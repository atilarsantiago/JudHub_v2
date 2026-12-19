"""python manage.py projuris_api_ouro [--hoje] [--manter]

Teste de ouro da base da API do ProJuris no lugar das prontas: roda o motor duas vezes, uma com as bases prontas em uso
e outra com as mesmas bases trocando só garantias e liberações pela conversão da base da API, e compara os resultados.

- sem --hoje (congelado): a base da API vai só até a data da última garantia pronta (cadastros até aquele dia) e o
  arquivo leva a mesma data. O que diferir é mudança feita no ProJuris depois disso (liberação, status, valor) ou
  diferença de conversão: o relatório lista as diferenças para explicar uma a uma;
- com --hoje: a base da API inteira, com a data de hoje: mostra o que muda no painel ao trocar.

Só lê as bases. Grava a cópia das bases e as saídas do motor em JUDHUB_PASTA_DADOS/tmp (apagadas no fim, salvo
--manter) e o relatório em JUDHUB_PASTA_DADOS/projuris_api/ouro/<data_hora>.json.
"""
import datetime as dt
import json
import shutil
from pathlib import Path

import pandas as pd
from django.core.management.base import BaseCommand, CommandError

from judhub.desempenho import FilhosEmVelocidadeNormal
from motor import atualizacao
from motor import execucao as ex
from motor import projuris_api as api
from motor import projuris_api_motor as pm


def montar_copia(prontas, destino, convertidas, data_nome, ate=None):
    """Cópia das bases prontas com garantias e liberações trocadas pela conversão (o motor lê a de data mais nova)."""
    trocar = {f"projuris/{t}" for t in convertidas}
    shutil.copytree(prontas, destino, ignore=lambda d, nomes: [n for n in nomes if n.endswith(".json")])
    for t, df in convertidas.items():
        pasta = destino / "projuris" / t
        for a in pasta.glob("????-??-??.parquet"):
            if a.name[:10] >= data_nome:
                a.unlink()  # na cópia: só a conversão fica como a mais nova
        if ate:
            df = df[df["data_de_cadastro"] < pd.Timestamp(ate) + pd.Timedelta(days=1)]
        df.to_parquet(pasta / f"{data_nome}.parquet", index=False)
    return trocar


MUTAVEIS = ("status", "liberada", "valor_liberado", "valor_resgatado", "data_liberacao", "motivo_da_liberacao", "ultima_modificacao", "bloqueio_classificacao", "tipo_de_bloqueio",
            "numero_atual_sem_mascara", "chave_processo", "uf_foro", "pasta_anterior", "nota")


def igualar(prontas, convertidas, ate):
    """Prova da conversão: tira os registros cadastrados depois das prontas e volta, nos registros que casam um a um,
    os campos que o ProJuris muda com o tempo (status, liberação, classificação, número) ao valor das prontas. O que
    vem da conversão (pasta, valores, datas de cadastro, tipo de garantia, documento, motivo...) fica como convertido.
    Se o motor der o mesmo resultado, a conversão está certa e toda diferença do modo normal é mudança no ProJuris."""
    saida, info = {}, {}
    for t, df in convertidas.items():
        ref = pd.read_parquet(pm._ult(prontas, t))
        val = "valor_resgatado" if t == "liberacoes" else "valor_da_garantia"

        def chave(x):
            partes = [x["pasta"], x["data_de_cadastro"].dt.strftime("%Y-%m-%d"), x[val].round(2),
                      x["numero_do_documento"], x["data_de_inclusao_inicio_da_vigencia"], x["garantia"]]
            k = pd.Series(["|".join(map(str, t)) for t in zip(*[p.astype(object).tolist() for p in partes])],
                          index=x.index)
            return k + "#" + x.assign(_k=k).groupby("_k").cumcount().astype(str)
        a = df.copy()
        a["_k"] = chave(a)
        cols = [c for c in MUTAVEIS if c in a.columns and c in ref.columns]
        b = ref.assign(_k=chave(ref))[["_k"] + cols]
        assert not b["_k"].duplicated().any() and not a["_k"].duplicated().any()
        casa = a["_k"].isin(set(b["_k"]))
        sem_par = a[~casa]
        a = a[casa].drop(columns=cols).merge(b, on="_k", how="left")[list(df.columns) + ["_k"]]
        novos = sem_par[sem_par["data_de_cadastro"] >= pd.Timestamp(ate)]
        info[t] = {"casados": int(casa.sum()), "sem_par": len(sem_par), "sem_par_cadastrados_no_dia": len(novos),
                   "prontas": len(ref)}
        ordem = pd.Series(range(len(b)), index=b["_k"].values)  # mesma ordem de linhas das prontas (o motor
        a = a.iloc[ordem.loc[a["_k"]].argsort().values]       # numera registros pela posição em algumas saídas)
        saida[t] = a.drop(columns="_k").reset_index(drop=True)  # só os que existem nas prontas
    return saida, info


def chaves_folha(d, caminho=""):
    if isinstance(d, dict):
        for k, v in d.items():
            yield from chaves_folha(v, f"{caminho}/{k}")
    else:
        yield caminho, d


class Command(BaseCommand):
    help = "Teste de ouro: motor com as prontas x motor com a base da API do ProJuris (garantias e liberações)."

    def add_arguments(self, parser):
        parser.add_argument("--hoje", action="store_true", help="base da API inteira, com a data de hoje")
        parser.add_argument("--manter", action="store_true", help="não apaga a cópia das bases nem as saídas")
        parser.add_argument("--igualar", action="store_true",
                            help="prova da conversão: só registros das prontas, com os campos que mudam no ProJuris "
                                 "voltados ao valor delas (o resultado tem de ser idêntico)")
        parser.add_argument("--historico", help="historico.csv.gz do painel de auditoria (ou a pasta dele)")

    def handle(self, *args, hoje=False, manter=False, historico=None, igualar_=False, **op):
        igualar_ = op.get("igualar", False)
        try:  # a trava do motor: nenhuma rodada (nem do agendador) junto com o teste (memória e bases fixas)
            trava = atualizacao.assumir("teste de ouro da base da API")
        except atualizacao.JaRodando as e:
            raise CommandError(str(e))
        tmp = None
        try:
            prontas = ex.pasta_prontas()
            hist = ex.achar_historico(historico)
            tmp = ex.criar_tmp("ouro_api")
            convertidas, refs = pm.converter(prontas)
            data_ref = min(r[:10] for r in refs.values())
            data_nome, ate = (dt.date.today().isoformat(), None) if hoje else (data_ref, data_ref)
            info_igualar = None
            if igualar_:
                convertidas, info_igualar = igualar(prontas, convertidas, data_ref)
                self.stdout.write(f"Igualado: {info_igualar}")
            copia = tmp / "prontas"
            montar_copia(prontas, copia, convertidas, data_nome, ate)
            self.stdout.write(f"Motor com as prontas ({prontas})...")
            with FilhosEmVelocidadeNormal():
                _, s1 = ex.rodar(ex.SCRIPT_APP, tmp / "prontas.json", hist, tmp, prontas=prontas)
                self.stdout.write(f"  {s1} s. Motor com a base da API ({'hoje' if hoje else 'congelada em ' + data_ref})...")
                _, s2 = ex.rodar(ex.SCRIPT_APP, tmp / "api.json", hist, tmp, prontas=copia)
            self.stdout.write(f"  {s2} s. Comparando...")
            a = json.loads((tmp / "prontas.json").read_text(encoding="utf-8"))
            b = json.loads((tmp / "api.json").read_text(encoding="utf-8"))
            difs = ex.comparar(b, a, limite=200)
            ta, tb = ex.totais(a, hist), ex.totais(b, hist)
            resumo_a, resumo_b = dict(chaves_folha(a.get("meta", {}))), dict(chaves_folha(b.get("meta", {})))
            meta_difs = {k: [resumo_a.get(k), resumo_b.get(k)] for k in sorted(set(resumo_a) | set(resumo_b))
                         if resumo_a.get(k) != resumo_b.get(k) and k not in ("/gerado",) and not k.startswith("/bases")}
            rel = {"modo": "hoje" if hoje else ("igualado" if igualar_ else "congelado"), "igualar": info_igualar, "data_das_prontas": data_ref, "referencias": refs,
                   "linhas_api": {t: len(df) for t, df in convertidas.items()},
                   "conferencia_colunas": pm.comparar(prontas, convertidas, ate=None if hoje else data_ref),
                   "totais_prontas": ta, "totais_api": tb, "diferencas": difs["total"],
                   "diferencas_por_bloco": difs["por_bloco"], "primeiras": difs["itens"], "meta_diferente": meta_difs}
            pasta_rel = ex.pasta_gravavel(Path(api.pasta()) / "ouro")
            pasta_rel.mkdir(parents=True, exist_ok=True)
            arq = pasta_rel / f"{ex.carimbo()}_{rel['modo']}.json"
            arq.write_text(json.dumps(rel, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        finally:
            try:
                if tmp is not None and not manter:
                    ex.apagar_tmp(tmp)
            finally:
                atualizacao.soltar(trava)
        self.stdout.write(json.dumps({"totais_prontas": ta, "totais_api": tb, "diferencas": difs["total"],
                                      "por_bloco": difs["por_bloco"]}, ensure_ascii=False, indent=1))
        for k, (x, y) in list(meta_difs.items())[:60]:
            self.stdout.write(f"  meta{k}: prontas {x} | API {y}")
        self.stdout.write(f"Relatório: {arq}")

"""Base da API do ProJuris no formato das bases prontas (garantias e liberações), para o motor e a busca.

Só LÊ: a base local da API (projuris_api/<servico>.parquet), a lista de processos da extração da outra frente
(projuris/extracao/processo*.jsonl.gz: liga o id do processo à pasta, ao número, ao status e ao tipo de ação) e as
bases prontas em uso (a última garantias/liberacoes dá a ordem e o tipo das colunas e a grafia dos valores; a última
processos dá a UF do foro, que a API não traz em texto). Grava só em C:\\JudHub\\dados.

De/para (conferido com as prontas de 15/12/2026: 99,9% ou mais iguais em cada coluna usada pelo motor; o resto é
mudança feita no ProJuris depois daquela data):
- garantias: valor -> valor_da_garantia, valor-liberado -> valor_liberado, valor-resgatado -> valor_resgatado,
  data-cadastro -> data_de_cadastro, data-inclusao -> data_de_inclusao_inicio_da_vigencia, garan-data-lan ->
  data_de_lancamento, garantia-data-doc -> data_do_documento, data-liberacao -> data_liberacao, id-garantia-garantia ->
  garantia, id-tipo-bloqueio-custom-nome -> tipo_de_bloqueio, id-bloqueio-custom-nome -> bloqueio_classificacao,
  garant-contarazao -> conta_razao, numerosap -> numero_do_documento, detalhes -> nota, liberada T/F -> Sim/Não;
  do processo: pasta, numero-sem-mascara (chave_processo = os 20 primeiros dígitos), status (A/B/E/P por extenso),
  id-tipo-acao-tipo-acao -> tipo_de_acao, serial-import, pasta-anterior-custom; uf_foro das prontas de processos.
- liberações: data-cadastro, data-liberacao, valor-resgatado, id-motivo-liberacao-motivo-lib -> motivo_da_liberacao;
  o resto vem da garantia liberada (valor, valor liberado, tipo, classificação, documento) e do processo (natureza).
Valores de texto saem na grafia das prontas (acentos e espaços), pela forma sem acento; texto vazio ou "-" vira nulo.
"""
import gzip
import json
import os
import re
import shutil
import unicodedata
from pathlib import Path

import pandas as pd

from . import projuris_api as api

STATUS = {"A": "Em Andamento", "B": "Baixa Provisória", "E": "Encerrado", "P": "Pré-Cadastrados"}
CAMPOS_PROCESSO = ("id-processo", "pasta", "numero-sem-mascara", "status", "id-tipo-acao-tipo-acao",
                   "id-natureza-natureza", "serial-import", "pasta-anterior-custom")
TABELAS = {"garantias": "garantia", "liberacoes": "liberacao-garantia"}
CATEGORIAS = ("status", "tipo_de_acao", "natureza", "bloqueio_classificacao", "tipo_de_bloqueio", "garantia", "conta_razao",
              "nota", "pasta_anterior", "numero_do_documento", "motivo_da_liberacao", "liberada")


class SemDados(Exception):
    """Falta alguma base para montar (a da API, a lista de processos ou a referência das prontas)."""


def arquivos_processos():
    return sorted(api.pasta_extracao().glob("processo*.jsonl.gz"))


def arq_mapa():
    return api.pasta() / "processos_mapa.parquet"


def mapa_processos():
    """id do processo -> pasta, número, status... (da extração da outra frente). Guardado em parquet e refeito só
    quando os arquivos da extração mudam (ler os .jsonl.gz leva minutos)."""
    arqs = arquivos_processos()
    if not arqs:
        raise SemDados("a lista de processos da extração do ProJuris (processo*.jsonl.gz) não foi encontrada")
    assinatura = [[a.name, a.stat().st_size, a.stat().st_mtime_ns] for a in arqs]
    meta = arq_mapa().with_suffix(".json")
    try:
        if json.loads(meta.read_text(encoding="utf-8")) == assinatura and arq_mapa().is_file():
            return pd.read_parquet(arq_mapa())
    except (OSError, ValueError):
        pass
    linhas = []
    # "recentes" por último: vale a leitura mais nova do mesmo processo
    for a in sorted(arqs, key=lambda p: ("recentes" in p.name, p.name)):
        with gzip.open(a, "rt", encoding="utf-8") as f:
            for linha in f:
                r = json.loads(linha)
                linhas.append(tuple(r.get(k) for k in CAMPOS_PROCESSO))
    m = pd.DataFrame(linhas, columns=CAMPOS_PROCESSO).astype("string")
    del linhas
    m = m[m["id-processo"].notna()].drop_duplicates("id-processo", keep="last").reset_index(drop=True)
    api.pasta().mkdir(parents=True, exist_ok=True)
    tmp = arq_mapa().with_name("processos_mapa.parcial.parquet")
    m.to_parquet(tmp, index=False)
    os.replace(tmp, arq_mapa())
    meta.write_text(json.dumps(assinatura), encoding="utf-8")
    return m


def _ult(prontas, tabela, ignorar=()):
    fora = {Path(x).resolve() for x in ignorar}
    arqs = [a for a in sorted(Path(prontas, "projuris", tabela).glob("????-??-??.parquet")) if a.resolve() not in fora]
    return arqs[-1] if arqs else None


RESGATADOR = {"A": "Adverso", "C": "Cliente"}  # código do campo "resgatador" da liberação (conferido com as prontas)


def _conserta(v):
    """Texto importado do CSV com acento trocado (UTF-8 lido como Latin-1): volta ao certo; o resto fica igual.
    O espaço não separável no fim (UTF-8 C2 A0) chegou só com o "Â" (o A0 foi cortado como espaço): é recomposto."""
    if isinstance(v, str) and v.endswith("\u00c2"):
        v = v + "\u00a0"
    try:
        return v.encode("latin-1").decode("utf-8")
    except (UnicodeError, AttributeError):
        return v


def _dobra(v):
    return re.sub(r"[^A-Z0-9]", "", unicodedata.normalize("NFKD", str(v)).encode("ascii", "ignore").decode().upper())


def _grafia(serie, referencia):
    """Cada valor na grafia usada nas prontas (a mais frequente, quando há mais de uma com a mesma forma sem acento)."""
    ref = pd.Series(referencia).dropna()
    exatos = set(ref.unique())
    canon = {}
    for v in ref.value_counts().index:  # a mais frequente primeiro
        canon.setdefault(_dobra(v), v)

    def um(v):
        if v is None or v is pd.NA or (isinstance(v, float) and pd.isna(v)):
            return None
        v = _conserta(str(v))
        if v.strip() in ("", "-"):
            return None
        return v if v in exatos else canon.get(_dobra(v), v)
    return serie.astype(object).map(um)


def _chave(n):
    if n is None or n is pd.NA:
        return None
    m = re.match(r"\d{20}", str(n))
    return m.group(0) if m else (str(n) or None)


def _num(s):
    return pd.to_numeric(s, errors="coerce")


def _data(s):
    return pd.to_datetime(s, errors="coerce", format="ISO8601")


def _com_processo(df, procs, ufs):
    d = df.merge(procs.rename(columns={k: f"p.{k}" for k in procs.columns if k != "id-processo"}),
                 on="id-processo", how="left")
    return d.merge(ufs, left_on="p.pasta", right_on="_pasta", how="left")


def converter(prontas, ignorar=()):
    """{tabela: DataFrame no formato da última base pronta}. 'ignorar': arquivos que não servem de referência (os
    que esta própria conversão gravou antes)."""
    ref_arq = {t: _ult(prontas, t, ignorar) for t in TABELAS}
    if not all(ref_arq.values()):
        raise SemDados("faltam as bases prontas de garantias ou liberações para servir de modelo")
    prc = _ult(prontas, "processos")
    if prc is None:
        raise SemDados("faltam as bases prontas de processos (UF do foro)")
    for s in TABELAS.values():
        if not api.arq_base(s).is_file():
            raise SemDados(f"a base da API '{s}' ainda não foi carregada")
    procs = mapa_processos()
    ufs = pd.read_parquet(prc, columns=["pasta", "uf_foro"]).astype("string").dropna(subset=["pasta"]) \
        .drop_duplicates("pasta", keep="last").rename(columns={"pasta": "_pasta"})
    g = api.carregar("garantia")
    gp = _com_processo(g, procs, ufs)
    garantia_cols = {
        "valor_da_garantia": _num(gp["valor"]), "valor_liberado": _num(gp["valor-liberado"]),
        "valor_resgatado": _num(gp["valor-resgatado"]), "data_de_cadastro": _data(gp["data-cadastro"]),
        "data_de_inclusao_inicio_da_vigencia": _data(gp["data-inclusao"]), "data_de_lancamento": _data(gp["garan-data-lan"]),
        "data_do_documento": _data(gp["garantia-data-doc"]), "data_liberacao": _data(gp["data-liberacao"]),
        "garantia": gp["id-garantia-garantia"], "tipo_de_bloqueio": gp["id-tipo-bloqueio-custom-nome"],
        "bloqueio_classificacao": gp["id-bloqueio-custom-nome"], "conta_razao": gp["garant-contarazao"],
        "numero_do_documento": gp["numerosap"], "nota": gp["detalhes"],
        # quem cadastrou e quando mudou: o motor tira linhas iguais (DISTINCT); sem eles, garantias/liberações diferentes
        # com os mesmos valores virariam uma só
        "cadastrado_por": gp["id-usuario-cadastro-nome"].map(_conserta), "ultima_modificacao": _data(gp["ultima-modificacao"]),
        "liberada": gp["liberada"].map({"T": "Sim", "F": "Não"}),
    }
    processo_cols = lambda d: {  # noqa: E731
        "chave_processo": d["p.numero-sem-mascara"].map(_chave), "numero_atual_sem_mascara": d["p.numero-sem-mascara"],
        "pasta": d["p.pasta"], "pasta_anterior": d["p.pasta-anterior-custom"], "serial_import": d["p.serial-import"],
        "status": d["p.status"].map(STATUS), "tipo_de_acao": d["p.id-tipo-acao-tipo-acao"], "uf_foro": d["uf_foro"],
        "natureza": d["p.id-natureza-natureza"]}
    saida = {"garantias": pd.DataFrame({**processo_cols(gp), **garantia_cols})}
    lib = api.carregar("liberacao-garantia")
    gl = pd.DataFrame({"id-processo-garantia": g["id-processo-garantia"], "id-processo": g["id-processo"],
                       **{f"g.{k}": v for k, v in garantia_cols.items()}})
    lp = _com_processo(lib.merge(gl, on="id-processo-garantia", how="left"), procs, ufs)
    saida["liberacoes"] = pd.DataFrame({
        **processo_cols(lp), **{k: lp[f"g.{k}"] for k in garantia_cols},
        "data_de_cadastro": _data(lp["data-cadastro"]), "data_liberacao": _data(lp["data-liberacao"]),
        "valor_resgatado": _num(lp["valor-resgatado"]), "motivo_da_liberacao": lp["id-motivo-liberacao-motivo-lib"],
        "cadastrado_por": lp["id-usuario-cadastro-nome"].map(_conserta), "ultima_modificacao": _data(lp["ultima-modificacao"]),
        "numero_do_documento_protocolo": lp["numero-alvara"].where(lp["numero-alvara"].str.strip() != ""),
        "resgatado_por": lp["resgatador"].map(RESGATADOR)})
    for t, df in saida.items():
        ref = pd.read_parquet(ref_arq[t])
        for c in CATEGORIAS:
            if c in df.columns and c in ref.columns:
                df[c] = _grafia(df[c], ref[c])
        # mesmas colunas, na mesma ordem e com o mesmo tipo das prontas; as que a API não traz ficam vazias
        out = pd.DataFrame(index=df.index)
        for c, tipo in ref.dtypes.items():
            v = df[c] if c in df.columns else pd.Series(None, index=df.index, dtype=object)
            if str(tipo).startswith("datetime"):
                v = pd.to_datetime(v, errors="coerce")
                if getattr(v.dt, "tz", None) is not None:
                    v = v.dt.tz_localize(None)
                r_ = ref[c].dropna()
                if len(r_) and (r_ == r_.dt.normalize()).all():
                    v = v.dt.normalize()  # nas prontas esta data vem sem hora: a API também passa a vir sem
                out[c] = v.astype(tipo)
            elif str(tipo).startswith(("float", "int")):
                out[c] = pd.to_numeric(v, errors="coerce").astype("float64")
            else:
                out[c] = v.astype(object).where(pd.notna(v), None).astype(tipo)
        saida[t] = out.reset_index(drop=True)
    return saida, {t: ref_arq[t].name for t in TABELAS}


def comparar(prontas, convertidas, ate=None, ignorar=()):
    """Concordância coluna a coluna entre a conversão e as prontas, casando registro a registro por
    (pasta, dia do cadastro, valor) quando o trio é único dos dois lados. 'ate': só registros cadastrados até a data
    da base pronta (os de depois não existem nela)."""
    r = {}
    for t, df in convertidas.items():
        ref = pd.read_parquet(_ult(prontas, t, ignorar))
        if ate:
            df = df[df["data_de_cadastro"] < pd.Timestamp(ate) + pd.Timedelta(days=1)]
        val = "valor_resgatado" if t == "liberacoes" else "valor_da_garantia"
        chave = lambda x: x["pasta"].astype(str) + "|" + x["data_de_cadastro"].dt.strftime("%Y-%m-%d") + "|" \
            + x[val].round(2).astype(str)  # noqa: E731
        a, b = df.assign(_k=chave(df)), ref.assign(_k=chave(ref))
        a, b = a[~a._k.duplicated(keep=False)], b[~b._k.duplicated(keep=False)]
        m = b.merge(a, on="_k", suffixes=("", "__api"))
        cols, fora = {}, []
        for c in ref.columns:
            if c + "__api" not in m.columns or m[c].isna().all():
                continue
            if df[c].isna().all():
                fora.append(c)  # a conversão não traz esta coluna (o motor e a busca não a usam)
                continue
            x, y = m[c], m[c + "__api"]
            if str(x.dtype).startswith("float"):
                igual = ((x - y).abs() < 0.005) | (x.isna() & y.isna())
            else:
                igual = (x.astype(str) == y.astype(str)) | (x.isna() & y.isna())
            cols[c] = round(float(igual.mean()), 5)
        r[t] = {"api": len(df), "prontas": len(ref), "casados": len(m), "colunas": cols, "nao_trazidas": fora}
    return r


# ---------------------------------------------------------------------------------------------------------------------
# Uso no motor (desligado até o OK do Átila: a chave fica em projuris_api/usar_no_motor.json, ligada pela tela)
# ---------------------------------------------------------------------------------------------------------------------
NOME_NO_MOTOR = "ProJuris (API) no motor"
COLUNAS_DO_MOTOR = {
    "garantias": ("pasta", "chave_processo", "status", "tipo_de_acao", "uf_foro", "bloqueio_classificacao", "conta_razao",
                  "data_de_cadastro", "data_de_inclusao_inicio_da_vigencia", "data_liberacao", "garantia", "liberada",
                  "numero_do_documento", "tipo_de_bloqueio", "valor_da_garantia", "valor_liberado", "valor_resgatado"),
    "liberacoes": ("pasta", "chave_processo", "natureza", "status", "bloqueio_classificacao", "garantia", "liberada",
                   "numero_do_documento", "tipo_de_bloqueio", "valor_da_garantia", "valor_liberado", "data_de_cadastro",
                   "data_liberacao", "motivo_da_liberacao", "valor_resgatado"),
}
MIN_IGUAIS = 0.97  # por coluna, nos registros casados (o resto é mudança feita no ProJuris depois das prontas)
MIN_CASADOS = 0.5  # registros casados um a um / registros das prontas
MAX_DIF_LINHAS = (50, 0.005)  # registros até a data das prontas: diferença máxima (absoluta, fração)
MAX_DIF_VALOR = 0.005  # soma dos valores até a data das prontas: diferença máxima (fração)
MAX_NULOS_A_MAIS = 0.005  # pasta, número e status vazios: no máximo isto acima da fração vazia nas prontas
MAX_NULOS_NOVOS = 0.02  # nos registros cadastrados depois das prontas (processo ainda fora da lista da extração)
MAX_DIAS_API = 2  # a base da API parada há mais que isto (sem atualização com sucesso) não entra no motor
CHAVES_DE_PROCESSO = ("pasta", "chave_processo", "status")
MAX_IGUAIS_A_MAIS = 0.002  # linhas inteiras repetidas (o motor faz DISTINCT): no máximo isto acima da fração das prontas


def arq_chave():
    return api.pasta() / "usar_no_motor.json"


def ligado():
    try:
        return bool(json.loads(arq_chave().read_text(encoding="utf-8")).get("ligado"))
    except (OSError, ValueError, AttributeError):
        return False


def ligar(ligado_, quem):
    import datetime as dt
    api.pasta().mkdir(parents=True, exist_ok=True)
    tmp = arq_chave().with_name("usar_no_motor.json.parcial")
    tmp.write_text(json.dumps({"ligado": bool(ligado_), "por": quem,
                               "quando": dt.datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False),
                   encoding="utf-8")
    os.replace(tmp, arq_chave())


def conferir_conversao(prontas, convertidas):
    """Lista de problemas (vazia = pode usar). Compara com as últimas prontas, só nos registros até a data delas."""
    problemas, rel = [], {}
    for t, df in convertidas.items():
        ref_arq = _ult(prontas, t)
        ate = ref_arq.name[:10]
        ref = pd.read_parquet(ref_arq, columns=["data_de_cadastro", "valor_resgatado" if t == "liberacoes"
                                                 else "valor_da_garantia"])
        val = ref.columns[1]
        ate_ts = pd.Timestamp(ate) + pd.Timedelta(days=1)
        nosso = df[df["data_de_cadastro"] < ate_ts]
        r = comparar(prontas, {t: df}, ate=ate)[t]
        rel[t] = r
        if r["casados"] < MIN_CASADOS * max(1, r["prontas"]):
            problemas.append(f"{t}: só {r['casados']} de {r['prontas']} registros casaram com as prontas")
        ref_cols = pd.read_parquet(ref_arq, columns=[c for c in COLUNAS_DO_MOTOR[t]])
        for c in COLUNAS_DO_MOTOR[t]:
            if df[c].isna().all() and ref_cols[c].notna().any():  # usada pelo motor, preenchida nas prontas
                problemas.append(f"{t}.{c}: veio vazia na conversão (nas prontas tem valores)")
            elif c in r["colunas"] and r["colunas"][c] < MIN_IGUAIS:
                problemas.append(f"{t}.{c}: só {r['colunas'][c]:.1%} igual às prontas")
        # o motor tira linhas inteiras iguais: se a conversão deixar iguais registros que nas prontas são diferentes
        # (falta de algum campo que os distingue), o valor deles seria contado uma vez só
        ref_todo = pd.read_parquet(ref_arq)
        rep_ref = float(ref_todo.astype(str).duplicated().mean()) if len(ref_todo) else 0.0
        rep = float(nosso.astype(str).duplicated().mean()) if len(nosso) else 0.0
        del ref_todo
        if rep > rep_ref + MAX_IGUAIS_A_MAIS:
            problemas.append(f"{t}: {rep:.2%} das linhas ficam iguais a outra na conversão x {rep_ref:.2%} nas prontas "
                             "(o motor contaria uma vez só)")
        novos = df[df["data_de_cadastro"] >= ate_ts]
        for c in CHAVES_DE_PROCESSO:
            vazio_ref = float(ref_cols[c].isna().mean()) if len(ref_cols) else 0.0
            vazio = float(df[c].isna().mean()) if len(df) else 0.0
            if vazio > vazio_ref + MAX_NULOS_A_MAIS:
                problemas.append(f"{t}.{c}: {vazio:.1%} vazio na conversão x {vazio_ref:.1%} nas prontas")
            if len(novos) and float(novos[c].isna().mean()) > vazio_ref + MAX_NULOS_NOVOS:
                problemas.append(f"{t}.{c}: {novos[c].isna().mean():.1%} vazio nos {len(novos)} registros novos "
                                 "(processos ainda fora da lista da extração?)")
        dif = abs(len(nosso) - len(ref))
        if dif > max(MAX_DIF_LINHAS[0], MAX_DIF_LINHAS[1] * len(ref)):
            problemas.append(f"{t}: {len(nosso)} registros até {ate} na API x {len(ref)} nas prontas")
        sa, sb = float(nosso[val].fillna(0).sum()), float(ref[val].fillna(0).sum())
        if sb and abs(sa - sb) / abs(sb) > MAX_DIF_VALOR:
            problemas.append(f"{t}: soma de {val} até {ate} difere {abs(sa - sb) / abs(sb):.2%} das prontas")
    return problemas, rel


def _ligar_arvore(origem, destino):
    """Cópia da árvore por links (mesmo disco: não ocupa espaço; o arquivo da área trocado depois não afeta a cópia)."""
    for raiz, _, arqs in os.walk(origem):
        d = Path(destino) / Path(raiz).relative_to(origem)
        d.mkdir(parents=True, exist_ok=True)
        for a in arqs:
            if a.endswith(".parquet"):
                try:
                    os.link(Path(raiz) / a, d / a)
                except FileExistsError:
                    raise  # nunca grava por cima do que já está no destino (poderia ser um link para a área)
                except OSError:
                    shutil.copy2(Path(raiz) / a, d / a)
            elif a.endswith(".json"):  # registros pequenos (ex.: pbl/diarios.json): cópia, nunca link
                shutil.copy2(Path(raiz) / a, d / a)


def data_da_base():
    """Até que dia a base da API está em dia, e de onde vem cada parte: (data, {parte: data}). É a menor entre
    - a última busca de novidades com sucesso (registros novos);
    - a última releitura que leu garantia e liberação até o fim (mudanças em registros antigos: liberação, valor, status
      da garantia; a busca de novidades não as traz);
    - os arquivos da lista de processos da extração (pasta, número e status do processo).
    Falta alguma: SemDados (a rodada usa as prontas)."""
    import datetime as dt

    from .models import Conferencia
    partes = {}
    ok = Conferencia.objects.filter(fonte_nome=api.NOME_FONTE, resultado__in=("atualizada", "sem_mudanca")) \
        .order_by("-quando").first()
    if ok is None:
        raise SemDados("a base da API ainda não foi atualizada com sucesso")
    partes["novidades"] = ok.quando.astimezone().date().isoformat()
    for s in TABELAS.values():
        feita, achou_fim = None, False
        for c in Conferencia.objects.filter(fonte_nome=api.NOME_RELEITURA,
                                            resultado__in=("atualizada", "incompleto", "erro", "ocupado")) \
                .order_by("-quando")[:60]:
            v = ((c.detalhe or {}).get("servicos") or {}).get(s) or {}
            if not achou_fim:
                if not (v.get("completo") or v.get("fim_da_tabela")):
                    continue
                achou_fim = True
            elif not v.get("paginas"):
                continue  # madrugada sem página lida desta tabela: a leitura continuou depois
            # a leitura que chegou ao fim (ou um pedaço dela): vale o dia da madrugada em que ela começou do zero
            if not v.get("retomada"):
                feita = c.quando.astimezone().date().isoformat()
                break
        if feita is None:
            raise SemDados(f"ainda não houve releitura completa de '{s}' (as mudanças em registros antigos só vêm por ela)")
        partes[f"releitura {s}"] = feita
    arqs = arquivos_processos()
    if not arqs:
        raise SemDados("a lista de processos da extração do ProJuris não foi encontrada")
    partes["lista de processos"] = dt.datetime.fromtimestamp(max(a.stat().st_mtime for a in arqs)).date().isoformat()
    return min(partes.values()), partes


def preparar_para_rodada(prontas, tmp, hoje=None):
    """Bases para uma rodada do motor. Com a chave ligada: as prontas com garantias e liberações da API (convertidas
    e conferidas); se algo falhar, as prontas como estão, com o motivo. Devolve (pasta, info) e registra o resultado."""
    import datetime as dt

    from .models import Conferencia
    if not ligado():
        return prontas, {"usada": False, "motivo": "desligada"}
    info = {"usada": False}
    try:
        data_api, partes = data_da_base()
        info["datas"] = partes
        hoje_ = hoje or dt.date.today()
        mais_nova = max(a.name[:10] for a in (_ult(prontas, t) for t in TABELAS) if a is not None)
        if (hoje_ - dt.date.fromisoformat(data_api)).days > MAX_DIAS_API:
            raise SemDados(f"a base da API está em dia só até {data_api} ({partes})")
        if mais_nova > data_api:
            raise SemDados(f"as bases prontas ({mais_nova}) são mais novas que a base da API ({data_api}: {partes})")
        convertidas, refs = converter(prontas)
        problemas, rel = conferir_conversao(prontas, convertidas)
        info["conferencia"] = {t: {k: v for k, v in r.items() if k != "nao_trazidas"} for t, r in rel.items()}
        if problemas:
            raise SemDados("; ".join(problemas)[:600])
        destino = Path(tmp) / "prontas_api"
        _ligar_arvore(prontas, destino)
        nome = data_api  # a data em que a base da API está em dia por inteiro (o motor usa a data do nome)
        for t, df in convertidas.items():
            pasta = destino / "projuris" / t
            for a in pasta.glob("????-??-??.parquet"):
                if a.name[:10] >= nome:
                    a.unlink()  # na cópia (link): a conversão é a mais nova
            df.to_parquet(pasta / f"{nome}.parquet", index=False)
        info.update(usada=True, registros={t: len(df) for t, df in convertidas.items()}, data=nome)
        Conferencia.objects.create(fonte_nome=NOME_NO_MOTOR, resultado="atualizada", detalhe=info)
        return destino, info
    except Exception as e:
        info.update(usada=False, motivo=f"{type(e).__name__}: {e}"[:700] if not isinstance(e, SemDados) else str(e)[:700])
        shutil.rmtree(Path(tmp) / "prontas_api", ignore_errors=True)
        try:  # sem o registro (banco ocupado) a rodada segue com as prontas; o motivo vai no detalhe da rodada
            Conferencia.objects.create(fonte_nome=NOME_NO_MOTOR, resultado="erro", detalhe=info)
        except Exception:
            pass
        return prontas, info


def situacao_no_motor():
    from .models import Conferencia
    try:
        chave = json.loads(arq_chave().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        chave = {}
    return {"ligado": ligado(), "chave": chave,
            "ultima": Conferencia.objects.filter(fonte_nome=NOME_NO_MOTOR).order_by("-quando").first()}

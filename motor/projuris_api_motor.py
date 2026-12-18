"""Base da API do ProJuris no formato das bases prontas (garantias e liberações), para o motor e a busca.

Só LÊ: a base local da API (projuris_api/<servico>.parquet; a de processos liga o id do processo à pasta, ao número, ao
status e ao tipo de ação; sem ela, vale a lista da extração da outra frente, projuris/extracao/processo*.jsonl.gz) e as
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


def _processos_da_api():
    """As colunas do mapa na base de processos da API (atualizada de hora em hora), ou None se ela não serve."""
    import pyarrow.parquet as pq
    a = api.arq_base("processo")
    if not a.is_file():
        return None
    try:
        if not set(CAMPOS_PROCESSO) <= set(pq.read_schema(a).names):
            return None
        m = pd.read_parquet(a, columns=list(CAMPOS_PROCESSO)).astype("string")
    except (OSError, ValueError) as e:
        raise SemDados(f"a base de processos da API não abriu ({type(e).__name__})") from e
    m = m[m["id-processo"].notna()].drop_duplicates("id-processo", keep="last").reset_index(drop=True)
    return m if len(m) else None


def origem_dos_processos():
    """("api", dia) com a base de processos da API em dia; senão ("extracao", dia) da lista da extração da outra frente.
    A data mostrada e os dados usados saem da mesma escolha. Nenhuma das duas: SemDados."""
    import datetime as dt
    motivo = "não foi carregada"
    try:
        if _processos_da_api() is not None:
            return "api", em_dia("processo")
    except SemDados as e:
        motivo = str(e)
    arqs = arquivos_processos()
    if not arqs:
        raise SemDados("a lista de processos da extração do ProJuris não foi encontrada e a base de processos da API não "
                       f"serve: {motivo}")
    return "extracao", dt.datetime.fromtimestamp(max(a.stat().st_mtime for a in arqs)).date().isoformat()


def mapa_processos(origem=None):
    """id do processo -> pasta, número, status..., da origem escolhida (origem_dos_processos). O da extração fica guardado
    em parquet e é refeito só quando os arquivos dela mudam (ler os .jsonl.gz leva minutos)."""
    if (origem or origem_dos_processos()[0]) == "api":
        m = _processos_da_api()
        if m is None:
            raise SemDados("a base de processos da API sumiu no meio da rodada")
        return m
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


def converter(prontas, ignorar=(), origem=None):
    """{tabela: DataFrame no formato da última base pronta}. 'origem': a dos processos (origem_dos_processos). 'ignorar': arquivos que não servem de referência (os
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
    procs = mapa_processos(origem)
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
NOME_PROCESSOS_NO_MOTOR = "ProJuris (API): processos no motor"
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


def _chaves():
    try:
        d = json.loads(arq_chave().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def ligado(parte="financeiro"):
    """parte "financeiro": garantias e liberações; "processos": a base de processos; "andamentos": os eventos
    recentes; "requisicoes": requisições e movimentação financeira (cada uma com chave própria, desligada até alguém ligar);
    "foto": a foto caso a caso feita pelo FarolJud (motor/foto.py)."""
    d = _chaves()
    d = d if parte == "financeiro" else d.get(parte)
    return bool(isinstance(d, dict) and d.get("ligado"))


def ligar(ligado_, quem, parte="financeiro"):
    import datetime as dt
    d = _chaves()
    v = {"ligado": bool(ligado_), "por": quem, "quando": dt.datetime.now().isoformat(timespec="seconds")}
    if parte == "financeiro":
        d.update(v)
    else:
        d[parte] = v
    api.pasta().mkdir(parents=True, exist_ok=True)
    tmp = arq_chave().with_name("usar_no_motor.json.parcial")
    tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, arq_chave())
    if parte == "foto" and not ligado_:
        from . import foto
        foto.descartar()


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
    - os processos (pasta, número e status): a base da API; sem ela, os arquivos da extração da outra frente.
    Falta alguma: SemDados (a rodada usa as prontas)."""
    from .models import Conferencia
    partes = {}
    ok = Conferencia.objects.filter(fonte_nome=api.NOME_FONTE, resultado__in=("atualizada", "sem_mudanca")) \
        .order_by("-quando").first()
    if ok is None:
        raise SemDados("a base da API ainda não foi atualizada com sucesso")
    partes["novidades"] = ok.quando.astimezone().date().isoformat()
    for s in TABELAS.values():
        partes[f"releitura {s}"] = em_dia(s, inteira_ate=MAX_DIAS_RELEITURA_INTEIRA)
    origem, dia = origem_dos_processos()
    partes["processos" if origem == "api" else "lista de processos"] = dia
    return min(partes.values()), partes


MAX_DIAS_RELEITURA_INTEIRA = 9  # garantias e liberações: a inteira (que tira os apagados) é no fim de semana


def em_dia(s, inteira_ate=None):
    """Até que dia as mudanças em registros antigos de 's' chegaram: a mais nova entre a última releitura inteira e a
    última passada pela ordem de modificação que chegou à marca. Nenhuma das duas: SemDados. inteira_ate: exige também
    uma releitura inteira de no máximo tantos dias (os apagados no ProJuris só saem por ela), ou a base equivalente a
    uma (md.em_dia_desde_a_carga: carga da extração completa, todas as mudanças desde antes dela e o total confere)."""
    import datetime as dt

    from . import projuris_api_modificados as md
    try:
        inteira = releitura_feita(s)
    except SemDados:
        if inteira_ate is not None and not md.em_dia_desde_a_carga(s):
            raise
        inteira = None
    if inteira_ate is not None:
        sem_falta = inteira_completa(s)  # do início ao fim numa vez só: a única que tira os apagados
        recente = sem_falta and (dt.date.today() - dt.date.fromisoformat(sem_falta)).days <= inteira_ate
        if not recente and md.em_dia_desde_a_carga(s):
            # ou: carga da extração completa + todas as mudanças desde antes dela + o total da tabela confere
            recente = True
        if not recente:
            raise SemDados(f"a última releitura inteira de '{s}' numa vez só (a que tira os apagados) é de "
                           f"{sem_falta or 'nunca'}")
    # as passadas pelas modificações valem só emendadas numa base inteira: desde antes da última releitura inteira, ou
    # desde antes da carga da extração completa
    pelas_mudancas = md.em_dia(s)
    e = md.estado().get(s, {})
    cobre, incerta_em = e.get("cobre_desde"), e.get("incerta_em")
    emenda_na_inteira = inteira and cobre and cobre[:10] < inteira and not (incerta_em and incerta_em >= inteira)
    if pelas_mudancas and not (emenda_na_inteira or md.em_dia_desde_a_carga(s)):
        pelas_mudancas = None
    if s in md.FILTRADOS:  # processos: a inteira levaria mais de 12 h; valem as passadas desde antes da extração
        pelas_mudancas = pelas_mudancas or md.em_dia_pelo_filtro(s)
    datas = [d for d in (inteira, pelas_mudancas) if d]
    if not datas:
        raise SemDados(f"ainda não houve releitura completa de '{s}' nem passada pelas modificações")
    return max(datas)


def inteira_completa(s):
    """Dia da última releitura de 's' lida do início ao fim numa madrugada só (completo): a que tira os apagados."""
    from .models import Conferencia
    for c in Conferencia.objects.filter(fonte_nome=api.NOME_RELEITURA,
                                        resultado__in=("atualizada", "incompleto", "erro", "ocupado")) \
            .order_by("-quando")[:60]:
        v = ((c.detalhe or {}).get("servicos") or {}).get(s) or {}
        if v.get("completo") and not v.get("retomada"):
            return c.quando.astimezone().date().isoformat()
    return None


def releitura_feita(s):
    """Dia da madrugada em que começou (do zero) a última releitura de 's' que chegou ao fim da tabela; senão SemDados."""
    from .models import Conferencia
    achou_fim = False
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
            return c.quando.astimezone().date().isoformat()
    raise SemDados(f"ainda não houve releitura completa de '{s}' (as mudanças em registros antigos só vêm por ela)")


def preparar_para_rodada(prontas, tmp, hoje=None):
    """Bases para uma rodada do motor: garantias e liberações da API (preparar_financeiro) e, à parte, os processos
    da API (preparar_processos). Cada parte que falhar fica com as prontas, com o motivo; a outra vale."""
    pasta, info = preparar_financeiro(prontas, tmp, hoje)
    if ligado("processos"):
        pasta, info["processos"] = preparar_processos(prontas, pasta, tmp, hoje)
    if ligado("andamentos"):  # depois dos processos: número, status e tipo de ação vêm dos processos em uso
        pasta, info["andamentos"] = preparar_andamentos(prontas, pasta, tmp, hoje)
    if ligado("requisicoes"):
        from . import projuris_api_requisicoes as rq
        pasta, info["requisicoes"] = rq.preparar(prontas, pasta, tmp, hoje)
    return pasta, info


def preparar_processos(prontas, pasta, tmp, hoje=None):
    """Processos da API no lugar do relatório 'processos', se a base estiver em dia (busca de novidades e releitura
    inteira) e a conversão bater com o relatório coluna a coluna. Devolve (pasta das bases, info)."""
    import datetime as dt

    from .models import Conferencia
    info = {"usada": False}
    if not api.arq_base("processo").is_file():  # antes da carga inicial: nem tenta (e não enche a tela de avisos)
        return pasta, {"usada": False, "motivo": "a base de processos da API ainda não foi carregada"}
    try:
        ok = None  # a última busca de novidades em que os processos vieram até o fim, sem erro
        for c in Conferencia.objects.filter(fonte_nome=api.NOME_FONTE).order_by("-quando")[:200]:
            v = ((c.detalhe or {}).get("servicos") or {}).get("processo") or {}
            if v.get("completo") and not v.get("erro"):
                ok = c
                break
        if ok is None:
            raise SemDados("a busca de novidades ainda não trouxe os processos até o fim")
        data_api = min(ok.quando.astimezone().date().isoformat(), em_dia("processo"))
        hoje_ = hoje or dt.date.today()
        if (hoje_ - dt.date.fromisoformat(data_api)).days > MAX_DIAS_PROCESSOS:
            raise SemDados(f"a base de processos da API está em dia só até {data_api}")
        ref = _ult(prontas, "processos")
        if ref is None or ref.name[:10] >= data_api:
            raise SemDados(f"o relatório de processos ({ref.name[:10] if ref else '-'}) não é mais velho que a API ({data_api})")
        Path(tmp).mkdir(parents=True, exist_ok=True)
        conv_arq, rel_arq = Path(tmp) / "processos_api.parquet", Path(tmp) / "processos_api.json"
        problemas, rel, registros = converter_em_processo(prontas, conv_arq, rel_arq)
        info["conferencia"] = rel
        if problemas:
            raise SemDados("; ".join(problemas)[:600])
        destino = Path(tmp) / "prontas_api"
        if Path(pasta) != destino:
            _ligar_arvore(prontas, destino)
        alvo = destino / "projuris" / "processos"
        for a in alvo.glob("????-??-??.parquet"):
            if a.name[:10] >= data_api:
                a.unlink()  # na cópia (link)
        os.replace(conv_arq, alvo / f"{data_api}.parquet")
        info.update(usada=True, registros=registros, data=data_api)
        Conferencia.objects.create(fonte_nome=NOME_PROCESSOS_NO_MOTOR, resultado="atualizada", detalhe=info)
        return destino, info
    except Exception as e:
        info.update(usada=False, motivo=str(e)[:700] if isinstance(e, SemDados) else f"{type(e).__name__}: {e}"[:700])
        if Path(pasta) == Path(tmp) / "prontas_api":
            for a in (Path(tmp) / "prontas_api" / "projuris" / "processos").glob("????-??-??.parquet"):
                if not (Path(prontas) / "projuris" / "processos" / a.name).is_file():
                    a.unlink()  # sobrou a conversão pela metade: o relatório (link) segue valendo
        elif (Path(tmp) / "prontas_api").exists():
            shutil.rmtree(Path(tmp) / "prontas_api", ignore_errors=True)
        try:
            Conferencia.objects.create(fonte_nome=NOME_PROCESSOS_NO_MOTOR, resultado="erro", detalhe=info)
        except Exception:
            pass
        return pasta, info


def converter_em_processo(prontas, saida, relatorio, prazo_s=1800):
    """converter_processos + conferir_processos num processo à parte (a memória da conversão volta ao sistema
    quando ele termina). Devolve (problemas, conferência, registros); o parquet fica em 'saida' se passou."""
    import subprocess
    import sys

    from django.conf import settings
    for a in (saida, relatorio):
        Path(a).unlink(missing_ok=True)
    cmd = [sys.executable, "-B", str(Path(settings.BASE_DIR) / "manage.py"), "projuris_api_converter_processos",
           str(prontas), str(saida), str(relatorio), "--pasta-dados", str(settings.PASTA_DADOS)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=prazo_s,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if r.returncode != 0 or not Path(relatorio).is_file():
        raise SemDados(f"a conversão dos processos falhou (código {r.returncode}): {(r.stderr or '')[-300:]}")
    d = json.loads(Path(relatorio).read_text(encoding="utf-8"))
    if not d.get("problemas") and not Path(saida).is_file():
        raise SemDados("a conversão dos processos não gravou o arquivo")
    return d.get("problemas") or [], d.get("conferencia") or {}, d.get("registros") or 0


def preparar_financeiro(prontas, tmp, hoje=None):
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
        convertidas, refs = converter(prontas, origem="api" if "processos" in partes else "extracao")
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
    from . import foto
    from . import projuris_api_requisicoes as rq
    from .models import Conferencia
    try:
        chave = json.loads(arq_chave().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        chave = {}
    return {"ligado": ligado(), "chave": chave,
            "ultima": Conferencia.objects.filter(fonte_nome=NOME_NO_MOTOR).order_by("-quando").first(),
            "processos": {"ligado": ligado("processos"), "chave": chave.get("processos") or {},
                          "carregada": api.arq_base("processo").is_file(),
                          "ultima": Conferencia.objects.filter(fonte_nome=NOME_PROCESSOS_NO_MOTOR)
                          .order_by("-quando").first()},
            "andamentos": {"ligado": ligado("andamentos"), "chave": chave.get("andamentos") or {},
                           "carregada": _eventos_carregados(),
                           "ultima": Conferencia.objects.filter(fonte_nome=NOME_ANDAMENTOS_NO_MOTOR)
                           .order_by("-quando").first()},
            "requisicoes": {"ligado": ligado("requisicoes"), "chave": chave.get("requisicoes") or {},
                            "carregada": rq.tem_base(),
                            "ultima": Conferencia.objects.filter(fonte_nome=rq.NOME_NO_MOTOR)
                            .order_by("-quando").first()},
            "foto": {"ligado": ligado("foto"), "chave": chave.get("foto") or {},
                     "ultima": Conferencia.objects.filter(fonte_nome=foto.NOME).order_by("-quando").first()}}


def _eventos_carregados():
    from . import projuris_api_eventos as ev
    return ev.tem_base()


# ---------------------------------------------------------------------------------------------------------------------
# Processos pela API (ProcessoWS): no formato da base pronta "processos", conferidos com ela antes de substituí-la
# ---------------------------------------------------------------------------------------------------------------------
# de/para conferido em 18/12/2026 (19.366 processos da extração x relatório de 10/12: 98% ou mais iguais em cada coluna,
# depois de consertar o acento; o resto é mudança feita no ProJuris depois do relatório)
DE_PARA_PROCESSO = {
    "pasta": "pasta", "pasta_anterior": "pasta-anterior-custom", "serial_import": "serial-import",
    "numero_atual_sem_mascara": "numero-sem-mascara", "numero_atual_do_processo": "numero-processo-atual-num-ori",
    "tipo_de_acao": "id-tipo-acao-tipo-acao", "natureza": "id-natureza-natureza", "codigo_do_associado": "cod-associado-custom",
    "data_de_cadastro": "data-cadastro", "ultima_modificacao": "ultima-modificacao",
    "data_encerramento_no_projuris": "data-encerramento", "data_recebimento_liminar": "data-receb-liminar-custom",
    "empresa": "id-empresa-custom-nome", "escritorio": "id-gestao-escritorio-nome",
    "grupo_contabilidade": "id-unidade-organizacional-cent", "periodicidade_da_multa": "id-periodicidade-custom-nome",
    "status_da_liminar": "id-status-liminar-custom-nome", "tipo_classificacao_civel": "id-tipo-civel-custom-nome",
    "tipo_de_liminar": "id-tipo-liminar-custom-nome", "valor_da_multa": "valor-multa-custom",
    "valor_maximo_da_multa": "valor-maximo-multa-custom", "valor_perda_remota_atualizado": "valor-perda-remota-atual",
    "valor_possivel_atualizado": "valor-possivel-atual", "valor_provavel_atualizado": "valor-provavel-atual",
    "valor_risco_atualizado": "valor-pedido-atual", "valor_da_causa": "valor-referencia", "vertical": "id-vertical-custom-nome",
    "causa_de_pedir_n1": "id-causa-raiz-nome", "motivo_n2": "id-causa-raiz-dois-nome", "tipo_de_demanda_n3": "id-causa-raiz-tres-nome",
    "setor": "id-setor-nome", "area": "id-area-escritorio-nome", "assunto": "id-assunto-custom-nome",
    "diagnostico": "diagnostico-custom", "medicamento_procedimento": "medicamento-procediment-custom",
    "motivo_encerramento": "id-encerramento-encerramento", "procedimento": "id-procedimento-procedimento",
    "resultado": "id-economia-custom-nome", "distribuicao": "id-distribuicao-integracao", "autor": "nome-autor-principal",
    "adverso_principal": "adverso-principal-esocial", "reu": "cliente-principal-esocial",
    "documento_principal_adverso": "doc-adverso-principal",
}
SIM_NAO = {"T": "Sim", "F": "Não"}
POLO = {"POLOP": "Passivo", "POLON": "Neutro", "POLOA": "Ativa"}
# o que a API de processo não traz (fase, juízo, foro, UF e eventos vêm do desdobramento e dos andamentos; quem
# cadastrou e os documentos das partes, de outras tabelas): fica o do relatório, pela pasta (processo novo: vazio)
DO_RELATORIO = ("uf_foro", "fase_atual", "juizo_atual", "municipio_foro", "cadastrado_por", "documento_autor",
                "documento_reu", "documento_adverso_principal", "proximo_evento", "ultimo_evento", "situacao")
COLUNAS_DO_MOTOR["processos"] = (
    "pasta", "chave_processo", "numero_atual_sem_mascara", "status", "natureza", "status_da_liminar", "causa_de_pedir_n1",
    "motivo_n2", "tipo_de_demanda_n3", "grupo_contabilidade", "periodicidade_da_multa", "valor_da_multa",
    "valor_maximo_da_multa", "tem_aplicacao_de_multa", "valor_risco_atualizado", "valor_provavel_atualizado",
    "valor_possivel_atualizado", "valor_perda_remota_atualizado", "tipo_classificacao_civel", "empresa", "setor",
    "data_de_cadastro", "data_encerramento_no_projuris", "codigo_do_associado", "numero_atual_do_processo")
# as mudanças nos processos vêm toda madrugada pela ordem de última modificação (projuris_api_modificados); os
# processos novos, de hora em hora pela busca de novidades. Mais velha que isto, fica o relatório.
MAX_DIAS_PROCESSOS = 4  # pelas modificações, de madrugada nos dias de semana: na segunda vale a passada de sexta
MAX_DIF_PROCESSOS = 0.005  # processos cadastrados até a data do relatório: diferença máxima de contagem (fração)
# processos cadastrados depois do relatório sem número único e sem desdobramento lido ficam sem UF: acima disto, fica o relatório
MAX_NOVOS_SEM_UF = 300


_SEM_GRAFIA = ("pasta", "chave_processo", "numero_atual_sem_mascara", "numero_atual_do_processo", "autor", "reu",
               "adverso_principal", "documento_principal_adverso", "diagnostico", "medicamento_procedimento", "nota")


def uf_pelo_numero(ref_arq, chaves):
    """UF do foro pelo número único do processo (20 algarismos): os de posição 14 a 20 são justiça, tribunal e foro. O mapa
    sai do próprio relatório: a UF de 95% ou mais dos processos de cada foro (na Justiça
    Estadual, em que cada tribunal é de um estado só, o foro fora do mapa usa a do tribunal).
    Medido em 18/12/2026 nos 5.527 processos mais novos do relatório: 99,96% certo nos que têm número único. O resto
    (NIP, Procon, número antigo) fica vazio. O mapa que não reproduzir 99% do próprio relatório não é usado."""
    r = pd.read_parquet(ref_arq, columns=["chave_processo", "uf_foro"]).astype("string")
    r = r[(r["chave_processo"].str.len() == 20) & r["uf_foro"].str.fullmatch("[A-Z]{2}").fillna(False)]
    k = pd.Series(chaves, dtype="string").reset_index(drop=True)
    k = k.where(k.str.fullmatch("[0-9]{20}").fillna(False))

    def mapa(fim, minimo):
        t = r.groupby([r["chave_processo"].str[13:fim], "uf_foro"]).size().unstack(fill_value=0)
        soma = t.sum(axis=1)
        return t.idxmax(axis=1)[(soma >= minimo) & (t.max(axis=1) >= 0.95 * soma)].to_dict() if len(t) else {}

    foro, tribunal = mapa(20, 5), mapa(16, 20)
    tribunal = {k: v for k, v in tribunal.items() if k.startswith("8")}  # trabalhista e federal: tribunal de vários estados
    uf = lambda s: s.str[13:20].map(foro).astype("string").fillna(s.str[13:16].map(tribunal).astype("string"))  # noqa: E731
    prova = uf(r["chave_processo"])
    tem = prova.notna()
    if not tem.any() or (prova[tem] == r.loc[tem, "uf_foro"]).mean() < 0.99:
        return pd.Series(pd.NA, index=k.index, dtype="string")
    return uf(k)


def converter_processos(prontas, ignorar=()):
    """A base de processos da API no formato da última base pronta 'processos' (mesmas colunas, ordem e tipos).
    O relatório é lido coluna a coluna (inteiro ele ocupa mais de 1 GB na memória)."""
    import gc

    import pyarrow.parquet as pq

    from . import projuris_api_desdobramentos as dd
    ref_arq = _ult(prontas, "processos", ignorar)
    if ref_arq is None:
        raise SemDados("falta a base pronta de processos para servir de modelo")
    if not api.arq_base("processo").is_file():
        raise SemDados("a base da API 'processo' ainda não foi carregada")
    p = api.carregar("processo")
    p = p[p["pasta"].fillna("").str.strip() != ""].drop_duplicates("pasta", keep="last")  # uma linha por pasta
    # texto vazio vira nulo (no relatório não há texto vazio); acento trocado da carga inicial, consertado
    vazio = lambda s: s.where(s.fillna("").str.strip() != "")  # noqa: E731
    cols = {c: vazio(p[a]).map(api._conserta, na_action="ignore") for c, a in DE_PARA_PROCESSO.items()}
    cols["pasta"] = p["pasta"].str.strip()
    # como a consolidação faz no relatório: só os dígitos do número atual do processo (pode passar de 20)
    cols["chave_processo"] = cols["numero_atual_do_processo"].str.replace(r"[^0-9]", "", regex=True).replace("", None)
    cols["status"] = p["status"].map(STATUS)
    cols["tem_aplicacao_de_multa"] = p["tem-aplicacao-multa-custom"].map(SIM_NAO)
    cols["bloqueado"] = p["bloquear"].map(SIM_NAO)
    cols["polo_da_acao"] = p["polo-acao-custom"].map(POLO)
    del p
    # linhas na ordem do relatório (os processos novos no fim, por ID): o motor numera categorias e registros pela
    # ordem em que aparecem, e outra ordem mudaria esses números no painel sem mudar nada de fato
    rp = pd.read_parquet(ref_arq, columns=["pasta"])["pasta"].astype("string").str.strip()
    pos = pd.Series(range(len(rp)), index=rp.values)
    pos = pos[~pos.index.duplicated()]
    na_ref = cols["pasta"].map(pos)  # posição de cada processo da API no relatório (vazio: processo novo)
    ordem = pd.Series(na_ref.fillna(len(rp)).to_numpy()).sort_values(kind="stable").index
    cols = {c: v.iloc[ordem].reset_index(drop=True) for c, v in cols.items()}
    na_ref = na_ref.iloc[ordem].reset_index(drop=True)
    tem = na_ref.notna()
    linha_ref = na_ref[tem].astype("int64").to_numpy()
    del rp, pos
    out = {}
    for campo in pq.read_schema(ref_arq):
        c = campo.name
        rc = pd.read_parquet(ref_arq, columns=[c])[c]
        tipo = rc.dtype
        if c in cols and c not in DO_RELATORIO:
            v = cols[c]
            texto = str(tipo).startswith(("string", "object", "str"))
            if texto and not (rc == "N/A").any():  # "N/A" da API: no relatório sai vazio
                v = v.where(v != "N/A")
            if texto and c not in _SEM_GRAFIA and rc.nunique() < 5000:
                v = _grafia(v, rc)  # a grafia de cada categoria como no relatório (acento, maiúsculas)
        else:  # o que a API de processo não traz: o do relatório, pela pasta (processo novo: vazio)
            v = pd.Series(pd.NA, index=na_ref.index, dtype=object)
            v[tem.to_numpy()] = rc.iloc[linha_ref].astype(object).to_numpy()
            if c == "uf_foro" and not tem.all():  # processo novo: a UF pelo número
                novo = ~tem.to_numpy()
                uf = uf_pelo_numero(ref_arq, cols["chave_processo"][novo])
                # sem número único (ou foro desconhecido): a UF do desdobramento atual
                do_desd = cols["pasta"][novo].reset_index(drop=True).map(dd.uf_por_pasta()).astype("string")
                v[novo] = uf.reset_index(drop=True).fillna(do_desd).astype(object).to_numpy()
        if str(tipo).startswith("datetime"):
            v = pd.to_datetime(v, errors="coerce", format="mixed")
            if getattr(v.dt, "tz", None) is not None:
                v = v.dt.tz_localize(None)
            r_ = rc.dropna()
            if len(r_) and (r_ == r_.dt.normalize()).all():
                v = v.dt.normalize()
            out[c] = v.astype(tipo)
        elif str(tipo).startswith(("float", "int")):
            out[c] = pd.to_numeric(v, errors="coerce").astype("float64")
        else:
            out[c] = v.astype(object).where(pd.notna(v), None).astype(tipo)
        del rc, v
    del cols
    gc.collect()
    return pd.DataFrame(out), ref_arq.name


def conferir_processos(prontas, conv, ignorar=()):
    """Problemas (vazio = pode usar) e o relatório: processos casados pela pasta com o relatório, só os cadastrados até
    a data dele; cada coluna usada pelo motor tem de estar igual em MIN_IGUAIS deles."""
    ref_arq = _ult(prontas, "processos", ignorar)
    ate = pd.Timestamp(ref_arq.name[:10]) + pd.Timedelta(days=1)
    ref = pd.read_parquet(ref_arq, columns=list(COLUNAS_DO_MOTOR["processos"]))
    ref["pasta"] = ref["pasta"].astype("string").str.strip()
    nosso = conv[conv["data_de_cadastro"] < ate]
    m = ref.merge(nosso[list(COLUNAS_DO_MOTOR["processos"])], on="pasta", suffixes=("", "__api"))
    problemas, cols = [], {}
    if len(m) < 0.97 * len(ref):
        problemas.append(f"processos: só {len(m)} de {len(ref)} processos do relatório casaram pela pasta")
    if abs(len(nosso) - len(ref)) > max(50, MAX_DIF_PROCESSOS * len(ref)):
        problemas.append(f"processos: {len(nosso)} cadastrados até {ref_arq.name[:10]} na API x {len(ref)} no relatório")
    for c in COLUNAS_DO_MOTOR["processos"]:
        if c == "pasta":
            continue
        x, y = m[c], m[c + "__api"]
        if conv[c].isna().all() and ref[c].notna().any():
            problemas.append(f"processos.{c}: veio vazia na conversão (no relatório tem valores)")
            continue
        if str(x.dtype).startswith("float"):
            igual = ((x.fillna(0) - y.fillna(0)).abs() < 0.005)
        else:
            igual = (x.astype(str) == y.astype(str)) | (x.isna() & y.isna())
        cols[c] = round(float(igual.mean()), 5) if len(m) else 0.0
        if cols[c] < MIN_IGUAIS:
            problemas.append(f"processos.{c}: só {cols[c]:.1%} igual ao relatório")
    # processos cadastrados depois do relatório: entram com o que a API traz. A UF sai do número do processo ou, sem número
    # único, do desdobramento atual; sem os dois, fica vazia (no painel, UF "?"). Fase e foro (do desdobramento, que a API de processo não traz) ficam vazios
    novos = conv[conv["data_de_cadastro"] >= ate]
    sem_uf = int(novos["uf_foro"].isna().sum()) if "uf_foro" in novos.columns else 0
    if sem_uf > MAX_NOVOS_SEM_UF:  # o painel por UF ficaria torto: espera um relatório mais novo
        problemas.append(f"{sem_uf} processos novos sem UF (o relatório de {ref_arq.name[:10]} está velho)")
    return problemas, {"api": len(conv), "relatorio": len(ref), "casados": len(m), "colunas": cols,
                       "relatorio_data": ref_arq.name[:10], "novos": len(novos),
                       "novos_sem_uf": sem_uf}


# ---------------------------------------------------------------------------------------------------------------------
# Eventos (andamentos) pela API: o relatório de andamentos completado com os eventos cadastrados depois dele
# ---------------------------------------------------------------------------------------------------------------------
# de/para conferido em 18/12/2026 (11.504 eventos de 10 a 14/12 da extração x relatório de 15/12: todos casaram por
# pasta, evento, dia de cadastro e data; realizado 99,2% igual, o resto mudou depois do relatório)
DE_PARA_EVENTO = {
    "pasta": "pasta", "pasta_2": "pasta", "evento": "id-evento-evento", "fase": "fase-rule",
    "cadastrado_por": "id-usuario-cadastro-nome", "cumprido_por": "id-usuario-cumprimento-nome",
    "advogados_responsaveis": "nomes-advogados-responsaveis", "responsavel_do_evento": "id-responsavel-custom-nome",
    "resultado": "id-resultado-custom-nome", "disparado_pelo_evento": "id-evento-disparado-evento",
    "objeto_fundamento": "id-objeto-fundamento-cus-nom", "status_fundamento": "id-status-fundamento-cus-nom",
    "evento_criado_no_peticionamento": "evento-peticionamento", "publicacao": "id-publicacao-id-publicacao",
    "classificacao": "evento-classificacao", "data_evento": "data-id-evento",
    "data": "data", "data_de_cadastro": "data-cadastro", "ultima_modificacao": "ultima-modificacao",
    "data_da_realizacao": "data-cumprimento", "data_analise_fundamento": "dat-analis-fundam",
}
EVENTO_SIM_NAO = {"realizado": "cumprido", "relevante": "relevante", "listar_como_andamento": "listar-andamento",
                  "atual": "atual", "proximo": "proximo", "validacao_fundamento": "valid-fund-cust"}
# do processo (pela pasta), como o relatório de andamentos traz
EVENTO_DO_PROCESSO = ("chave_processo", "numero_atual_sem_mascara", "pasta_anterior", "serial_import", "status",
                      "tipo_de_acao")
CHAVE_EVENTO = ("pasta", "evento", "data_de_cadastro", "data")
DIAS_CONFERIDOS = 3  # dias inteiros antes do relatório, lidos pelos dois: a conferência compara esses dias
MIN_CASADOS_EVENTOS = 0.97
MAX_DIF_DIA = 0.03  # contagem de eventos por dia: diferença máxima (fração; no mínimo 20)
MAX_DIAS_EVENTOS = 2  # busca de novidades e releitura da janela dos eventos: mais velhas que isto, fica o relatório
MEMORIA_DUCKDB = "1500MB"  # a junção de 4 milhões de andamentos roda no processo da rodada: com teto
NOME_ANDAMENTOS_NO_MOTOR = "ProJuris (API): andamentos no motor"


def _dia_do_relatorio(ref_arq):
    """O dia mais novo de cadastro no relatório de andamentos (este dia está pela metade: foi tirado nele)."""
    import duckdb
    c = duckdb.connect()
    try:
        d = c.execute("SELECT max(CAST(data_de_cadastro AS DATE)) FROM read_parquet(?)", [str(ref_arq)]).fetchone()[0]
    finally:
        c.close()
    if d is None:
        raise SemDados("o relatório de andamentos não tem datas de cadastro")
    return pd.Timestamp(d)


def converter_eventos(prontas, processos, de=None, ate=None, ignorar=()):
    """Os eventos da API (cadastrados de 'de' até 'ate', dias inteiros; padrão: do dia mais novo do relatório em
    diante) no formato do relatório de andamentos. processos: a base de processos em uso na rodada (pela pasta vêm
    número, status, tipo de ação). Devolve (eventos, relatório de andamentos usado de modelo, dia do relatório)."""
    import pyarrow.parquet as pq

    from . import projuris_api_eventos as ev
    ref_arq = _ult(prontas, "andamentos", ignorar)
    if ref_arq is None:
        raise SemDados("falta o relatório de andamentos para servir de modelo")
    if not ev.tem_base():
        raise SemDados("a base de eventos da API ainda não foi carregada")
    dia = _dia_do_relatorio(ref_arq)
    de = pd.Timestamp(de) if de is not None else dia
    e = api.carregar(ev.S)
    cad = pd.to_datetime(e["data-cadastro"], errors="coerce").dt.normalize()
    sel = cad >= de
    if ate is not None:
        sel &= cad <= pd.Timestamp(ate)
    e = e[sel].copy()
    e["_id"] = e[api.chave(ev.S)].astype("int64")
    e = e.sort_values("_id")
    vazio = lambda s: s.where(s.fillna("").str.strip() != "")  # noqa: E731
    cols = {c: vazio(e[a]).map(api._conserta, na_action="ignore") for c, a in DE_PARA_EVENTO.items()}
    for c, a in EVENTO_SIM_NAO.items():
        cols[c] = e[a].map(SIM_NAO)
    df = pd.DataFrame(cols).reset_index(drop=True)
    df["pasta"] = df["pasta"].str.strip()
    pr = processos.assign(pasta=processos["pasta"].astype("string").str.strip()).drop_duplicates("pasta")
    pr = pr.set_index("pasta")
    for c in EVENTO_DO_PROCESSO:
        if c in pr.columns:
            df[c] = df["pasta"].map(pr[c])
    esquema = pq.read_schema(ref_arq)
    out = pd.DataFrame(index=df.index)
    for campo in esquema:
        c, tipo = campo.name, str(campo.type)
        v = df[c] if c in df.columns else pd.Series(None, index=df.index, dtype=object)
        if tipo.startswith("timestamp"):
            v = pd.to_datetime(v, errors="coerce", format="mixed").dt.normalize()  # o relatório traz só o dia
            out[c] = v.astype("datetime64[us]")
        elif tipo in ("double", "float", "int64"):
            out[c] = pd.to_numeric(v, errors="coerce").astype("float64")
        else:
            out[c] = v.astype(object).where(pd.notna(v), None).astype("string")
    return out, ref_arq, dia


def conferir_eventos(prontas, processos, ignorar=()):
    """Problemas (vazio = pode usar) e o relatório: nos DIAS_CONFERIDOS dias inteiros antes do dia do relatório, os
    eventos da API e os do relatório têm de casar (pasta, evento, dia de cadastro, data) e o realizado bater."""
    import duckdb

    from . import projuris_api_eventos as ev
    ref_arq = _ult(prontas, "andamentos", ignorar)
    dia = _dia_do_relatorio(ref_arq)
    de, ate = dia - pd.Timedelta(days=DIAS_CONFERIDOS), dia - pd.Timedelta(days=1)
    desde = ev.estado().get("desde")
    if not desde or pd.Timestamp(desde) > de:
        return [f"eventos: a base da API começa em {desde}, depois do período de conferência ({de:%Y-%m-%d} a "
                f"{ate:%Y-%m-%d})"], {}
    api_ev, _, _ = converter_eventos(prontas, processos, de=de, ate=ate, ignorar=ignorar)
    c = duckdb.connect()
    try:
        ref = c.execute("SELECT pasta, evento, data_de_cadastro, data, realizado FROM read_parquet(?) "
                        "WHERE CAST(data_de_cadastro AS DATE) BETWEEN ? AND ?",
                        [str(ref_arq), de.date(), ate.date()]).df()
    finally:
        c.close()

    def chaves(x):
        k = pd.Series(["|".join(map(str, t)) for t in zip(x["pasta"].astype(str), x["evento"].astype(str),
                                                         pd.to_datetime(x["data_de_cadastro"]).dt.strftime("%Y-%m-%d"),
                                                         pd.to_datetime(x["data"]).dt.strftime("%Y-%m-%d"))],
                      index=x.index)
        return k + "#" + k.groupby(k).cumcount().astype(str)
    a = api_ev.assign(_k=chaves(api_ev))
    r = ref.assign(_k=chaves(ref))
    m = r.merge(a[["_k", "realizado"]], on="_k", suffixes=("", "__api"))
    problemas = []
    por_dia = {}
    na = pd.to_datetime(a["data_de_cadastro"]).dt.strftime("%Y-%m-%d").value_counts()
    nr = pd.to_datetime(r["data_de_cadastro"]).dt.strftime("%Y-%m-%d").value_counts()
    for d in sorted(set(na.index) | set(nr.index)):
        x, y = int(na.get(d, 0)), int(nr.get(d, 0))
        por_dia[d] = {"api": x, "relatorio": y}
        if abs(x - y) > max(20, MAX_DIF_DIA * y):
            problemas.append(f"eventos de {d}: {x} na API x {y} no relatório")
    if not len(r):
        problemas.append(f"eventos: o relatório não tem eventos de {de:%Y-%m-%d} a {ate:%Y-%m-%d}")
    casados = len(m) / max(1, len(r))
    if casados < MIN_CASADOS_EVENTOS or len(m) < MIN_CASADOS_EVENTOS * len(a):
        problemas.append(f"eventos: só {len(m)} casaram ({len(a)} na API, {len(r)} no relatório)")
    iguais = float((m["realizado"].astype(str) == m["realizado__api"].astype(str)).mean()) if len(m) else 0.0
    if iguais < MIN_IGUAIS:
        problemas.append(f"eventos.realizado: só {iguais:.1%} igual ao relatório")
    return problemas, {"dias": por_dia, "api": len(a), "relatorio": len(r), "casados": len(m),
                       "realizado_igual": round(iguais, 5), "relatorio_data": ref_arq.name[:10],
                       "dia_do_relatorio": f"{dia:%Y-%m-%d}"}


def gravar_andamentos(ref_arq, dia, eventos, saida):
    """O relatório de andamentos sem o dia em que foi tirado (pela metade) + os eventos da API desse dia em diante,
    gravado em 'saida' (DuckDB: os 4 milhões de linhas não passam pela memória do Python)."""
    import duckdb
    import pyarrow.parquet as pq
    cols = [f.name for f in pq.read_schema(ref_arq)]
    lista = ", ".join(f'"{c}"' for c in cols)
    tmp = Path(saida).with_name(Path(saida).name + ".parcial")
    c = duckdb.connect()
    try:
        c.execute("SET preserve_insertion_order = true")
        c.register("api_ev", eventos[cols])
        q = lambda t: "'" + str(t).replace("'", "''") + "'"  # noqa: E731
        c.execute(f"SET memory_limit = '{MEMORIA_DUCKDB}'")
        c.execute(f"SET temp_directory = {q(Path(saida).parent.as_posix())}")
        c.execute(f"COPY (SELECT {lista} FROM read_parquet({q(Path(ref_arq).as_posix())}) "
                  f"WHERE data_de_cadastro IS NULL "
                  f"OR CAST(data_de_cadastro AS DATE) < DATE {q(pd.Timestamp(dia).date())} "
                  f"UNION ALL SELECT {lista} FROM api_ev) TO {q(tmp.as_posix())} (FORMAT PARQUET)")
    finally:
        c.close()
    os.replace(tmp, saida)


def _processos_da_rodada(pasta):
    """Os processos em uso na rodada (relatório ou da API), só as colunas que os andamentos levam."""
    import pyarrow.parquet as pq
    arq = _ult(pasta, "processos")
    if arq is None:
        raise SemDados("falta a base de processos")
    cols = [c for c in ("pasta",) + EVENTO_DO_PROCESSO if c in pq.read_schema(arq).names]
    return pd.read_parquet(arq, columns=cols)


def preparar_andamentos(prontas, pasta, tmp, hoje=None):
    """Andamentos: o relatório até o dia em que foi tirado + os eventos da API desse dia em diante, se a base de
    eventos estiver em dia (busca de novidades e releitura da janela) e os dias lidos pelos dois baterem. Senão fica o
    relatório, com o motivo. Devolve (pasta das bases, info)."""
    import datetime as dt

    from . import projuris_api_eventos as ev
    from .models import Conferencia
    info = {"usada": False}
    if not ev.tem_base():
        return pasta, {"usada": False, "motivo": "a base de eventos da API ainda não foi carregada"}
    destino = Path(tmp) / "prontas_api"
    novo = None
    try:
        ok = None  # a última busca de novidades em que os eventos vieram até o fim, sem erro
        for c in Conferencia.objects.filter(fonte_nome=api.NOME_FONTE).order_by("-quando")[:200]:
            v = ((c.detalhe or {}).get("servicos") or {}).get(ev.S) or {}
            if v.get("completo") and not v.get("erro"):
                ok = c
                break
        if ok is None:
            raise SemDados("a busca de novidades ainda não trouxe os eventos até o último guardado")
        data_api = min(ok.quando.astimezone().date().isoformat(), releitura_feita(ev.S))
        hoje_ = hoje or dt.date.today()
        if (hoje_ - dt.date.fromisoformat(data_api)).days > MAX_DIAS_EVENTOS:
            raise SemDados(f"a base de eventos da API está em dia só até {data_api}")
        ref = _ult(pasta, "andamentos")
        if ref is None or ref.name[:10] >= data_api:
            raise SemDados(f"o relatório de andamentos ({ref.name[:10] if ref else '-'}) não é mais velho que a API "
                           f"({data_api})")
        processos = _processos_da_rodada(pasta)
        problemas, rel = conferir_eventos(pasta, processos)
        info["conferencia"] = rel
        if problemas:
            raise SemDados("; ".join(problemas)[:600])
        eventos, ref_arq, dia = converter_eventos(pasta, processos)
        if Path(pasta) != destino:
            _ligar_arvore(pasta, destino)
        alvo = destino / "projuris" / "andamentos"
        for a in alvo.glob("????-??-??.parquet"):
            if a.name[:10] >= data_api:
                a.unlink()  # na cópia (link)
        novo = alvo / f"{data_api}.parquet"
        gravar_andamentos(ref_arq, dia, eventos, novo)
        info.update(usada=True, eventos_api=len(eventos), desde=f"{dia:%Y-%m-%d}", data=data_api)
        Conferencia.objects.create(fonte_nome=NOME_ANDAMENTOS_NO_MOTOR, resultado="atualizada", detalhe=info)
        return destino, info
    except Exception as e:
        info.update(usada=False, motivo=str(e)[:700] if isinstance(e, SemDados) else f"{type(e).__name__}: {e}"[:700])
        if novo is not None:
            for a in (novo, novo.with_name(novo.name + ".parcial")):
                a.unlink(missing_ok=True)  # o relatório (link) segue valendo
        if Path(pasta) != destino and destino.exists():
            shutil.rmtree(destino, ignore_errors=True)  # a cópia foi feita aqui: some
        try:
            Conferencia.objects.create(fonte_nome=NOME_ANDAMENTOS_NO_MOTOR, resultado="erro", detalhe=info)
        except Exception:
            pass
        return pasta, info

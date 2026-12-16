"""Acompanhamento da Judicialização: retrato por processo de cada rodada do motor, para a gestão do andamento.

A cada rodada bem-sucedida, o rodar_motor chama construir(), que grava na pasta da rodada:
- acompanhamento.parquet: um registro por processo da planilha da Judicialização (esteiras, Kanban e Acervo), com setor,
  esteira, distribuição, responsáveis, pendência, conclusão e cadastro no ProJuris/PBL;
- acompanhamento_mudancas.parquet: o que mudou desde a rodada anterior (entrou, saiu, concluiu, mudou de setor...);
- acompanhamento.json: data da planilha, a conferência com o painel do motor e os totais da rodada.

Processo, setor e "concluído" seguem a MESMA regra do painel do motor (motor/nucleo/gerencial_dados.py, seção "setores
segundo a planilha da Judicialização"): o número do processo da liminar (ou o principal), o setor da linha mais recente
(data do input; empate: a última linha, na ordem das abas da planilha), "concluído" se alguma linha diz Jurídico/Concluído,
e processos só no Kanban ou só no Acervo entram também. A tabela de nomes de setor é lida da própria cópia do motor. Para
garantir, cada rodada confere os totais por setor com os do painel (dados.json, bloco SET); se não baterem, a tela avisa.
"""
import ast
import datetime as dt
import functools
import json
import os
import re
import unicodedata
from pathlib import Path

import duckdb
import pandas as pd

NUCLEO = Path(__file__).resolve().parent / "nucleo" / "gerencial_dados.py"
ARQ = "acompanhamento.parquet"
ARQ_MUDANCAS = "acompanhamento_mudancas.parquet"
ARQ_RESUMO = "acompanhamento.json"
SISTEMA = "planilha_judicializacao"
ESTEIRAS_FORA = ("KANBAN", "ACERVO")


def _do_motor(nome):
    """Valor literal de uma constante da cópia do motor (sem executar o motor)."""
    arvore = ast.parse(NUCLEO.read_text(encoding="utf-8"))
    for no in arvore.body:
        if isinstance(no, ast.Assign) and any(isinstance(a, ast.Name) and a.id == nome for a in no.targets):
            return ast.literal_eval(no.value)
    raise LookupError(f"{nome} não encontrado em {NUCLEO.name}")


@functools.lru_cache(maxsize=None)
def constantes_do_motor():
    """(SETN, _ORD) da cópia do motor, lidas na primeira vez que o acompanhamento é montado (não na importação: se a cópia
    mudar de formato, só o acompanhamento falha; o motor e as telas seguem)."""
    return _do_motor("SETN"), _do_motor("_ORD")


def normalizar_setor(v):
    """Igual ao _setn do motor."""
    v = "" if v is None or (isinstance(v, float) and v != v) or v is pd.NA else v
    v = re.sub(r"\s+", " ", unicodedata.normalize("NFKD", str(v)).encode("ascii", "ignore").decode().upper().strip())
    return constantes_do_motor()[0].get(v, v)


def _sim_nao(v):
    if v is None or (isinstance(v, float) and v != v) or v is pd.NA:
        return None
    t = unicodedata.normalize("NFKD", str(v)).encode("ascii", "ignore").decode().upper().strip()
    t = re.sub(r"[^A-Z ]", " ", t).split()
    if not t:
        return None
    if t[0] in ("S", "SIM", "OK", "CADASTRADO", "CADASTRADA", "MOVIMENTADO", "MOVIMENTADA"):
        return True
    if t[0] in ("N", "NAO", "PENDENTE", "SEM"):
        return False
    return None


def _ult(prontas, sistema, tabela):
    a = sorted(Path(prontas, sistema, tabela).glob("????-??-??.parquet"))
    return a[-1] if a else None


def _dsql(x):
    # igual ao _dsql do motor: data, texto de data ou número de série do Excel
    return (f"coalesce(try_cast({x} AS DATE), CASE WHEN regexp_full_match(trim(CAST({x} AS VARCHAR)), '[0-9]{{5}}([.][0-9]+)?') "
            f"THEN DATE '1899-12-30' + CAST(floor(CAST(trim(CAST({x} AS VARCHAR)) AS DOUBLE)) AS INTEGER) END)")


def _linhas(c, prontas):
    """Todas as linhas das esteiras (mais Kanban e Acervo para processos que só estão lá), como no motor."""
    tabs = sorted(p.name for p in Path(prontas, SISTEMA).glob("esteira_*") if _ult(prontas, SISTEMA, p.name))
    ordem = constantes_do_motor()[1]
    tabs = sorted(tabs, key=lambda t: (ordem.index(t) if t in ordem else 99, t))
    if not tabs:
        raise ValueError("a planilha da Judicialização (layout V7, abas de esteira) não está nas bases prontas")
    partes = []
    for t in tabs:
        f = _ult(prontas, SISTEMA, t).as_posix()
        cols = {r[0] for r in c.execute(f"DESCRIBE SELECT * FROM '{f}'").fetchall()}

        def col(n, alt="NULL"):
            return n if n in cols else alt
        dconc = f"coalesce(CAST({col('data_da_conclusao_envio_para_jc')} AS VARCHAR), {col('data_da_conclusao_envio_para_jc_texto')})"
        partes.append(f"""SELECT '{t[8:].upper()}' aba, file_row_number o,
          CASE WHEN length(regexp_replace(coalesce(CAST({col('numero_do_processo_liminar')} AS VARCHAR), ''), '[^0-9]', '', 'g')) = 20
               THEN regexp_replace(CAST({col('numero_do_processo_liminar')} AS VARCHAR), '[^0-9]', '', 'g')
               ELSE nullif(regexp_replace(coalesce(CAST({col('processo_principal')} AS VARCHAR), ''), '[^0-9]', '', 'g'), '') END k,
          CAST({col('setor_area_responsavel')} AS VARCHAR) setor, {_dsql(col('data_do_input'))} dinp,
          CAST({col('tipo_de_pendencia')} AS VARCHAR) pend, {_dsql(col('data_da_liminar'))} dlim,
          nullif(trim(CAST({col('responsavel_disitribuicao')} AS VARCHAR)), '') rdist,
          {_dsql(col('data_da_disitrbuicao_dados_preenche_inicio_monitoramento'))} ddist,
          nullif(trim(CAST({col('responsavel_monitoramento')} AS VARCHAR)), '') rmon,
          nullif(trim(CAST({col('esteira_a_tratar')} AS VARCHAR)), '') est,
          try_cast({dconc} AS DATE) dconc, {dconc} IS NOT NULL tem_conc,
          CAST({col('jc_movimentado_pbl')} AS VARCHAR) mov_pbl, CAST({col('jc_cadastrado_no_projuris')} AS VARCHAR) cad_pj,
          {_dsql(col('jc_data_de_cadastro_projuris'))} dcad,
          nullif(trim(CAST({col('jc_analista_de_qualidade_responsavel')} AS VARCHAR)), '') ajc
          FROM read_parquet('{f}', file_row_number=true)""")
    linhas = c.execute(" UNION ALL ".join(partes)).df()
    sem_chave = int(((linhas.k.isna()) | (linhas.k.str.len() != 20)).sum())
    linhas = linhas[linhas.k.notna() & (linhas.k.str.len() == 20)].copy()
    ja = set(linhas.k)
    extra = []
    for t in ("kanban", "acervo"):
        f = _ult(prontas, SISTEMA, t)
        if f is None:
            continue
        setor = "CAST(setor_final AS VARCHAR)" if t == "kanban" else "NULL::VARCHAR"
        ks = c.execute(f"""SELECT '{t.upper()}' aba, 0 o, chave_processo k, {setor} setor, NULL::DATE dinp, NULL::VARCHAR pend
            FROM '{f.as_posix()}' WHERE length(chave_processo) = 20""").df()
        ks = ks[~ks.k.isin(ja)].drop_duplicates("k", keep="last")
        ja |= set(ks.k)
        extra.append(ks)
    if extra:
        linhas = pd.concat([linhas, *extra], ignore_index=True)
    return linhas, sem_chave


def _na_pbl(c, prontas):
    """Processos "na PBL" como no painel do motor (tabela pblx): o processo tem liminar ou bloqueio na PBL, ou o número
    é o de uma liminar/bloqueio que a PBL guarda dentro de outro processo que tem (pbln)."""
    f = {t: _ult(prontas, "pbl", t) for t in ("processos", "liminares", "bloqueios")}
    if any(v is None for v in f.values()):
        return set()
    p, li, bl = (f[t].as_posix() for t in ("processos", "liminares", "bloqueios"))

    def dg(x):
        return f"nullif(regexp_replace(coalesce({x}, ''), '[^0-9]', '', 'g'), '')"
    tem = set(c.execute(f"""SELECT DISTINCT p.chave_processo k FROM (
            SELECT CAST(idprocesso AS VARCHAR) idp FROM '{li}' WHERE regexp_matches(id, '^[0-9]+$')
            UNION ALL SELECT CAST(idprocesso AS VARCHAR) FROM '{bl}' WHERE regexp_matches(id, '^[0-9]+$')) x
        JOIN '{p}' p ON CAST(p.id AS VARCHAR) = x.idp WHERE p.chave_processo IS NOT NULL""").df().k)
    dentro = c.execute(f"""SELECT n, any_value(k) k FROM (
            SELECT {dg('l.numeroliminar')} n, p.chave_processo k FROM '{li}' l JOIN '{p}' p ON CAST(p.id AS VARCHAR) = CAST(l.idprocesso AS VARCHAR)
            UNION ALL SELECT {dg('b.numerobloqueio')}, p.chave_processo FROM '{bl}' b JOIN '{p}' p ON CAST(p.id AS VARCHAR) = CAST(b.idprocesso AS VARCHAR))
        WHERE length(n) = 20 AND k IS NOT NULL AND n <> k
          AND n NOT IN (SELECT DISTINCT chave_processo FROM '{p}' WHERE chave_processo IS NOT NULL) GROUP BY 1""").df()
    return tem | set(dentro.n[dentro.k.isin(tem)])


def retrato(prontas):
    """Um registro por processo (DataFrame) e informações da leitura."""
    c = duckdb.connect()
    try:
        linhas, sem_chave = _linhas(c, prontas)
        linhas["s"] = linhas.setor.map(normalizar_setor)
        linhas["ord"] = range(len(linhas))
        pc = linhas.pend.astype("string").str.strip()
        vc = pc.value_counts()
        ok = set(vc[(vc >= 5) & (vc.index.str.len() <= 60)].index)
        linhas["pend"] = pc.where(pc.isin(ok) | pc.isna(), "Outro (texto livre)")
        for coluna in ("mov_pbl", "cad_pj"):
            linhas[coluna] = linhas[coluna].map(_sim_nao) if coluna in linhas else None
        linhas = linhas.sort_values(["k", "dinp", "ord"], na_position="first")
        linhas["_conc"] = linhas.s == "CONCLUÍDO"
        linhas["_cad"] = linhas.cad_pj.map(lambda v: v is True) if "cad_pj" in linhas else False
        linhas["_mov"] = linhas.mov_pbl.map(lambda v: v is True) if "mov_pbl" in linhas else False
        linhas["tem_conc"] = linhas.tem_conc.fillna(False).astype(bool) if "tem_conc" in linhas else False
        g = linhas.groupby("k", sort=False)
        r = g.agg(s=("s", "last"), conc=("_conc", "max"), dinp=("dinp", "min"), aba=("aba", "last"),
                  pend=("pend", "last"), linhas=("s", "size"), dlim=("dlim", "min"), ddist=("ddist", "min"),
                  rdist=("rdist", "last"), rmon=("rmon", "last"), est=("est", "last"), dconc=("dconc", "max"),
                  tem_conc=("tem_conc", "max"), dcad=("dcad", "max"), ajc=("ajc", "last"), cad_pj=("_cad", "max"),
                  mov_pbl=("_mov", "max"))
        r.loc[r.conc, "s"] = "CONCLUÍDO"
        r["dist"] = r.rdist.notna() | r.ddist.notna()
        for b in ("conc", "cad_pj", "mov_pbl", "tem_conc"):
            r[b] = r[b].fillna(False).astype(bool)
        r = r.reset_index()
        # ligações: ProJuris (natureza cível como no motor: fora do ProJuris conta como cível), PBL e etapa do Kanban
        prc = _ult(prontas, "projuris", "processos")
        if prc is not None:
            pj = c.execute(f"""SELECT chave_processo k, bool_or(natureza ILIKE 'C_vel') civ FROM '{prc.as_posix()}'
                               WHERE chave_processo IS NOT NULL GROUP BY 1""").df().set_index("k")
        else:
            pj = pd.DataFrame({"civ": pd.Series(dtype=bool)})
        r["pj"] = r.k.isin(pj.index)
        r["civ"] = r.k.map(pj.civ).fillna(True).astype(bool)
        r["pbl"] = r.k.isin(_na_pbl(c, prontas))
        kb = _ult(prontas, SISTEMA, "kanban")
        if kb is not None:
            et = c.execute(f"""SELECT chave_processo k, last(CAST(etapa_esteira AS VARCHAR) ORDER BY file_row_number) etapa
                               FROM read_parquet('{kb.as_posix()}', file_row_number=true) GROUP BY 1""").df().set_index("k")
            r["etapa"] = r.k.map(et.etapa)
        else:
            r["etapa"] = None
        for d in ("dinp", "dlim", "ddist", "dconc", "dcad"):
            r[d] = pd.to_datetime(r[d], errors="coerce").dt.date
        datas = {t: _ult(prontas, SISTEMA, t).name[:10] for t in ("esteira_geral", "kanban", "acervo") if _ult(prontas, SISTEMA, t)}
        return r, {"linhas": int(len(linhas)), "sem_chave": sem_chave, "datas": datas}
    finally:
        c.close()


def conferir_com_o_painel(r, dados_json):
    """Totais por setor (processos e em aberto) iguais aos do painel do motor desta mesma rodada?"""
    try:
        SET = json.loads(Path(dados_json).read_text(encoding="utf-8")).get("SET") or {}
    except (OSError, ValueError) as e:
        return {"ok": False, "motivo": f"não consegui ler o painel desta rodada: {e}"}
    if not SET.get("all"):
        return {"ok": False, "motivo": "o painel desta rodada não tem a tabela por setor (planilha fora do layout V7?)"}
    diferencas = []
    for nome, m in (("all", r.k.notna()), ("civ", r.civ)):
        x = r[m]
        nosso = {s: (int(len(g)), int((~g.conc).sum()), int((~g.conc & g.pj).sum()), int((~g.conc & g.pbl).sum()))
                 for s, g in x.groupby("s")}
        deles = {s: (v["n"], v["ab"], v.get("pj"), v.get("pbl")) for s, v in SET[nome].items()}
        for s in sorted(set(nosso) | set(deles)):
            if nosso.get(s) != deles.get(s):
                diferencas.append({"recorte": nome, "setor": s, "acompanhamento": nosso.get(s), "painel": deles.get(s)})
    return {"ok": not diferencas, "diferencas": diferencas[:30], "processos": int(len(r)), "processos_painel": SET.get("proc")}


TIPOS_MUDANCA = {
    "entrou": "Entraram na planilha", "saiu": "Saíram da planilha", "concluiu": "Concluídos",
    "reabriu": "Reabertos (deixaram de estar concluídos)", "setor": "Mudaram de setor", "distribuido": "Distribuídos",
    "responsavel": "Mudaram de responsável pelo monitoramento", "cadastro_projuris": "Marcados como cadastrados no ProJuris",
}


def mudancas(atual, anterior):
    """Processo a processo, o que mudou entre a rodada anterior e esta. dlim/civ são os do processo (para o filtro)."""
    if anterior is None:
        return pd.DataFrame(columns=["k", "tipo", "antes", "depois", "dlim", "civ"])
    a = atual.set_index("k")
    b = anterior.set_index("k")
    out = []

    def junta(ks, tipo, antes=None, depois=None, base=a):
        for k in ks:
            out.append({"k": k, "tipo": tipo, "antes": antes(k) if antes else None, "depois": depois(k) if depois else None,
                        "dlim": base.at[k, "dlim"], "civ": bool(base.at[k, "civ"])})
    junta(a.index.difference(b.index), "entrou", depois=lambda k: a.at[k, "s"])
    junta(b.index.difference(a.index), "saiu", antes=lambda k: b.at[k, "s"], base=b)
    comum = a.index.intersection(b.index)
    aa, bb = a.loc[comum], b.loc[comum]
    junta(comum[aa.conc.values & ~bb.conc.values], "concluiu", antes=lambda k: b.at[k, "s"])
    junta(comum[~aa.conc.values & bb.conc.values], "reabriu", depois=lambda k: a.at[k, "s"])
    junta(comum[(aa.s.values != bb.s.values) & (aa.conc.values == bb.conc.values)], "setor",
          antes=lambda k: b.at[k, "s"], depois=lambda k: a.at[k, "s"])
    junta(comum[aa.dist.values & ~bb.dist.values], "distribuido")
    rm_a, rm_b = aa.rmon.fillna("").values, bb.rmon.fillna("").values
    junta(comum[(rm_a != rm_b) & (rm_a != "")], "responsavel")
    junta(comum[aa.cad_pj.values & ~bb.cad_pj.values], "cadastro_projuris")
    return pd.DataFrame(out, columns=["k", "tipo", "antes", "depois", "dlim", "civ"])


def totais(r):
    """Números principais (todos os processos da planilha, sem filtro), para o histórico e a página inicial."""
    ab = ~r.conc
    return {"processos": int(len(r)), "concluidos": int(r.conc.sum()), "em_aberto": int(ab.sum()),
            "em_aberto_distribuidos": int((ab & r.dist).sum()), "em_aberto_sem_distribuicao": int((ab & ~r.dist).sum()),
            "concluidos_cadastrados_projuris": int((r.conc & r.cad_pj).sum()),
            "civel_processos": int(r.civ.sum()), "civel_em_aberto": int((ab & r.civ).sum())}


def anterior_com_acompanhamento(raiz, atual):
    """Rodada completa mais recente, antes de `atual`, que tem o acompanhamento (para as mudanças)."""
    from . import painel
    raiz = Path(raiz)
    if not raiz.is_dir():
        return None
    pastas = sorted((p for p in raiz.iterdir() if p.is_dir() and painel.NOME_RODADA.fullmatch(p.name)
                     and p.name < Path(atual).name), key=lambda p: p.name, reverse=True)
    return next((p for p in pastas if (p / ARQ_RESUMO).is_file() and (p / ARQ).is_file() and painel.rodada_completa(p)),
                None)


def construir(prontas, dados_json, pasta, anterior=None):
    """Grava o acompanhamento da rodada em `pasta`. `anterior` é a pasta da rodada anterior que tem acompanhamento (ou
    None). O acompanhamento.json é gravado por último: só com ele a rodada "tem acompanhamento"."""
    (Path(pasta) / ARQ_RESUMO).unlink(missing_ok=True)
    r, info = retrato(prontas)
    ant = None
    if anterior is not None and (Path(anterior) / ARQ_RESUMO).is_file() and (Path(anterior) / ARQ).is_file():
        ant = pd.read_parquet(Path(anterior) / ARQ)
    mud = mudancas(r, ant)
    for df, nome in ((r, ARQ), (mud, ARQ_MUDANCAS)):
        parcial = Path(pasta) / (nome + ".parcial")
        df.to_parquet(parcial, index=False)
        os.replace(parcial, Path(pasta) / nome)
    resumo = {"gerado": dt.datetime.now().isoformat(timespec="seconds"), **info,
              "conferencia": conferir_com_o_painel(r, dados_json), "totais": totais(r),
              "anterior": Path(anterior).name if ant is not None else None,
              "mudancas": {t: int((mud.tipo == t).sum()) for t in TIPOS_MUDANCA}}
    parcial = Path(pasta) / (ARQ_RESUMO + ".parcial")
    parcial.write_text(json.dumps(resumo, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.replace(parcial, Path(pasta) / ARQ_RESUMO)
    return resumo

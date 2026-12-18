"""Monta as tabelas do banco do dinheiro a partir do que o motor desta rodada calculou (sem regra nova de valor).

Uso: python -B banco_dinheiro_montar.py DINHEIRO.pkl H.pkl IA_PROC_A.csv.gz DADOS.json PRONTAS SAIDA/ [UNIVERSO.parquet]

Entrada (tudo da rodada):
- DINHEIRO.pkl: variáveis do motor gravadas pelo determinista.py: _MV (movimentação judicial do banco, já classificada:
  kk B bloqueio, t DJO de bloqueio, x DJO do mesmo dinheiro, j DJO sem bloqueio antes, d desbloqueado, e excesso, rp/rv
  resgatado; kp/kdoc ligação pelo documento), _LQ0 (liberações do ProJuris), gb_df (garantias do ProJuris), _pg e _bxm
  (despesamento ligado a processo e baixa contábil), F (bases da rodada) e _MF;
- H.pkl: tabela de liminares da rodada (_H); IA_PROC_A.csv.gz: tabela por processo para IA; DADOS.json: totais do painel;
- UNIVERSO.parquet (opcional, motor/universo_montar.py): cada processo do universo com a pasta do ProJuris e como casou.
  Completa a pasta de quem o motor deixou sem (liminar, processo, lançamento com número lido sem processo no ProJuris
  de 12/2026: camada 5), marcando "pelo universo". Não muda tipo, valor, camada nem a conferência com o painel.

Saída em SAIDA/: lancamentos.parquet, lancamentos_pasta.parquet, liminares.parquet, processos.parquet, universo.parquet
(se veio) e resumo.json (com a conferência e o que o universo ligou).

Ligação de cada lançamento do banco a um processo do ProJuris, em camadas (cada um na 1ª que servir):
 0 documento e valor batem com a garantia da pasta (kdoc do motor; bloqueio e DJO). Lançamentos do próprio ProJuris
   (garantias, liberações, despesamento) também ficam na camada 0: já estão na pasta.
 1 número lido no texto é processo do ProJuris
 2 número de cumprimento/bloqueio/liminar ligado a um único processo principal (PBL ou planilha), ou número lido que leva
   a um único processo principal pelo documento de outro lançamento (herança do motor)
 3 número citado nos registros de um único processo do ProJuris
 4 número digitado com dígito faltando ou a mais (sequencial + dígito + ano batem com um único processo)
 5 número lido sem processo no ProJuris; 6 texto sem número de processo
As camadas 1 a 6 são a regra liga.py da consolidação (relatorios/src/leitura_numero_resgates), com as bases da rodada e
aplicada a todo o dinheiro da movimentação; camada_sem_documento guarda o que ela daria sem a camada 0.
"""
import glob
import json
import os
import pickle
import re
import sys
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent / "nucleo"))
import regras  # noqa: E402  (cópia do motor: mesma leitura do número do processo)

CAMADAS = {0: "documento e valor batem com a garantia da pasta", 1: "número lido é processo do ProJuris",
           2: "número de cumprimento/bloqueio/liminar leva ao processo principal",
           3: "número citado nos registros de um único processo", 4: "número incompleto (dígito faltando ou a mais)",
           5: "número lido sem processo no ProJuris", 6: "sem número de processo"}
TIPO_KK = {"B": "bloqueio", "t": "DJO de bloqueio", "x": "DJO do mesmo dinheiro do desbloqueio", "j": "DJO sem bloqueio antes",
           "d": "desbloqueado", "e": "excesso", "rp": "resgatado", "rv": "resgatado"}
DETALHE_KK = {"B": "bloqueio judicial lançado pelo banco",
              "t": "desbloqueio com depósito judicial de mesmo valor em até 15 dias: o dinheiro segue preso",
              "x": "depósito judicial que é o mesmo dinheiro do desbloqueio (não soma de novo)",
              "j": "depósito judicial sem bloqueio antes", "d": "desbloqueio sem depósito: voltou para a empresa",
              "e": "desbloqueio em até 5 dias úteis de um bloqueio: bloqueio em excesso desfeito (desconta do bloqueio no ainda preso)",
              "rv": "resgate judicial já ligado a uma liberação do ProJuris", "rp": "resgate judicial ainda sem liberação ligada"}
GRUPO_LIB = {"r": "resgatado", "d": "desbloqueado", "p": "despesamento (foi para o adverso)", "t": "transferência para depósito judicial",
             "o": "outro motivo"}
RX = r"\d{7}[-. ]?\d{2}[-. ]?\d{4}[-. ]?\d[-. ]?\d{2}[-. ]?\d{4}"


def dig(s):
    return s.fillna("").astype(str).str.replace(r"\D", "", regex=True)


def ult(pasta):
    a = sorted(glob.glob(os.path.join(pasta, "????-??-??.parquet")))
    return a[-1] if a else None


def nat_projuris(x):  # a mesma leitura da natureza que o motor usa nas liberações (_NATC)
    if not isinstance(x, str) or not x:
        return "Não informada"
    if re.fullmatch(r"C.vel", x, re.I):
        return "Cível"
    lx = x.lower()
    return ("Trabalhista" if "trabalh" in lx else "Tributária" if lx.startswith("tribut") else
            "Regulatória (ANS)" if "ans" in lx else "Criminal" if x == "Criminal" else "Outras")


PROC_NUMEROS = {"valor_multa", "liminares_desde_corte", "liminares_sem_desfecho", "prazo_juiz_horas",
                "dias_uteis_decisao_ate_cumprimento", "dias_corridos_apos_data_fatal", "bloqueado_desde_corte", "bloqueado_2026",
                "condenacao_bloqueada", "deposito_judicial", "desbloqueado_voltou_direto", "resgatado_voltou_do_deposito",
                "despesamento_foi_para_o_adverso", "liberacao_desbloqueio", "liberacao_resgate_judicial",
                "bloqueio_lancado_pelo_banco", "bloqueios_qtd", "escritorio_requisicoes_qtd", "escritorio_requisicoes_abertas",
                "escritorio_ultima_dias_corridos"}
PROC_DATAS = {"primeiro_bloqueio", "ultimo_bloqueio"}


def _universo(arq):
    """chave (dígitos) -> (pastas, como casou), só dos achados; None sem o arquivo."""
    if not arq or not Path(arq).is_file():
        return None, None
    U = pd.read_parquet(arq)
    A = U[U.achado].set_index("chave_processo")
    return U, A


def main(dinheiro, hpkl, ia_a, dados_json, prontas, saida, universo=""):
    saida = Path(saida)
    U, UA = _universo(universo)
    ganho = {}
    saida.mkdir(parents=True, exist_ok=True)
    D = pickle.load(open(dinheiro, "rb"))
    F = D["F"]
    c = duckdb.connect()
    tmpdir = os.environ.get("JUDHUB_MOTOR_TMP")
    c.execute("SET threads=2; SET memory_limit='1500MB'" + (f"; SET temp_directory='{tmpdir}'" if tmpdir else ""))
    # ---------- processos do ProJuris: número -> pasta(s) (como no liga.py) ----------
    P = c.execute(f"SELECT CAST(pasta AS VARCHAR) pasta, chave_processo, numero_atual_sem_mascara, natureza FROM '{D['_PRC']}'").df()
    P["pasta"] = P.pasta.str.replace(r"\.0$", "", regex=True)
    pj = pd.concat([pd.DataFrame({"n": dig(P.chave_processo), "pasta": P.pasta}),
                    pd.DataFrame({"n": dig(P.numero_atual_sem_mascara), "pasta": P.pasta})])
    pj = pj[pj.n.str.len() == 20].drop_duplicates()
    PJ = pj.groupby("n").pasta.agg(lambda s: ";".join(sorted(set(s))))
    PJ_todos = P.assign(n=dig(P.chave_processo)).query("n != ''").groupby("n").pasta.agg(lambda s: ";".join(sorted(set(s))))
    pasta_chave = P.assign(k=dig(P.chave_processo)).drop_duplicates("pasta").set_index("pasta").k
    pasta_nat = P.drop_duplicates("pasta").set_index("pasta").natureza
    lin = []
    # ---------- movimentação judicial do banco ----------
    MV = D.get("_MV")
    cam_res = {}
    if MV is not None and len(MV):
        MV = MV.reset_index(drop=True).copy()
        if "kdoc" not in MV:  # motor sem a ligação pelo documento: ninguém na camada 0, processo pelo número lido
            MV["kdoc"], MV["kp"] = False, MV.cnj
        # texto descritivo (o motor tira a coluna depois de ler o número): de volta pela mesma linha da base, para a camada 4
        txt = c.execute(f"""SELECT DISTINCT detalhes, CASE WHEN conta_razao LIKE '13171913%' THEN 'Cível' WHEN conta_razao LIKE '13171914%' THEN 'Trabalhista'
              WHEN conta_razao LIKE '13171912%' THEN 'Tributária' ELSE 'Outras' END nat, CAST(data_efetiva AS DATE) d,
              coalesce(nullif(valor_bloqueio, 0), valor) v, coalesce(numero_do_documento, numero_requisicao) doc
            FROM '{D['_MF']}' WHERE tipo_requisicao ILIKE '%MOVIMENTA%FINANC%'""").df()
        txt["cnj"] = txt.detalhes.map(regras.numero_processo)
        txt = txt[txt.cnj == ""].assign(d=lambda x: pd.to_datetime(x.d)).sort_values("detalhes").drop_duplicates(["nat", "d", "v", "doc"])
        MV = MV.merge(txt[["nat", "d", "v", "doc", "detalhes"]], on=["nat", "d", "v", "doc"], how="left")
        MV.loc[MV.cnj != "", "detalhes"] = None
        # L2: números secundários -> principal (PBL e planilha da rodada)
        sec = []
        fpb = ult(os.path.join(prontas, "pbl", "processos"))
        pbp = (c.execute(f"SELECT id, chave_processo, numeroprocessoprincipal FROM '{fpb}'").df() if fpb else
               pd.DataFrame({"id": [], "chave_processo": [], "numeroprocessoprincipal": []}, dtype=str))
        pbp["ch"] = dig(pbp.chave_processo)
        pbp["pr"] = dig(pbp.numeroprocessoprincipal)
        pbp["id"] = pbp.id.astype(str)
        sec.append(pd.DataFrame({"s": pbp.ch, "p": pbp.pr}))
        for t, col in [("bloqueios", "numerobloqueio"), ("liminares", "numeroliminar")]:
            f = ult(os.path.join(prontas, "pbl", t))
            if not f or not fpb:
                continue
            x = c.execute(f"SELECT CAST(idprocesso AS VARCHAR) idprocesso, {col} n FROM '{f}'").df().merge(
                pbp[["id", "ch", "pr"]], left_on="idprocesso", right_on="id")
            sec += [pd.DataFrame({"s": dig(x.n), "p": x.ch}), pd.DataFrame({"s": dig(x.n), "p": x.pr})]
        for pasta_p in sorted(glob.glob(os.path.join(prontas, "planilha_judicializacao", "esteira_*"))):
            f = ult(pasta_p)
            if not f:
                continue
            cols = c.execute(f"SELECT * FROM '{f}' LIMIT 0").df().columns
            for a in ["numero_do_bloqueio", "numero_do_processo_liminar"]:
                if a not in cols:
                    continue
                for b in ["chave_processo", "processo_principal"]:
                    if b in cols:
                        x = c.execute(f'SELECT "{a}" s, "{b}" p FROM \'{f}\'').df()
                        sec.append(pd.DataFrame({"s": dig(x.s), "p": dig(x.p)}))
        S = pd.concat(sec)
        S = S[(S.s.str.len() == 20) & (S.p.str.len() == 20) & (S.s != S.p)].drop_duplicates()
        S = S[~S.s.isin(set(pbp.pr[pbp.pr.str.len() == 20]))]
        S = S.groupby("s").p.agg(lambda s: sorted(set(s)))
        S2 = S[S.map(len) == 1].map(lambda l: l[0])
        S2 = S2[S2.isin(PJ.index)]
        # L3: número citado nos registros de um único processo
        ns = sorted(set(MV.cnj[(MV.cnj != "") & ~MV.cnj.isin(PJ.index) & ~MV.cnj.isin(S2.index)]))
        c.register("ns_df", pd.DataFrame({"n": ns}))
        cit = []
        for nome in ["projuris/processos", "projuris/andamentos", "projuris/garantias", "projuris/liberacoes", "projuris/requisicoes"]:
            f = D["_PRC"] if nome == "projuris/processos" else F.get(nome)
            if not f or not ns:
                continue
            desc = c.execute(f"DESCRIBE SELECT * FROM '{f}'").df()
            vc = [x for x in desc[desc.column_type == "VARCHAR"].column_name if x not in ("chave_processo", "numero_atual_sem_mascara")]
            if not vc:
                continue
            x = c.execute(f"""WITH t AS (SELECT chave_processo, unnest(regexp_extract_all(concat_ws(' | ', {', '.join('"' + v + '"' for v in vc)}), '{RX}')) mm FROM '{f}'),
                u AS (SELECT DISTINCT regexp_replace(mm, '\\D', '', 'g') n, regexp_replace(coalesce(chave_processo, ''), '\\D', '', 'g') p FROM t)
                SELECT u.* FROM u JOIN ns_df USING (n)""").df()
            x = x[x.p.isin(PJ.index)]
            x["onde"] = nome.split("/")[1]
            cit.append(x)
        C3 = pd.DataFrame(columns=["p", "onde"])
        if cit:
            C = pd.concat(cit)
            if len(C):
                C3 = C.groupby("n").agg(p=("p", lambda s: sorted(set(s))), onde=("onde", lambda s: ", ".join(sorted(set(s)))))
                C3 = C3[C3.p.map(len) == 1]
                C3["p"] = C3.p.str[0]
        # L4: digitado com erro -> sequencial+dígito+ano único
        pre = pd.Series(PJ.index, index=[n[:13] for n in PJ.index]).groupby(level=0).agg(list)

        def parcial(t):
            t = regras.limpa_texto(t)
            for mm in re.finditer(r"(?<!\d)0?(\d{7})[\s.\-/_,;:]*(\d{2})[\s.\-/_,;:]*(\d{4})", t):
                l = pre.get("".join(mm.groups()))
                if l is not None and len(l) == 1:
                    return l[0]
            return ""

        def liga(n, detalhes):
            if n and n in PJ.index:
                return 1, n, CAMADAS[1]
            if n and n in S2.index:
                return 2, S2[n], "número de cumprimento/bloqueio/liminar ligado ao principal (PBL ou planilha)"
            if n and n in C3.index:
                return 3, C3.p[n], "número citado nos registros do processo (" + C3.onde[n] + ")"
            p = parcial(detalhes) if not n and isinstance(detalhes, str) else ""
            if p:
                return 4, p, "número digitado com erro; sequencial, dígito e ano batem com um processo"
            return (5, "", CAMADAS[5]) if n else (6, "", CAMADAS[6])

        L = [liga(n, t) for n, t in zip(MV.cnj, MV.detalhes)]
        MV["camada_sem_documento"] = [x[0] for x in L]
        MV["camada"] = MV.camada_sem_documento
        MV["processo_ligado"] = [x[1] for x in L]
        MV["como_ligou"] = [x[2] for x in L]
        kdoc = MV.kdoc.fillna(False).astype(bool)
        MV.loc[kdoc, ["camada", "processo_ligado", "como_ligou"]] = [0, None, CAMADAS[0]]
        MV.loc[kdoc, "processo_ligado"] = MV.kp[kdoc]
        # herança do motor: número lido que leva a um único processo principal pelo documento (kp diferente do número lido)
        her = ~kdoc & (MV.kp.fillna("") != MV.cnj) & (MV.kp.fillna("") != "")
        MV.loc[her, "camada"] = 2
        MV.loc[her, "processo_ligado"] = MV.kp[her]
        MV.loc[her, "como_ligou"] = "número lido leva ao processo principal pelo documento de outro lançamento do mesmo número"
        MV["pasta_ligada"] = MV.processo_ligado.map(PJ).fillna(MV.processo_ligado.map(PJ_todos)).fillna("")
        # universo: o número lido sem processo no ProJuris da rodada é de um processo do universo (por desdobramento,
        # pela pasta da PBL ou pelo número atual na extração mais nova) -> fica com a pasta, marcado; a camada não muda
        MV["pela_universo"] = False
        if UA is not None:
            u = (MV.camada == 5) & (MV.pasta_ligada == "") & (MV.cnj != "") & MV.cnj.isin(UA.index)  # só o que o motor não ligou
            MV.loc[u, "pasta_ligada"] = MV.cnj[u].map(UA.pastas)
            # o processo é o principal da pasta (o número atual no ProJuris), quando é um só; senão, o número lido
            pr = MV.cnj[u].map(UA.processos) if "processos" in UA else pd.Series("", index=MV.index[u])
            MV.loc[u, "processo_ligado"] = pr.where(pr.fillna("").ne("") & ~pr.fillna("").str.contains(";"), MV.cnj[u])
            MV.loc[u, "como_ligou"] = MV.como_ligou[u] + "; pasta pelo universo (" + MV.cnj[u].map(UA.como_casou) + ")"
            MV.loc[u, "pela_universo"] = True
        # camada 0: a pasta é a da garantia que casou (mesmo documento, valor até 1% e o processo do motor), como no motor;
        # se o documento casar com garantias de mais de uma pasta, ficam as pastas do processo
        fg = (D.get("F") or {}).get("projuris/garantias")
        if fg and kdoc.any():
            gd = c.execute(f"""SELECT trim(numero_do_documento) doc, valor_da_garantia vg, CAST(pasta AS VARCHAR) pasta,
                regexp_replace(coalesce(chave_processo, ''), '[^0-9]', '', 'g') kg FROM '{fg}'
                WHERE coalesce(trim(numero_do_documento), '') <> '' AND garantia IN {regras.TIPOS_BLOQ}""").df()
            x = (MV[kdoc].reset_index()[["index", "doc", "v", "kp"]].assign(doc=lambda d: d.doc.astype(str).str.strip())
                 .merge(gd, on="doc"))
            x = x[((x.vg - x.v).abs() <= .01 * x.v) & (x.kg == x.kp)]
            um = x.groupby("index").pasta.agg(lambda s: s.iloc[0] if s.nunique() == 1 else None).dropna()
            MV.loc[um.index, "pasta_ligada"] = um.values
        cam_res = {str(k): int(v) for k, v in MV.camada.value_counts().sort_index().items()}
        mv = pd.DataFrame({
            "tipo": MV.kk.map(TIPO_KK), "detalhe_tipo": MV.kk.map(DETALHE_KK), "codigo_motor": MV.kk,
            "data": MV.d.dt.date, "mes": MV.dm.dt.strftime("%Y-%m"), "valor": MV.v.astype(float), "natureza": MV.nat,
            "fonte": "banco (movimentação judicial, requisições do ProJuris)", "id_fonte": MV.doc.astype(str),
            "numero_lido": MV.cnj, "processo_ligado": MV.processo_ligado.fillna(""), "pasta_ligada": MV.pasta_ligada,
            "camada": MV.camada.astype(int), "camada_sem_documento": MV.camada_sem_documento.astype(int),
            "como_ligou": MV.como_ligou, "soma": MV.kk != "x", "ainda_sem_pasta": MV.vsp > 0, "condenacao": False, "visao": "banco",
            "pasta_pelo_universo": MV.pela_universo.astype(bool)})
        lin.append(mv)
    # ---------- liberações do ProJuris (despesamento = pago ao adverso, sem condenação) ----------
    LQ = D.get("_LQ0")
    if LQ is not None and len(LQ):
        LQ = LQ.copy()
        desp = (LQ.g == "p") & (LQ.cond == 0)
        # despesamento: natureza como o painel a conta (Cível, Trabalhista, Tributária e o resto em Outras); o resto, como nas liberações
        nat_lq = LQ.nat.where(~desp | LQ.nat.isin(["Cível", "Trabalhista", "Tributária"]), "Outras")
        lq = pd.DataFrame({
            "tipo": np.where(desp, "despesamento", "liberação ProJuris"),
            "detalhe_tipo": LQ.g.map(GRUPO_LIB).fillna("") + " · " + LQ.mot.fillna("").astype(str) + np.where(LQ.cond == 1, " · condenação", ""),
            "codigo_motor": LQ.g, "data": pd.to_datetime(LQ.dl).dt.date, "mes": LQ.m, "valor": LQ.vr.astype(float), "natureza": nat_lq,
            "fonte": "ProJuris (liberações)", "id_fonte": LQ.doc.astype(str), "numero_lido": "",
            "processo_ligado": LQ.pasta.map(pasta_chave).fillna(""), "pasta_ligada": LQ.pasta.astype(str), "camada": 0,
            "camada_sem_documento": 0, "como_ligou": "lançado na própria pasta do ProJuris", "soma": True,
            "ainda_sem_pasta": False, "condenacao": LQ.cond == 1, "visao": "ProJuris"})
        lin.append(lq)
    # despesamento pela baixa contábil mensal (só o que passa do ligado a processo), sem processo
    bxm, pg = D.get("_bxm"), D.get("_pg")
    if bxm is not None and len(bxm):
        v = [max(0.0, float(x) - float(pg.get((m, "Cível"), 0.0)) if pg is not None else float(x)) for m, x in bxm.items()]
        lin.append(pd.DataFrame({
            "tipo": "despesamento", "detalhe_tipo": "baixa contábil mensal do depósito judicial cível, a mais que o ligado a processo",
            "codigo_motor": "bx", "data": pd.to_datetime([m + "-01" for m in bxm.index]).date, "mes": list(bxm.index), "valor": v,
            "natureza": "Cível", "fonte": "banco (baixa contábil, BX DEP)", "id_fonte": "", "numero_lido": "", "processo_ligado": "",
            "pasta_ligada": "", "camada": 6, "camada_sem_documento": 6, "como_ligou": "baixa contábil mensal, sem processo",
            "soma": True, "ainda_sem_pasta": False, "condenacao": False, "visao": "banco"}))
    # ---------- garantias do ProJuris (regras.bloqueios do motor) ----------
    gb = D.get("gb_df")
    if gb is not None and len(gb):
        gb = gb.copy()
        gb["pasta"] = gb.pasta.astype(str).str.replace(r"\.0$", "", regex=True)
        lin.append(pd.DataFrame({
            "tipo": "garantia ProJuris", "detalhe_tipo": gb.tipo.fillna("").astype(str) + np.where(gb.cond == 1, " · condenação", ""),
            "codigo_motor": np.where(gb.cond == 1, "cond", "lim"), "data": pd.to_datetime(gb.dinc).dt.date,
            "mes": pd.to_datetime(gb.dinc).dt.strftime("%Y-%m"), "valor": gb.v.astype(float), "natureza": gb.pasta.map(pasta_nat).map(nat_projuris),
            "fonte": "ProJuris (garantias)", "id_fonte": "", "numero_lido": "", "processo_ligado": gb.pasta.map(pasta_chave).fillna(""),
            "pasta_ligada": gb.pasta, "camada": 0, "camada_sem_documento": 0, "como_ligou": "lançado na própria pasta do ProJuris",
            "soma": True, "ainda_sem_pasta": False, "condenacao": gb.cond == 1, "valor_liberado": gb.vl.astype(float), "visao": "ProJuris"}))
    T = pd.concat(lin, ignore_index=True)
    if "valor_liberado" not in T:
        T["valor_liberado"] = np.nan
    T["pasta_pelo_universo"] = T.get("pasta_pelo_universo", pd.Series(False, index=T.index)).fillna(False).astype(bool)
    T["mes"] = T.mes.fillna("")
    T["ano"] = pd.to_numeric(T.mes.str[:4], errors="coerce").fillna(0).astype(int)
    T["descricao_camada"] = T.camada.map(CAMADAS)
    T["ligacao"] = np.select([T.camada <= 1, T.camada <= 3, T.pasta_pelo_universo],
                             ["ligado", "ligado por inferência", "ligado pelo universo"], "não ligado")
    if UA is not None:
        g = T[T.pasta_pelo_universo & T.soma]
        ganho["lancamentos"] = {"quantidade": int(len(g)), "valor": round(float(g.valor.sum()), 2),
                                "processos": int(g.processo_ligado.nunique()),
                                "por_tipo": {k: round(float(v), 2) for k, v in g.groupby("tipo").valor.sum().items()}}
    T.insert(0, "id", np.arange(1, len(T) + 1))
    T.to_parquet(saida / "lancamentos.parquet", index=False)
    # uma linha por (lançamento, pasta): o número que pertence a mais de uma pasta fica com todas (consulta por pasta)
    LP = T.loc[T.pasta_ligada != "", ["id", "pasta_ligada"]].assign(pasta=lambda d: d.pasta_ligada.str.split(";")).explode("pasta")
    LP = LP[["id", "pasta"]].drop_duplicates()
    LP["fracao"] = 1.0 / LP.groupby("id").pasta.transform("size")  # somar várias pastas: valor * fracao (sem contar duas vezes)
    LP.to_parquet(saida / "lancamentos_pasta.parquet", index=False)
    # ---------- liminares (_H) e processos (tabela A para IA) ----------
    H = pickle.load(open(hpkl, "rb"))["_H"]
    lim = pd.DataFrame({
        "numero_processo": H.cnj, "pasta": H.pasta, "id_liminar": H.lid, "tipo": H.tipo, "decisao_em": H.dec1, "mes_decisao": H.dec_mes,
        "natureza": H.natureza, "uf": H.uf, "tema": H.tema, "motivo": H.motivo, "operacao": H.operacao, "multa": H.multa,
        "situacao_pasta": H.pasta_status, "recebida_em": H.dint, "prazo_juiz_horas": pd.to_numeric(H.p_prazo, errors="coerce"),
        "data_fatal": H.pfim, "primeiro_cumprimento_em": H.cump1, "cumprimento_integral_em": H.j_integral,
        "cumprimento_parcial_em": H.j_parcial, "outro_desfecho": H.j_outro, "desfecho": H.j_desf, "etapa": H.etapa,
        "o_que_falta": H.falta, "pbl_status": H.p_status, "pbl_com_quem": H.p_com, "pbl_area": H.p_grupo,
        "planilha_setor": H.l_setor, "planilha_situacao": H.l_sit, "dias_uteis_decisao_ate_cumprimento": H.d_cump})
    for col in lim.columns:
        if not pd.api.types.is_numeric_dtype(lim[col]):  # texto vazio vira nulo (pandas 3: colunas str, não object)
            lim[col] = lim[col].astype(object).map(lambda v: None if v is None or (isinstance(v, float) and v != v) or str(v).strip() in ("", "nan", "NaT", "None", "<NA>") else str(v))
    for col in ("decisao_em", "recebida_em", "data_fatal", "primeiro_cumprimento_em", "cumprimento_integral_em", "cumprimento_parcial_em"):
        lim[col] = pd.to_datetime(lim[col], errors="coerce").dt.date  # data de verdade (DATE no PostgreSQL); vazia = nulo
        lim[col] = lim[col].astype(object).where(lim[col].notna(), None)
    lim.loc[~(lim.prazo_juiz_horas > 0), "data_fatal"] = None  # como na tabela por processo: data fatal só com prazo na PBL
    lim = _com_universo(lim, dig(lim.numero_processo.astype(object).where(lim.numero_processo.notna(), "")),
                        lim.pasta, U, UA, ganho, "liminares")
    lim.to_parquet(saida / "liminares.parquet", index=False)
    A = pd.read_csv(ia_a, sep=";", dtype=str, keep_default_na=False)
    # números e datas com tipo de verdade (somar, ordenar e comparar no SQL); vazio = nulo. Números de processo e pastas
    # ficam texto (zeros à esquerda)
    for col in A.columns:
        if col in PROC_NUMEROS:
            A[col] = pd.to_numeric(A[col].replace("", None), errors="coerce")
        elif col in PROC_DATAS or col.endswith("_em") or col in ("primeira_decisao", "ultima_decisao", "data_fatal"):
            d = pd.to_datetime(A[col].replace("", None), errors="coerce").dt.date
            A[col] = d.astype(object).where(d.notna(), None)
        else:
            A[col] = A[col].astype(object).where(A[col] != "", None)
    if "digitos" in A:
        tem = A["pastas_projuris"] if "pastas_projuris" in A else pd.Series(None, index=A.index, dtype=object)
        A = _com_universo(A, A.digitos.fillna("").astype(str), tem, U, UA, ganho, "processos")
    A.to_parquet(saida / "processos.parquet", index=False)
    if U is not None:
        U.to_parquet(saida / "universo.parquet", index=False)
    # ---------- conferência com os totais do painel desta rodada (nada pode divergir) ----------
    TOT = json.load(open(dados_json, encoding="utf-8"))["TOT"]
    conf = {}
    if MV is not None and len(MV) and "mov" in TOT:
        a = T[T.fonte.str.startswith("banco (mov") & T.soma].groupby("codigo_motor").valor.sum()
        b = pd.DataFrame(TOT["mov"]["r"], columns=["m", "nat", "kk", "n", "v", "vs"]).groupby("kk").v.sum()
        conf["movimentacao"] = bool(((a.reindex(b.index.union(a.index)).fillna(0) - b.reindex(b.index.union(a.index)).fillna(0)).abs() < 1).all())
        conf["linhas_movimentacao"] = bool(int((T.fonte.str.startswith("banco (mov") & T.soma).sum()) == sum(r[3] for r in TOT["mov"]["r"]))
    if LQ is not None and len(LQ) and "lib" in TOT:
        a = T[T.fonte == "ProJuris (liberações)"].valor.sum()
        conf["liberacoes"] = bool(abs(a - sum(r[5] for r in TOT["lib"]["r"])) < 1)
    if "mov" in TOT and TOT["mov"].get("desp") is not None:
        m0 = pd.Period(D["CORTE"], "M")
        a = T[(T.tipo == "despesamento") & (T.codigo_motor == "p")].groupby(["mes", "natureza"]).valor.sum()
        a = a[a > 0]
        b = pd.Series({((m0 + int(r[0])).strftime("%Y-%m"), r[1]): float(r[2]) for r in TOT["mov"]["desp"]})
        ix = a.index.union(b.index)
        conf["despesamento"] = bool(((a.reindex(ix).fillna(0) - b.reindex(ix).fillna(0)).abs() < 1).all())
        a = T[T.codigo_motor == "bx"].valor.sum()
        conf["baixa_contabil"] = bool(abs(a - sum(r[2] for r in TOT["mov"].get("bx", []))) < 1)
    if gb is not None and len(gb) and "blq" in TOT:
        g = T[(T.tipo == "garantia ProJuris") & ~T.condenacao]
        a = g[(pd.to_datetime(g.data) >= pd.Timestamp(D["CORTE"])) & (pd.to_datetime(g.data) <= pd.Timestamp(D.get("_BG") or D["_B"]))].valor.sum()
        conf["garantias"] = bool(abs(a - sum(r[3] for r in TOT["blq"])) < 1)
    resumo = {"linhas": {"lancamentos": int(len(T)), "liminares": int(len(lim)), "processos": int(len(A))},
              "camadas_movimentacao": cam_res, "conferencia": conf,
              "universo": None if U is None else {
                  "universo": int(len(U)), "achados": int(U.achado.sum()), "nao_achados": int((~U.achado).sum()),
                  "como_casou": {k: int(v) for k, v in U[U.achado].como_casou.value_counts().items()},
                  "ganharam_pasta": ganho},
              "conferencia_ok": {"movimentacao", "liberacoes", "garantias"} <= set(conf) and all(conf.values()),
              "bases": {k: os.path.basename(v)[:10] for k, v in F.items() if isinstance(v, str)}}
    (saida / "resumo.json").write_text(json.dumps(resumo, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(resumo, ensure_ascii=False))


def _com_universo(df, chave, pasta_motor, U, UA, ganho, nome):
    """Colunas pasta_universo e universo_como_casou (de todos do universo achados), universo_origem; no resumo, quantos que
    o motor deixou sem pasta ganharam uma e em quantos a pasta do motor não está entre as do universo (conferência)."""
    if UA is None:
        return df
    df = df.copy()
    nulo = lambda x: [v if isinstance(v, str) and v else None for v in x]  # vazio = nulo (não NaN nem '')
    df["pasta_universo"] = nulo(chave.map(UA.pastas))
    df["universo_como_casou"] = nulo(chave.map(UA.como_casou))
    df["universo_origem"] = nulo(chave.map(U.set_index("chave_processo").origem))
    pm = pasta_motor.astype(object).where(pasta_motor.notna() & (pasta_motor.astype(str).str.strip() != ""), None)
    tem_u = pd.notna(df.pasta_universo).values
    g = pm.isna().values & tem_u
    conjunto = lambda v: set(re.split(r"[;, ]+", str(v).strip())) - {""}
    difere = [bool(pd.notna(a) and pd.notna(b) and not (conjunto(a) & conjunto(b)))
              for a, b in zip(pm.values, df.pasta_universo.values)]
    ganho[nome] = {"ganharam_pasta": int(g.sum()), "linhas_no_universo": int(pd.notna(df.universo_origem).sum()),
                   "fora_do_universo": int(pd.isna(df.universo_origem).sum()),
                   "pasta_do_motor_fora_das_do_universo": int(sum(difere)),
                   "por_como_casou": {k: int(v) for k, v in df.universo_como_casou[g].value_counts().items()}}
    return df


if __name__ == "__main__":
    main(*sys.argv[1:8])

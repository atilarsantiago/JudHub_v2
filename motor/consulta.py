"""Base de consulta da busca e da ficha de processo (um arquivo DuckDB por rodada do motor).

Por que um arquivo próprio: ler os andamentos do ProJuris direto do Parquet leva uns 2 s por processo (são 4 milhões de linhas
sem ordem). A cada rodada, o rodar_motor grava em <rodada>/consulta.duckdb só o que a ficha mostra, ordenado por processo:
a busca e a ficha leem esse arquivo, em modo só leitura, em centésimos de segundo. As bases (C:\\00_DADOS_JUDICIALIZACAO\\prontas)
são só lidas. Os números do motor vêm do dados.json da mesma rodada, então a ficha bate com o painel.

Dados pessoais (nome das partes, diagnóstico, medicamento ou procedimento) ficam em colunas próprias, que as telas só mostram a
quem tem a permissão de ver dados pessoais. CPF, carteirinha e textos livres das bases não entram no arquivo.
"""
import glob
import json
import os
import re
from pathlib import Path

ARQUIVO = "consulta.duckdb"
ANDAMENTOS_POR_PASTA = 20

# colunas que só aparecem para quem tem ver_dados_pessoais (as telas conferem pelo nome): nomes, dados de saúde e TODO
# texto livre digitado nas bases (pendências, observações, eventos digitados, fase dos andamentos, outro desfecho), que pode
# trazer nome da parte ou diagnóstico (o número e o juízo digitados no ProJuris às vezes trazem o nome da parte: a tela
# mostra o número montado pelos dígitos)
PESSOAIS = {"numero", "juizo_atual", "objeto", "esteira_a_tratar", "autor", "reu", "adverso_principal", "diagnostico", "medicamento_procedimento", "parte_adversa",
            "pend", "tipo_de_pendencia", "status_do_processo", "ultimo_evento", "proximo_evento", "fase", "jout",
            "motivo_encerramento", "motivoliminarencerrada", "motivobloqueioencerrado", "motivo_da_liberacao"}


def _ult(prontas, tabela):
    arqs = sorted(glob.glob(os.path.join(str(prontas), *tabela.split("/"), "????-??-??.parquet")))
    return arqs[-1] if arqs else None


def _q(caminho):
    return "'" + str(caminho).replace("'", "''") + "'"


def _colunas(c, arq):
    return {r[0] for r in c.execute(f"DESCRIBE SELECT * FROM {_q(arq)}").fetchall()}


def construir(prontas, dados_json, destino, tmp_duckdb):
    """Grava destino (consulta.duckdb). prontas: pasta das bases prontas; dados_json: dados.json interno da rodada."""
    import duckdb

    destino = Path(destino)
    parcial = destino.with_suffix(".parcial")
    for p in (parcial, Path(str(parcial) + ".wal")):
        if p.exists():
            p.unlink()
    c = duckdb.connect(str(parcial))
    fontes = {}
    try:
        c.execute(f"SET temp_directory={_q(tmp_duckdb)}")
        c.execute("SET memory_limit='1500MB'")
        c.execute("SET threads=2")

        def ult(t):
            a = _ult(prontas, t)
            if a:
                fontes[t] = Path(a).stem
            return a

        pr = ult("projuris/processos")
        if not pr:
            raise FileNotFoundError("base de processos do ProJuris não encontrada nas bases prontas")
        c.execute(f"""CREATE TABLE processos AS SELECT
              regexp_replace(coalesce(chave_processo, ''), '[^0-9]', '', 'g') AS chave,
              CAST(pasta AS VARCHAR) AS pasta, numero_atual_do_processo AS numero, natureza, status, fase_atual, situacao, area,
              uf_foro, municipio_foro, juizo_atual, tipo_de_acao, assunto, polo_da_acao, data_de_cadastro, data_recebimento_liminar,
              status_da_liminar, tipo_de_liminar, ultimo_evento, proximo_evento, valor_da_causa, valor_da_multa,
              periodicidade_da_multa, escritorio, data_encerramento_no_projuris, motivo_encerramento,
              autor, reu, adverso_principal, diagnostico, medicamento_procedimento
            FROM {_q(pr)} ORDER BY chave, pasta""")

        an = ult("projuris/andamentos")
        if an:
            c.execute(f"""CREATE TABLE andamentos AS SELECT * EXCLUDE (n) FROM (
                SELECT CAST(pasta AS VARCHAR) AS pasta, coalesce(data_da_realizacao, data) AS quando, evento, realizado, fase, situacao,
                       row_number() OVER (PARTITION BY CAST(pasta AS VARCHAR)
                                          ORDER BY coalesce(data_da_realizacao, data) DESC NULLS LAST, evento) AS n
                FROM {_q(an)} WHERE pasta IS NOT NULL) WHERE n <= {ANDAMENTOS_POR_PASTA} ORDER BY pasta, quando DESC""")

        ga = ult("projuris/garantias")
        if ga:
            c.execute(f"""CREATE TABLE garantias AS SELECT CAST(pasta AS VARCHAR) AS pasta,
                coalesce(data_de_lancamento, data_do_documento, data_de_cadastro) AS quando, garantia, tipo_de_bloqueio,
                bloqueio_classificacao, status, liberada, valor_da_garantia, valor_liberado, data_liberacao
                FROM {_q(ga)} WHERE pasta IS NOT NULL ORDER BY pasta, quando""")
        li = ult("projuris/liberacoes")
        if li:
            c.execute(f"""CREATE TABLE liberacoes AS SELECT CAST(pasta AS VARCHAR) AS pasta, data_liberacao AS quando,
                motivo_da_liberacao, garantia, tipo_de_bloqueio, valor_da_garantia, valor_liberado
                FROM {_q(li)} WHERE pasta IS NOT NULL ORDER BY pasta, quando""")

        pp, pl, pb = ult("pbl/processos"), ult("pbl/liminares"), ult("pbl/bloqueios")
        if not pp:  # sem a base da PBL: tabela vazia (o índice e a ficha continuam funcionando)
            c.execute("CREATE TABLE pbl_processos (id VARCHAR, chave VARCHAR, pasta VARCHAR, uf VARCHAR, "
                      "statusinatividade VARCHAR, parte_adversa VARCHAR)")
        if pp:
            c.execute(f"""CREATE TABLE pbl_processos AS SELECT CAST(id AS VARCHAR) AS id,
                regexp_replace(coalesce(chave_processo, ''), '[^0-9]', '', 'g') AS chave, CAST(pastaprojuris AS VARCHAR) AS pasta,
                uf, statusinatividade, parteadversa AS parte_adversa FROM {_q(pp)}""")
            if pl:
                c.execute(f"""CREATE TABLE pbl_liminares AS SELECT CAST(idprocesso AS VARCHAR) AS idprocesso, numeroliminar,
                    datarecebimentoliminar, prazocumprimentohoras, prazofinalparacumprimento, atualmentecom, statusoperacional,
                    ultimaetapaconcluida, classificacao, tiposolicitacao, liminarencerrada, motivoliminarencerrada, criadoem
                    FROM {_q(pl)} ORDER BY idprocesso, datarecebimentoliminar""")
            if pb:
                c.execute(f"""CREATE TABLE pbl_bloqueios AS SELECT CAST(idprocesso AS VARCHAR) AS idprocesso, numerobloqueio,
                    databloqueio, valorbloqueioassistencial, valorbloqueionaoassistencial, atualmentecom, statusoperacional,
                    bloqueioencerrado, motivobloqueioencerrado
                    FROM {_q(pb)} ORDER BY idprocesso, databloqueio""")

        _planilha(c, prontas, ult)
        _motor(c, dados_json)

        c.execute("""CREATE TABLE indice AS
            SELECT chave, max(numero) AS numero, string_agg(DISTINCT pasta, ', ' ORDER BY pasta) AS pastas,
                   bool_or(f = 'projuris') AS projuris, bool_or(f = 'pbl') AS pbl, bool_or(f = 'planilha') AS planilha,
                   bool_or(f = 'motor') AS motor
            FROM (SELECT chave, numero, pasta, 'projuris' f FROM processos
                  UNION ALL SELECT chave, NULL, NULL, 'pbl' FROM pbl_processos  -- pasta da PBL não é conferida: fica de fora
                  UNION ALL SELECT chave, NULL, NULL, 'planilha' FROM planilha
                  UNION ALL SELECT cnj, NULL, pasta, 'motor' FROM motor_liminares)
            WHERE chave <> '' GROUP BY chave ORDER BY chave""")
        c.execute("CREATE TABLE fontes AS SELECT * FROM (VALUES " +
                  ", ".join(f"({_q(k)}, {_q(v)})" for k, v in sorted(fontes.items())) + ") t(base, data)")
        c.execute("CHECKPOINT")
    finally:
        c.close()
    os.replace(parcial, destino)
    return fontes


PLANILHA_COLS = ["aba", "chave", "data_do_input", "bloq_ou_liminar", "data_da_liminar", "tipo_de_classificacao", "uf", "objeto",
                 "esteira_a_tratar", "setor_area_responsavel", "tipo_de_pendencia", "status_do_processo", "data_fatal",
                 "data_da_conclusao_envio_para_jc", "jc_cadastrado_no_projuris", "valor_do_bloqueio", "parte_adversa"]
# planilha antiga (uma aba por tipo de caso): mesmas informações com outros nomes de coluna
ANTIGA = {"data_do_input": "data_recebimento", "bloq_ou_liminar": "tipo_liminar_bloqueio", "data_da_liminar": "data_da_decisao",
          "tipo_de_classificacao": "tipo_class", "status_do_processo": "observacao", "data_da_conclusao_envio_para_jc": "data_da_conclusao",
          "valor_do_bloqueio": "valor_bloqueado", "parte_adversa": "autor", "esteira_a_tratar": "categoria"}


def _planilha(c, prontas, ult):
    """Planilha da Judicialização na mesma regra do motor: as abas de esteira (layout novo) quando são as mais recentes; senão
    as abas antigas de casos."""
    raiz = Path(prontas) / "planilha_judicializacao"
    esteiras = sorted(p.name for p in raiz.glob("esteira_*") if p.is_dir())
    antigas = sorted(p.name for p in raiz.glob("aba_*") if p.is_dir() and p.name not in ("aba_validacoes",))
    d_est = max((Path(_ult(prontas, f"planilha_judicializacao/{t}") or "0").stem for t in esteiras), default="")
    d_old = max((Path(_ult(prontas, f"planilha_judicializacao/{t}") or "0").stem for t in antigas), default="")
    abas, nova = (esteiras, True) if esteiras and d_est >= d_old else (antigas, False)
    partes = []
    for t in abas:
        arq = ult(f"planilha_judicializacao/{t}")
        if not arq:
            continue
        tem = _colunas(c, arq)
        dig = lambda x: f"regexp_replace(coalesce(CAST({x} AS VARCHAR), ''), '[^0-9]', '', 'g')"  # noqa: E731
        if nova and {"numero_do_processo_liminar", "processo_principal"} <= set(tem):
            # mesma ligação do motor (gerencial_dados.py, abas de esteira): o número da liminar quando tem 20 dígitos;
            # senão, o processo principal
            chave = (f"CASE WHEN length({dig('numero_do_processo_liminar')}) = 20 THEN {dig('numero_do_processo_liminar')} "
                     f"ELSE {dig('processo_principal')} END")
        else:
            chave = dig("chave_processo")
        cols = [f"{_q(t.replace('esteira_', '').replace('aba_', ''))} AS aba", f"{chave} AS chave"]
        for col in PLANILHA_COLS[2:]:
            orig = col if nova else ANTIGA.get(col, col)
            cols.append(f"CAST({orig} AS VARCHAR) AS {col}" if orig in tem else f"CAST(NULL AS VARCHAR) AS {col}")
        partes.append(f"SELECT {', '.join(cols)} FROM {_q(arq)}")
    if partes:
        c.execute("CREATE TABLE planilha AS SELECT * FROM (" + " UNION ALL ".join(partes) + ") WHERE chave <> '' ORDER BY chave")
    else:
        c.execute("CREATE TABLE planilha AS SELECT " + ", ".join(f"CAST(NULL AS VARCHAR) AS {x}" for x in PLANILHA_COLS) + " WHERE false")
    ac = ult("planilha_judicializacao/acervo")
    if ac:
        c.execute(f"""CREATE TABLE acervo AS SELECT regexp_replace(coalesce(chave_processo, ''), '[^0-9]', '', 'g') AS chave,
            categoria, classificacao, etapa_esteira, fila_kanban FROM {_q(ac)} ORDER BY chave""")


# colunas dos casos do motor (C de dados.json, mesma ordem do modelo do painel; veja C_ em gerencial_template.html)
C_ = {"lid": 0, "cnj": 1, "coorte": 2, "tipo": 3, "obj": 4, "dec": 5, "idade": 6, "area": 8, "parado": 9, "prazo": 10, "area1": 11,
      "dev": 12, "desf": 14, "jreq": 16, "pet": 17, "bloq": 18, "reit": 19, "lsit": 21, "laba": 22, "etapa": 23, "falta": 25,
      "dcump": 28, "setor": 30, "pend": 31, "pstatus": 32, "pmot": 33, "jint": 34, "jpar": 35, "jout": 36, "pcom": 38, "pult": 39,
      "pfim": 42}
DICIONARIO = {"coorte", "tipo", "obj", "area", "desf", "jreq", "lsit", "laba", "etapa", "setor", "pend", "pmot", "pcom"}


def _motor(c, dados_json):
    """Casos da data mais recente do motor (os mesmos do painel), já com os códigos traduzidos."""
    import pandas as pd

    d = json.loads(Path(dados_json).read_text(encoding="utf-8"))
    dic = d["dic"]
    fotos = sorted(d["C"].keys())
    foto = fotos[-1] if fotos else ""
    lbyp = {str(r[0]): r for r in d.get("LX", []) + d["L"]}  # L por último: vale a liminar desde o corte (meta.corte)
    linhas = []
    for r in d["C"].get(foto, []):
        x = {}
        for nome, i in C_.items():
            v = r[i] if i < len(r) else None
            if nome in DICIONARIO and isinstance(v, int):
                v = dic[nome][v] if 0 <= v < len(dic[nome]) else None
            x[nome] = v
        x["falta"] = " | ".join(re.sub(r"^\d+ ", "", str(dic["falta"][j])) for j in (x["falta"] or []) if 0 <= j < len(dic["falta"]))
        x["etapa"] = re.sub(r"^\d+ ", "", x["etapa"] or "")
        x["reit"] = "Sim" if x["reit"] else ""
        lid = str(x["lid"])
        x["lid"] = lid
        x["pasta"] = lid.split("-")[0]
        x["liminar_n"] = int(lid.split("-")[1]) if "-" in lid else 1
        x["cnj"] = re.sub(r"\D", "", str(x["cnj"] or ""))
        lr = lbyp.get(lid)
        x["natureza"] = dic["nat"][lr[18]] if lr is not None and isinstance(lr[18], int) else None
        x["bloqueado_liminar"] = lr[13] if lr is not None else None
        x["liberado_liminar"] = lr[14] if lr is not None else None
        x["pstatus"] = None if x["pstatus"] is None else str(x["pstatus"])
        x["jout"] = None if x["jout"] is None else str(x["jout"])
        linhas.append(x)
    colunas = list(C_.keys()) + ["pasta", "liminar_n", "natureza", "bloqueado_liminar", "liberado_liminar"]
    df = pd.DataFrame(linhas, columns=colunas).astype({"lid": "string", "cnj": "string", "pasta": "string"})
    for col in colunas:
        if df[col].dtype == object:
            df[col] = df[col].astype("string")
    c.register("_motor_df", df)
    c.execute("CREATE TABLE motor_liminares AS SELECT * FROM _motor_df ORDER BY cnj, pasta, liminar_n")
    c.unregister("_motor_df")
    c.execute(f"CREATE TABLE motor_meta AS SELECT {_q(foto)} AS foto, {_q(d.get('meta', {}).get('gerado', ''))} AS gerado")


# ---------------------------------------------------------------------------------------------------------------------------
# Leitura (telas)

def abrir(pasta_rodada):
    import duckdb
    return duckdb.connect(str(Path(pasta_rodada) / ARQUIVO), read_only=True)


def so_digitos(termo):
    return re.sub(r"\D", "", termo or "")


def termo_valido(termo):
    """A busca aceita número do processo (com ou sem pontuação), pasta ou parte do número: só dígitos e pontuação."""
    termo = (termo or "").strip()
    return bool(termo) and len(termo) <= 40 and re.fullmatch(r"[0-9.\-/ ]+", termo) is not None and len(so_digitos(termo)) >= 3


def buscar(con, termo, limite=50):
    dig = so_digitos(termo)
    sql = """SELECT chave, numero, pastas, projuris, pbl, planilha, motor,
                    (chave = ? OR list_contains(string_split(coalesce(pastas, ''), ', '), ?)) AS exato
             FROM indice
             WHERE chave = ? OR list_contains(string_split(coalesce(pastas, ''), ', '), ?) OR (length(?) >= 3 AND chave LIKE '%' || ? || '%')
             ORDER BY exato DESC, chave LIMIT ?"""
    cur = con.execute(sql, [dig, dig, dig, dig, dig, dig, limite + 1])
    nomes = [x[0] for x in cur.description]
    linhas = [dict(zip(nomes, r)) for r in cur.fetchall()]
    return linhas[:limite], len(linhas) > limite


def por_outro_numero(con, achados, res):
    """Junta ao resultado da busca (res) os processos das pastas achadas por outro número (ficha_banco.pastas_do_numero), com o
    número que levou a cada um. Número inteiro ou pasta vêm primeiro; havendo um deles, parte de outro número não entra."""
    if any(r["exato"] for r in res) or any(a["exato"] for a in achados):
        achados = [a for a in achados if a["exato"]]
    pastas = sorted({a["pasta"] for a in achados})
    r = {x["chave"]: dict(x) for x in res}
    if pastas:
        marcas = ", ".join("?" * len(pastas))
        linhas = _dicts(con.execute(f"""SELECT DISTINCT p.pasta AS pasta_achada, i.* FROM processos p JOIN indice i ON i.chave = p.chave
                                        WHERE p.pasta IN ({marcas}) ORDER BY p.pasta, i.chave""", pastas))
        for a in achados:
            for lin in linhas:
                if lin["pasta_achada"] == a["pasta"]:
                    ja = r.get(lin["chave"])
                    if ja is None or (a["exato"] and not ja["exato"]):  # já veio, mas só por parte do número
                        r[lin["chave"]] = {**lin, "exato": bool(a["exato"]), "por": a}
    return sorted(r.values(), key=lambda x: not x["exato"])


def _dicts(cur):
    nomes = [x[0] for x in cur.description]
    return [dict(zip(nomes, r)) for r in cur.fetchall()]


def ficha(con, chave):
    """Tudo o que a ficha mostra de um processo (chave = só os dígitos do número). None se o processo não está em nenhuma fonte."""
    idx = _dicts(con.execute("SELECT * FROM indice WHERE chave = ?", [chave]))
    if not idx:
        return None
    pro = _dicts(con.execute("SELECT * FROM processos WHERE chave = ? ORDER BY pasta", [chave]))
    do_projuris = {p["pasta"] for p in pro if p["pasta"]}
    do_motor = {r[0] for r in con.execute("SELECT DISTINCT pasta FROM motor_liminares WHERE cnj = ? AND pasta IS NOT NULL",
                                          [chave]).fetchall()}
    # pasta do painel que o ProJuris liga a OUTRO número: vale o ProJuris, e os andamentos/garantias dela ficam de fora
    outras = sorted(m for m in do_motor - do_projuris if con.execute(
        "SELECT count(*) FROM processos WHERE pasta = ? AND chave <> ?", [m, chave]).fetchone()[0])
    pastas = sorted((do_projuris | do_motor) - set(outras))
    avisos = []
    if outras:
        avisos.append("O painel liga a este número a(s) pasta(s) " + ", ".join(outras) + ", que no ProJuris são de outro "
                      "número; andamentos e garantias dessas pastas não aparecem aqui.")
    if do_motor and not pro:
        avisos.append("Número não encontrado no ProJuris: a ficha mostra só o que está no painel e nas outras fontes.")
    pbl = _dicts(con.execute("SELECT * FROM pbl_processos WHERE chave = ?", [chave])) if _tem(con, "pbl_processos") else []
    ids = [p["id"] for p in pbl]
    r = {
        "indice": idx[0],
        "processos": pro,
        "pastas": pastas,
        "avisos": avisos,
        "motor": _dicts(con.execute("SELECT * FROM motor_liminares WHERE cnj = ? ORDER BY pasta, liminar_n", [chave])),
        "motor_meta": _dicts(con.execute("SELECT * FROM motor_meta"))[0],
        "andamentos": _por_pasta(con, "andamentos", pastas, "pasta, quando DESC"),
        "garantias": _por_pasta(con, "garantias", pastas, "pasta, quando"),
        "liberacoes": _por_pasta(con, "liberacoes", pastas, "pasta, quando"),
        "pbl": pbl,
        "pbl_liminares": _por_id(con, "pbl_liminares", ids, "datarecebimentoliminar"),
        "pbl_bloqueios": _por_id(con, "pbl_bloqueios", ids, "databloqueio"),
        "planilha": _dicts(con.execute("SELECT * FROM planilha WHERE chave = ? ORDER BY aba", [chave])),
        "acervo": _dicts(con.execute("SELECT * FROM acervo WHERE chave = ?", [chave])) if _tem(con, "acervo") else [],
        "fontes": dict(con.execute("SELECT base, data FROM fontes").fetchall()),
    }
    return r


def _tem(con, tabela):
    return con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = ?", [tabela]).fetchone()[0] > 0


def _por_pasta(con, tabela, pastas, ordem):
    if not pastas or not _tem(con, tabela):
        return []
    return _dicts(con.execute(f"SELECT * FROM {tabela} WHERE list_contains(?, pasta) ORDER BY {ordem}", [pastas]))


def _por_id(con, tabela, ids, ordem):
    if not ids or not _tem(con, tabela):
        return []
    return _dicts(con.execute(f"SELECT * FROM {tabela} WHERE list_contains(?, idprocesso) ORDER BY idprocesso, {ordem}", [ids]))

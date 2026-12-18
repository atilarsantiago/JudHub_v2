"""Banco do dinheiro (bloqueios, DJO, desbloqueios, resgates, despesamento, garantias e liberações) e das liminares e
processos, no banco de dados do FarolJud (PostgreSQL), refeito a cada rodada do motor a partir do que a própria rodada
calculou. Nenhuma regra de valor nova: os tipos e valores são os do motor; a ligação a processo segue as camadas de
motor/banco_dinheiro_montar.py. Explicação para quem consulta: docs/DADOS.md.

Tabelas (trocadas de uma vez, numa transação, só quando a conferência com o painel da rodada passa):
  dados_dinheiro   um lançamento de dinheiro por linha
  dados_liminar    uma liminar por linha (a mesma tabela de casos do painel)
  dados_processo   um processo por linha (a mesma tabela por processo para IA do painel)
  dados_dinheiro_pasta  lançamento x pasta ligada (uma linha por pasta, quando o número tem mais de uma)
  dados_universo   um processo do universo (planilha, PBL, Pulso) por linha, com a pasta do ProJuris e como casou
                   (motor/universo.py; só quando a extração do universo existe)
  dados_rodada     de que rodada são os dados, bases usadas e a conferência
Visões: dinheiro_completo, dinheiro_ligado, dinheiro_por_mes, dinheiro_por_tipo, dinheiro_por_processo,
dinheiro_por_camada, dinheiro_ainda_preso, universo_nao_achados.
"""
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction

from . import execucao as ex
from . import ia_tabelas
from . import universo

MONTAR = Path(__file__).resolve().parent / "banco_dinheiro_montar.py"
TABELAS = {"dados_dinheiro": "lancamentos.parquet", "dados_liminar": "liminares.parquet", "dados_processo": "processos.parquet",
           "dados_dinheiro_pasta": "lancamentos_pasta.parquet"}
OPCIONAIS = {"dados_universo": "universo.parquet"}  # sem o arquivo na rodada, a tabela some (não fica a de antes)
INDICES = {
    "dados_dinheiro": [("id",), ("tipo", "ano", "natureza"), ("mes",), ("processo_ligado",), ("pasta_ligada",), ("camada",), ("numero_lido",)],
    "dados_liminar": [("numero_processo",), ("pasta",), ("mes_decisao",)],
    "dados_processo": [("digitos",), ("numero_processo",)],
    "dados_dinheiro_pasta": [("pasta",), ("id",)],
    "dados_universo": [("chave_processo",), ("como_casou",)],
}
# visões: SQL que roda igual no PostgreSQL e no SQLite (testes)
VISOES = {
    "dinheiro_completo": "SELECT * FROM dados_dinheiro WHERE soma",
    "dinheiro_ligado": "SELECT * FROM dados_dinheiro WHERE soma AND camada <= 1",
    "dinheiro_por_mes": """SELECT ano, mes, natureza, tipo, ligacao, count(*) AS quantidade, sum(valor) AS valor
        FROM dados_dinheiro WHERE soma GROUP BY ano, mes, natureza, tipo, ligacao""",
    "dinheiro_por_tipo": """SELECT ano, natureza, tipo, ligacao, count(*) AS quantidade, sum(valor) AS valor
        FROM dados_dinheiro WHERE soma GROUP BY ano, natureza, tipo, ligacao""",
    "dinheiro_por_processo": """SELECT processo_ligado, visao, tipo, ligacao, min(camada) AS melhor_camada, count(*) AS quantidade,
        sum(valor) AS valor, min(data) AS primeira_data, max(data) AS ultima_data, max(pasta_ligada) AS pasta_ligada
        FROM dados_dinheiro WHERE soma AND processo_ligado <> '' GROUP BY processo_ligado, visao, tipo, ligacao""",
    "dinheiro_por_camada": """SELECT ano, natureza, tipo, camada, descricao_camada, count(*) AS quantidade, sum(valor) AS valor
        FROM dados_dinheiro WHERE soma GROUP BY ano, natureza, tipo, camada, descricao_camada""",
    # "ainda fora da empresa" pela movimentação judicial, como no painel: bloqueado sem o excesso + DJO sem bloqueio antes
    # - desbloqueado - resgatado - despesamento (ligado a processo + baixa contábil a mais)
    "dinheiro_ainda_preso": """SELECT ano, natureza,
        sum(CASE WHEN tipo = 'bloqueio' THEN valor ELSE 0 END) AS bloqueado,
        sum(CASE WHEN tipo = 'excesso' THEN valor ELSE 0 END) AS excesso,
        sum(CASE WHEN tipo = 'DJO sem bloqueio antes' THEN valor ELSE 0 END) AS djo_sem_bloqueio_antes,
        sum(CASE WHEN tipo = 'desbloqueado' THEN valor ELSE 0 END) AS desbloqueado,
        sum(CASE WHEN tipo = 'resgatado' THEN valor ELSE 0 END) AS resgatado,
        sum(CASE WHEN tipo = 'despesamento' THEN valor ELSE 0 END) AS despesamento,
        sum(CASE WHEN tipo IN ('bloqueio', 'DJO sem bloqueio antes') THEN valor
                 WHEN tipo IN ('excesso', 'desbloqueado', 'resgatado', 'despesamento') THEN -valor ELSE 0 END) AS ainda_preso,
        -- como no painel: zero ou negativo = não calculável no período (saiu dinheiro bloqueado antes dele)
        sum(CASE WHEN tipo IN ('bloqueio', 'DJO sem bloqueio antes') THEN valor
                 WHEN tipo IN ('excesso', 'desbloqueado', 'resgatado', 'despesamento') THEN -valor ELSE 0 END) > 0 AS calculavel
        FROM dados_dinheiro WHERE soma AND tipo IN ('bloqueio', 'excesso', 'DJO sem bloqueio antes', 'desbloqueado', 'resgatado', 'despesamento')
        GROUP BY ano, natureza""",
}
VISOES_OPCIONAIS = {
    "universo_nao_achados": ("dados_universo", """SELECT chave_processo, origem, na_planilha, na_pbl, na_pulso, motivo
        FROM dados_universo WHERE NOT achado"""),
}


class SemBanco(Exception):
    pass


def montar(ia, dados_json, prontas, tmp):
    """Roda banco_dinheiro_montar.py (subprocesso, memória curta) e devolve (pasta com os .parquet, resumo)."""
    ia = Path(ia)
    for a in ("dinheiro.pkl", "h.pkl", "ia_proc_A.csv.gz"):
        if not (ia / a).is_file():
            raise SemBanco(f"a rodada não gravou {a}")
    saida = Path(tmp) / "banco_dinheiro"
    try:  # universo -> pastas (opcional: sem ele, o banco sai sem a ligação; o painel não muda de um jeito ou de outro)
        uni = universo.preparar(prontas, tmp)
        uni_erro = ""
    except Exception as e:  # noqa: BLE001
        uni, uni_erro = universo.ultimo(), ex.descrever_falha(e)  # fica a última ligação boa (se houver)
    amb = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("JUDHUB_", "DJANGO_", "DATABASE")) and k.upper() not in ex.VARIAVEIS_DO_MOTOR}
    amb.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONHASHSEED": "0",
                "JUDHUB_MOTOR_TMP": str(Path(tmp) / "duckdb_banco")})
    Path(amb["JUDHUB_MOTOR_TMP"]).mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run([sys.executable, "-B", str(MONTAR), str(ia / "dinheiro.pkl"), str(ia / "h.pkl"),
                            str(ia / "ia_proc_A.csv.gz"), str(dados_json), str(prontas), str(saida), str(uni or "")],
                           cwd=str(Path(tmp)), env=amb, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=ia_tabelas.LIMITE_SEGUNDOS)
    except subprocess.TimeoutExpired:
        raise SemBanco(f"banco_dinheiro_montar.py passou de {ia_tabelas.LIMITE_SEGUNDOS // 60} minutos e foi interrompido")
    if r.returncode != 0:
        # a saída pode trazer valores das bases: vai para um arquivo em C:\JudHub\dados, nunca para o registro
        pasta_err = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "motor" / "erros")
        pasta_err.mkdir(parents=True, exist_ok=True)
        arq = pasta_err / f"{ex.carimbo()}_{os.getpid()}_banco.txt"
        arq.write_text((r.stderr or "") + "\n--- saída ---\n" + (r.stdout or ""), encoding="utf-8")
        raise SemBanco(f"banco_dinheiro_montar.py falhou (código {r.returncode}); detalhes em {arq}")
    resumo = json.loads((saida / "resumo.json").read_text(encoding="utf-8"))
    if uni_erro:
        resumo["universo_erro"] = uni_erro
    return saida, resumo


def _tipo_sql(serie, pg):
    k = serie.dtype.kind
    if k == "b":
        return "BOOLEAN" if pg else "INTEGER"
    if k in "iu":
        return "BIGINT" if pg else "INTEGER"
    if k == "f":
        return "DOUBLE PRECISION" if pg else "REAL"
    if k == "M":
        return "TIMESTAMP" if pg else "TEXT"
    amostra = serie.dropna().head(50)
    if len(amostra) and all(isinstance(v, dt.date) and not isinstance(v, dt.datetime) for v in amostra):
        return "DATE" if pg else "TEXT"
    return "TEXT"


def _q(nome):
    return '"' + nome.replace('"', '""') + '"'


def _criar_e_encher(cur, nome, df, pg):
    import pandas as pd
    cols = list(df.columns)
    cur.execute(f"DROP TABLE IF EXISTS {_q(nome)}")
    cur.execute(f"CREATE TABLE {_q(nome)} (" + ", ".join(f"{_q(c)} {_tipo_sql(df[c], pg)}" for c in cols) + ")")
    df = df.astype(object).where(pd.notna(df), None)
    if pg:
        raw = cur.cursor  # cursor do psycopg 3 por baixo do Django: COPY, rápido para centenas de milhares de linhas
        with raw.copy(f"COPY {_q(nome)} (" + ", ".join(_q(c) for c in cols) + ") FROM STDIN") as cp:
            for linha in df.itertuples(index=False, name=None):
                cp.write_row(linha)
    else:
        marc = ", ".join("%s" for _ in cols)
        conv = lambda v: v.isoformat() if isinstance(v, (dt.date, dt.datetime)) else (int(v) if isinstance(v, bool) else v)
        cur.executemany(f"INSERT INTO {_q(nome)} VALUES ({marc})", [tuple(conv(v) for v in l) for l in df.itertuples(index=False, name=None)])


def carregar(pasta, resumo, rodada):
    """Troca as tabelas e visões pelas desta rodada, numa transação só: nunca fica meia troca. Durante a troca (segundos),
    quem consulta espera; se alguém segurar as tabelas por mais de 30 s, a carga desiste e o banco fica com a anterior."""
    import pandas as pd
    if not resumo.get("conferencia_ok"):
        raise SemBanco(f"a conferência com o painel da rodada não passou: {resumo.get('conferencia')}; o banco segue com a rodada anterior")
    pg = connection.vendor == "postgresql"
    dfs = {t: pd.read_parquet(Path(pasta) / a) for t, a in TABELAS.items()}
    dfs.update({t: pd.read_parquet(Path(pasta) / a) for t, a in OPCIONAIS.items() if (Path(pasta) / a).is_file()})
    with transaction.atomic():
        with connection.cursor() as cur:
            if pg:  # nunca prende a rodada: consulta aberta segurando as tabelas faz a carga desistir, não esperar
                cur.execute("SET LOCAL lock_timeout = '30s'")
                cur.execute("SET LOCAL statement_timeout = '600s'")
            for v in list(VISOES) + list(VISOES_OPCIONAIS):
                cur.execute(f"DROP VIEW IF EXISTS {_q(v)}")
            for t in list(TABELAS) + list(OPCIONAIS) + ["dados_rodada"]:  # visão criada por fora sobre as tabelas: a carga avisa, não apaga
                cur.execute(f"DROP TABLE IF EXISTS {_q(t)}")
            for t, df in dfs.items():
                _criar_e_encher(cur, t, df, pg)
                for i, cols in enumerate(INDICES.get(t, [])):
                    if not set(cols) <= set(df.columns):
                        continue
                    cur.execute(f"CREATE INDEX {_q(f'{t}_i{i}')} ON {_q(t)} (" + ", ".join(_q(c) for c in cols) + ")")
            ro = pd.DataFrame([{"rodada": rodada, "carregado_em": dt.datetime.now().isoformat(timespec="seconds"),
                                "bases": json.dumps(resumo.get("bases", {}), ensure_ascii=False),
                                "conferencia": json.dumps(resumo.get("conferencia", {}), ensure_ascii=False),
                                "linhas": json.dumps(resumo.get("linhas", {}), ensure_ascii=False)}])
            _criar_e_encher(cur, "dados_rodada", ro, pg)
            for v, sql in VISOES.items():
                cur.execute(f"CREATE VIEW {_q(v)} AS {sql}")
            for v, (t, sql) in VISOES_OPCIONAIS.items():
                if t in dfs:
                    cur.execute(f"CREATE VIEW {_q(v)} AS {sql}")
            if pg:
                for t in dfs:
                    cur.execute(f"ANALYZE {_q(t)}")
    return {"rodada": rodada, **resumo.get("linhas", {})}


def atualizar(ia, dados_json, prontas, tmp, rodada):
    pasta, resumo = montar(ia, dados_json, prontas, tmp)
    carregar(pasta, resumo, rodada)
    return resumo

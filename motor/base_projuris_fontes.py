"""Requisições, pagamentos e andamentos para a base relacional (base_projuris): cópia enxuta das bases que a rodada do motor leu.

As bases da rodada (relatório do ProJuris completado com a API) somem quando ela termina; a carga das tabelas pj_* vem depois, em
outro processo. Por isso a rodada guarda aqui, em JUDHUB_PASTA_DADOS/base_projuris, só as colunas usadas. Ficam de fora os campos
de nome de pessoa e de texto livre (título, detalhes, fase, responsável...)."""
import json
import os
from pathlib import Path

from django.conf import settings

TABELAS = ("requisicoes", "requisicoes_financeiras", "andamentos")


def pasta():
    return Path(settings.PASTA_DADOS) / "base_projuris"


def _ultimo(prontas, tabela):
    arqs = sorted((Path(prontas) / "projuris" / tabela).glob("????-??-??.parquet"))
    if not arqs:
        raise FileNotFoundError(f"base {tabela} não encontrada")
    return arqs[-1]


def guardar(prontas, rodada, tmp):
    """Grava requisicao.parquet, andamento.parquet e fontes.json {rodada, datas, linhas}. fontes.json sai primeiro e volta por
    último: sem ele, quem lê sabe que a troca não terminou."""
    import duckdb
    a = {t: _ultimo(prontas, t) for t in TABELAS}
    destino = pasta()
    destino.mkdir(parents=True, exist_ok=True)
    c = duckdb.connect()
    try:
        c.execute(f"SET memory_limit='900MB'; SET threads=2; SET temp_directory='{(Path(tmp) / 'duckdb_base_projuris').as_posix()}'")
        sql = {
            "requisicao": f"""
                SELECT numero_requisicao, trim(CAST(r.pasta AS VARCHAR)) pasta, coalesce(f.tipo_requisicao, r.tipo_requisicao) tipo,
                    coalesce(f.status, r.status_2) status, CAST(coalesce(f.data_de_cadastro, r.data_de_cadastro) AS DATE) cadastrada_em,
                    CAST(r.ultima_modificacao AS TIMESTAMP) alterada_em, f.numero_requisicao IS NOT NULL financeira,
                    f.tipo_de_pagamento, f.valor, CAST(f.data_de_lancamento_sap AS DATE) lancada_sap_em,
                    CAST(f.data_efetiva AS DATE) efetiva_em, CAST(f.numero_do_documento AS VARCHAR) documento, CAST(f.registro_sap AS VARCHAR) registro_sap
                FROM (SELECT * FROM '{a['requisicoes'].as_posix()}'
                      QUALIFY row_number() OVER (PARTITION BY numero_requisicao ORDER BY ultima_modificacao DESC NULLS LAST) = 1) r
                FULL JOIN '{a['requisicoes_financeiras'].as_posix()}' f USING (numero_requisicao)""",
            "andamento": f"""
                SELECT trim(CAST(pasta AS VARCHAR)) pasta, trim(evento) evento, CAST("data" AS DATE) "data", CAST(data_da_realizacao AS DATE) realizado_em,
                    CAST(data_de_cadastro AS DATE) cadastrado_em, realizado = 'Sim' realizado, atual = 'Sim' atual, proximo = 'Sim' proximo,
                    situacao, resultado FROM '{a['andamentos'].as_posix()}'"""}
        linhas = {}
        for nome, q in sql.items():
            novo = destino / f"{nome}.parquet.novo"
            c.execute(f"COPY ({q}) TO '{novo.as_posix()}' (FORMAT parquet, COMPRESSION zstd)")
            linhas[nome] = c.execute(f"SELECT count(*) FROM read_parquet('{novo.as_posix()}')").fetchone()[0]
    finally:
        c.close()
    (destino / "fontes.json").unlink(missing_ok=True)
    for nome in sql:
        os.replace(destino / f"{nome}.parquet.novo", destino / f"{nome}.parquet")
    tmp_json = destino / "fontes.json.novo"
    tmp_json.write_text(json.dumps({"rodada": rodada, "linhas": linhas, "datas": {t: p.stem for t, p in a.items()}}), encoding="utf-8")
    os.replace(tmp_json, destino / "fontes.json")
    return linhas


def ler():
    """{rodada, linhas, datas} do que está guardado, ou None."""
    try:
        d = json.loads((pasta() / "fontes.json").read_text(encoding="utf-8"))
        return d if all((pasta() / f"{n}.parquet").is_file() for n in ("requisicao", "andamento")) else None
    except (OSError, ValueError):
        return None


def pagamentos_do_painel(rodada):
    """{grupo: (quantidade, valor)} dos pagamentos que o painel desta rodada mostra, com o início e o fim do período; None sem eles."""
    try:
        d = json.loads((Path(settings.PASTA_DADOS) / "motor" / rodada / "dados.json").read_text(encoding="utf-8"))["TOT"]["fin"]
        r = {}
        for _m, _nat, grupo, _lim, n, v in d["r"]:
            q, t = r.get(grupo, (0, 0.0))
            r[grupo] = (q + int(n), t + float(v))
        return {"data": d["data"], "grupos": r}
    except (OSError, ValueError, KeyError, TypeError):
        return None

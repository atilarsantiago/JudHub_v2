"""Requisições, pagamentos e andamentos para a base relacional (base_projuris): cópia enxuta das bases que a rodada do motor leu.

As bases da rodada (relatório do ProJuris completado com a API) somem quando ela termina; a carga das tabelas pj_* vem depois, em
outro processo. Por isso a rodada guarda aqui, em JUDHUB_PASTA_DADOS/base_projuris, só as colunas usadas. Ficam de fora os campos
de nome de pessoa e de texto livre (título, detalhes, fase, responsável...)."""
import json
import os
import shutil
import time
from pathlib import Path

from django.conf import settings

TABELAS = ("requisicoes", "requisicoes_financeiras", "andamentos")
MIN_EVENTO = 5
EVENTO_RARO = "outro evento (raro)"


def pasta():
    return Path(settings.PASTA_DADOS) / "base_projuris"


def _ultimo(prontas, tabela):
    arqs = sorted((Path(prontas) / "projuris" / tabela).glob("????-??-??.parquet"))
    if not arqs:
        raise FileNotFoundError(f"base {tabela} não encontrada")
    return arqs[-1]


def guardar(prontas, rodada, tmp):
    """Grava requisicao.parquet e andamento.parquet na pasta da rodada e só então aponta fontes.json para ela. Quem lê usa sempre
    os dois arquivos da mesma rodada; se algo falhar aqui, continua valendo a rodada anterior."""
    import duckdb
    a = {t: _ultimo(prontas, t) for t in TABELAS}
    destino = pasta() / rodada
    destino.mkdir(parents=True, exist_ok=True)
    c = duckdb.connect()
    try:
        c.execute(f"SET memory_limit='900MB'; SET threads=2; SET temp_directory='{(Path(tmp) / 'duckdb_base_projuris').as_posix()}'")
        and_ = a["andamentos"].as_posix()
        sql = {
            # o registro do SAP é digitado: só vale se for um número (o resto são anotações)
            "requisicao": f"""
                SELECT numero_requisicao, trim(CAST(r.pasta AS VARCHAR)) pasta, coalesce(f.tipo_requisicao, r.tipo_requisicao) tipo,
                    coalesce(f.status, r.status_2) status, CAST(coalesce(f.data_de_cadastro, r.data_de_cadastro) AS DATE) cadastrada_em,
                    CAST(r.ultima_modificacao AS TIMESTAMP) alterada_em, f.tipo_de_pagamento, f.valor,
                    CAST(f.data_de_lancamento_sap AS DATE) lancada_sap_em,
                    CASE WHEN regexp_full_match(trim(CAST(f.registro_sap AS VARCHAR)), '[0-9]{{1,12}}') THEN trim(CAST(f.registro_sap AS VARCHAR)) END registro_sap
                FROM (SELECT * FROM '{a['requisicoes'].as_posix()}'
                      QUALIFY row_number() OVER (PARTITION BY numero_requisicao ORDER BY ultima_modificacao DESC NULLS LAST) = 1) r
                FULL JOIN '{a['requisicoes_financeiras'].as_posix()}' f USING (numero_requisicao)""",
            # nome de evento usado poucas vezes pode ter sido digitado: fica sem o nome já aqui
            "andamento": f"""
                WITH comuns AS (SELECT trim(evento) nome FROM '{and_}' GROUP BY 1 HAVING count(*) >= {MIN_EVENTO})
                SELECT trim(CAST(x.pasta AS VARCHAR)) pasta,
                    CASE WHEN trim(x.evento) IS NULL THEN 'sem nome' ELSE coalesce(k.nome, '{EVENTO_RARO}') END evento,
                    CAST(x."data" AS DATE) "data", CAST(x.data_da_realizacao AS DATE) realizado_em, CAST(x.data_de_cadastro AS DATE) cadastrado_em,
                    coalesce(x.realizado = 'Sim', false) realizado, coalesce(x.atual = 'Sim', false) atual, coalesce(x.proximo = 'Sim', false) proximo,
                    x.situacao, x.resultado FROM '{and_}' x LEFT JOIN comuns k ON k.nome = trim(x.evento)"""}
        linhas = {}
        for nome, q in sql.items():
            c.execute(f"COPY ({q}) TO '{(destino / nome).as_posix()}.parquet' (FORMAT parquet, COMPRESSION zstd)")
            linhas[nome] = c.execute(f"SELECT count(*) FROM '{(destino / nome).as_posix()}.parquet'").fetchone()[0]
    finally:
        c.close()
    novo = pasta() / "fontes.json.novo"
    novo.write_text(json.dumps({"rodada": rodada, "linhas": linhas, "datas": {t: p.stem for t, p in a.items()}}), encoding="utf-8")
    for tentativa in range(20):  # no Windows, trocar o arquivo falha enquanto outro processo o lê
        try:
            os.replace(novo, pasta() / "fontes.json")
            break
        except PermissionError:
            if tentativa == 19:
                raise
            time.sleep(0.2)
    for velha in sorted((p for p in pasta().iterdir() if p.is_dir() and p.name != rodada), key=lambda p: p.stat().st_mtime)[:-1]:
        shutil.rmtree(velha, ignore_errors=True)  # fica a anterior: uma carga pode estar copiando dela
    return linhas


def ler():
    """{rodada, linhas, datas, arquivos} do que está guardado; None se nenhuma rodada guardou ainda. Estragado: erro, e não vazio."""
    try:
        d = json.loads((pasta() / "fontes.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    d["arquivos"] = {n: pasta() / d["rodada"] / f"{n}.parquet" for n in ("requisicao", "andamento")}
    return d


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

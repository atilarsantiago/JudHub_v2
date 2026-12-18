"""Universo da judicialização -> pastas do ProJuris: de que pasta é cada processo da planilha, da PBL e do Pulso.

Uso: python -B universo_montar.py UNIVERSO.csv PROCESSO.csv EXTRACAO/ PBL_PROCESSOS.parquet SAIDA.parquet

Entrada (só leitura):
- UNIVERSO.csv: um processo por linha (chave_processo, na_planilha, na_pbl, na_pulso, origem), da pasta liminares/ da
  extração completa do ProJuris;
- PROCESSO.csv: os processos do ProJuris que casaram com o universo (id-processo, pasta, numero-sem-mascara, recorte_2022);
- EXTRACAO/: desdobramento.parcial.jsonl.gz e desdobramento-busca.parcial.jsonl.gz (números dos desdobramentos:
  recurso, cumprimento...); sem eles, desdobramento.csv ao lado de PROCESSO.csv;
- PBL_PROCESSOS.parquet: processos da PBL (pastaprojuris), a base pronta da rodada.

Como casa (cada processo do universo na 1ª que servir; a mesma ordem da extração):
 1 número atual: o número do processo no ProJuris (numero-sem-mascara) é o do universo;
 2 número de um desdobramento: o número de um desdobramento do processo no ProJuris é o do universo;
 3 pasta da PBL: a pasta do ProJuris anotada na PBL (pastaprojuris, 5+ caracteres) é a pasta de um processo do ProJuris.
Números com menos de 8 dígitos não casam (casariam por acaso): ficam na lista dos não achados, com o motivo.

Saída: um processo do universo por linha (chave_processo, origem, na_planilha, na_pbl, na_pulso, achado, como_casou,
pastas separadas por ';', qtd_pastas, processos (número atual no ProJuris dos processos dessas pastas, por ';'),
recorte_2022, motivo). Só números, pastas e de onde veio: nada de nome ou CPF.
"""
import json
import os
import sys
from pathlib import Path

import duckdb

MIN_DIGITOS = 8
MIN_PASTA = 5
COMO = {1: "número atual", 2: "número de um desdobramento", 3: "pasta da PBL"}


def _csv(f):
    return f"read_csv('{Path(f).as_posix()}', delim=';', header=true, all_varchar=true, quote='\"')"


def _dig(expr):
    return f"regexp_replace(coalesce(CAST({expr} AS VARCHAR), ''), '[^0-9]', '', 'g')"


def montar(universo, processo, extracao, pbl, saida):
    c = duckdb.connect()
    tmpdir = os.environ.get("JUDHUB_MOTOR_TMP")
    c.execute("SET threads=2; SET memory_limit='1200MB'" + (f"; SET temp_directory='{Path(tmpdir).as_posix()}'" if tmpdir else ""))
    c.execute(f"""CREATE TABLE u AS SELECT {_dig('chave_processo')} k, any_value(origem) origem,
        bool_or(lower(coalesce(na_planilha, '')) IN ('true', 'sim', '1')) na_planilha,
        bool_or(lower(coalesce(na_pbl, '')) IN ('true', 'sim', '1')) na_pbl,
        bool_or(lower(coalesce(na_pulso, '')) IN ('true', 'sim', '1')) na_pulso
        FROM {_csv(universo)} WHERE {_dig('chave_processo')} <> '' GROUP BY 1""")
    c.execute(f"""CREATE TABLE p AS SELECT DISTINCT CAST("id-processo" AS VARCHAR) idp, trim(CAST(pasta AS VARCHAR)) pasta,
        {_dig('"numero-sem-mascara"')} n, coalesce(recorte_2022, '') recorte FROM {_csv(processo)}
        WHERE trim(coalesce(CAST(pasta AS VARCHAR), '')) <> ''""")  # processo sem pasta não liga ninguém
    # 1 número atual
    c.execute(f"CREATE TABLE m AS SELECT u.k, p.pasta, 1 como FROM u JOIN p ON p.n = u.k WHERE length(u.k) >= {MIN_DIGITOS}")
    # 2 desdobramentos (todas as colunas de número que houver)
    ex = Path(extracao)
    js = [f for f in (ex / "desdobramento.parcial.jsonl.gz", ex / "desdobramento-busca.parcial.jsonl.gz") if f.is_file()]
    if js:
        lista = ", ".join(f"'{f.as_posix()}'" for f in js)
        cols = {"id-processo": "VARCHAR", "numero": "VARCHAR", "numero-original": "VARCHAR", "numeracao-cnj": "VARCHAR"}
        fonte_d = f"read_json([{lista}], format='newline_delimited', columns={json.dumps(cols)}, ignore_errors=true)"
    else:
        alt = Path(processo).with_name("desdobramento.csv")
        fonte_d = _csv(alt) if alt.is_file() else None
    origem_d = "jsonl da extração" if js else ("desdobramento.csv" if fonte_d else "nenhum")
    if fonte_d:
        tem = set(c.execute(f"SELECT * FROM {fonte_d} LIMIT 0").df().columns)
        c.execute(f"""CREATE TABLE d AS SELECT CAST("id-processo" AS VARCHAR) idp, * EXCLUDE ("id-processo") FROM {fonte_d}""")
        uniao = " UNION ".join(f"""SELECT idp, {_dig(f'"{x}"')} n FROM d""" for x in ("numero", "numero-original", "numeracao-cnj") if x in tem)
        if uniao:  # sem nenhuma coluna de número, a regra 2 fica de fora (as outras seguem)
            c.execute(f"""INSERT INTO m SELECT DISTINCT u.k, p.pasta, 2 FROM ({uniao}) d JOIN p USING (idp)
                JOIN u ON u.k = d.n WHERE length(u.k) >= {MIN_DIGITOS} AND u.k NOT IN (SELECT k FROM m)""")
    # 3 pasta da PBL
    if pbl and Path(pbl).is_file():
        c.execute(f"""INSERT INTO m SELECT DISTINCT b.k, p.pasta, 3 FROM (
                SELECT DISTINCT {_dig('chave_processo')} k, regexp_replace(trim(CAST(pastaprojuris AS VARCHAR)), '\\.0$', '') pasta
                FROM '{Path(pbl).as_posix()}' WHERE pastaprojuris IS NOT NULL) b
            JOIN p ON p.pasta = b.pasta JOIN u ON u.k = b.k
            WHERE length(b.pasta) >= {MIN_PASTA} AND length(b.k) >= {MIN_DIGITOS} AND b.k NOT IN (SELECT k FROM m)""")
    como_sql = " ".join(f"WHEN {i} THEN '{t}'" for i, t in COMO.items())
    r = c.execute(f"""WITH g AS (SELECT m.k, min(como) como, string_agg(DISTINCT m.pasta, ';' ORDER BY m.pasta) pastas,
                count(DISTINCT m.pasta) qtd, bool_or(p.recorte = 'sim') r22,
                string_agg(DISTINCT nullif(p.n, ''), ';' ORDER BY nullif(p.n, '')) procs
            FROM m LEFT JOIN (SELECT DISTINCT pasta, recorte, n FROM p) p USING (pasta) GROUP BY m.k)
        SELECT u.k chave_processo, u.origem, u.na_planilha, u.na_pbl, u.na_pulso, g.k IS NOT NULL achado,
            CASE g.como {como_sql} ELSE '' END como_casou, coalesce(g.pastas, '') pastas, coalesce(g.qtd, 0) qtd_pastas, coalesce(g.procs, '') processos,
            CASE WHEN g.k IS NULL THEN '' WHEN g.r22 THEN 'sim' ELSE 'nao' END recorte_2022,
            CASE WHEN g.k IS NOT NULL THEN '' WHEN length(u.k) < {MIN_DIGITOS}
                 THEN 'número com menos de {MIN_DIGITOS} dígitos: não casa (casaria por acaso)'
                 ELSE 'não achado no ProJuris (nem pelo número atual, nem por desdobramento, nem pela pasta da PBL)' END motivo
        FROM u LEFT JOIN g ON g.k = u.k ORDER BY u.k""").df()
    Path(saida).parent.mkdir(parents=True, exist_ok=True)
    r.to_parquet(saida, index=False)
    resumo = {"universo": int(len(r)), "achados": int(r.achado.sum()), "nao_achados": int((~r.achado).sum()),
              "como_casou": {t: int((r.como_casou == t).sum()) for t in COMO.values()},
              "numeros_curtos": int(r.motivo.str.startswith("número com menos").sum()),
              "pastas": int(len(set(";".join(r.pastas[r.achado]).split(";")) - {""})),
              "mais_de_uma_pasta": int((r.qtd_pastas > 1).sum()), "desdobramentos": origem_d}
    Path(str(saida) + ".json").write_text(json.dumps(resumo, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(resumo, ensure_ascii=False))
    return resumo


if __name__ == "__main__":
    montar(*sys.argv[1:6])

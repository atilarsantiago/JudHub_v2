"""Base relacional do ProJuris no banco do FarolJud: a pasta no centro, todos os números ligados a ela e o dinheiro com a
explicação de como cada valor foi ligado. Tabelas próprias (pj_*), AO LADO das do banco do dinheiro (dados_*): não mexe
nelas, não cria visão sobre elas (travaria a troca de cada rodada) e não faz parte da rodada do motor. Explicação para quem
consulta: docs/BASE_PROJURIS.md.

Lê (cópias temporárias, para não prender os arquivos que a busca da API troca): bases da API, desdobramentos da extração
completa, universo e a última rodada (PBL, planilha). Grava tudo numa transação; se a conferência não passar, nada muda.
Não guarda nome de pessoa, documento de pessoa nem texto livre."""
import datetime as dt
import functools
import json
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction

from . import painel, universo
from . import projuris_api as api
from .projuris_api_motor import _conserta

LIMITE = 50_000_000  # R$ 50 milhões: o mesmo limite do motor (valor assim costuma ser erro de digitação e não entra em soma)
MIN_DIGITOS = 8  # como no universo: número menor casaria por acaso
MIN_ACHADOS = 0.995  # parte do dinheiro do ProJuris do banco atual que precisa existir aqui (a base muda de hora em hora)
MOTIVO_LIMITE = "valor de R$ 50 milhões ou mais (a conferir)"
DIRETO = "id do processo no ProJuris"

T, I, D, N, B, H = "TEXT", "BIGINT", "DATE", "NUMERIC(18,2)", "BOOLEAN", "TIMESTAMP"
# tabela -> [(coluna, tipo)]; a primeira coluna é a chave, salvo em CHAVES
TABELAS = {
    "pj_pasta": [("id_processo", I), ("pasta", T), ("numero_atual", T), ("situacao", T), ("natureza", T), ("tipo_acao", T),
                 ("escritorio", T), ("unidade", T), ("assunto", T), ("causa_raiz", T), ("cadastrada_em", D), ("encerrada_em", D),
                 ("liminar_recebida_em", D), ("multa_valor", N), ("multa_periodicidade", T), ("alterada_em", H)],
    "pj_numero": [("numero", T), ("digitos", I), ("qtd_pastas", I), ("na_pbl", B), ("na_planilha", B)],
    "pj_pasta_numero": [("id_processo", I), ("numero", T), ("papel", T), ("como_ligou", T)],
    "pj_desdobramento": [("id_desdobramento", I), ("id_processo", I), ("numero", T), ("fase", T), ("atual", B), ("uf", T),
                         ("data", D), ("alterado_em", H)],
    "pj_garantia": [("id_garantia", I), ("id_processo", I), ("tipo", T), ("classificacao", T), ("tipo_bloqueio", T), ("data", D),
                    ("cadastrada_em", D), ("valor", N), ("valor_liberado", N), ("liberada", B), ("documento", T), ("soma", B),
                    ("motivo_fora", T), ("como_ligou", T)],
    "pj_liberacao": [("id_liberacao", I), ("id_garantia", I), ("id_processo", I), ("motivo", T), ("data", D), ("cadastrada_em", D),
                     ("valor_lancado", N), ("valor", N), ("liberada", B), ("soma", B), ("motivo_fora", T), ("como_ligou", T)],
    "pj_quitacao": [("id_quitacao", I), ("id_processo", I), ("tipo", T), ("forma", T), ("data_pagamento", D), ("vencimento", D),
                    ("cadastrada_em", D), ("valor_devido", N), ("valor", N), ("paga", B), ("estornada", B), ("documento", T),
                    ("soma", B), ("motivo_fora", T), ("como_ligou", T)],
    "pj_custa": [("id_custa", I), ("id_processo", I), ("tipo", T), ("data", D), ("data_pagamento", D), ("cadastrada_em", D),
                 ("valor_devido", N), ("valor", N), ("paga", B), ("soma", B), ("motivo_fora", T), ("como_ligou", T)],
    "pj_banco": [("id_lancamento", I), ("tipo", T), ("data", D), ("valor", N), ("natureza", T), ("documento", T), ("numero_lido", T),
                 ("camada", I), ("ligacao", T), ("como_ligou", T), ("soma", B)],
    "pj_banco_pasta": [("id_lancamento", I), ("pasta", T), ("id_processo", I), ("fracao", "DOUBLE PRECISION")],
    "pj_carga": [("base", T), ("data_da_base", T), ("linhas", I), ("carregada_em", H), ("observacao", T)],
}
CHAVES = {"pj_pasta_numero": ("id_processo", "numero", "papel"), "pj_banco_pasta": ("id_lancamento", "pasta")}
LIGACOES = [("pj_pasta_numero", "id_processo", "pj_pasta"), ("pj_pasta_numero", "numero", "pj_numero"),
            ("pj_desdobramento", "id_processo", "pj_pasta"), ("pj_garantia", "id_processo", "pj_pasta"),
            ("pj_liberacao", "id_garantia", "pj_garantia"), ("pj_liberacao", "id_processo", "pj_pasta"),
            ("pj_quitacao", "id_processo", "pj_pasta"), ("pj_custa", "id_processo", "pj_pasta"),
            ("pj_banco_pasta", "id_lancamento", "pj_banco"), ("pj_banco_pasta", "id_processo", "pj_pasta")]
INDICES = [("pj_pasta", "pasta"), ("pj_pasta", "numero_atual"), ("pj_pasta_numero", "numero"), ("pj_desdobramento", "id_processo"),
           ("pj_desdobramento", "numero"), ("pj_garantia", "id_processo, data"), ("pj_garantia", "documento"),
           ("pj_liberacao", "id_processo, data"), ("pj_liberacao", "id_garantia"), ("pj_quitacao", "id_processo, data_pagamento"),
           ("pj_custa", "id_processo, data"), ("pj_banco", "tipo, data"), ("pj_banco", "documento"), ("pj_banco", "numero_lido"),
           ("pj_banco_pasta", "id_processo")]
VISOES = {
    # uma linha por valor e pasta. Some sempre dentro de uma origem e de um tipo: banco e ProJuris são duas visões do mesmo dinheiro
    "pj_dinheiro": """
        SELECT 'garantia' AS origem, g.id_garantia AS id_origem, g.id_processo, g.tipo, g.data, g.valor, g.soma, g.motivo_fora, g.como_ligou
          FROM pj_garantia g
        UNION ALL SELECT 'liberação', l.id_liberacao, l.id_processo, l.motivo, l.data, l.valor, l.soma, l.motivo_fora, l.como_ligou
          FROM pj_liberacao l
        UNION ALL SELECT 'quitação', q.id_quitacao, q.id_processo, q.tipo, q.data_pagamento, q.valor, q.soma, q.motivo_fora, q.como_ligou
          FROM pj_quitacao q
        UNION ALL SELECT 'custa', c.id_custa, c.id_processo, c.tipo, coalesce(c.data_pagamento, c.data), c.valor, c.soma, c.motivo_fora,
            c.como_ligou FROM pj_custa c
        UNION ALL SELECT 'banco', b.id_lancamento, p.id_processo, b.tipo, b.data, b.valor * coalesce(p.fracao, 1), b.soma,
            CASE WHEN b.soma THEN '' ELSE 'repete um desbloqueio' END, b.como_ligou
          FROM pj_banco b LEFT JOIN pj_banco_pasta p ON p.id_lancamento = b.id_lancamento""",
    "pj_dinheiro_por_pasta": """
        SELECT p.pasta, p.numero_atual, p.natureza, d.origem, d.tipo, count(*) AS quantidade, sum(d.valor) AS valor,
               min(d.data) AS primeira_data, max(d.data) AS ultima_data
          FROM pj_dinheiro d JOIN pj_pasta p ON p.id_processo = d.id_processo WHERE d.soma
         GROUP BY p.pasta, p.numero_atual, p.natureza, d.origem, d.tipo""",
    "pj_numeros_em_varias_pastas": """
        SELECT n.numero, n.qtd_pastas, p.pasta, x.papel, x.como_ligou FROM pj_numero n
          JOIN pj_pasta_numero x ON x.numero = n.numero JOIN pj_pasta p ON p.id_processo = x.id_processo WHERE n.qtd_pastas > 1""",
}


class ConferenciaFalhou(Exception):
    pass


# ---- trechos de SQL (DuckDB) ---------------------------------------------------------------------------------------------
def _dig(c):
    return f"regexp_replace(coalesce(CAST({c} AS VARCHAR), ''), '[^0-9]', '', 'g')"


def _hora(c):
    return f"try_cast(nullif(CAST(\"{c}\" AS VARCHAR), '') AS TIMESTAMP)"


def _data(c):
    return f"CAST({_hora(c)} AS DATE)"


def _num(c):
    return f"try_cast(\"{c}\" AS DOUBLE)"


def _reais(c):
    return f"CAST({_num(c)} AS DECIMAL(38,2))"


def _id(c):
    return f"try_cast(\"{c}\" AS BIGINT)"


def _texto(c):
    return f"nullif(nullif(trim(CAST(\"{c}\" AS VARCHAR)), ''), '-')"


def _fora(valor, *regras):
    """Por que o valor não entra em soma ('' = entra). As regras próprias vêm antes; depois, sem valor e acima do limite."""
    casos = " ".join(f"WHEN {quando} THEN '{motivo}'" for quando, motivo in regras)
    return (f"CASE {casos} WHEN coalesce({_num(valor)}, 0) <= 0 THEN 'sem valor' "
            f"WHEN {_num(valor)} >= {LIMITE} THEN '{MOTIVO_LIMITE}' ELSE '' END")


def _ler(arquivo):
    return f"read_parquet('{Path(arquivo).as_posix()}')"


# ---- montagem ------------------------------------------------------------------------------------------------------------
COLS_DESD = ("id-processo-desdobramento", "id-processo", "numero", "id-fase-fase", "atual", "id-uf-uf", "data", "ultima-modificacao")


def _pastas_e_desdobramentos(c, arq):
    c.execute(f"""CREATE TABLE pj_pasta AS SELECT {_id('id-processo')} id_processo, trim(CAST(pasta AS VARCHAR)) pasta,
        nullif({_dig('"numero-sem-mascara"')}, '') numero_atual,
        CASE status WHEN 'A' THEN 'Em Andamento' WHEN 'B' THEN 'Baixa Provisória' WHEN 'E' THEN 'Encerrado' WHEN 'P' THEN 'Pré-Cadastrado' END situacao,
        {_texto('id-natureza-natureza')} natureza, {_texto('id-tipo-acao-tipo-acao')} tipo_acao, {_texto('id-gestao-escritorio-nome')} escritorio,
        {_texto('id-unidade-organizacional-cent')} unidade, {_texto('id-assunto-custom-nome')} assunto, {_texto('id-causa-raiz-nome')} causa_raiz,
        {_data('data-cadastro')} cadastrada_em, {_data('data-encerramento')} encerrada_em, {_data('data-receb-liminar-custom')} liminar_recebida_em,
        CASE WHEN {_num('valor-multa-custom')} < {LIMITE} THEN {_reais('valor-multa-custom')} END multa_valor,
        {_texto('id-periodicidade-custom-nome')} multa_periodicidade, {_hora('ultima-modificacao')} alterada_em
        FROM {_ler(arq['processo'])}""")
    # a extração traz o número de cada desdobramento; a API só diz o que mudou depois (pasta, atual, UF), sem o número
    c.execute("CREATE TABLE d0 (" + ", ".join(f'"{x}" VARCHAR' for x in COLS_DESD) + ")")
    if arq.get("desdobramentos"):
        lista = ", ".join(f"'{Path(a).as_posix()}'" for a in arq["desdobramentos"])
        c.execute(f"""INSERT INTO d0 SELECT * FROM read_json([{lista}], format='newline_delimited',
            columns={json.dumps({x: 'VARCHAR' for x in COLS_DESD})}, ignore_errors=true)""")
    c.execute(f"""CREATE TABLE d1 AS SELECT {_id('id-processo-desdobramento')} id_desdobramento, {_id('id-processo')} id_processo,
        nullif({_dig('numero')}, '') numero, {_texto('id-fase-fase')} fase, atual = 'T' atual, {_texto('id-uf-uf')} uf, {_data('data')} "data",
        {_hora('ultima-modificacao')} alterado_em FROM d0
        QUALIFY row_number() OVER (PARTITION BY "id-processo-desdobramento" ORDER BY "ultima-modificacao" DESC NULLS LAST) = 1""")
    c.execute("CREATE TABLE d2 (id_desdobramento BIGINT, id_processo BIGINT, atual BOOLEAN, uf VARCHAR, alterado_em TIMESTAMP)")
    if arq.get("desdobramento"):
        c.execute(f"""INSERT INTO d2 SELECT {_id('id-processo-desdobramento')}, p.id_processo, x.atual = 'T', {_texto('id-uf-uf')},
            {_hora('ultima-modificacao')} FROM {_ler(arq['desdobramento'])} x LEFT JOIN pj_pasta p ON p.pasta = trim(CAST(x.pasta AS VARCHAR))""")
    c.execute("""CREATE TABLE pj_desdobramento AS SELECT * FROM (
        SELECT id_desdobramento, coalesce(d2.id_processo, d1.id_processo) id_processo, d1.numero, d1.fase, coalesce(d2.atual, d1.atual) atual,
               coalesce(d2.uf, d1.uf) uf, d1."data", coalesce(d2.alterado_em, d1.alterado_em) alterado_em
        FROM d1 FULL JOIN d2 USING (id_desdobramento)) WHERE id_processo IN (SELECT id_processo FROM pj_pasta)""")


def _numeros(c, arq):
    """Todos os números de cada pasta, com o papel de cada um e como foi ligado."""
    c.execute("""CREATE TABLE ponte AS
        SELECT id_processo, numero_atual numero, 'atual' papel, 'número atual do processo no ProJuris' como_ligou
          FROM pj_pasta WHERE numero_atual IS NOT NULL
        UNION SELECT d.id_processo, d.numero,
            CASE WHEN regexp_matches(coalesce(d.fase, ''), '^(Inicial|Conhecimento)$', 'i') THEN 'origem' ELSE 'desdobramento' END,
            'desdobramento da pasta no ProJuris'
          FROM pj_desdobramento d JOIN pj_pasta p USING (id_processo)
          WHERE d.numero IS NOT NULL AND d.numero IS DISTINCT FROM p.numero_atual""")
    c.execute("CREATE TABLE conhecidos AS SELECT numero, id_processo, min(papel) papel FROM ponte GROUP BY 1, 2")
    c.execute("CREATE TABLE externos (numero VARCHAR, papel VARCHAR)")
    if arq.get("consulta"):
        c.execute(f"ATTACH '{Path(arq['consulta']).as_posix()}' AS rod (READ_ONLY)")
        for tab, papel in (("pbl_processos", "PBL"), ("planilha", "planilha")):
            c.execute(f"INSERT INTO externos SELECT DISTINCT {_dig('chave')}, '{papel}' FROM rod.{tab} WHERE {_dig('chave')} <> ''")
        c.execute("DETACH rod")
    c.execute(f"""INSERT INTO ponte SELECT k.id_processo, e.numero, e.papel, 'mesmo número no ProJuris (' || k.papel || ')'
        FROM externos e JOIN conhecidos k USING (numero) WHERE length(e.numero) >= {MIN_DIGITOS}""")
    if arq.get("universo"):  # quem não casou pelo número: o universo acha por desdobramento ou pela pasta anotada na PBL
        c.execute(f"""INSERT INTO ponte SELECT DISTINCT p.id_processo, e.numero, e.papel, 'universo da judicialização (' || u.como_casou || ')'
            FROM externos e JOIN (SELECT {_dig('chave_processo')} numero, como_casou, unnest(string_split(pastas, ';')) pasta
                FROM {_ler(arq['universo'])} WHERE achado) u USING (numero) JOIN pj_pasta p ON p.pasta = u.pasta
            WHERE e.numero NOT IN (SELECT numero FROM conhecidos)""")
    c.execute("CREATE TABLE pj_pasta_numero AS SELECT id_processo, numero, papel, min(como_ligou) como_ligou FROM ponte GROUP BY 1, 2, 3")
    # número da PBL ou da planilha que não achou pasta fica registrado, com zero pastas
    c.execute("""CREATE TABLE pj_numero AS SELECT numero, length(numero) digitos, count(DISTINCT id_processo) qtd_pastas,
        bool_or(papel = 'PBL') na_pbl, bool_or(papel = 'planilha') na_planilha
        FROM (SELECT numero, papel, id_processo FROM pj_pasta_numero UNION ALL SELECT numero, papel, NULL FROM externos) GROUP BY 1""")


def _dinheiro(c, arq):
    """Garantias, liberações, quitações e custas: ligadas pelo id do ProJuris, não por número lido."""
    c.execute(f"""CREATE TABLE pj_garantia AS SELECT *, motivo_fora = '' soma, '{DIRETO}' como_ligou FROM (
        SELECT {_id('id-processo-garantia')} id_garantia, {_id('id-processo')} id_processo, {_texto('id-garantia-garantia')} tipo,
            {_texto('id-bloqueio-custom-nome')} classificacao, {_texto('id-tipo-bloqueio-custom-nome')} tipo_bloqueio,
            coalesce({_data('garan-data-lan')}, {_data('garantia-data-doc')}, {_data('data-cadastro')}) "data",
            {_data('data-cadastro')} cadastrada_em, {_reais('valor')} valor, {_reais('valor-liberado')} valor_liberado, liberada = 'T' liberada,
            {_texto('numerosap')} documento,
            {_fora('valor', ("coalesce(\"id-bloqueio-custom-nome\", '') LIKE '%DUPLICIDADE%'", 'duplicidade marcada no ProJuris'),
                   ("upper(trim(coalesce(\"id-bloqueio-custom-nome\", ''))) = 'ESTORNADO'", 'estornada no ProJuris'))} motivo_fora
        FROM {_ler(arq['garantia'])})""")
    # liberação: as regras do motor (nucleo/regras.py, sql_liberacoes_validas, e gerencial_dados.py, _LQ0). Vale a marcada como
    # liberada (a transferência para depósito judicial vale com qualquer marca), limitada ao valor da garantia
    c.execute(f"""CREATE TABLE pj_liberacao AS SELECT *, motivo_fora = '' soma, 'pela garantia liberada' como_ligou FROM (
        SELECT {_id('id-processo-garantia-liberacao')} id_liberacao, g.id_garantia, g.id_processo, {_texto('id-motivo-liberacao-motivo-lib')} motivo,
            {_data('data-liberacao')} "data", {_data('data-cadastro')} cadastrada_em, {_reais('valor-resgatado')} valor_lancado,
            least({_reais('valor-resgatado')}, g.valor) valor, g.liberada,
            {_fora('valor-resgatado',
                   ("g.motivo_fora LIKE 'duplicidade%' OR g.motivo_fora LIKE 'estornada%'", 'a garantia é duplicidade ou estorno no ProJuris'),
                   ("g.valor >= " + str(LIMITE), 'a garantia tem valor de R$ 50 milhões ou mais (a conferir)'),
                   ("NOT g.liberada AND coalesce(\"id-motivo-liberacao-motivo-lib\", '') NOT LIKE 'Transfer%'",
                    'sem a marca de liberada no ProJuris'))} motivo_fora
        FROM {_ler(arq['liberacao-garantia'])} l LEFT JOIN pj_garantia g ON g.id_garantia = {_id('id-processo-garantia')})""")
    c.execute(f"""CREATE TABLE pj_quitacao AS SELECT *, motivo_fora = '' soma, '{DIRETO}' como_ligou FROM (
        SELECT {_id('id-processo-quitacao')} id_quitacao, {_id('id-processo')} id_processo, {_texto('id-tipo-pagamento-custom-nome')} tipo,
            {_texto('id-forma-pagamento-forma-pag')} forma, {_data('data-pagamento')} data_pagamento, {_data('data-vencimento')} vencimento,
            {_data('data-cadastro')} cadastrada_em, {_reais('valor-devido')} valor_devido, {_reais('valor-pago')} valor,
            pago = 'T' paga, estornado = 'T' estornada, {_texto('numerosap')} documento,
            {_fora('valor-pago', ("estornado = 'T'", 'estornada'), ("pago IS DISTINCT FROM 'T'", 'não paga'))} motivo_fora
        FROM {_ler(arq['quitacao'])})""")
    c.execute(f"""CREATE TABLE pj_custa AS SELECT *, motivo_fora = '' soma, '{DIRETO}' como_ligou FROM (
        SELECT {_id('id-processo-lancamento')} id_custa, {_id('id-processo')} id_processo,
            coalesce({_texto('id-conta-nome-tipo-conta')}, 'sem tipo no ProJuris') tipo, {_data('data')} "data",
            {_data('data-pagamento')} data_pagamento, {_data('data-cadastro')} cadastrada_em,
            {_reais('valor-devido')} valor_devido, {_reais('valor-realizado')} valor, pago = 'T' paga,
            {_fora('valor-realizado', ("pago IS DISTINCT FROM 'T'", 'não paga'))} motivo_fora
        FROM {_ler(arq['lancamento'])})""")
    # avisos do banco: a mesma classificação e a mesma ligação do banco do dinheiro (dados_dinheiro), copiadas
    c.execute("""CREATE TABLE pj_banco AS SELECT id id_lancamento, tipo, "data", CAST(valor AS DECIMAL(38,2)) valor, natureza, documento,
        numero_lido, camada, ligacao, como_ligou, soma FROM m_dinheiro""")
    c.execute("""CREATE TABLE pj_banco_pasta AS SELECT m.id id_lancamento, m.pasta, p.id_processo, m.fracao
        FROM m_dinheiro_pasta m LEFT JOIN pj_pasta p ON p.pasta = m.pasta WHERE m.id IN (SELECT id_lancamento FROM pj_banco)""")


def montar(c, arq):
    """Cria no DuckDB 'c' as tabelas pj_*. arq: {nome: caminho}; os avisos do banco já estão em m_dinheiro e m_dinheiro_pasta."""
    _pastas_e_desdobramentos(c, arq)
    _numeros(c, arq)
    _dinheiro(c, arq)


def _ler_banco(c):
    """Copia do banco do dinheiro atual os avisos do banco e a ligação deles a pasta. Devolve a rodada."""
    import pandas as pd
    copias = {
        "m_dinheiro": ("id tipo data valor natureza documento numero_lido camada ligacao como_ligou soma",
                       "SELECT id, tipo, data, valor, natureza, id_fonte, numero_lido, camada, ligacao, como_ligou, soma "
                       "FROM dados_dinheiro WHERE visao = 'banco'"),
        "m_dinheiro_pasta": ("id pasta fracao", "SELECT id, pasta, fracao FROM dados_dinheiro_pasta")}
    c.execute("""CREATE TABLE m_dinheiro (id BIGINT, tipo VARCHAR, "data" DATE, valor DOUBLE, natureza VARCHAR, documento VARCHAR,
        numero_lido VARCHAR, camada BIGINT, ligacao VARCHAR, como_ligou VARCHAR, soma BOOLEAN)""")
    c.execute("CREATE TABLE m_dinheiro_pasta (id BIGINT, pasta VARCHAR, fracao DOUBLE)")
    with connection.cursor() as cur:
        cur.execute("SELECT rodada FROM dados_rodada")
        rodada = cur.fetchone()[0]
        for tab, (cols, sql) in copias.items():
            cur.execute(sql)
            while linhas := cur.fetchmany(50_000):
                df = pd.DataFrame(linhas, columns=cols.split())
                if "data" in df:
                    df["data"] = pd.to_datetime(df["data"], errors="coerce")
                c.register("lote", df)
                c.execute(f"INSERT INTO {tab} SELECT * FROM lote")
                c.unregister("lote")
    return rodada


# ---- gravação e conferência ----------------------------------------------------------------------------------------------
def _simples(v):
    """Valor para o SQLite (testes)."""
    if isinstance(v, (dt.date, dt.datetime)):
        return str(v)
    return float(v) if type(v).__name__ == "Decimal" else v


def _gravar(cur, c, pg):
    for v in reversed(list(VISOES)):
        cur.execute(f"DROP VIEW IF EXISTS {v}")
    for t in reversed(list(TABELAS)):
        cur.execute(f"DROP TABLE IF EXISTS {t}")
    conserta = functools.lru_cache(maxsize=100_000)(_conserta)  # acento trocado na importação do ProJuris
    for t, cols in TABELAS.items():
        cur.execute(f"CREATE TABLE {t} (" + ", ".join(f"{n} {k}" for n, k in cols) + ")")
        nomes, texto = [n for n, _ in cols], [k == T for _, k in cols]
        r = c.execute("SELECT " + ", ".join(f'"{n}"' for n in nomes) + f" FROM {t}")
        if pg:
            with cur.cursor.copy(f"COPY {t} ({', '.join(nomes)}) FROM STDIN") as cp:
                while linhas := r.fetchmany(20_000):
                    for linha in linhas:
                        cp.write_row([conserta(v) if x else v for v, x in zip(linha, texto)])
        else:
            while linhas := r.fetchmany(20_000):
                cur.executemany(f"INSERT INTO {t} VALUES ({', '.join(['%s'] * len(cols))})",
                                [[conserta(v) if x else _simples(v) for v, x in zip(linha, texto)] for linha in linhas])
        if t != "pj_carga":
            chave = ", ".join(CHAVES.get(t, (nomes[0],)))
            cur.execute(f"ALTER TABLE {t} ADD PRIMARY KEY ({chave})" if pg else f"CREATE UNIQUE INDEX {t}_chave ON {t} ({chave})")
    for i, (t, cs) in enumerate(INDICES):
        cur.execute(f"CREATE INDEX pj_i{i} ON {t} ({cs})")
    if pg:  # o banco garante: nenhum valor aponta para pasta ou garantia que não existe
        for t, col, alvo in LIGACOES:
            cur.execute(f"ALTER TABLE {t} ADD FOREIGN KEY ({col}) REFERENCES {alvo}")
    for v, sql in VISOES.items():
        cur.execute(f"CREATE VIEW {v} AS {sql}")


def conferir(cur, c):
    """Confere o que ficou gravado: com a origem (linhas e centavos) e com o banco do dinheiro atual. {nome: {ok, ...}}"""
    r = {}

    def um(sql):
        cur.execute(sql)
        return cur.fetchone()
    for t, cols in TABELAS.items():
        if t == "pj_carga":
            continue
        q = f"SELECT count(*){', coalesce(sum(valor), 0)' if any(n == 'valor' for n, _ in cols) else ''} FROM {t}"
        a, b = ([round(float(x), 2) for x in linha] for linha in (c.execute(q).fetchone(), um(q)))
        r[t] = {"ok": all(abs(x - y) < 0.05 for x, y in zip(a, b)), "origem": a, "gravado": b}

    def por_tipo(sql):
        cur.execute(sql)
        return {t: (int(n), round(float(v), 2)) for t, n, v in cur.fetchall()}
    atual = por_tipo("SELECT tipo, count(*), sum(valor) FROM dados_dinheiro WHERE visao = 'banco' GROUP BY tipo")
    novo = por_tipo("SELECT tipo, count(DISTINCT id_origem), sum(valor) FROM pj_dinheiro WHERE origem = 'banco' GROUP BY tipo")
    r["banco igual ao atual"] = {"ok": set(atual) == set(novo) and all(novo[t][0] == n and abs(novo[t][1] - v) < 1
                                                                       for t, (n, v) in atual.items()), "atual": atual, "novo": novo}
    # cada garantia e liberação do banco atual precisa existir aqui, na mesma pasta e com o mesmo valor
    for nome, tab, fonte in (("garantias do banco atual", "pj_garantia", "ProJuris (garantias)"),
                             ("liberações do banco atual", "pj_liberacao", "ProJuris (liberações)")):
        n, achadas, v, va = um(f"""SELECT count(*), coalesce(sum(CASE WHEN x.k <= coalesce(y.n, 0) THEN 1 ELSE 0 END), 0),
              coalesce(sum(x.valor), 0), coalesce(sum(CASE WHEN x.k <= coalesce(y.n, 0) THEN x.valor ELSE 0 END), 0)
            FROM (SELECT pasta, valor, row_number() OVER (PARTITION BY pasta, valor ORDER BY valor) k
                  FROM (SELECT pasta_ligada pasta, round(CAST(valor AS NUMERIC), 2) valor FROM dados_dinheiro WHERE fonte = '{fonte}') d) x
            LEFT JOIN (SELECT p.pasta, round(t.valor, 2) valor, count(*) n FROM {tab} t JOIN pj_pasta p ON p.id_processo = t.id_processo
                  WHERE t.soma GROUP BY p.pasta, round(t.valor, 2)) y ON y.pasta = x.pasta AND y.valor = x.valor""")
        r[nome] = {"ok": not n or achadas / n >= MIN_ACHADOS, "linhas": int(n), "achadas": int(achadas), "valor": round(float(v), 2),
                   "valor_achado": round(float(va), 2)}
    return r


def arquivos():
    """{nome: caminho ou lista} das entradas que existem; faltando uma base principal da API, erro."""
    a = {s: api.arq_base(s) for s in ("processo", "garantia", "liberacao-garantia", "quitacao", "lancamento")}
    falta = [s for s, p in a.items() if not p.is_file()]
    if falta:
        raise ConferenciaFalhou(f"faltam bases da API: {', '.join(falta)}")
    if api.arq_base("desdobramento").is_file():
        a["desdobramento"] = api.arq_base("desdobramento")
    nomes = ("desdobramento.parcial.jsonl.gz", "desdobramento-busca.parcial.jsonl.gz")
    a["desdobramentos"] = [p for p in (universo.pasta_extracao() / n for n in nomes) if p.is_file()]
    if universo.ultimo():
        a["universo"] = universo.ultimo()
    rodada = painel.ultima_rodada()
    if rodada is not None and (rodada / "consulta.duckdb").is_file():
        a["consulta"] = rodada / "consulta.duckdb"
    return a


DE_ONDE = {"pj_pasta": "processo", "pj_desdobramento": "desdobramentos", "pj_garantia": "garantia", "pj_liberacao": "liberacao-garantia",
           "pj_quitacao": "quitacao", "pj_custa": "lancamento"}


def _registrar_carga(c, datas, rodada):
    c.execute("CREATE TABLE pj_carga (base VARCHAR, data_da_base VARCHAR, linhas BIGINT, carregada_em TIMESTAMP, observacao VARCHAR)")
    agora = dt.datetime.now().replace(microsecond=0)
    for t in TABELAS:
        if t == "pj_carga":
            continue
        obs = ""
        if t == "pj_desdobramento":
            com = c.execute("SELECT count(DISTINCT id_processo) FROM pj_desdobramento WHERE numero IS NOT NULL").fetchone()[0]
            obs = f"parcial: a extração dos números ainda não terminou ({com} pastas com número de desdobramento)"
        c.execute("INSERT INTO pj_carga VALUES (?, ?, ?, ?, ?)",
                  [t, datas.get(DE_ONDE.get(t), rodada), c.execute(f"SELECT count(*) FROM {t}").fetchone()[0], agora, obs])


def carregar():
    """Refaz as tabelas pj_* e devolve o resumo da conferência. Qualquer falha deixa tudo como estava."""
    import duckdb
    raiz = Path(settings.PASTA_DADOS) / "tmp"
    raiz.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="base_projuris_", dir=raiz))
    c = None
    try:
        arq, datas = arquivos(), {}
        for k, v in arq.items():
            copias = []
            for i, o in enumerate(v if isinstance(v, list) else [v]):
                datas[k] = dt.datetime.fromtimestamp(o.stat().st_mtime).isoformat(sep=" ", timespec="minutes")
                copias.append(Path(shutil.copyfile(o, tmp / f"{k}_{i}{'.jsonl.gz' if o.name.endswith('.gz') else o.suffix}")))
            arq[k] = copias if isinstance(v, list) else copias[0]
        c = duckdb.connect(str(tmp / "base.duckdb"))
        c.execute(f"SET memory_limit='900MB'; SET threads=2; SET temp_directory='{(tmp / 'd').as_posix()}'")
        pg = connection.vendor == "postgresql"
        with transaction.atomic(), connection.cursor() as cur:
            if pg:
                cur.execute("SET LOCAL lock_timeout = '30s'")
                cur.execute("SET LOCAL statement_timeout = '600s'")
                cur.execute("LOCK TABLE dados_rodada, dados_dinheiro, dados_dinheiro_pasta IN ACCESS SHARE MODE")  # a mesma rodada até o fim
            rodada = _ler_banco(c)
            montar(c, arq)
            _registrar_carga(c, datas, rodada)
            _gravar(cur, c, pg)
            conf = conferir(cur, c)
            ruins = [k for k, v in conf.items() if not v["ok"]]
            if ruins:
                raise ConferenciaFalhou("não bateu: " + "; ".join(f"{k} {json.dumps(conf[k], ensure_ascii=False)}" for k in ruins))
            if pg:
                for t in TABELAS:
                    cur.execute(f"ANALYZE {t}")
        return {"rodada": rodada, "conferencia": conf}
    finally:
        if c is not None:
            c.close()
        shutil.rmtree(tmp, ignore_errors=True)

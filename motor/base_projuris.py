"""Base relacional do ProJuris no banco do FarolJud: a pasta no centro, todos os números ligados a ela e o dinheiro com a
explicação de como cada valor foi ligado. Tabelas próprias (pj_*), AO LADO das do banco do dinheiro (dados_*): não mexe
nelas e não cria visão sobre elas (travaria a troca de cada rodada). Recarrega sozinha depois de cada rodada, em outro
processo, sem poder segurá-la nem derrubá-la. Explicação para quem
consulta: docs/BASE_PROJURIS.md.

Lê (cópias temporárias, para não prender os arquivos que a busca da API troca): bases da API, desdobramentos da extração
completa, universo e a última rodada (PBL, planilha). Grava tudo numa transação; se a conferência não passar, nada muda.
Não guarda nome de pessoa, documento de pessoa nem texto livre."""
import datetime as dt
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from django.conf import settings
from django.db import OperationalError, connection, transaction

from . import base_projuris_fontes as bfontes
from . import painel, universo
from . import projuris_api as api
from . import projuris_api_desdobramentos_completo as completo
from .projuris_api_motor import _conserta

LIMITE = 50_000_000  # R$ 50 milhões: o mesmo limite do motor (valor assim costuma ser erro de digitação e não entra em soma)
INICIO_DO_PAINEL = "2022-01-01"  # CORTE do motor
MIN_DIGITOS = 8  # como no universo: número menor casaria por acaso
MIN_ACHADOS = 0.995  # parte do dinheiro do ProJuris do banco atual que precisa existir aqui (a base muda de hora em hora)
MOTIVO_LIMITE = "valor de R$ 50 milhões ou mais (a conferir)"
DIRETO = "id do processo no ProJuris"
BAIXA = "baixa contábil além do ligado a processo"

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
                    ("cadastrada_em", D), ("valor", N), ("valor_liberado", N), ("liberada", B), ("documento", T), ("data_a_conferir", B),
                    ("soma", B), ("motivo_fora", T), ("como_ligou", T), ("no_motor", B)],
    "pj_liberacao": [("id_liberacao", I), ("id_garantia", I), ("id_processo", I), ("motivo", T), ("data", D), ("cadastrada_em", D),
                     ("valor_lancado", N), ("valor", N), ("liberada", B), ("data_a_conferir", B), ("soma", B), ("motivo_fora", T),
                     ("como_ligou", T), ("no_motor", B)],
    "pj_quitacao": [("id_quitacao", I), ("id_processo", I), ("tipo", T), ("forma", T), ("data_pagamento", D), ("vencimento", D),
                    ("cadastrada_em", D), ("valor_devido", N), ("valor", N), ("paga", B), ("estornada", B), ("documento", T),
                    ("data_a_conferir", B), ("soma", B), ("motivo_fora", T), ("como_ligou", T)],
    "pj_custa": [("id_custa", I), ("id_processo", I), ("tipo", T), ("data", D), ("data_pagamento", D), ("cadastrada_em", D),
                 ("valor_devido", N), ("valor", N), ("paga", B), ("data_a_conferir", B), ("soma", B), ("motivo_fora", T), ("como_ligou", T)],
    "pj_requisicao": [("id_requisicao", I), ("id_processo", I), ("tipo", T), ("status", T), ("cadastrada_em", D), ("alterada_em", H),
                      ("financeira", B), ("como_ligou", T)],
    "pj_pagamento": [("id_requisicao", I), ("id_processo", I), ("grupo", T), ("tipo", T), ("data", D), ("cadastrada_em", D),
                     ("lancada_sap_em", D), ("valor", N), ("status", T), ("registro_sap", T), ("data_a_conferir", B),
                     ("soma", B), ("motivo_fora", T), ("como_ligou", T)],
    "pj_evento": [("id_evento", I), ("nome", T), ("quantidade", I)],
    "pj_andamento": [("id_andamento", I), ("id_processo", I), ("id_evento", I), ("data", D), ("realizado_em", D), ("cadastrado_em", D),
                     ("realizado", B), ("atual", B), ("proximo", B), ("situacao", T), ("resultado", T), ("repetido", B), ("data_a_conferir", B)],
    "pj_banco": [("id_lancamento", I), ("tipo", T), ("data", D), ("mes", T), ("valor", N), ("natureza", T), ("documento", T), ("numero_lido", T),
                 ("camada", I), ("ligacao", T), ("como_ligou", T), ("soma", B)],
    "pj_banco_pasta": [("id_lancamento", I), ("pasta", T), ("id_processo", I), ("fracao", "DOUBLE PRECISION")],
    "pj_carga": [("base", T), ("data_da_base", T), ("linhas", I), ("carregada_em", H), ("observacao", T)],
}
EM_LOTE = {"pj_requisicao", "pj_andamento"}  # milhões de linhas: vão por arquivo, sem conserto de acento (os relatórios já vêm certos)
CHAVES = {"pj_pasta_numero": ("id_processo", "numero", "papel"), "pj_banco_pasta": ("id_lancamento", "pasta")}
LIGACOES = [("pj_pasta_numero", "id_processo", "pj_pasta"), ("pj_pasta_numero", "numero", "pj_numero"),
            ("pj_desdobramento", "id_processo", "pj_pasta"), ("pj_garantia", "id_processo", "pj_pasta"),
            ("pj_liberacao", "id_garantia", "pj_garantia"), ("pj_liberacao", "id_processo", "pj_pasta"),
            ("pj_quitacao", "id_processo", "pj_pasta"), ("pj_custa", "id_processo", "pj_pasta"),
            ("pj_requisicao", "id_processo", "pj_pasta"), ("pj_pagamento", "id_requisicao", "pj_requisicao"),
            ("pj_pagamento", "id_processo", "pj_pasta"), ("pj_andamento", "id_processo", "pj_pasta"),
            ("pj_andamento", "id_evento", "pj_evento"), ("pj_banco_pasta", "id_lancamento", "pj_banco"), ("pj_banco_pasta", "id_processo", "pj_pasta")]
INDICES = [("pj_pasta", "pasta"), ("pj_pasta", "numero_atual"), ("pj_pasta_numero", "numero"), ("pj_desdobramento", "id_processo"),
           ("pj_desdobramento", "numero"), ("pj_garantia", "id_processo, data"), ("pj_garantia", "documento"),
           ("pj_liberacao", "id_processo, data"), ("pj_liberacao", "id_garantia"), ("pj_quitacao", "id_processo, data_pagamento"),
           ("pj_custa", "id_processo, data"), ("pj_banco", "tipo, data"), ("pj_banco", "documento"), ("pj_banco", "numero_lido"),
           ("pj_banco_pasta", "id_processo"), ("pj_requisicao", "id_processo, cadastrada_em"), ("pj_requisicao", "tipo, cadastrada_em"),
           ("pj_pagamento", "id_processo, data"), ("pj_pagamento", "data"),
           ("pj_andamento", "id_processo, data"), ("pj_andamento", "id_evento, data")]
_PROPRIO = "CASE WHEN {0}.id_processo IS NULL THEN 'não ligado' ELSE 'ligado' END AS ligacao, 0 AS camada, {0}.valor AS valor_inteiro, 1 AS fracao, {1} AS no_motor"
VISOES = {
    # uma linha por valor e pasta. Some sempre dentro de uma origem e de um tipo: banco e ProJuris são duas visões do mesmo dinheiro
    "pj_dinheiro": f"""
        SELECT 'garantia' AS origem, g.id_garantia AS id_origem, g.id_processo, g.tipo, g.data, g.data_a_conferir, g.valor, g.soma,
            g.motivo_fora, g.como_ligou, {_PROPRIO.format("g", "g.no_motor")} FROM pj_garantia g
        UNION ALL SELECT 'liberação', l.id_liberacao, l.id_processo, l.motivo, l.data, l.data_a_conferir, l.valor, l.soma,
            l.motivo_fora, l.como_ligou, {_PROPRIO.format("l", "l.no_motor")} FROM pj_liberacao l
        UNION ALL SELECT 'quitação', q.id_quitacao, q.id_processo, q.tipo, q.data_pagamento, q.data_a_conferir, q.valor, q.soma,
            q.motivo_fora, q.como_ligou, {_PROPRIO.format("q", "false")} FROM pj_quitacao q
        UNION ALL SELECT 'custa', c.id_custa, c.id_processo, c.tipo, coalesce(c.data_pagamento, c.data), c.data_a_conferir, c.valor, c.soma,
            c.motivo_fora, c.como_ligou, {_PROPRIO.format("c", "false")} FROM pj_custa c
        UNION ALL SELECT 'pagamento', g.id_requisicao, g.id_processo, g.tipo, g.data, g.data_a_conferir, g.valor, g.soma,
            g.motivo_fora, g.como_ligou, {_PROPRIO.format("g", "(g.soma AND NOT g.data_a_conferir)")} FROM pj_pagamento g
        UNION ALL SELECT 'banco', b.id_lancamento, p.id_processo, b.tipo, b.data, (b.data IS NULL OR b.data > CURRENT_DATE), b.valor * coalesce(p.fracao, 1), b.soma,
            CASE WHEN b.soma THEN '' ELSE 'repete um desbloqueio' END, b.como_ligou, b.ligacao, b.camada, b.valor, coalesce(p.fracao, 1), b.soma
          FROM pj_banco b LEFT JOIN pj_banco_pasta p ON p.id_lancamento = b.id_lancamento""",
    "pj_dinheiro_por_pasta": """
        SELECT p.pasta, p.numero_atual, p.natureza, d.origem, d.tipo, d.ligacao, count(*) AS quantidade, sum(d.valor) AS valor,
               min(d.data) AS primeira_data, max(d.data) AS ultima_data
          FROM pj_dinheiro d JOIN pj_pasta p ON p.id_processo = d.id_processo WHERE d.soma
         GROUP BY p.pasta, p.numero_atual, p.natureza, d.origem, d.tipo, d.ligacao""",
    "pj_numeros_em_varias_pastas": f"""
        SELECT n.numero, n.qtd_pastas, p.pasta, x.papel, x.como_ligou FROM pj_numero n
          JOIN pj_pasta_numero x ON x.numero = n.numero JOIN pj_pasta p ON p.id_processo = x.id_processo
         WHERE n.qtd_pastas > 1 AND n.digitos >= {MIN_DIGITOS}""",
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


def _estranha(data):
    """Data futura ou antiga demais (erro de digitação no ProJuris): fica como está, com a marca."""
    return f"coalesce({data} > current_date OR {data} < DATE '1980-01-01', false)"


def _chave(texto):
    """Texto comparável entre a base crua e o banco do dinheiro: sem acento (que vem trocado), sem caixa, espaço simples."""
    return f"trim(regexp_replace(lower(regexp_replace({texto}, '[^ -~]', '', 'g')), ' +', ' ', 'g'))"


CONDENACAO = "CASE WHEN upper(coalesce({0}, '')) LIKE 'CONDENA%' THEN ' · condenação' ELSE '' END"
SEM_PASTA = ("p.id_processo IS NULL", "a pasta ainda não está na base de processos")


def _ler(arquivo):
    return f"read_parquet('{Path(arquivo).as_posix()}')"


# ---- montagem ------------------------------------------------------------------------------------------------------------
COLS_DESD = ("id-processo-desdobramento", "id-processo", "numero", "id-fase-fase", "atual", "id-uf-uf", "data", "ultima-modificacao")


def _pastas_e_desdobramentos(c, arq):
    c.execute(f"""CREATE TABLE pj_pasta AS SELECT {_id('id-processo')} id_processo, trim(CAST(pasta AS VARCHAR)) pasta,
        nullif({_dig('"numero-sem-mascara"')}, '') numero_atual,
        CASE status WHEN 'A' THEN 'Em Andamento' WHEN 'B' THEN 'Baixa Provisória' WHEN 'E' THEN 'Encerrado' WHEN 'P' THEN 'Pré-Cadastrados' END situacao,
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
        SELECT id_desdobramento, CASE WHEN d1.alterado_em > d2.alterado_em THEN coalesce(d1.id_processo, d2.id_processo) ELSE coalesce(d2.id_processo, d1.id_processo) END id_processo, d1.numero, d1.fase, CASE WHEN d1.alterado_em > d2.alterado_em THEN d1.atual ELSE coalesce(d2.atual, d1.atual) END atual,
               CASE WHEN d1.alterado_em > d2.alterado_em THEN d1.uf ELSE coalesce(d2.uf, d1.uf) END uf, d1."data", greatest(d2.alterado_em, d1.alterado_em) alterado_em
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
    """Garantias, liberações, quitações e custas: ligadas pelo id do ProJuris, não por número lido. As bases da API são gravadas
    em horas diferentes: valor de pasta (ou garantia) que ainda não chegou fica registrado, sem pasta e fora das somas."""
    pasta = f"LEFT JOIN pj_pasta p ON p.id_processo = {_id('id-processo')}"
    fim = f"""{_estranha('"data"')} data_a_conferir, motivo_fora = '' soma"""
    ligou = f"CASE WHEN id_processo IS NULL THEN '' ELSE '{DIRETO}' END como_ligou"
    # data da garantia: a de inclusão (início da vigência), a mesma que o motor usa
    c.execute(f"""CREATE TABLE g0 AS SELECT *, {fim}, {ligou}, true preferida,
            {_chave("coalesce(tipo, '') || " + CONDENACAO.format('classificacao'))} chave FROM (
        SELECT {_id('id-processo-garantia')} id_garantia, p.id_processo, {_texto('id-garantia-garantia')} tipo,
            {_texto('id-bloqueio-custom-nome')} classificacao, {_texto('id-tipo-bloqueio-custom-nome')} tipo_bloqueio,
            coalesce({_data('data-inclusao')}, {_data('data-cadastro')}) "data",
            {_data('data-cadastro')} cadastrada_em, {_reais('valor')} valor, {_reais('valor-liberado')} valor_liberado, liberada = 'T' liberada,
            {_texto('numerosap')} documento,
            {_fora('valor', SEM_PASTA, ("coalesce(\"id-bloqueio-custom-nome\", '') LIKE '%DUPLICIDADE%'", 'duplicidade marcada no ProJuris'),
                   ("upper(trim(coalesce(\"id-bloqueio-custom-nome\", ''))) = 'ESTORNADO'", 'estornada no ProJuris'))} motivo_fora
        FROM {_ler(arq['garantia'])} x {pasta})""")
    # liberação: as regras do motor (nucleo/regras.py, sql_liberacoes_validas, e gerencial_dados.py, _LQ0). Vale a marcada como
    # liberada (a transferência para depósito judicial vale com qualquer marca), limitada ao valor da garantia
    c.execute(f"""CREATE TABLE l0 AS SELECT *, {fim},
            CASE WHEN id_processo IS NULL THEN '' ELSE 'pela garantia liberada' END como_ligou,
            coalesce(g_tipo IN (SELECT DISTINCT replace(detalhe, ' · condenação', '') FROM m_projuris WHERE fonte = 'ProJuris (garantias)'), false) preferida,
            {_chave("coalesce(motivo, '') || " + CONDENACAO.format('g_classificacao'))} chave FROM (
        SELECT {_id('id-processo-garantia-liberacao')} id_liberacao, g.id_garantia, g.id_processo, {_texto('id-motivo-liberacao-motivo-lib')} motivo,
            {_data('data-liberacao')} "data", {_data('data-cadastro')} cadastrada_em, {_reais('valor-resgatado')} valor_lancado,
            least({_reais('valor-resgatado')}, g.valor) valor, g.liberada, g.tipo g_tipo, g.classificacao g_classificacao,
            {_fora('valor-resgatado',
                   ("g.id_garantia IS NULL", 'a garantia ainda não está na base de garantias'),
                   ("g.id_processo IS NULL", SEM_PASTA[1]),
                   ("g.motivo_fora LIKE 'duplicidade%' OR g.motivo_fora LIKE 'estornada%'", 'a garantia é duplicidade ou estorno no ProJuris'),
                   ("coalesce(g.valor, 0) <= 0", 'a garantia está sem valor'),
                   ("g.valor >= " + str(LIMITE), 'a garantia tem valor de R$ 50 milhões ou mais (a conferir)'),
                   ("NOT g.liberada AND coalesce(\"id-motivo-liberacao-motivo-lib\", '') NOT LIKE 'Transfer%'",
                    'sem a marca de liberada no ProJuris'))} motivo_fora
        FROM {_ler(arq['liberacao-garantia'])} x LEFT JOIN g0 g ON g.id_garantia = {_id('id-processo-garantia')})""")
    c.execute(f"""CREATE TABLE pj_quitacao AS SELECT *, {fim.replace('"data"', 'data_pagamento')}, {ligou} FROM (
        SELECT {_id('id-processo-quitacao')} id_quitacao, p.id_processo, {_texto('id-tipo-pagamento-custom-nome')} tipo,
            {_texto('id-forma-pagamento-forma-pag')} forma, {_data('data-pagamento')} data_pagamento, {_data('data-vencimento')} vencimento,
            {_data('data-cadastro')} cadastrada_em, {_reais('valor-devido')} valor_devido, {_reais('valor-pago')} valor,
            pago = 'T' paga, estornado = 'T' estornada, {_texto('numerosap')} documento,
            {_fora('valor-pago', SEM_PASTA, ("estornado = 'T'", 'estornada'), ("pago IS DISTINCT FROM 'T'", 'não paga'))} motivo_fora
        FROM {_ler(arq['quitacao'])} x {pasta})""")
    c.execute(f"""CREATE TABLE pj_custa AS SELECT *, {fim.replace('"data"', 'coalesce(data_pagamento, "data")')}, {ligou} FROM (
        SELECT {_id('id-processo-lancamento')} id_custa, p.id_processo,
            coalesce({_texto('id-conta-nome-tipo-conta')}, 'sem tipo no ProJuris') tipo, {_data('data')} "data",
            {_data('data-pagamento')} data_pagamento, {_data('data-cadastro')} cadastrada_em,
            {_reais('valor-devido')} valor_devido, {_reais('valor-realizado')} valor, pago = 'T' paga,
            {_fora('valor-realizado', SEM_PASTA, ("pago IS DISTINCT FROM 'T'", 'não paga'))} motivo_fora
        FROM {_ler(arq['lancamento'])} x {pasta})""")
    # no_motor: a garantia ou liberação que o motor conta (mesma pasta, valor, data, tipo ou motivo e condenação no
    # banco do dinheiro). Iguais em tudo, vale a de tipo que o motor conta e depois a mais antiga
    for de, para, chave, fonte, detalhe, sobra in (
            ("g0", "pj_garantia", "id_garantia", "garantias", "detalhe", ""),
            # nas liberações o detalhe é "classe · motivo · condenação": compara do motivo em diante
            ("l0", "pj_liberacao", "id_liberacao", "liberações", "regexp_replace(detalhe, '^[^·]*·', '')", ", g_tipo, g_classificacao")):
        c.execute(f"""CREATE TABLE {para} AS SELECT x.* EXCLUDE (pasta, k, chave, preferida{sobra}), coalesce(x.k <= m.n, false) no_motor
            FROM (SELECT t.*, p.pasta, row_number() OVER (PARTITION BY p.pasta, t.valor, t."data", t.soma, t.chave
                        ORDER BY t.preferida DESC, t.{chave}) k
                  FROM {de} t LEFT JOIN pj_pasta p USING (id_processo)) x
            LEFT JOIN (SELECT pasta, CAST(valor AS DECIMAL(38,2)) valor, "data", {_chave(detalhe)} chave, count(*) n FROM m_projuris
                  WHERE fonte = 'ProJuris ({fonte})' GROUP BY ALL) m ON x.soma AND m.pasta = x.pasta AND m.valor = x.valor AND m."data" = x."data"
                AND m.chave = x.chave""")
    # avisos do banco: a mesma classificação e a mesma ligação do banco do dinheiro (dados_dinheiro), copiadas. O "despesamento" do
    # banco é só o que a baixa contábil do mês passa do que está ligado a processo: ganha nome próprio
    c.execute(f"""CREATE TABLE pj_banco AS SELECT id id_lancamento, CASE WHEN tipo = 'despesamento' THEN '{BAIXA}' ELSE tipo END tipo, "data", mes,
        CAST(valor AS DECIMAL(38,2)) valor, natureza, documento, numero_lido, camada, ligacao, como_ligou, soma FROM m_dinheiro""")
    c.execute("""CREATE TABLE pj_banco_pasta AS SELECT m.id id_lancamento, m.pasta, p.id_processo, m.fracao
        FROM m_dinheiro_pasta m LEFT JOIN pj_pasta p ON p.pasta = m.pasta WHERE m.id IN (SELECT id_lancamento FROM pj_banco)""")


_MES = "CAST(substr(CAST({} AS TEXT), 1, 7) || '-01' AS DATE)" if connection.vendor == "postgresql" else "substr(CAST({} AS TEXT), 1, 7) || '-01'"
# totais já prontos por mês: o relatório por período não precisa somar milhões de linhas. Feitos no banco, das próprias tabelas
RESUMOS = {
    "pj_resumo_dinheiro": f"""SELECT {_MES.format("data")} mes, origem, tipo, ligacao, soma, no_motor, count(DISTINCT id_origem) quantidade, sum(valor) valor
        FROM pj_dinheiro GROUP BY 1, 2, 3, 4, 5, 6""",
    "pj_resumo_andamento": f"""SELECT {_MES.format("data")} mes, id_evento, realizado, count(*) quantidade FROM pj_andamento WHERE NOT repetido GROUP BY 1, 2, 3""",
}
GRUPOS = {"m": "multa", "c": "condenação", "a": "acordo", "u": "custas", "o": "outros"}  # os do painel ("Quanto custa")
PELA_REQUISICAO = "pasta da requisição no ProJuris"


def _requisicoes_e_andamentos(c, arq):
    """Requisições, pagamentos (as financeiras, regra do painel em gerencial_dados.py, TOT['fin']) e andamentos."""
    r, a = arq.get("requisicao"), arq.get("andamento")
    ligou = f"CASE WHEN p.id_processo IS NULL THEN '' ELSE '{PELA_REQUISICAO}' END"
    if not (r and a):  # nenhuma rodada guardou as bases ainda: tabelas vazias
        c.execute("CREATE TABLE rq0 AS SELECT NULL::VARCHAR numero_requisicao, NULL::VARCHAR pasta, NULL::VARCHAR tipo, NULL::VARCHAR status, NULL::DATE "
                  "cadastrada_em, NULL::TIMESTAMP alterada_em, NULL::VARCHAR tipo_de_pagamento, NULL::DOUBLE valor, NULL::DATE lancada_sap_em, "
                  "NULL::VARCHAR registro_sap WHERE false")
        c.execute("CREATE TABLE an0 AS SELECT NULL::VARCHAR pasta, NULL::VARCHAR evento, NULL::DATE \"data\", NULL::DATE realizado_em, NULL::DATE cadastrado_em, "
                  "false realizado, false atual, false proximo, NULL::VARCHAR situacao, NULL::VARCHAR resultado WHERE false")
    else:
        c.execute(f"CREATE VIEW rq0 AS SELECT * FROM {_ler(r)}")
        c.execute(f"CREATE VIEW an0 AS SELECT * FROM {_ler(a)}")
    c.execute(f"""CREATE TABLE pj_requisicao AS SELECT CAST(numero_requisicao AS BIGINT) id_requisicao, p.id_processo, x.tipo, x.status, x.cadastrada_em,
        x.alterada_em, coalesce(x.tipo ILIKE 'FINANCEIRO%', false) financeira, {ligou} como_ligou FROM rq0 x LEFT JOIN pj_pasta p ON p.pasta = x.pasta""")
    # entra em soma o que o painel conta: executada ou finalizada, com valor, abaixo do limite. Sem pasta também conta, como lá
    c.execute(f"""CREATE TABLE pj_pagamento AS SELECT *, {_estranha('"data"')} data_a_conferir, motivo_fora = '' soma FROM (
        SELECT CAST(numero_requisicao AS BIGINT) id_requisicao, p.id_processo,
            CASE WHEN tipo_de_pagamento ILIKE '%ASTREINT%' OR tipo_de_pagamento ILIKE 'CONDENA%MULTA%' THEN '{GRUPOS['m']}'
                 WHEN tipo_de_pagamento ILIKE 'CONDENA%' THEN '{GRUPOS['c']}' WHEN tipo_de_pagamento ILIKE 'ACORDO%' THEN '{GRUPOS['a']}'
                 WHEN tipo_de_pagamento ILIKE 'CUSTAS%' THEN '{GRUPOS['u']}' ELSE '{GRUPOS['o']}' END grupo,
            coalesce(tipo_de_pagamento, 'sem tipo no ProJuris') tipo, coalesce(x.lancada_sap_em, x.cadastrada_em) "data", x.cadastrada_em,
            x.lancada_sap_em, CAST(x.valor AS DECIMAL(38,2)) valor, x.status, x.registro_sap,
            CASE WHEN coalesce(x.status, '') NOT IN ('EXECUTADA', 'FINALIZADA') THEN 'não executada (' || lower(coalesce(x.status, 'sem status')) || ')'
                 WHEN coalesce(x.valor, 0) <= 0 THEN 'sem valor' WHEN x.valor >= {LIMITE} THEN '{MOTIVO_LIMITE}' ELSE '' END motivo_fora,
            {ligou} como_ligou
        FROM rq0 x LEFT JOIN pj_pasta p ON p.pasta = x.pasta
        WHERE (x.tipo ILIKE 'FINANCEIRO%FLUXO NORMAL%' OR x.tipo ILIKE 'FINANCEIRO%FLUXO ESPECIAL%') AND x.tipo NOT ILIKE '%DIVERSOS%')""")
    # o relatório do ProJuris repete linhas inteiras (8,7% em 12/2026): ficam todas, marcadas, e só a primeira conta
    c.execute("CREATE TABLE pj_evento AS SELECT row_number() OVER (ORDER BY evento) id_evento, evento nome, 0::BIGINT quantidade FROM an0 GROUP BY evento")
    c.execute("""CREATE TABLE pj_andamento AS SELECT row_number() OVER () id_andamento, *, coalesce("data" < DATE '1980-01-01' OR realizado_em < DATE '1980-01-01'
            OR realizado_em > current_date OR "data" > current_date + INTERVAL 2 YEAR, false) data_a_conferir FROM (
        SELECT p.id_processo, e.id_evento, x."data", x.realizado_em, x.cadastrado_em, x.realizado, x.atual, x.proximo, x.situacao, x.resultado,
            row_number() OVER (PARTITION BY x.pasta, e.id_evento, x."data", x.realizado_em, x.cadastrado_em, x.realizado, x.atual, x.proximo,
                               x.situacao, x.resultado) > 1 repetido
        FROM an0 x LEFT JOIN pj_pasta p ON p.pasta = x.pasta JOIN pj_evento e ON e.nome = x.evento)""")
    c.execute("UPDATE pj_evento SET quantidade = (SELECT count(*) FROM pj_andamento a WHERE a.id_evento = pj_evento.id_evento AND NOT a.repetido)")


def montar(c, arq):
    """Cria no DuckDB 'c' as tabelas pj_*. arq: {nome: caminho}; os avisos do banco já estão em m_dinheiro e m_dinheiro_pasta."""
    _pastas_e_desdobramentos(c, arq)
    _numeros(c, arq)
    _dinheiro(c, arq)
    _requisicoes_e_andamentos(c, arq)


def _rodada_no_banco():
    with connection.cursor() as cur:
        cur.execute("SELECT rodada FROM dados_rodada")
        return cur.fetchone()[0]


def _ler_banco(c):
    """Copia do banco do dinheiro atual os avisos do banco, a ligação deles a pasta e as garantias e liberações que o motor conta.
    Transação curta: a troca das tabelas pela rodada do motor desiste se alguém as segura por mais de 30 s. Devolve a rodada."""
    import pandas as pd
    copias = {
        "m_dinheiro": ("id tipo data mes valor natureza documento numero_lido camada ligacao como_ligou soma",
                       "SELECT id, tipo, data, mes, valor, natureza, id_fonte, numero_lido, camada, ligacao, como_ligou, soma "
                       "FROM dados_dinheiro WHERE visao = 'banco'"),
        "m_projuris": ("fonte pasta valor data detalhe", "SELECT fonte, pasta_ligada, valor, data, coalesce(detalhe_tipo, '') FROM dados_dinheiro WHERE visao <> 'banco'"),
        "m_dinheiro_pasta": ("id pasta fracao", "SELECT id, pasta, fracao FROM dados_dinheiro_pasta")}
    c.execute("""CREATE TABLE m_dinheiro (id BIGINT, tipo VARCHAR, "data" DATE, mes VARCHAR, valor DOUBLE, natureza VARCHAR, documento VARCHAR,
        numero_lido VARCHAR, camada BIGINT, ligacao VARCHAR, como_ligou VARCHAR, soma BOOLEAN)""")
    c.execute('CREATE TABLE m_projuris (fonte VARCHAR, pasta VARCHAR, valor DOUBLE, "data" DATE, detalhe VARCHAR)')
    c.execute("CREATE TABLE m_dinheiro_pasta (id BIGINT, pasta VARCHAR, fracao DOUBLE)")
    with transaction.atomic(), connection.cursor() as cur:
        if connection.vendor == "postgresql":
            cur.execute("SET LOCAL lock_timeout = '10s'")
            cur.execute("SET LOCAL statement_timeout = '20s'")
            # as três de uma vez, na ordem em que o motor as troca: a mesma rodada nas três, sem impasse
            cur.execute("LOCK TABLE dados_dinheiro, dados_dinheiro_pasta, dados_rodada IN ACCESS SHARE MODE")
        rodada = _rodada_no_banco()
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


NOVO = "pj_novo"  # no PostgreSQL, as tabelas nascem neste esquema e trocam de lugar com as atuais só no fim


def _apagar(cur, onde=""):
    for t in RESUMOS:
        cur.execute(f"DROP TABLE IF EXISTS {onde}{t}")
    for v in reversed(list(VISOES)):
        cur.execute(f"DROP VIEW IF EXISTS {onde}{v}")
    for t in reversed(list(TABELAS)):
        cur.execute(f"DROP TABLE IF EXISTS {onde}{t}")


def _trocar(cur):
    """As tabelas novas no lugar das atuais: quem consulta só espera este instante."""
    # relatório longo aberto nas tabelas atuais: duas tentativas curtas, soltando tudo entre elas; depois desiste e fica a carga
    # anterior. Ao todo, menos que os 30 s em que a rodada do motor desiste de trocar o banco do dinheiro
    cur.execute("SET LOCAL lock_timeout = '12s'")
    for tentativa in (1, 2):
        try:
            with transaction.atomic():
                _apagar(cur, "public.")
            break
        except OperationalError:
            if tentativa == 2:
                raise ConferenciaFalhou("um relatório aberto segurou as tabelas atuais: ficou a carga anterior")
            time.sleep(2)
    for t in [*TABELAS, *RESUMOS]:
        cur.execute(f"ALTER TABLE {NOVO}.{t} SET SCHEMA public")
    for v in VISOES:
        cur.execute(f"ALTER VIEW {NOVO}.{v} SET SCHEMA public")
    cur.execute(f"DROP SCHEMA {NOVO}")


def _copiar_em_lote(cur, c, t, nomes, tmp):
    arq = Path(tmp) / f"{t}.csv"
    c.execute(f"COPY (SELECT {', '.join(chr(34) + n + chr(34) for n in nomes)} FROM {t}) TO '{arq.as_posix()}' (FORMAT csv, HEADER false, NULLSTR '\\N')")
    with open(arq, "rb") as f, cur.cursor.copy(f"COPY {t} ({', '.join(nomes)}) FROM STDIN (FORMAT csv, NULL '\\N', ENCODING 'UTF8')") as cp:
        while bloco := f.read(1 << 20):
            cp.write(bloco)
    arq.unlink()


def _gravar(cur, c, pg, tmp):
    if pg:
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('base_projuris'))")  # uma carga por vez
        cur.execute(f"DROP SCHEMA IF EXISTS {NOVO} CASCADE")
        cur.execute(f"CREATE SCHEMA {NOVO}")
        cur.execute(f"SET LOCAL search_path = {NOVO}, public")
    else:
        _apagar(cur)

    @functools.lru_cache(maxsize=100_000)
    def conserta(v):  # acento trocado na importação do ProJuris e espaço especial, que esconderia o valor numa busca
        v = _conserta(v)
        return " ".join(v.split()) if isinstance(v, str) else v
    for t, cols in TABELAS.items():
        cur.execute(f"CREATE TABLE {t} (" + ", ".join(f"{n} {k}" for n, k in cols) + ")")
        nomes, texto = [n for n, _ in cols], [k == T for _, k in cols]
        if pg and t in EM_LOTE:
            _copiar_em_lote(cur, c, t, nomes, tmp)
            cur.execute(f"ALTER TABLE {t} ADD PRIMARY KEY ({nomes[0]})")
            continue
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
    for t, sql in RESUMOS.items():
        cur.execute(f"CREATE TABLE {t} AS {sql}")
        cur.execute(f"CREATE INDEX {t}_mes ON {t} (mes)")


# tabela -> (base da API, coluna do valor na base, coluna do valor na tabela)
BASES = {"pj_pasta": ("processo", None, None), "pj_garantia": ("garantia", "valor", "valor"),
         "pj_liberacao": ("liberacao-garantia", "valor-resgatado", "valor_lancado"),
         "pj_quitacao": ("quitacao", "valor-pago", "valor"), "pj_custa": ("lancamento", "valor-realizado", "valor")}


def conferir(cur, c, arq):
    """Confere o que ficou gravado: com os arquivos lidos (linhas e centavos) e com o banco do dinheiro atual (pasta, valor e
    data). {nome: {ok, ...}}"""
    r = {}

    def gravado(sql):
        cur.execute(sql)
        return [round(float(x or 0), 2) for x in cur.fetchone()]

    def lido(sql):
        return [round(float(x or 0), 2) for x in c.execute(sql).fetchone()]
    for t in TABELAS:
        if t == "pj_carga":
            continue
        if t in BASES:
            base, na_base, na_tabela = BASES[t]
            a = lido(f"SELECT count(*){f', sum({_reais(na_base)})' if na_base else ''} FROM {_ler(arq[base])}")
            b = gravado(f"SELECT count(*){f', sum({na_tabela})' if na_tabela else ''} FROM {t}")
        else:
            a, b = lido(f"SELECT count(*) FROM {t}"), gravado(f"SELECT count(*) FROM {t}")
        r[t] = {"ok": len(a) == len(b) and all(abs(x - y) < 0.05 for x, y in zip(a, b)), "origem": a, "gravado": b}
    if arq.get("requisicao"):
        lidas = {n: lido(f"SELECT count(*) FROM {_ler(arq[n])}")[0] for n in ("requisicao", "andamento")}
        for n, t in (("requisicao", "pj_requisicao"), ("andamento", "pj_andamento")):
            total, sem = gravado(f"SELECT count(*), sum(CASE WHEN id_processo IS NULL THEN 1 ELSE 0 END) FROM {t}")
            com = lido(f"SELECT count(pasta) FROM {_ler(arq[n])}")[0]
            r[f"{t} da base da rodada"] = {"ok": total == lidas[n] == arq["linhas_guardadas"][n] and total - sem >= com * MIN_ACHADOS, "linhas": int(total), "na_base": int(lidas[n]),
                                           "com_pasta_na_base": int(com), "com_pasta": int(total - sem)}
        painel_fin = bfontes.pagamentos_do_painel(arq["rodada_das_requisicoes"])
        if painel_fin is not None:  # cada grupo, quantidade e centavos, igual ao painel da mesma rodada
            cur.execute("SELECT grupo, count(*), sum(valor) FROM pj_pagamento WHERE soma AND data BETWEEN %s AND %s GROUP BY grupo",
                        [INICIO_DO_PAINEL, painel_fin["data"]])
            aqui = {g: (int(n), round(float(v), 2)) for g, n, v in cur.fetchall()}
            la = {GRUPOS[g]: (n, round(v, 2)) for g, (n, v) in painel_fin["grupos"].items()}
            r["pagamentos iguais aos do painel"] = {"ok": set(aqui) == set(la) and all(aqui[g][0] == n and abs(aqui[g][1] - v) < 1
                                                                                       for g, (n, v) in la.items()), "aqui": aqui, "painel": la}
    if arq.get("desdobramentos"):  # linha da extração que não deu para ler ou sem pasta não some em silêncio
        linhas = 0
        for a in arq["desdobramentos"]:
            linhas += c.execute(f"SELECT count(*) FROM read_csv('{Path(a).as_posix()}', columns={{'x': 'VARCHAR'}}, delim='\x01', quote='', "
                                "escape='', header=false, ignore_errors=true)").fetchone()[0]
        lidas, unicas = lido("SELECT count(*), count(DISTINCT \"id-processo-desdobramento\") FROM d0")
        com = lido("SELECT count(*) FROM pj_desdobramento WHERE id_desdobramento IN (SELECT id_desdobramento FROM d1)")[0]
        r["desdobramentos da extração"] = {"ok": linhas - lidas <= linhas * (1 - MIN_ACHADOS) and com >= unicas * MIN_ACHADOS,
                                           "linhas": linhas, "lidas": int(lidas), "unicos": int(unicas), "com pasta": int(com)}
    cur.execute("SELECT tipo, count(DISTINCT id_origem), sum(valor) FROM pj_dinheiro WHERE origem = 'banco' GROUP BY tipo")
    novo = {t: (int(n), round(float(v), 2)) for t, n, v in cur.fetchall()}
    atual = {BAIXA if t == "despesamento" else t: (n, round(v, 2)) for t, n, v in
             c.execute("SELECT tipo, count(*), sum(valor) FROM m_dinheiro GROUP BY tipo").fetchall()}
    r["banco igual ao atual"] = {"ok": set(atual) == set(novo) and all(novo[t][0] == n and abs(novo[t][1] - v) < 1
                                                                       for t, (n, v) in atual.items()), "atual": atual, "novo": novo}
    # cada garantia e liberação do banco atual precisa existir aqui, na mesma pasta, com o mesmo valor e a mesma data
    for nome, tab in (("garantias", "pj_garantia"), ("liberações", "pj_liberacao")):
        n, v = lido(f"SELECT count(*), sum(valor) FROM m_projuris WHERE fonte = 'ProJuris ({nome})'")
        achadas, va = gravado(f"SELECT count(*), sum(valor) FROM {tab} WHERE no_motor")
        r[f"{nome} do banco atual"] = {"ok": achadas >= n * MIN_ACHADOS and va >= v * MIN_ACHADOS, "linhas": int(n), "achadas": int(achadas),
                                       "valor": v, "valor_achado": va}
    for tab in ("pj_garantia", "pj_liberacao", "pj_quitacao", "pj_custa"):
        total, sem = gravado(f"SELECT count(*), sum(CASE WHEN id_processo IS NULL THEN 1 ELSE 0 END) FROM {tab}")
        r[f"{tab} sem pasta"] = {"ok": sem <= total * (1 - MIN_ACHADOS), "linhas": int(total), "sem_pasta": int(sem)}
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
    a["desdobramentos"] = [p for p in (universo.pasta_extracao() / n for n in nomes) if p.is_file()] + completo.partes()
    if not a["desdobramentos"]:
        raise ConferenciaFalhou("não achei os arquivos da extração dos desdobramentos: a tabela ficaria quase sem números")
    if universo.ultimo():
        a["universo"] = universo.ultimo()
    a["guardado"] = guardado = bfontes.ler()
    if guardado:
        a.update(guardado["arquivos"])
    rodada = painel.ultima_rodada()
    if rodada is not None and (rodada / "consulta.duckdb").is_file():
        a["consulta"] = rodada / "consulta.duckdb"
    return a


DE_ONDE = {"pj_pasta": "processo", "pj_numero": "consulta", "pj_pasta_numero": "consulta",
           "pj_requisicao": "requisicao", "pj_pagamento": "requisicao", "pj_evento": "andamento", "pj_andamento": "andamento", "pj_desdobramento": "desdobramentos", "pj_garantia": "garantia", "pj_liberacao": "liberacao-garantia",
           "pj_quitacao": "quitacao", "pj_custa": "lancamento"}


def _extracao_dos_desdobramentos():
    try:
        e = completo.estado()
    except (OSError, ValueError):
        return "extração dos números: situação não informada"
    if e.get("completo_ate"):
        return f"números completos até o desdobramento {e['completo_ate']} (lidos em {e.get('em')}); os criados ou renumerados depois podem estar sem o número novo"
    if e.get("menor_id"):
        return f"parcial: faltam os números de cerca de {max(0, e.get('menor_id', 0) - e.get('ate_id', 0))} desdobramentos, dos mais antigos"
    try:
        e = json.loads((universo.pasta_extracao() / "estado_desdobramento.json").read_text(encoding="utf-8"))
        return "extração dos números completa" if e.get("fim") else f"parcial: extração dos números em {e.get('start')} de {e.get('total')}"
    except (OSError, ValueError, AttributeError):
        return "extração dos números: situação não informada"


def _registrar_carga(c, datas, rodada, das_requisicoes=""):
    outra = das_requisicoes and das_requisicoes != rodada
    sem_painel = "totais não conferidos com o painel (dados da rodada não encontrados)" if das_requisicoes and bfontes.pagamentos_do_painel(das_requisicoes) is None else ""
    c.execute("CREATE TABLE pj_carga (base VARCHAR, data_da_base VARCHAR, linhas BIGINT, carregada_em TIMESTAMP, observacao VARCHAR)")
    agora = dt.datetime.now().replace(microsecond=0)
    for t in TABELAS:
        if t == "pj_carga":
            continue
        obs, data = "", datas.get(DE_ONDE.get(t), rodada)
        if t == "pj_desdobramento":
            com = c.execute("SELECT count(DISTINCT id_processo) FROM pj_desdobramento WHERE numero IS NOT NULL").fetchone()[0]
            obs = f"{_extracao_dos_desdobramentos()}; {com} pastas com número de desdobramento"
            data = f"números: {datas.get('desdobramentos', '?')}; mudanças pela API: {datas.get('desdobramento', '?')}"
        if t in ("pj_requisicao", "pj_pagamento", "pj_andamento") and outra:
            obs = f"a rodada {rodada} não guardou estas bases: são as de uma rodada anterior"
        if t == "pj_pagamento":
            obs = "; ".join(x for x in (obs, sem_painel, "o mesmo pagamento pode estar também em garantias, quitações e custas: não some entre tabelas") if x)
        if t == "pj_andamento":
            n = c.execute("SELECT count(*) FROM pj_andamento WHERE repetido").fetchone()[0]
            obs = "; ".join(x for x in (obs, f"{n} linhas repetidas no relatório do ProJuris, marcadas em repetido") if x)
        c.execute("INSERT INTO pj_carga VALUES (?, ?, ?, ?, ?)",
                  [t, data, c.execute(f"SELECT count(*) FROM {t}").fetchone()[0], agora, obs])


ARQ_RESULTADO = "base_projuris.json"  # na pasta da rodada
PRAZO_CARGA_S = 10 * 60  # leva 1 a 2 min; iniciada há mais que isto e sem resultado: parou no meio
ESPERA_DA_CARGA_S = 5 * 60  # o agendador não começa outra rodada com a carga no meio (memória), até este limite
DIAS_LOG = 7


def iniciar_depois_da_rodada(pasta):
    """Chamado pelo rodar_motor, com a rodada já pronta e a trava solta: carrega as tabelas pj_* em outro processo, que não
    segura a rodada nem a derruba se falhar. O resultado fica na pasta da rodada (ARQ_RESULTADO). Devolve o número do processo."""
    if str(connection.settings_dict["NAME"]).startswith("test_") or sys.argv[1:2] == ["test"]:
        return None  # o outro processo usaria o banco de verdade
    logs = Path(settings.PASTA_DADOS) / "motor" / "execucoes"
    logs.mkdir(parents=True, exist_ok=True)
    _limpar(logs)
    # sem janela: com DETACHED_PROCESS, o python do venv abre uma janela preta, e fechá-la mataria a carga
    extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {
        "start_new_session": True}
    amb = {k: v for k, v in os.environ.items() if k != "JUDHUB_TRAVA"}
    anotar_resultado(pasta.name, situacao="carregando")  # se o processo morrer, é isto que a tela encontra
    try:
        with open(logs / f"{dt.datetime.now():%Y-%m-%d_%H%M%S}_base_projuris.txt", "w", encoding="utf-8") as log:
            return subprocess.Popen([sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), "carregar_base_projuris", f"--rodada={pasta.name}"],
                                    cwd=settings.BASE_DIR, env=dict(amb, PYTHONIOENCODING="utf-8"), stdout=log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, **extra).pid
    except BaseException as e:
        anotar_resultado(pasta.name, situacao="falhou", erro=f"a carga não começou ({type(e).__name__})")
        raise


def _limpar(logs):
    """Sobras de carga interrompida (cópias das bases) de mais de 1 dia e registros de carga velhos."""
    agora = time.time()
    for p in (Path(settings.PASTA_DADOS) / "tmp").glob("base_projuris_*"):
        if p.is_dir() and agora - p.stat().st_mtime > 86400:
            shutil.rmtree(p, ignore_errors=True)
    for p in logs.glob("*_base_projuris.txt"):
        if agora - p.stat().st_mtime > DIAS_LOG * 86400:
            p.unlink(missing_ok=True)


def anotar_resultado(rodada, **dados):
    """Grava a situação da carga na pasta da rodada, para a tela Atualizar. Nunca derruba quem chama. Uma falha não apaga o
    registro de que esta mesma rodada já foi carregada (na mão, por exemplo)."""
    pasta = Path(settings.PASTA_DADOS) / "motor" / rodada
    if not pasta.is_dir() or (dados.get("situacao") == "falhou" and _resultado(pasta).get("situacao") == "carregada"):
        return
    tmp = pasta / f"{ARQ_RESULTADO}.{os.getpid()}.parcial"
    try:
        tmp.write_text(json.dumps({"quando": dt.datetime.now().isoformat(timespec="seconds"), **dados}, ensure_ascii=False), encoding="utf-8")
        for _ in range(5):  # no Windows, a página pode estar lendo o arquivo neste instante
            try:
                os.replace(tmp, pasta / ARQ_RESULTADO)
                return
            except PermissionError:
                time.sleep(0.5)
        tmp.unlink(missing_ok=True)
    except OSError:
        pass


def _resultado(pasta):
    try:
        d = json.loads((pasta / ARQ_RESULTADO).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _idade_s(d):
    try:
        return (dt.datetime.now() - dt.datetime.fromisoformat(d["quando"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return float("inf")


def carregando():
    """Uma carga começou há pouco e ainda não deu resultado?"""
    pasta = painel.ultima_rodada()
    d = _resultado(pasta) if pasta is not None else {}
    return d.get("situacao") == "carregando" and _idade_s(d) < ESPERA_DA_CARGA_S


def para_tela(pasta):
    """{situacao: carregando | carregada | falhou, erro, quando} da carga feita com esta rodada, ou None."""
    d = _resultado(pasta)
    if not d.get("situacao"):
        return None
    q = str(d.get("quando") or "")
    r = {"situacao": d["situacao"], "erro": str(d.get("erro") or ""), "quando": f"{q[8:10]}/{q[5:7]} {q[11:16]}"}
    if r["situacao"] == "carregando" and _idade_s(d) > PRAZO_CARGA_S:
        r.update(situacao="falhou", erro="a carga parou no meio")
    return r


def carregar():
    """Refaz as tabelas pj_* e devolve o resumo da conferência. Qualquer falha deixa tudo como estava."""
    import duckdb
    raiz = Path(settings.PASTA_DADOS) / "tmp"
    raiz.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="base_projuris_", dir=raiz))
    c = None
    try:
        arq, datas = arquivos(), {}
        consulta = arq["consulta"].parent.name if "consulta" in arq else "sem rodada do motor"
        for k, v in arq.items():
            if k == "guardado":
                continue
            copias = []
            for i, o in enumerate(v if isinstance(v, list) else [v]):
                datas[k] = dt.datetime.fromtimestamp(o.stat().st_mtime).isoformat(sep=" ", timespec="minutes")
                copias.append(Path(shutil.copyfile(o, tmp / f"{k}_{i}{'.jsonl.gz' if o.name.endswith('.gz') else o.suffix}")))
            arq[k] = copias if isinstance(v, list) else copias[0]
        guardado = arq.pop("guardado")
        if guardado is None and "pj_requisicao" in connection.introspection.table_names():
            with connection.cursor() as cur:
                cur.execute("SELECT count(*) FROM pj_requisicao")
                if cur.fetchone()[0]:
                    raise ConferenciaFalhou("sumiu a cópia das requisições e andamentos da rodada: as tabelas ficariam vazias")
        arq["rodada_das_requisicoes"] = (guardado or {}).get("rodada", "")
        arq["linhas_guardadas"] = (guardado or {}).get("linhas", {})
        for n, t in (("requisicao", "requisicoes_financeiras"), ("andamento", "andamentos")):
            datas[n] = f"{guardado['datas'][t]} (rodada {guardado['rodada']})" if guardado else "ainda não guardada: entra na próxima atualização do painel"
        datas["consulta"] = consulta  # a rodada de onde vieram os números, que pode não ser a do banco do dinheiro
        c = duckdb.connect(str(tmp / "base.duckdb"))
        c.execute(f"SET memory_limit='900MB'; SET threads=2; SET temp_directory='{(tmp / 'd').as_posix()}'")
        rodada = _ler_banco(c)  # solta as tabelas do banco do dinheiro antes da parte demorada
        montar(c, arq)
        _registrar_carga(c, datas, rodada, arq["rodada_das_requisicoes"])
        pg = connection.vendor == "postgresql"
        with transaction.atomic(), connection.cursor() as cur:
            if pg:
                cur.execute("SET LOCAL lock_timeout = '150s'")  # outra carga destas tabelas leva uns 90 s
                cur.execute("SET LOCAL statement_timeout = '300s'")
            _gravar(cur, c, pg, tmp)
            conf = conferir(cur, c, arq)
            if (agora := _rodada_no_banco()) != rodada:  # outra rodada trocou o banco do dinheiro: a carga dela vem em seguida
                raise ConferenciaFalhou(f"a rodada {agora} entrou no banco durante a carga da {rodada}")
            ruins = [k for k, v in conf.items() if not v["ok"]]
            if ruins:
                raise ConferenciaFalhou("não bateu: " + "; ".join(ruins), {k: conf[k] for k in ruins})
            if pg:
                for t in [*TABELAS, *RESUMOS]:
                    cur.execute(f"ANALYZE {t}")
                _trocar(cur)
        return {"rodada": rodada, "conferencia": conf}
    finally:
        if c is not None:
            c.close()
        shutil.rmtree(tmp, ignore_errors=True)

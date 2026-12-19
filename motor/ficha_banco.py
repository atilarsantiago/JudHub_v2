"""Ficha do processo pelo banco novo (tabelas pj_*, docs/BASE_PROJURIS.md): números, dinheiro e linha do tempo das pastas.

Só leitura e só campos de categoria, data, número e valor: estas tabelas não têm nome de pessoa nem texto livre. Se as tabelas não
existem ou não respondem, devolve None e a ficha usa a base de consulta da rodada, como antes."""
import datetime as dt
import logging
from collections import defaultdict

from django.db import Error, connection, transaction

log = logging.getLogger(__name__)

LIMITE = 2000  # a pasta com mais andamentos tem uns 650
GRUPOS = ("Ligado", "Ligável", "Sem ligação")
SEM_LIGACAO = GRUPOS[2]
CONFERIVEIS = ("garantia", "liberação")  # origens em que o motor escolhe lançamento por lançamento (no_motor)
ORIGENS = {"garantia": "Bloqueios e garantias", "liberação": "Liberações", "pagamento": "Pagamentos (SAP)", "quitação": "Quitações",
           "custa": "Custas e despesas", "banco": "Avisos do banco"}
# o que aparece na linha do tempo quando o valor não tem tipo
NOMES = {"garantia": "Garantia", "liberação": "Liberação", "pagamento": "Pagamento", "quitação": "Quitação", "custa": "Custa", "banco": "Aviso do banco"}


def _linhas(cur, sql, args):
    cur.execute(sql, args)
    nomes = [d[0] for d in cur.description]
    return [dict(zip(nomes, r)) for r in cur.fetchall()]


def _em(valores):
    return "(" + ", ".join(["%s"] * len(valores)) + ")"


MIN_PARTE = 5  # parte do número: com menos dígitos viria quase tudo
LIMITE_BUSCA = 200


def _preparar(cur):
    """Limites de tempo curtos e a visão travada para leitura antes das tabelas. A carga troca as visões antes das tabelas: pegar a
    visão primeiro, como ela, evita que uma espere pela outra."""
    if connection.vendor == "postgresql":
        cur.execute("SET LOCAL statement_timeout = '5s'")
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("LOCK TABLE pj_dinheiro IN ACCESS SHARE MODE")


def pastas_do_numero(digitos):
    """As pastas que têm este número (inteiro, ou parte dele) além do número atual: desdobramento, origem, número da PBL ou da
    planilha. Devolve {achados: [{pasta, numero, papel, como_ligou, exato}], cortado, parcial}, com parcial = a carga ainda não tem
    todos os números de desdobramento. None se o banco novo não responde."""
    parte = len(digitos) >= MIN_PARTE
    # alguns números estão no ProJuris sem os zeros da esquerda
    iguais = [digitos] + ([digitos.lstrip("0")] if len(digitos) == 20 and 14 <= len(digitos.lstrip("0")) < 20 else [])
    try:
        with transaction.atomic(), connection.cursor() as cur:
            _preparar(cur)
            achados = _linhas(cur, f"""SELECT p.pasta, x.numero, x.papel, x.como_ligou, (x.numero IN {_em(iguais)}) AS exato FROM pj_pasta_numero x
                JOIN pj_pasta p ON p.id_processo = x.id_processo
                WHERE (x.numero IN {_em(iguais)}{" OR x.numero LIKE %s" if parte else ""}) AND x.papel <> 'atual' AND p.pasta IS NOT NULL
                  AND (p.numero_atual IS NULL OR x.numero <> p.numero_atual)
                ORDER BY (x.numero IN {_em(iguais)}) DESC, x.numero, p.pasta,
                  CASE x.papel WHEN 'desdobramento' THEN 1 WHEN 'origem' THEN 2 ELSE 3 END, x.papel
                LIMIT {LIMITE_BUSCA}""", [*iguais, *iguais, *([f"%{digitos}%"] if parte else []), *iguais])
            obs = _linhas(cur, "SELECT observacao FROM pj_carga WHERE base = 'pj_desdobramento'", [])
    except Error as e:
        log.warning("busca sem o banco novo: %s", type(e).__name__)
        return None
    return {"achados": achados, "cortado": len(achados) >= LIMITE_BUSCA, "parcial": bool(obs) and str(obs[0]["observacao"] or "").startswith("parcial")}


def ler(chave, pastas):
    """{carregada_em, numeros, dinheiro, resumo, linha, total_da_linha, requisicoes} do processo (chave = só dígitos) e das pastas
    dele, ou None."""
    try:
        with transaction.atomic(), connection.cursor() as cur:
            _preparar(cur)
            return _ler(cur, chave, pastas)
    except Error as e:
        log.warning("ficha sem o banco novo: %s: %s", type(e).__name__, (str(e).splitlines() or [""])[0][:200])
        return None


def _ler(cur, chave, pastas):
    carga = {r["base"]: r for r in _linhas(cur, "SELECT base, data_da_base, carregada_em FROM pj_carga", [])}
    if not {"pj_pasta", "pj_banco"} <= set(carga):
        return None
    ids = [r["id_processo"] for r in _linhas(cur, f"SELECT id_processo FROM pj_pasta WHERE pasta IN {_em(pastas)}", pastas)] if pastas else []
    if len(ids) < len(set(pastas)):  # pasta mais nova que a carga: mostrar parte da história como se fosse toda enganaria
        return None
    numeros = _linhas(cur, f"""SELECT p.pasta, x.numero, x.papel, x.como_ligou, d.fase, n.qtd_pastas FROM pj_pasta_numero x JOIN pj_pasta p ON p.id_processo = x.id_processo
        LEFT JOIN pj_numero n ON n.numero = x.numero
        LEFT JOIN (SELECT id_processo, numero, min(fase) fase FROM pj_desdobramento WHERE id_processo IN {_em(ids)} GROUP BY id_processo, numero) d
          ON d.id_processo = x.id_processo AND d.numero = x.numero
        WHERE x.id_processo IN {_em(ids)} ORDER BY p.pasta, x.papel, x.numero""", ids + ids) if ids else []
    dinheiro = _linhas(cur, f"""SELECT p.pasta, d.origem, d.id_origem, d.tipo, d.data, d.data_a_conferir, d.valor, d.valor_inteiro, d.fracao, d.soma, d.motivo_fora,
        d.como_ligou, d.ligacao, d.no_motor, g.tipo AS garantia, g.classificacao, g.tipo_bloqueio, g.data AS garantia_de, g.valor AS garantia_valor,
        g.liberada, g.valor_liberado, l.valor_lancado FROM pj_dinheiro d JOIN pj_pasta p ON p.id_processo = d.id_processo
        LEFT JOIN pj_liberacao l ON d.origem = 'liberação' AND l.id_liberacao = d.id_origem
        LEFT JOIN pj_garantia g ON g.id_garantia = CASE d.origem WHEN 'garantia' THEN d.id_origem WHEN 'liberação' THEN l.id_garantia END
        WHERE d.id_processo IN {_em(ids)}""", ids) if ids else []
    # aviso do banco que traz um número deste processo e não foi ligado a nenhuma pasta
    todos = sorted({chave} | {n["numero"] for n in numeros})
    soltos = _linhas(cur, f"""SELECT '' AS pasta, 'banco' AS origem, b.id_lancamento AS id_origem, b.tipo, b.data, (b.data IS NULL OR b.data > CURRENT_DATE) AS data_a_conferir,
        b.valor, b.valor AS valor_inteiro, 1 AS fracao, b.soma, CASE WHEN b.soma THEN '' ELSE 'repete um desbloqueio' END AS motivo_fora, b.ligacao, b.soma AS no_motor
        FROM pj_banco b
        WHERE b.numero_lido IN {_em(todos)} AND NOT EXISTS (SELECT 1 FROM pj_banco_pasta p WHERE p.id_lancamento = b.id_lancamento AND p.id_processo IS NOT NULL)""", todos)
    for d in soltos:
        d["como_ligou"] = "o banco informou um número deste processo, mas o aviso não está ligado a nenhuma pasta"
    dinheiro += soltos
    andamentos = _linhas(cur, f"""SELECT p.pasta, a.data, a.realizado_em, a.realizado, a.situacao, a.data_a_conferir, e.nome FROM pj_andamento a
        JOIN pj_evento e ON e.id_evento = a.id_evento JOIN pj_pasta p ON p.id_processo = a.id_processo
        WHERE a.id_processo IN {_em(ids)} AND NOT a.repetido""", ids) if ids else []
    requisicoes = _linhas(cur, f"""SELECT p.pasta, r.tipo, r.status, r.cadastrada_em FROM pj_requisicao r JOIN pj_pasta p ON p.id_processo = r.id_processo
        WHERE r.id_processo IN {_em(ids)} ORDER BY r.cadastrada_em DESC, r.id_requisicao DESC""", ids) if ids else []
    for d in dinheiro:
        # número digitado com erro que bate com um processo: tem pasta, mas é só provável
        d["grupo"] = "Ligado" if d["ligacao"] == "ligado" else "Ligável" if d["pasta"] else SEM_LIGACAO
    dinheiro.sort(key=lambda d: (list(ORIGENS).index(d["origem"]), _dia(d["data"]), d["tipo"] or ""))
    linha = _linha_do_tempo(andamentos, dinheiro)
    return {"carregada_em": carga["pj_pasta"]["carregada_em"], "rodada": carga["pj_banco"]["data_da_base"],
            "datas": {b: carga[b]["data_da_base"] for b in ("pj_garantia", "pj_liberacao") if b in carga},
            "numeros": numeros, "dinheiro": dinheiro, "resumo": _resumo(dinheiro),
            "linha": linha[:LIMITE], "total_da_linha": len(linha), "requisicoes": requisicoes}


def _dia(v):
    """Data comparável: o PostgreSQL devolve date e o SQLite dos testes, texto. Sem data: o começo."""
    if isinstance(v, dt.datetime):
        v = v.date()
    return v.isoformat() if isinstance(v, dt.date) else str(v or "")[:10]


def _resumo(dinheiro):
    """Uma linha por origem e tipo, com quantidade e valor em cada grupo, e quanto disso o painel conta. Só o que entra em soma;
    origens não se somam. Um aviso do banco dividido entre pastas deste processo conta uma vez."""
    r = defaultdict(lambda: {g: [set(), 0] for g in (*GRUPOS, "painel")})
    for d in dinheiro:
        if d["soma"]:
            linha = r[(d["origem"], d["tipo"] or "sem tipo")]
            for g in [d["grupo"]] + (["painel"] if d["origem"] in CONFERIVEIS and d["no_motor"] else []):
                linha[g][0].add(d["id_origem"])
                linha[g][1] += d["valor"] or 0
    return [{"origem": o, "tipo": t, "grupos": {g: (len(ids), v) for g, (ids, v) in x.items()}}
            for (o, t), x in sorted(r.items(), key=lambda x: (list(ORIGENS).index(x[0][0]), x[0][1]))]


def _andamento(a):
    """Data em que aconteceu (ou a prevista, sem essa) e a situação em palavras."""
    quando, hoje = a["realizado_em"] or a["data"], dt.date.today().isoformat()
    if a["realizado"]:
        feito = "realizado"
        if a["realizado_em"] and a["data"] and _dia(a["data"]) != _dia(a["realizado_em"]):
            feito += f" (previsto para {'/'.join(reversed(_dia(a['data']).split('-')))})"
    else:  # metade do que não tem a marca é antigo: não é pendência
        feito = "a realizar" if _dia(quando) >= hoje else "sem marca de realizado"
    return {"pasta": a["pasta"], "data": quando, "o_que": "Andamento", "descricao": a["nome"], "valor": None,
            "situacao": "; ".join(x for x in (feito, a["situacao"] or "", "data a conferir" if a["data_a_conferir"] else "") if x)}


def _linha_do_tempo(andamentos, dinheiro):
    """Andamentos e dinheiro numa lista só, do mais novo para o mais antigo; sem data, no fim."""
    linha = [_andamento(a) for a in andamentos]
    linha += [{"pasta": d["pasta"], "data": d["data"], "o_que": NOMES[d["origem"]], "descricao": d["tipo"] or "sem tipo", "valor": d["valor"],
               "situacao": "; ".join(x for x in (d["grupo"] if d["origem"] == "banco" else "", "" if d["soma"] else f"não conta: {d['motivo_fora']}",
                                                 "data a conferir" if d["data_a_conferir"] else "") if x)} for d in dinheiro]
    return sorted(linha, key=lambda x: (_dia(x["data"]), x["o_que"], x["descricao"]), reverse=True)

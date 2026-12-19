"""Ficha do processo pelo banco novo (tabelas pj_*, docs/BASE_PROJURIS.md): números, dinheiro e linha do tempo das pastas.

Só leitura e só campos de categoria, data, número e valor: estas tabelas não têm nome de pessoa nem texto livre. Se as tabelas não
existem ou não respondem, devolve None e a ficha usa a base de consulta da rodada, como antes."""
import datetime as dt
from collections import defaultdict

from django.db import DatabaseError, connection, transaction

LIMITE = 2000  # a pasta com mais andamentos tem uns 650
GRUPOS = {"ligado": "Ligado", "ligado por inferência": "Ligável", "ligado pelo universo": "Ligável"}
SEM_LIGACAO = "Sem ligação"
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


def ler(chave, pastas):
    """{carregada_em, numeros, dinheiro, resumo, linha, total_da_linha, requisicoes} do processo (chave = só dígitos) e das pastas
    dele, ou None."""
    try:
        with transaction.atomic(), connection.cursor() as cur:
            if connection.vendor == "postgresql":
                cur.execute("SET LOCAL statement_timeout = '10s'")
                cur.execute("SET LOCAL lock_timeout = '3s'")  # no instante em que a carga troca as tabelas
            return _ler(cur, chave, pastas)
    except DatabaseError:
        return None


def _ler(cur, chave, pastas):
    carga = _linhas(cur, "SELECT carregada_em FROM pj_carga WHERE base = 'pj_pasta'", [])
    if not carga:
        return None
    ids = [r["id_processo"] for r in _linhas(cur, f"SELECT id_processo FROM pj_pasta WHERE pasta IN {_em(pastas)}", pastas)] if pastas else []
    if len(ids) < len(set(pastas)):  # pasta mais nova que a carga: mostrar parte da história como se fosse toda enganaria
        return None
    numeros = _linhas(cur, f"""SELECT p.pasta, x.numero, x.papel, x.como_ligou, d.fase, n.qtd_pastas FROM pj_pasta_numero x JOIN pj_pasta p ON p.id_processo = x.id_processo
        LEFT JOIN pj_numero n ON n.numero = x.numero
        LEFT JOIN (SELECT id_processo, numero, min(fase) fase FROM pj_desdobramento WHERE id_processo IN {_em(ids)} GROUP BY id_processo, numero) d
          ON d.id_processo = x.id_processo AND d.numero = x.numero
        WHERE x.id_processo IN {_em(ids)} ORDER BY p.pasta, x.papel, x.numero""", ids + ids) if ids else []
    dinheiro = _linhas(cur, f"""SELECT p.pasta, d.origem, d.tipo, d.data, d.data_a_conferir, d.valor, d.valor_inteiro, d.fracao, d.soma, d.motivo_fora, d.como_ligou,
        d.ligacao, g.classificacao, g.tipo_bloqueio FROM pj_dinheiro d JOIN pj_pasta p ON p.id_processo = d.id_processo
        LEFT JOIN pj_garantia g ON d.origem = 'garantia' AND g.id_garantia = d.id_origem WHERE d.id_processo IN {_em(ids)}""", ids) if ids else []
    # aviso do banco que traz um número deste processo e não foi ligado a nenhuma pasta
    todos = sorted({chave} | {n["numero"] for n in numeros})
    dinheiro += _linhas(cur, f"""SELECT '' AS pasta, 'banco' AS origem, b.tipo, b.data, (b.data IS NULL OR b.data > CURRENT_DATE) AS data_a_conferir, b.valor,
        b.valor AS valor_inteiro, 1 AS fracao, b.soma, CASE WHEN b.soma THEN '' ELSE 'repete um desbloqueio' END AS motivo_fora, b.como_ligou, b.ligacao,
        NULL AS classificacao, NULL AS tipo_bloqueio FROM pj_banco b
        WHERE b.numero_lido IN {_em(todos)} AND NOT EXISTS (SELECT 1 FROM pj_banco_pasta p WHERE p.id_lancamento = b.id_lancamento AND p.id_processo IS NOT NULL)""", todos)
    andamentos = _linhas(cur, f"""SELECT p.pasta, a.data, a.realizado_em, a.realizado, a.proximo, a.situacao, a.data_a_conferir, e.nome FROM pj_andamento a
        JOIN pj_evento e ON e.id_evento = a.id_evento JOIN pj_pasta p ON p.id_processo = a.id_processo
        WHERE a.id_processo IN {_em(ids)} AND NOT a.repetido""", ids) if ids else []
    requisicoes = _linhas(cur, f"""SELECT p.pasta, r.tipo, r.status, r.cadastrada_em FROM pj_requisicao r JOIN pj_pasta p ON p.id_processo = r.id_processo
        WHERE r.id_processo IN {_em(ids)} ORDER BY r.cadastrada_em DESC, r.id_requisicao DESC""", ids) if ids else []
    for d in dinheiro:
        d["grupo"] = GRUPOS.get(d["ligacao"], SEM_LIGACAO)
    dinheiro.sort(key=lambda d: (list(ORIGENS).index(d["origem"]), _dia(d["data"]), d["tipo"] or ""))
    linha = _linha_do_tempo(andamentos, dinheiro)
    return {"carregada_em": carga[0]["carregada_em"], "numeros": numeros, "dinheiro": dinheiro, "resumo": _resumo(dinheiro),
            "linha": linha[:LIMITE], "total_da_linha": len(linha), "requisicoes": requisicoes}


def _dia(v):
    """Data comparável: o PostgreSQL devolve date e o SQLite dos testes, texto. Sem data: o começo."""
    if isinstance(v, dt.datetime):
        v = v.date()
    return v.isoformat() if isinstance(v, dt.date) else str(v or "")[:10]


def _resumo(dinheiro):
    """Uma linha por origem e tipo, com quantidade e valor em cada grupo. Só o que entra em soma; origens não se somam."""
    r = defaultdict(lambda: {g: [0, 0] for g in ("Ligado", "Ligável", SEM_LIGACAO)})
    for d in dinheiro:
        if d["soma"]:
            c = r[(d["origem"], d["tipo"] or "sem tipo")][d["grupo"]]
            c[0] += 1
            c[1] += d["valor"] or 0
    return [{"origem": o, "tipo": t, "grupos": g} for (o, t), g in sorted(r.items(), key=lambda x: (list(ORIGENS).index(x[0][0]), x[0][1]))]


def _linha_do_tempo(andamentos, dinheiro):
    """Andamentos e dinheiro numa lista só, do mais novo para o mais antigo; sem data, no fim."""
    linha = [{"pasta": a["pasta"], "data": a["data"], "o_que": "Andamento", "descricao": a["nome"], "valor": None,
              "situacao": "; ".join(x for x in ("realizado" if a["realizado"] else "a realizar", a["situacao"] or "",
                                                "data a conferir" if a["data_a_conferir"] else "") if x)} for a in andamentos]
    linha += [{"pasta": d["pasta"], "data": d["data"], "o_que": NOMES[d["origem"]], "descricao": d["tipo"] or "sem tipo", "valor": d["valor"],
               "situacao": "; ".join(x for x in (d["grupo"] if d["origem"] == "banco" else "", "" if d["soma"] else f"não conta: {d['motivo_fora']}",
                                                 "data a conferir" if d["data_a_conferir"] else "") if x)} for d in dinheiro]
    return sorted(linha, key=lambda x: (_dia(x["data"]), x["o_que"], x["descricao"]), reverse=True)

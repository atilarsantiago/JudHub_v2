"""O que mudou de uma rodada do motor para a outra, para as telas "Atualizar os dados" e "Painel gerencial".

Os números saem do banco do dinheiro (motor/banco_dinheiro.py): retrato antes e depois da troca das tabelas da rodada. Só
totais, nunca dado de processo. Fica em mudancas.json na pasta da rodada; sem ele (o banco não foi carregado), a tela não
mostra a comparação."""
import datetime as dt
import json

from django.db import DatabaseError, connection, transaction

ARQ = "mudancas.json"
# nome na tela -> tipos de dados_dinheiro
DINHEIRO = [("Bloqueios", ("bloqueio",)), ("Transferências para depósito judicial (DJO)", ("DJO de bloqueio", "DJO sem bloqueio antes")),
            ("Desbloqueios", ("excesso", "desbloqueado")), ("Resgates", ("resgatado",)),
            ("Pagamentos ao adverso (despesamento)", ("despesamento",)),
            ("Garantias no ProJuris", ("garantia ProJuris",)), ("Liberações no ProJuris", ("liberação ProJuris",))]


def retrato():
    """Totais da rodada que está no banco agora, ou None (banco ainda sem rodada)."""
    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("SELECT rodada, bases FROM dados_rodada")
            linha = cur.fetchone()
            if linha is None:
                return None
            r = {"rodada": linha[0], "bases": json.loads(linha[1] or "{}")}
            cur.execute("SELECT count(*), sum(CASE WHEN desfecho <> 'Nenhum registro' THEN 1 ELSE 0 END) FROM dados_liminar")
            n, com = cur.fetchone()
            r["liminares"], r["com_desfecho"] = int(n), int(com or 0)
            cur.execute("SELECT count(*) FROM dados_processo")
            r["processos"] = int(cur.fetchone()[0])
            cur.execute("SELECT tipo, count(*), sum(valor) FROM dados_dinheiro WHERE soma GROUP BY tipo")
            r["dinheiro"] = {t: [int(q), round(float(v or 0), 2)] for t, q, v in cur.fetchall()}
            return r
    except (DatabaseError, ValueError, TypeError):
        return None


def gravar(pasta, antes, depois):
    if depois is not None:
        (pasta / ARQ).write_text(json.dumps({"antes": antes, "depois": depois}, ensure_ascii=False), encoding="utf-8")


def _num(v, casas=0):
    return f"{v:,.{casas}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _dif(v, casas=0):
    return "sem mudança" if round(v, casas) == 0 else ("+" if v > 0 else "−") + _num(abs(v), casas)


def _hora(rodada):
    try:
        return dt.datetime.strptime(rodada[:17], "%Y-%m-%d_%H%M%S")
    except (TypeError, ValueError):
        return None


def _data(v):
    try:
        return dt.date.fromisoformat(str(v)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(v or "?")


def para_tela(pasta):
    """{"anterior": quando começou a rodada comparada, "linhas": [...], "bases": [...], "mudou": bool} ou None."""
    try:
        d = json.loads((pasta / ARQ).read_text(encoding="utf-8"))
        a, b = d["antes"], d["depois"]
        if not a or not b or a["rodada"] == b["rodada"]:
            return None
        linhas = [{"nome": nome, "agora": _num(b[k]), "dif": _dif(b[k] - a[k]), "mudou": b[k] != a[k]}
                  for nome, k in (("Liminares", "liminares"), ("Liminares com desfecho", "com_desfecho"), ("Processos", "processos"))]
        for nome, tipos in DINHEIRO:
            q0, v0, q1, v1 = (sum(x["dinheiro"].get(t, [0, 0])[i] for t in tipos) for x, i in ((a, 0), (a, 1), (b, 0), (b, 1)))
            linhas.append({"nome": nome, "agora": f"{_num(q1)} · R$ {_num(v1 / 1e6, 2)} mi", "mudou": q1 != q0 or round(v1 - v0, 2) != 0,
                           "dif": f"{_dif(q1 - q0)} · R$ {_dif(v1 - v0, 2)}" if q1 != q0 or round(v1 - v0, 2) else "sem mudança"})
        bases = [{"nome": k, "agora": _data(v), "antes": _data(a["bases"].get(k)), "mudou": v != a["bases"].get(k)}
                 for k, v in sorted(b["bases"].items())]
        return {"anterior": _hora(a["rodada"]), "linhas": linhas, "bases": bases,
                "mudou": any(x["mudou"] for x in linhas + bases)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return None

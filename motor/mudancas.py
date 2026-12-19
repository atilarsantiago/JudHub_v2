"""O que mudou de uma rodada do motor para a outra, para as telas "Atualizar os dados" e "Painel gerencial".

Os números saem do banco do dinheiro (motor/banco_dinheiro.py): retrato antes e depois da troca das tabelas da rodada, com
os mesmos filtros dos totais do painel (docs/DADOS.md). Só totais, nunca dado de processo. Fica em mudancas.json na pasta
da rodada; sem ele (o banco não foi carregado), a tela não mostra a comparação."""
import datetime as dt
import json

from django.db import connection, transaction

from . import painel

ARQ = "mudancas.json"
# nome na tela -> filtro em dados_dinheiro
BASES = [("ProJuris (andamentos)", "projuris/andamentos"), ("ProJuris (processos)", "projuris/processos"),
         ("ProJuris (garantias)", "projuris/garantias"), ("ProJuris (liberações)", "projuris/liberacoes"),
         ("ProJuris (requisições)", "projuris/requisicoes"), ("ProJuris (requisições financeiras)", "projuris/requisicoes_financeiras"),
         ("PBL", "pbl/liminares"), ("planilha da Judicialização", "planilha"), ("Deliberação da alta gestão", "deliberacao")]
LIB = "fonte = 'ProJuris (liberações)' AND NOT condenacao"
DINHEIRO = [
    ("Bloqueios", "tipo = 'bloqueio'"),
    ("Depósitos judiciais (DJO)", "tipo IN ('DJO de bloqueio', 'DJO sem bloqueio antes')"),
    ("Desbloqueios (com o excesso)", "tipo IN ('excesso', 'desbloqueado')"),
    ("Resgates", "tipo = 'resgatado'"),
    ("Pagamentos ao adverso (despesamento, com a baixa contábil)", "tipo = 'despesamento'"),
    ("Garantias de liminar no ProJuris, desde 2022", "tipo = 'garantia ProJuris' AND NOT condenacao AND ano >= 2022"),
    ("Liberações de liminar no ProJuris (com o despesamento)", LIB),
]


def retrato():
    """Totais da rodada que está no banco agora, ou None (banco sem rodada, ocupado ou fora). Nunca prende a rodada."""
    try:
        with transaction.atomic(), connection.cursor() as cur:
            if connection.vendor == "postgresql":
                cur.execute("SET LOCAL lock_timeout = '5s'")
                cur.execute("SET LOCAL statement_timeout = '30s'")
            cur.execute("SELECT rodada FROM dados_rodada")
            linha = cur.fetchone()
            if linha is None:
                return None
            r = {"rodada": linha[0]}
            cur.execute("SELECT count(*), sum(CASE WHEN desfecho <> 'Nenhum registro' THEN 1 ELSE 0 END) FROM dados_liminar")
            n, com = cur.fetchone()
            r["liminares"], r["com_desfecho"] = int(n), int(com or 0)
            cur.execute("SELECT count(*) FROM dados_processo")
            r["processos"] = int(cur.fetchone()[0])
            cur.execute("SELECT " + ", ".join(
                f"sum(CASE WHEN {f} THEN 1 ELSE 0 END), sum(CASE WHEN {f} THEN valor ELSE 0 END)" for _, f in DINHEIRO)
                + " FROM dados_dinheiro WHERE soma")
            v = cur.fetchone()
            r["dinheiro"] = {nome: [int(v[2 * i] or 0), round(float(v[2 * i + 1] or 0), 2)] for i, (nome, _) in enumerate(DINHEIRO)}
            return r
    except Exception:  # só a comparação da tela: a rodada e a carga do banco seguem
        return None


def gravar(pasta, antes, depois):
    """Guarda os dois retratos, com a hora do painel e as datas das bases de cada rodada (as mesmas que as telas mostram)."""
    if depois is None:
        return
    for r in (antes, depois):
        if r:
            try:
                s = painel.resumo(pasta.parent / r["rodada"])
            except (OSError, ValueError):  # a pasta da rodada anterior já saiu: compara os totais, sem as datas
                s = {}
            b = s.get("resumo_do_motor", {}).get("bases", {})
            r["concluida"] = s.get("concluida_em", "")
            r["bases"] = [[n, "/".join(reversed(b[k].split("-")))] for n, k in BASES if b.get(k)]
    (pasta / ARQ).write_text(json.dumps({"antes": antes, "depois": depois}, ensure_ascii=False), encoding="utf-8")


def _num(v, casas=0):
    return f"{v:,.{casas}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _dif(v, casas=0):
    return "sem mudança" if round(v, casas) == 0 else ("+" if v > 0 else "−") + _num(abs(v), casas)


def para_tela(pasta):
    """{"anterior": hora do painel comparado, "linhas": [...], "bases": [...], "mudou": bool} ou None."""
    try:
        d = json.loads((pasta / ARQ).read_text(encoding="utf-8"))
        a, b = d["antes"], d["depois"]
        if not a or not b or a["rodada"] == b["rodada"]:
            return None
        linhas = [{"nome": nome, "agora": _num(b[k]), "dif": _dif(b[k] - a[k]), "mudou": b[k] != a[k]}
                  for nome, k in (("Liminares", "liminares"), ("Liminares com desfecho", "com_desfecho"),
                                  ("Processos nas bases", "processos"))]
        for nome, (q1, v1) in b["dinheiro"].items():
            q0, v0 = a["dinheiro"][nome]
            mudou = q1 != q0 or round(v1 - v0, 2) != 0
            linhas.append({"nome": nome, "agora": f"{_num(q1)} · R$ {_num(v1 / 1e6, 2)} mi", "mudou": mudou,
                           "dif": f"{_dif(q1 - q0)} · R$ {_dif(v1 - v0, 2)}" if mudou else "sem mudança"})
        antes = dict(a["bases"])
        bases = [{"nome": n, "agora": v, "antes": antes.get(n, "?"), "mudou": n in antes and v != antes[n]} for n, v in b["bases"]]
        return {"anterior": dt.datetime.fromisoformat(a["concluida"]) if a["concluida"] else None, "linhas": linhas,
                "bases": bases, "mudou": any(x["mudou"] for x in linhas + bases)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        return None

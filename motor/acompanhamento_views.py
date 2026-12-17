"""Tela "Acompanhamento da Judicialização" e o filtro geral de período.

Quem vê o quê (conferido no servidor, inclusive no HTML baixado):
- contas.ver_paineis: a tela, com totais;
- contas.ver_equipe: nomes de responsáveis e analistas (Gestão não tem, por padrão);
- contas.ver_dados_pessoais: listas de processos (número do processo) e link para a ficha;
- Baixar HTML: contas.exportar; nomes e números de processo só vão no arquivo com contas.exportar_com_nomes também.
"""
import functools
import json
from pathlib import Path

import pandas as pd
from django.contrib.auth.decorators import permission_required
from django.http import HttpResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.cache import never_cache

from auditoria.models import RegistroAuditoria, registrar

from . import acompanhamento as acomp
from . import pbl_diarios
from . import painel
from .models import AcompanhamentoRodada, Fonte

PRIMEIRO_ANO = 2022
LISTA_MAX = 200
NOMES_ABA = {"DISTRIBUICAO": "Distribuição", "MEDPREV": "Medprev", "CIRURGIA": "Cirurgia", "HOMECARE": "Homecare",
             "TEA": "TEA", "HOTLINE": "Hotline", "ONCOLOGIA": "Oncologia", "GERAL": "Geral", "CAMPANHAS": "Campanhas",
             "NAO_ASSISTENCIAL": "Não assistencial", "KANBAN": "Só no Kanban", "ACERVO": "Só no Acervo"}


# ---- filtro geral de período (fica na sessão e vale para as telas que conseguem seguir) --------------------------------

def opcoes_periodo():
    ano = timezone.localdate().year
    return [("desde2022", f"Desde {PRIMEIRO_ANO}")] + [(str(a), str(a)) for a in range(ano, PRIMEIRO_ANO - 1, -1)]


def periodo(request):
    """Período escolhido (GET ?periodo=, guardado na sessão). Padrão: desde 2022."""
    validos = {k for k, _ in opcoes_periodo()}
    p = request.GET.get("periodo")
    if p in validos:
        request.session["periodo"] = p
    p = request.session.get("periodo", "desde2022")
    return p if p in validos else "desde2022"


def rotulo_periodo(p):
    return dict(opcoes_periodo()).get(p, f"Desde {PRIMEIRO_ANO}")


def filtrar(df, p, coluna="dlim"):
    """Processos do período pela data da liminar. 'Desde 2022' inclui os sem data (ex.: só no Kanban/Acervo); um ano
    só os com data naquele ano. Devolve (filtrado, notas)."""
    d = pd.to_datetime(df[coluna], errors="coerce")
    sem = d.isna()
    antes = d.dt.year < PRIMEIRO_ANO
    if p == "desde2022":
        m = sem | ~antes
        futuro = d.dt.year > timezone.localdate().year
        notas = {"sem_data_incluidos": int(sem.sum()), "antes_de_2022_fora": int(antes.sum()),
                 "futuro_incluidos": int(futuro.sum())}
    else:
        m = d.dt.year == int(p)
        notas = {"sem_data_fora": int(sem.sum())}
    return df[m.fillna(False)], notas


# ---- dados da rodada ---------------------------------------------------------------------------------------------------

def rodada_com_acompanhamento(nome=None):
    pasta = painel.rodada_pedida(nome)
    # o acompanhamento.json é gravado por último: sem ele, a montagem não terminou
    if pasta is None or not (pasta / acomp.ARQ_RESUMO).is_file() or not (pasta / acomp.ARQ).is_file():
        return pasta, False
    return pasta, True


@functools.lru_cache(maxsize=4)
def _ler(pasta_str, mtime, mtime_resumo):
    pasta = Path(pasta_str)
    r = pd.read_parquet(pasta / acomp.ARQ)
    m = pd.read_parquet(pasta / acomp.ARQ_MUDANCAS) if (pasta / acomp.ARQ_MUDANCAS).is_file() else None
    info = json.loads((pasta / acomp.ARQ_RESUMO).read_text(encoding="utf-8"))
    return r, m, info


def ler(pasta):
    """(retrato, mudanças, resumo) da rodada, ou None se os arquivos estiverem ilegíveis (a tela diz que não tem)."""
    try:
        return _ler(str(pasta), (pasta / acomp.ARQ).stat().st_mtime_ns, (pasta / acomp.ARQ_RESUMO).stat().st_mtime_ns)
    except Exception:
        return None


def _br(d):
    return d.strftime("%d/%m/%Y") if d is not None and not pd.isna(d) else ""


def _pct(a, b):
    return f"{100 * a / b:.0f}%" if b else "—"


MINIMO_PROCESSOS = 5


def _sem_texto_raro(f):
    """Para quem não vê dados de processos (e no arquivo sem nomes): setor, etapa e pendência que aparecem em menos de
    MINIMO_PROCESSOS processos viram "Outro" (texto digitado na planilha pode ter nome de pessoa). Setores da tabela do
    motor ficam sempre."""
    conhecidos = set(acomp.constantes_do_motor()[0].values()) | {"CONCLUÍDO", "SEM INFORMAÇÃO"}
    f = f.copy()
    for col, outro, fixos in (("s", "OUTRO SETOR", conhecidos), ("etapa", "Outra etapa", set()),
                              ("pend", "Outro (texto livre)", set())):
        n = f.groupby(col)["k"].nunique()
        raros = set(n[n < MINIMO_PROCESSOS].index) - fixos
        if raros:
            f[col] = f[col].where(~f[col].isin(raros), outro)
    return f


def calcular(r, mud, info, p, ver_equipe, ver_processos):
    """Tudo o que a tela mostra, já filtrado e com o que cada perfil pode ver."""
    f, notas = filtrar(r, p)
    if not ver_processos:
        f = _sem_texto_raro(f)
    ab = ~f.conc
    cartoes = [
        ("Processos na planilha", len(f), ""),
        ("Concluídos", int(f.conc.sum()), _pct(int(f.conc.sum()), len(f))),
        ("Em aberto", int(ab.sum()), ""),
        ("Em aberto já distribuídos", int((ab & f.dist).sum()), _pct(int((ab & f.dist).sum()), int(ab.sum()))),
        ("Em aberto sem distribuição", int((ab & ~f.dist).sum()), ""),
        ("Em aberto sem responsável pelo monitoramento", int((ab & f.rmon.isna()).sum()), ""),
        ("Concluídos marcados como cadastrados no ProJuris", int((f.conc & f.cad_pj).sum()),
         _pct(int((f.conc & f.cad_pj).sum()), int(f.conc.sum()))),
    ]
    # por esteira (aba da planilha onde o processo está por último)
    por_aba = []
    ordem = [a[8:].upper() for a in acomp.constantes_do_motor()[1]] + list(acomp.ESTEIRAS_FORA)
    for aba, g in sorted(f.groupby("aba"), key=lambda x: (ordem.index(x[0]) if x[0] in ordem else 99, x[0])):
        a = ~g.conc
        por_aba.append({"aba": NOMES_ABA.get(aba, aba.title()), "n": len(g), "conc": int(g.conc.sum()), "ab": int(a.sum()),
                        "dist": int((a & g.dist).sum()), "sem_dist": int((a & ~g.dist).sum()),
                        "pct": _pct(int(g.conc.sum()), len(g))})
    # por setor (em aberto), como no painel
    por_setor = []
    for s, g in f[ab].groupby("s"):
        pend = g.pend.fillna("Sem informação").value_counts().head(3)
        por_setor.append({"setor": s, "ab": len(g), "velho": _br(g.dinp.min()), "dist": int(g.dist.sum()),
                          "sem_resp": int(g.rmon.isna().sum()), "pend": ", ".join(f"{k} ({v})" for k, v in pend.items())})
    por_setor.sort(key=lambda x: -x["ab"])
    por_etapa = [{"etapa": e, "n": len(g), "ab": int((~g.conc).sum())}
                 for e, g in f[f.etapa.notna()].groupby("etapa")]
    # cadastro e divergências entre a planilha, o ProJuris e a PBL
    criterios = [
        ("Concluídos sem a marca de cadastrado no ProJuris", f.conc & ~f.cad_pj),
        ("Marcados como cadastrados no ProJuris, mas o processo não está na base do ProJuris", f.cad_pj & ~f.pj),
        ("Em aberto e fora da base do ProJuris", ab & ~f.pj),
        ("Em aberto e fora da base da PBL", ab & ~f.pbl),
        ("… desses, já aparecem nos relatórios diários da PBL (chegaram depois da extração completa)",
         ab & ~f.pbl & f.k.isin(_chaves_pbl_diarios())),
        ("Concluídos com data de conclusão em branco", f.conc & ~f.tem_conc),
        ("Com data de conclusão, mas o setor não diz Jurídico/Concluído", ~f.conc & f.tem_conc),
    ]
    divergencias = [{"nome": n, "n": int(m.sum()),
                     "processos": sorted(f.k[m])[:LISTA_MAX] if ver_processos else []} for n, m in criterios]
    pessoas = None
    if ver_equipe:
        def tabela(col, g):
            x = g[g[col].notna()]
            out = [{"nome": nome, "n": len(h), "ab": int((~h.conc).sum()), "conc": int(h.conc.sum()),
                    "cad": int(h.cad_pj.sum())} for nome, h in x.groupby(col)]
            return sorted(out, key=lambda z: (-z["ab"], -z["n"]))[:60]
        pessoas = {"monitoramento": tabela("rmon", f), "distribuicao": tabela("rdist", f), "qualidade": tabela("ajc", f)}
    # mudanças desde a rodada anterior
    mudancas = None
    if mud is not None and info.get("anterior"):
        mf, _ = filtrar(mud, p)
        mudancas = []
        for t, nome in acomp.TIPOS_MUDANCA.items():
            x = mf[mf.tipo == t]
            mudancas.append({"tipo": t, "nome": nome, "n": len(x),
                             "itens": x.sort_values("k").head(LISTA_MAX).to_dict("records") if ver_processos else []})
    return {"cartoes": cartoes, "por_aba": por_aba, "por_setor": por_setor, "por_etapa": por_etapa,
            "divergencias": divergencias, "pessoas": pessoas, "mudancas": mudancas, "notas": notas}


def _chaves_pbl_diarios():
    try:
        return pbl_diarios.chaves()
    except Exception:  # base dos relatórios diários ilegível: o acompanhamento segue sem essa linha
        return set()


def _contexto(request, export=False):
    pasta, tem = rodada_com_acompanhamento(request.GET.get("rodada"))
    p = periodo(request)
    u = request.user
    ver_equipe = u.has_perm("contas.ver_equipe")
    ver_processos = u.has_perm("contas.ver_dados_pessoais")
    if export and not u.has_perm("contas.exportar_com_nomes"):
        ver_equipe = ver_processos = False  # arquivo que sai do JudHub: nomes e processos só com exportar_com_nomes
    ctx = {"periodo": p, "rotulo_periodo": rotulo_periodo(p), "opcoes": opcoes_periodo(), "export": export,
           "ver_equipe": ver_equipe, "ver_processos": ver_processos, "rodada": pasta.name if pasta else None,
           "tem": tem, "fontes": Fonte.objects.filter(ativa=True).order_by("nome"),
           "historico": AcompanhamentoRodada.objects.all()[:30], "agora": timezone.localtime()}
    lido = ler(pasta) if tem else None
    if lido is None:
        ctx["tem"] = False
    else:
        r, mud, info = lido
        try:
            ctx.update(info=info, **calcular(r, mud, info, p, ver_equipe, ver_processos))
        except Exception:  # a tela mostra "sem acompanhamento" em vez de erro
            ctx["tem"] = False
    return ctx


@never_cache
@permission_required("contas.ver_paineis", raise_exception=True)
def acompanhamento(request):
    return render(request, "motor/acompanhamento.html", _contexto(request))


@never_cache
@permission_required("contas.ver_paineis", raise_exception=True)
@permission_required("contas.exportar", raise_exception=True)
def acompanhamento_baixar(request):
    ctx = _contexto(request, export=True)
    html = render_to_string("motor/acompanhamento_export.html", ctx, request=request)
    nome = f"Acompanhamento da Judicialização - {ctx['rotulo_periodo']} - {timezone.localtime():%Y-%m-%d %H%M}.html"
    resposta = HttpResponse(html, content_type="text/html; charset=utf-8")
    resposta["Content-Disposition"] = f"attachment; filename*=UTF-8''{_url(nome)}"
    registrar(request, RegistroAuditoria.Evento.EXPORTACAO, relatorio="acompanhamento da Judicialização",
              periodo=ctx["periodo"], rodada=ctx["rodada"], com_nomes=ctx["ver_equipe"], com_processos=ctx["ver_processos"])
    return resposta


def _url(s):
    from urllib.parse import quote
    return quote(s)


def resumo_para_inicio(request):
    """Números principais e fontes, para a página inicial (com o período escolhido)."""
    pasta, tem = rodada_com_acompanhamento()
    p = periodo(request)
    out = {"rotulo_periodo": rotulo_periodo(p), "fontes": Fonte.objects.filter(ativa=True).order_by("nome")}
    lido = ler(pasta) if tem else None
    if lido is not None:
        r, mud, info = lido
        f, _ = filtrar(r, p)
        out.update(tem=True, processos=len(f), concluidos=int(f.conc.sum()), em_aberto=int((~f.conc).sum()),
                   sem_distribuicao=int(((~f.conc) & ~f.dist).sum()), conferencia_ok=info.get("conferencia", {}).get("ok"),
                   data_planilha=info.get("datas", {}).get("esteira_geral", ""),
                   mudancas=sum((info.get("mudancas") or {}).values()) if info.get("anterior") else None)
    return out

"""Tela "Novas na PBL (relatórios diários)": liminares e bloqueios que chegaram depois da extração completa da PBL.
Números à parte: não entram no painel gerencial. Número do processo só para quem pode ver dados pessoais."""
from django.contrib.auth.decorators import permission_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache

from . import pbl_diarios
from .models import Fonte


@never_cache
@permission_required("contas.ver_paineis", raise_exception=True)
def novas(request):
    ver = request.user.has_perm("contas.ver_dados_pessoais")
    try:
        r = pbl_diarios.resumo(com_lista=ver)
        erro = None
    except Exception as e:  # base ilegível: a tela avisa em vez de dar erro
        r, erro = None, type(e).__name__
    return render(request, "motor/pbl_diarios.html", {
        "r": r, "erro": erro, "ver_processos": ver,
        "fonte": Fonte.objects.filter(formato=Fonte.Formato.DIARIOS).order_by("-ativa", "nome").first()})

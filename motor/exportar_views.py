"""Tela "Exportar bases" (só Administrador: permissão exportar_bases). Com dados pessoais exige também ver_dados_pessoais e
exportar_com_nomes, no pedido e de novo na hora de baixar. Pedido e download vão para o registro de auditoria, sem dados."""
from django.contrib.auth.decorators import permission_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache

from auditoria.models import RegistroAuditoria, registrar

from . import exportar as ex
from .models import Exportacao

so_administrador = permission_required("contas.exportar_bases", raise_exception=True)


def _pode_pessoais(u):
    return u.has_perm("contas.ver_dados_pessoais") and u.has_perm("contas.exportar_com_nomes")


@never_cache
@so_administrador
def exportar(request):
    aviso = None
    if request.method == "POST":
        tipo, com = request.POST.get("tipo"), request.POST.get("pessoais") == "com"
        if tipo not in Exportacao.Tipo.values or request.POST.get("pessoais") not in ("com", "sem"):
            aviso = "Escolha o que exportar e se vai com ou sem dados pessoais."
        elif com and not _pode_pessoais(request.user):
            raise PermissionDenied("Seu perfil não pode exportar dados pessoais.")
        else:
            try:
                e = ex.pedir(tipo, com, request.user)
                registrar(request, RegistroAuditoria.Evento.EXPORTACAO, relatorio="bases", acao="pediu", tipo=tipo,
                          com_dados_pessoais=com, pedido=e.pk)
                return redirect("motor:exportar")
            except ex.JaExportando as e:
                aviso = str(e)
            except OSError:
                aviso = "Não consegui iniciar a exportação. Tente de novo."
    ex.marcar_paradas()
    ex.limpar_vencidos()
    lista = list(Exportacao.objects.all()[:20])
    for e in lista:
        e.tem_arquivo = e.situacao == "pronta" and ex.caminho(e) is not None
        e.pode_baixar = e.tem_arquivo and (not e.com_pessoais or _pode_pessoais(request.user))
    return render(request, "motor/exportar.html", {
        "aviso": aviso, "lista": lista, "pode_pessoais": _pode_pessoais(request.user), "dias": ex.DIAS_GUARDADOS,
        "andamento": next((e for e in lista if e.situacao in ("fila", "gerando")), None)})


@never_cache
@so_administrador
def baixar(request, pk):
    e = get_object_or_404(Exportacao, pk=pk, situacao="pronta")
    if e.com_pessoais and not _pode_pessoais(request.user):
        raise PermissionDenied("Seu perfil não pode baixar dados pessoais.")
    arq = ex.caminho(e)
    if arq is None:
        raise Http404("O arquivo não está mais guardado. Gere de novo.")
    resposta = FileResponse(open(arq, "rb"), as_attachment=True, filename=arq.name, content_type="application/zip")
    registrar(request, RegistroAuditoria.Evento.EXPORTACAO, relatorio="bases", acao="baixou", tipo=e.tipo,
              com_dados_pessoais=e.com_pessoais, pedido=e.pk, tabelas=[t["nome"] for t in e.tabelas])
    return resposta

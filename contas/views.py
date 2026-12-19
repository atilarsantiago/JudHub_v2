from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import PermissionDenied
from django.conf import settings
from django.shortcuts import redirect, render, resolve_url
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme

from auditoria.models import RegistroAuditoria, registrar

from .models import TentativasLogin

MSG_BLOQUEIO = "Muitas senhas erradas seguidas. Tente de novo em alguns minutos."


@method_decorator(login_not_required, name="dispatch")
class Entrar(auth_views.LoginView):
    template_name = "contas/entrar.html"
    redirect_authenticated_user = True

    def get_success_url(self):
        # um "next" apontando para a própria tela de login faria o Django acusar loop (erro 500)
        url = super().get_success_url()
        if url.split("?")[0] == self.request.path:
            return resolve_url(settings.LOGIN_REDIRECT_URL)
        return url

    def post(self, request, *args, **kwargs):
        digitado = request.POST.get("username", "")
        tentativas = TentativasLogin.de(digitado)
        if tentativas.bloqueado():
            registrar(request, RegistroAuditoria.Evento.LOGIN_FALHOU, usuario_nome=digitado,
                      motivo="tentativa durante bloqueio")
            form = self.get_form()
            form.add_error(None, MSG_BLOQUEIO)
            return self.form_invalid(form)
        resposta = super().post(request, *args, **kwargs)
        if request.user.is_authenticated:
            TentativasLogin.limpar(digitado)
        elif tentativas.registrar_falha():
            registrar(request, RegistroAuditoria.Evento.BLOQUEIO, usuario_nome=digitado)
            messages.error(request, MSG_BLOQUEIO)
        return resposta


class Sair(auth_views.LogoutView):
    pass


@login_not_required
def entrar_administracao(request):
    """Entrada da administração: quem não entrou vai para a tela de login (com bloqueio de tentativas).
    Quem já entrou e caiu aqui não tem acesso à administração: recebe 403 em vez de voltar ao login em loop."""
    if request.user.is_authenticated:
        if not request.user.is_staff:
            raise PermissionDenied("Seu perfil não dá acesso à administração.")
        destino = request.GET.get("next", "")
        if not url_has_allowed_host_and_scheme(destino, allowed_hosts={request.get_host()},
                                               require_https=request.is_secure()):
            destino = reverse("admin:index")
        return redirect(destino)
    destino = redirect("contas:entrar")
    if request.META.get("QUERY_STRING"):
        destino["Location"] += "?" + request.META["QUERY_STRING"]
    return destino


def inicio(request):
    perfis = list(request.user.groups.values_list("name", flat=True))
    from motor.acompanhamento_views import resumo_para_inicio
    from motor.views import andamento_agora, situacao_dos_dados
    from .models import SenhaProvisoria
    acomp = None
    if request.user.has_perm("contas.ver_paineis"):
        try:
            acomp = resumo_para_inicio(request)
        except Exception:  # a página inicial abre mesmo se o acompanhamento da rodada estiver ilegível
            acomp = None
    return render(request, "inicio.html", {"perfis": perfis, "dados": situacao_dos_dados(), "acomp": acomp, "andamento": andamento_agora(),
                                           "senha_provisoria": SenhaProvisoria.tem(request.user)})

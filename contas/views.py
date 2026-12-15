from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_not_required
from django.shortcuts import render
from django.utils.decorators import method_decorator

from auditoria.models import RegistroAuditoria, registrar

from .models import TentativasLogin

MSG_BLOQUEIO = "Muitas senhas erradas seguidas. Tente de novo em alguns minutos."


@method_decorator(login_not_required, name="dispatch")
class Entrar(auth_views.LoginView):
    template_name = "contas/entrar.html"
    redirect_authenticated_user = True

    def post(self, request, *args, **kwargs):
        digitado = request.POST.get("username", "")
        tentativas = TentativasLogin.de(digitado)
        if tentativas.bloqueado():
            registrar(request, RegistroAuditoria.Evento.SENHA_ERRADA, usuario_nome=digitado,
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


def inicio(request):
    perfis = list(request.user.groups.values_list("name", flat=True))
    return render(request, "inicio.html", {"perfis": perfis})

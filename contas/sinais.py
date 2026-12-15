from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from auditoria.models import RegistroAuditoria, registrar


@receiver(user_logged_in)
def ao_entrar(sender, request, user, **kwargs):
    registrar(request, RegistroAuditoria.Evento.ENTRADA, usuario=user)


@receiver(user_logged_out)
def ao_sair(sender, request, user, **kwargs):
    if user is not None:
        registrar(request, RegistroAuditoria.Evento.SAIDA, usuario=user)


@receiver(user_login_failed)
def ao_errar_senha(sender, credentials, request=None, **kwargs):
    registrar(request, RegistroAuditoria.Evento.SENHA_ERRADA, usuario_nome=str(credentials.get("username", "")))

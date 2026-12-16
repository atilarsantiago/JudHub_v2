"""Registro de auditoria: só o que importa, e ninguém altera ou apaga pela aplicação."""
import ipaddress

from django.conf import settings
from django.db import models


class RegistroImutavel(Exception):
    pass


class _ConsultaSoLeitura(models.QuerySet):
    def update(self, **kwargs):
        raise RegistroImutavel("O registro de auditoria não pode ser alterado.")

    def delete(self):
        raise RegistroImutavel("O registro de auditoria não pode ser apagado.")


class RegistroAuditoria(models.Model):
    class Evento(models.TextChoices):
        ENTRADA = "entrada", "Entrada"
        LOGIN_FALHOU = "senha_errada", "Senha errada"
        BLOQUEIO = "bloqueio", "Usuário bloqueado por tentativas"
        SAIDA = "saida", "Saída"
        BUSCA = "busca", "Busca de processo"
        FICHA = "ficha", "Ficha de processo aberta"
        EXPORTACAO = "exportacao", "Exportação de relatório"
        CARGA = "carga", "Carga de base"
        RODADA_MOTOR = "rodada_motor", "Rodada do motor"
        USUARIO_PERFIL = "usuario_perfil", "Mudança de usuário ou perfil"
        FONTE = "fonte", "Mudança de fonte de dados"

    quando = models.DateTimeField(auto_now_add=True, db_index=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="+")
    usuario_nome = models.CharField("usuário", max_length=150, db_index=True)  # guardado em texto: fica mesmo se o usuário sumir
    evento = models.CharField(max_length=20, choices=Evento.choices, db_index=True)
    detalhe = models.JSONField(default=dict, blank=True)
    origem_ip = models.GenericIPAddressField(null=True, blank=True)
    externo = models.BooleanField(default=False, help_text="Acesso de fora da rede da empresa")

    objects = _ConsultaSoLeitura.as_manager()

    class Meta:
        ordering = ["-quando"]
        verbose_name = "registro de auditoria"
        verbose_name_plural = "registros de auditoria"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise RegistroImutavel("O registro de auditoria não pode ser alterado.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RegistroImutavel("O registro de auditoria não pode ser apagado.")

    def __str__(self):
        return f"{self.quando:%d/%m/%Y %H:%M} {self.usuario_nome} {self.get_evento_display()}"


def ip_da_requisicao(request):
    if request is None:
        return None
    # Atrás do intermediário de publicação (fase 2), o IP real vem no cabeçalho X-Forwarded-For
    if getattr(settings, "SECURE_PROXY_SSL_HEADER", None):
        encaminhado = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if encaminhado:
            return encaminhado.split(",")[-1].strip()  # o último é o que o intermediário de confiança acrescentou
    return request.META.get("REMOTE_ADDR")


def eh_externo(ip):
    if not ip:
        return False
    try:
        end = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return not (end.is_private or end.is_loopback)


def registrar(request, evento, usuario=None, usuario_nome=None, **detalhe):
    """Grava um evento. Uso: registrar(request, RegistroAuditoria.Evento.BUSCA, termo='0001234-...')."""
    if usuario is None and request is not None and getattr(request, "user", None) is not None \
            and request.user.is_authenticated:
        usuario = request.user
    nome = usuario_nome or (usuario.get_username() if usuario is not None else "")
    ip = ip_da_requisicao(request)
    return RegistroAuditoria.objects.create(
        usuario=usuario, usuario_nome=nome[:150], evento=evento, detalhe=detalhe,
        origem_ip=ip, externo=eh_externo(ip),
    )

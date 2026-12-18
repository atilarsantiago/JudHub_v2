import unicodedata
from datetime import timedelta

from django.conf import settings
from django.db import models, transaction
from django.utils import timezone


class Perfil(models.Model):
    """Só existe para carregar as permissões dos perfis. Os perfis em si são grupos do Django
    (Administrador, Analista da Judicialização, Gestão), criados na migração 0002."""

    class Meta:
        managed = False
        default_permissions = ()
        permissions = [
            ("ver_paineis", "Ver painéis e indicadores"),
            ("buscar_processos", "Buscar processos e abrir fichas"),
            ("ver_dados_pessoais", "Ver nome da parte e dado de saúde"),
            ("exportar", "Exportar relatórios com dados reduzidos"),
            ("exportar_com_nomes", "Exportar relatórios com nomes"),
            ("carregar_bases", "Carregar bases"),
            ("ver_auditoria", "Ver registros de auditoria"),
            ("administrar_usuarios", "Criar usuários e dar perfis"),
            ("administrar_fontes", "Configurar as fontes de dados e o tempo de atualização"),
            ("ver_equipe", "Ver nomes da equipe no acompanhamento (responsáveis e analistas)"),
            ("exportar_bases", "Exportar as bases inteiras (ProJuris e as demais)"),
        ]


class TentativasLogin(models.Model):
    """Conta senhas erradas seguidas por usuário digitado, para o bloqueio temporário."""
    usuario_digitado = models.CharField(max_length=150, unique=True)
    falhas = models.PositiveIntegerField(default=0)
    bloqueado_ate = models.DateTimeField(null=True, blank=True)

    def bloqueado(self):
        return self.bloqueado_ate is not None and self.bloqueado_ate > timezone.now()

    def registrar_falha(self):
        """Soma uma falha com trava no banco (pedidos simultâneos não escapam). Devolve True se bloqueou agora."""
        with transaction.atomic():
            atual = TentativasLogin.objects.select_for_update().get(pk=self.pk)
            agora = timezone.now()
            if atual.bloqueado_ate is not None and atual.bloqueado_ate <= agora:
                atual.falhas = 0
                atual.bloqueado_ate = None
            atual.falhas += 1
            bloqueou = False
            if atual.falhas >= settings.CONTAS_MAX_TENTATIVAS and atual.bloqueado_ate is None:
                atual.bloqueado_ate = agora + timedelta(minutes=settings.CONTAS_MINUTOS_BLOQUEIO)
                bloqueou = True
            atual.save()
        self.falhas, self.bloqueado_ate = atual.falhas, atual.bloqueado_ate
        return bloqueou

    @staticmethod
    def chave(usuario_digitado):
        """Mesma forma que o login usa para achar o usuário (formas Unicode equivalentes contam juntas)."""
        return unicodedata.normalize("NFKC", usuario_digitado or "").strip().casefold()[:150]

    @classmethod
    def de(cls, usuario_digitado):
        obj, _ = cls.objects.get_or_create(usuario_digitado=cls.chave(usuario_digitado))
        return obj

    @classmethod
    def limpar(cls, usuario_digitado):
        cls.objects.filter(usuario_digitado=cls.chave(usuario_digitado)).delete()


class SenhaProvisoria(models.Model):
    """Usuário com senha provisória (dada pelo administrador): a página inicial sugere trocar (não é obrigatório).
    Some quando o próprio usuário troca a senha."""
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True,
                                   related_name="senha_provisoria")
    desde = models.DateTimeField(auto_now=True)

    @staticmethod
    def marcar(usuario):
        SenhaProvisoria.objects.update_or_create(usuario=usuario)

    @staticmethod
    def tem(usuario):
        return usuario.is_authenticated and SenhaProvisoria.objects.filter(usuario=usuario).exists()

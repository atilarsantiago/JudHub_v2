"""Fontes de dados do motor e o registro de cada conferência (agendador)."""
from django.conf import settings
from django.db import models
from django.utils import timezone


class Fonte(models.Model):
    """Uma fonte que o agendador confere de tempos em tempos.

    - formato "planilha": um arquivo .xlsx (ou a pasta onde ele fica; vale o mais recente que case com o padrão). Quando muda,
      é copiado para C:\\JudHub\\dados\\fontes e convertido com as rotinas da consolidação (motor/conversao).
    - formato "prontas": uma pasta de bases já convertidas (prontas\\<sistema> da consolidação). Quando muda, os arquivos novos
      ou alterados são copiados para a área das fontes.
    - formato "diarios" (só PBL): a pasta onde chegam os relatórios diários de novas liminares e bloqueios. Não vai para o
      motor: vira a base à parte de motor/pbl_diarios.py, mostrada nas telas com a marca "relatório diário".
    O caminho é da máquina: fica no banco, nunca no código."""

    class Tipo(models.TextChoices):
        PLANILHA = "planilha", "Planilha da Judicialização"
        PROJURIS = "projuris", "ProJuris"
        PBL = "pbl", "PBL"
        DELIBERACAO = "deliberacao", "Deliberação da alta gestão"
        PULSO = "pulso", "Pulso"

    class Formato(models.TextChoices):
        PLANILHA = "planilha", "Planilha (.xlsx) a converter"
        PRONTAS = "prontas", "Pasta de bases prontas (.parquet)"
        DIARIOS = "diarios", "Relatórios diários da PBL (.zip, .xlsm)"

    class Situacao(models.TextChoices):
        NOVA = "nova", "Ainda não conferida"
        SEM_MUDANCA = "sem_mudanca", "Sem mudança"
        ATUALIZADA = "atualizada", "Atualizada"
        AGUARDANDO = "aguardando", "Aguardando o arquivo ficar estável"
        ERRO = "erro", "Erro"

    nome = models.CharField(max_length=120, unique=True)
    tipo = models.CharField(max_length=20, choices=Tipo.choices)
    formato = models.CharField(max_length=20, choices=Formato.choices)
    caminho = models.CharField("caminho (arquivo ou pasta)", max_length=500)
    padrao = models.CharField("padrão do nome (em pasta)", max_length=200, blank=True, default="*.xlsx",
                              help_text="Em pasta: o arquivo mais recente que case com o padrão (ex.: *.xlsx ou */planilha_judicializacao/*.xlsx)")
    intervalo_min = models.PositiveIntegerField("intervalo (minutos)", default=30)
    ativa = models.BooleanField(default=True)
    ultima_conferencia = models.DateTimeField(null=True, blank=True)
    ultima_mudanca = models.DateTimeField(null=True, blank=True)
    proxima = models.DateTimeField("próxima conferência", null=True, blank=True)
    situacao = models.CharField(max_length=20, choices=Situacao.choices, default=Situacao.NOVA)
    erro = models.TextField(blank=True)
    assinatura = models.JSONField(default=dict, blank=True)  # tamanho, data e hash do que foi copiado por último
    aguardando_rodada = models.BooleanField(default=False)  # mudou e o motor ainda não rodou com ela

    class Meta:
        ordering = ["nome"]
        default_permissions = ()

    def __str__(self):
        return self.nome

    def vencida(self, agora=None):
        agora = agora or timezone.now()
        return self.ativa and (self.proxima is None or self.proxima <= agora)


class Conferencia(models.Model):
    """Cada conferência de uma fonte (sem mudança, atualizada, aguardando, erro) e cada rodada disparada pelo agendador."""
    fonte = models.ForeignKey(Fonte, null=True, blank=True, on_delete=models.SET_NULL, related_name="conferencias")
    fonte_nome = models.CharField(max_length=120)  # fica mesmo se a fonte for apagada
    quando = models.DateTimeField(default=timezone.now, db_index=True)
    resultado = models.CharField(max_length=20)
    arquivo = models.CharField(max_length=300, blank=True)
    detalhe = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-quando", "-id"]
        default_permissions = ()


class AcompanhamentoRodada(models.Model):
    """Totais do acompanhamento de cada rodada bem-sucedida do motor (o retrato por processo fica na pasta da rodada)."""
    rodada = models.CharField(max_length=60, unique=True)
    concluida_em = models.DateTimeField()
    data_planilha = models.CharField(max_length=10, blank=True)
    totais = models.JSONField(default=dict)
    mudancas = models.JSONField(default=dict)
    conferencia_ok = models.BooleanField(default=False)

    class Meta:
        ordering = ["-concluida_em"]
        default_permissions = ()

    def __str__(self):
        return self.rodada


class Exportacao(models.Model):
    """Pacote das bases pedido na tela Exportar bases (só Administrador). Guarda quem, quando e quais tabelas: sem dados."""

    class Tipo(models.TextChoices):
        PROJURIS = "projuris", "Só ProJuris"
        TUDO = "tudo", "Tudo"

    tipo = models.CharField(max_length=10, choices=Tipo.choices)
    com_pessoais = models.BooleanField("com dados pessoais", default=False)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    usuario_nome = models.CharField(max_length=150)
    pedida_em = models.DateTimeField(default=timezone.now)
    sinal_em = models.DateTimeField(default=timezone.now)
    concluida_em = models.DateTimeField(null=True, blank=True)
    situacao = models.CharField(max_length=10, default="fila")  # fila, gerando, pronta, erro, vencida
    andamento = models.CharField(max_length=200, blank=True)
    erro = models.CharField(max_length=300, blank=True)
    arquivo = models.CharField(max_length=200, blank=True)
    tamanho = models.BigIntegerField(default=0)
    tabelas = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-pedida_em", "-id"]
        default_permissions = ()
        constraints = [models.UniqueConstraint(models.Value(1), condition=models.Q(situacao__in=["fila", "gerando"]),
                                               name="exportacao_uma_por_vez")]

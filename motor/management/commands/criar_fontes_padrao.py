"""python manage.py criar_fontes_padrao

Cria as fontes de dados que o motor já usa, se ainda não houver nenhuma (roda no instalar.ps1; não mexe em fontes que já
existem). Os caminhos vêm da configuração da máquina (JUDHUB_PASTA_BASES), nunca do código. Depois, o Administrador ajusta
na tela "Fontes de dados" (por exemplo, a planilha no SharePoint sincronizado).
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from auditoria.models import RegistroAuditoria, registrar
from motor.models import Fonte


class Command(BaseCommand):
    help = "Cria as fontes de dados padrão (só se não houver nenhuma)."

    def handle(self, *args, **op):
        self._pbl_diarios()
        if Fonte.objects.exclude(formato=Fonte.Formato.DIARIOS).exists():
            self.stdout.write("Fontes de dados já configuradas: nada a fazer.")
            return
        base = Path(settings.PASTA_BASES_CONSOLIDADAS)
        P, PR = Fonte.Formato.PLANILHA, Fonte.Formato.PRONTAS
        padrao = [
            ("Planilha da Judicialização", Fonte.Tipo.PLANILHA, P, base / "brutas", "*/planilha_judicializacao/*.xlsx", 30),
            ("Planilha da Judicialização (bases da consolidação)", Fonte.Tipo.PLANILHA, PR,
             base / "prontas" / "planilha_judicializacao", "", 60),
            ("ProJuris", Fonte.Tipo.PROJURIS, PR, base / "prontas" / "projuris", "", 60),
            ("PBL", Fonte.Tipo.PBL, PR, base / "prontas" / "pbl", "", 60),
            ("Deliberação da alta gestão", Fonte.Tipo.DELIBERACAO, PR, base / "prontas" / "deliberacao", "", 240),
        ]
        for nome, tipo, formato, caminho, pad, minutos in padrao:
            Fonte.objects.create(nome=nome, tipo=tipo, formato=formato, caminho=str(caminho), padrao=pad,
                                 intervalo_min=minutos)
            registrar(None, RegistroAuditoria.Evento.FONTE, usuario_nome="(instalação)", alvo=f"fonte {nome}",
                      acao="criou fonte de dados", depois={"tipo": tipo, "formato": formato, "intervalo_min": minutos})
            self.stdout.write(f"Fonte criada: {nome} (a cada {minutos} min)")

    def _pbl_diarios(self):
        """Relatórios diários da PBL (incrementais que chegam por e-mail): caixa de entrada C:\\JudHub\\dados\\pbl_diarios.
        Criada também em instalação que já tinha as outras fontes (rodar o instalar.ps1 de novo)."""
        if Fonte.objects.filter(formato=Fonte.Formato.DIARIOS).exists():
            return
        pasta = Path(settings.PASTA_DADOS) / "pbl_diarios"
        pasta.mkdir(parents=True, exist_ok=True)
        nome = "PBL – relatórios diários"
        Fonte.objects.create(nome=nome, tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.DIARIOS, caminho=str(pasta), padrao="",
                             intervalo_min=30)
        registrar(None, RegistroAuditoria.Evento.FONTE, usuario_nome="(instalação)", alvo=f"fonte {nome}",
                  acao="criou fonte de dados", depois={"tipo": "pbl", "formato": "diarios", "intervalo_min": 30})
        self.stdout.write(f"Fonte criada: {nome} (a cada 30 min; coloque os relatórios em {pasta})")

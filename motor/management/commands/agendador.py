"""python manage.py agendador [--uma-vez]

Confere as fontes de dados no intervalo de cada uma e, quando alguma mudou, roda o motor (o mesmo rodar_motor do botão
"Atualizar os dados", com a mesma trava: uma rodada de cada vez). Sobe junto com o iniciar.ps1 (atalho "Abrir JudHub") e
segue sozinho, sem navegador. Só um agendador por máquina (arquivo motor/agendador.json).
"""
import datetime as dt
import json
import os
import secrets
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.utils import timezone

from auditoria.models import RegistroAuditoria, registrar
from motor import atualizacao, fontes
from motor.models import Conferencia, Fonte

PASSO_S = 60
QUEM = "agendador"


def arq_agendador():
    return Path(settings.PASTA_DADOS) / "motor" / "agendador.json"


def agendador_vivo():
    """Situação do agendador para as telas: dict com pid e último sinal, ou None se não está rodando."""
    try:
        a = arq_agendador()
        d = json.loads(a.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not atualizacao.processo_vivo(d.get("pid")):
        return None
    return d


class Command(BaseCommand):
    help = "Confere as fontes de dados no intervalo de cada uma e roda o motor quando alguma mudou."

    def add_arguments(self, parser):
        parser.add_argument("--uma-vez", action="store_true", help="uma passada só (para teste)")
        parser.add_argument("--sem-espera", action="store_true", help="não espera o arquivo ficar estável (para teste)")

    def handle(self, *args, **op):
        self._ocupar()
        try:
            while True:
                close_old_connections()
                try:
                    self.passada(esperar_s=0 if op["sem_espera"] else fontes.ESPERA_ESTAVEL_S)
                except Exception as e:  # o agendador não pode morrer por uma falha: registra e segue
                    registrar(None, RegistroAuditoria.Evento.CARGA, usuario_nome=QUEM, resultado="falhou",
                              erro=f"{type(e).__name__}: {e}"[:500])
                self._sinal()
                if op["uma_vez"]:
                    return
                time.sleep(PASSO_S)
        finally:
            self._soltar()

    # ---- uma passada -------------------------------------------------------------------------------------------------
    def passada(self, esperar_s):
        agora = timezone.now()
        vencidas = [f for f in Fonte.objects.filter(ativa=True) if f.vencida(agora)]
        if vencidas and atualizacao.ler_trava() is None:
            self._conferir(vencidas, esperar_s)
        if Fonte.objects.filter(aguardando_rodada=True).exists() and atualizacao.ler_trava() is None:
            self._rodar_motor()
        if agora.minute < 2:  # uma vez por hora, mais ou menos
            fontes.limpar_copias_antigas()

    def _conferir(self, vencidas, esperar_s):
        """Confere com a trava do motor: nenhuma rodada começa no meio de uma conversão (e vice-versa)."""
        codigo = secrets.token_hex(8)
        try:
            atualizacao._criar({"codigo": codigo, "pid": os.getpid(), "usuario": f"{QUEM} (conferindo as fontes)",
                                "desde": dt.datetime.now().isoformat(timespec="seconds")})
        except atualizacao.JaRodando:
            return  # começou uma rodada agora: confere na próxima passada
        try:
            for f in vencidas:
                conf = fontes.conferir(f, esperar_s)
                self.stdout.write(f"{timezone.localtime(conf.quando):%d/%m %H:%M} {f.nome}: {conf.resultado}")
                if conf.resultado in ("atualizada", "erro"):
                    registrar(None, RegistroAuditoria.Evento.CARGA, usuario_nome=QUEM, fonte=f.nome,
                              resultado=conf.resultado, arquivo=conf.arquivo,
                              **{k: v for k, v in conf.detalhe.items() if k in ("data_base", "linhas", "copiados", "erro")})
        finally:
            atualizacao.soltar(codigo)

    def _rodar_motor(self):
        mudaram = list(Fonte.objects.filter(aguardando_rodada=True).values_list("nome", flat=True))
        try:
            atualizacao.iniciar(QUEM)
        except atualizacao.JaRodando:
            return
        Fonte.objects.filter(nome__in=mudaram).update(aguardando_rodada=False)
        Conferencia.objects.create(fonte_nome="(motor)", resultado="rodada_iniciada", detalhe={"fontes": mudaram})
        self.stdout.write(f"{timezone.localtime():%d/%m %H:%M} rodada do motor iniciada ({', '.join(mudaram)})")

    # ---- um agendador por máquina ------------------------------------------------------------------------------------
    def _ocupar(self):
        a = arq_agendador()
        a.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(a, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if agendador_vivo():
                    raise CommandError("Já há um agendador rodando nesta máquina.")
                try:
                    a.unlink()  # sobra de um agendador que não existe mais
                except OSError:
                    pass
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "desde": dt.datetime.now().isoformat(timespec="seconds")}, f)
            return
        raise CommandError("Não consegui marcar o agendador como ativo.")

    def _sinal(self):
        a = arq_agendador()
        try:
            d = json.loads(a.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {"pid": os.getpid()}
        if d.get("pid") != os.getpid():
            return
        d["ultimo_sinal"] = dt.datetime.now().isoformat(timespec="seconds")
        parcial = a.with_name(a.name + ".parcial")
        parcial.write_text(json.dumps(d), encoding="utf-8")
        os.replace(parcial, a)

    def _soltar(self):
        a = arq_agendador()
        try:
            if json.loads(a.read_text(encoding="utf-8")).get("pid") == os.getpid():
                a.unlink()
        except (OSError, ValueError):
            pass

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

import psutil
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.utils import timezone

from auditoria.models import RegistroAuditoria, registrar
from motor import atualizacao, fontes
from motor.models import Conferencia, Fonte

PASSO_S = 60
NOVA_TENTATIVA_MIN = 60  # rodada do motor que falhou: o agendador tenta de novo depois desse tempo
QUEM = "agendador"


def arq_agendador():
    return Path(settings.PASTA_DADOS) / "motor" / "agendador.json"


def _inicio_do_processo(pid):
    try:
        return psutil.Process(int(pid)).create_time()
    except (psutil.Error, TypeError, ValueError):
        return None


def agendador_vivo():
    """Situação do agendador para as telas: dict com pid e último sinal, ou None se não está rodando. Confere também a hora
    em que o processo começou: depois de reiniciar a máquina, o Windows pode dar o mesmo número a outro programa."""
    try:
        a = arq_agendador()
        d = json.loads(a.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    inicio = _inicio_do_processo(d.get("pid"))
    if inicio is None or d.get("criado") is None or abs(inicio - float(d["criado"])) > 2:
        return None
    return d


class Command(BaseCommand):
    help = "Confere as fontes de dados no intervalo de cada uma e roda o motor quando alguma mudou."

    def add_arguments(self, parser):
        parser.add_argument("--uma-vez", action="store_true", help="uma passada só (para teste)")
        parser.add_argument("--sem-espera", action="store_true", help="não espera o arquivo ficar estável (para teste)")

    def handle(self, *args, **op):
        self._trava_presa = None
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
        if self._trava_presa:  # a trava da última conferência não saiu (Windows segurando o arquivo): tenta de novo
            atualizacao.soltar(self._trava_presa)
            if (atualizacao.ler_trava() or {}).get("codigo") == self._trava_presa:
                return
            self._trava_presa = None
        agora = timezone.now()
        livre = atualizacao.ler_trava() is None
        forcar = self._retomar_publicacao() if livre else None
        vencidas = [f for f in Fonte.objects.filter(ativa=True) if f.vencida(agora)]
        if forcar is not None and forcar.pk not in {f.pk for f in vencidas}:
            vencidas.insert(0, forcar)
        if vencidas and livre:
            self._conferir(vencidas, esperar_s, forcar)
        if self._rodada_devida(agora) and atualizacao.ler_trava() is None:
            self._rodar_motor()
        if agora.minute < 2:  # uma vez por hora, mais ou menos
            fontes.limpar_copias_antigas()

    def _retomar_publicacao(self):
        """Publicação que parou no meio (agendador morto durante a cópia): a fonte é conferida de novo, do zero."""
        pend = fontes.publicacao_pendente()
        if pend is None:
            return None
        f = Fonte.objects.filter(pk=pend.get("fonte")).first()
        if f is None:  # marca ilegível ou de fonte que não existe mais: todas as fontes conferem de novo do zero
            Fonte.objects.update(assinatura={}, proxima=timezone.now())
            fontes.arq_publicando().unlink(missing_ok=True)
            return None
        f.assinatura = {}
        f.save(update_fields=["assinatura"])
        return f

    def _rodada_devida(self, agora):
        """Há fonte aguardando e nenhuma rodada começou depois da última mudança, ou a última começou e falhou há mais de
        NOVA_TENTATIVA_MIN minutos (a fonte só deixa de aguardar quando uma rodada termina bem)."""
        esperando = Fonte.objects.filter(aguardando_rodada=True)
        if not esperando.exists():
            return False
        mudanca = max((f.ultima_mudanca for f in esperando if f.ultima_mudanca), default=None)
        ultima = Conferencia.objects.filter(resultado="rodada_iniciada").order_by("-quando").first()
        if ultima is None or mudanca is None or ultima.quando < mudanca:
            return True
        return ultima.quando < agora - dt.timedelta(minutes=NOVA_TENTATIVA_MIN)

    def _conferir(self, vencidas, esperar_s, forcar=None):
        """Confere com a trava do motor: nenhuma rodada começa no meio de uma conversão (e vice-versa)."""
        codigo = secrets.token_hex(8)
        try:
            atualizacao._criar({"codigo": codigo, "pid": os.getpid(), "usuario": f"{QUEM} (conferindo as fontes)",
                                "desde": dt.datetime.now().isoformat(timespec="seconds")})
        except atualizacao.JaRodando:
            return  # começou uma rodada agora: confere na próxima passada
        try:
            for f in vencidas:
                try:
                    f.refresh_from_db()  # o administrador pode ter mudado a fonte durante a conferência anterior
                except Fonte.DoesNotExist:
                    continue
                if not f.ativa and (forcar is None or f.pk != forcar.pk):
                    continue
                conf = fontes.conferir(f, esperar_s)
                self.stdout.write(f"{timezone.localtime(conf.quando):%d/%m %H:%M} {f.nome}: {conf.resultado}")
                if conf.resultado in ("atualizada", "erro"):
                    registrar(None, RegistroAuditoria.Evento.CARGA, usuario_nome=QUEM, fonte=f.nome,
                              resultado=conf.resultado, arquivo=conf.arquivo,
                              **{k: v for k, v in conf.detalhe.items() if k in ("data_base", "linhas", "copiados", "erro")})
        finally:
            atualizacao.soltar(codigo)
            if (atualizacao.ler_trava() or {}).get("codigo") == codigo:
                self._trava_presa = codigo

    def _rodar_motor(self):
        mudaram = list(Fonte.objects.filter(aguardando_rodada=True).values_list("nome", flat=True))
        try:
            atualizacao.iniciar(QUEM)
        except atualizacao.JaRodando:
            return
        # a fonte continua "aguardando" até a rodada terminar bem (o rodar_motor desmarca); se falhar, tenta de novo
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
                json.dump({"pid": os.getpid(), "criado": _inicio_do_processo(os.getpid()),
                           "desde": dt.datetime.now().isoformat(timespec="seconds")}, f)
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

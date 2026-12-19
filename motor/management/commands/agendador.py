"""python manage.py agendador [--uma-vez]

Confere as fontes de dados no intervalo de cada uma e, quando alguma mudou, roda o motor (o mesmo rodar_motor do botão
"Atualizar os dados", com a mesma trava: uma rodada de cada vez). Sobe junto com o iniciar.ps1 (atalho "Abrir FarolJud") e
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
from motor import atualizacao, base_projuris, exportar, fontes, projuris_api
from motor.models import Conferencia, Fonte

PASSO_S = 60
NOVA_TENTATIVA_MIN = 60  # rodada do motor que falhou: o agendador tenta de novo depois desse tempo
QUEM = "agendador"
# Rodada das 05:00: todo dia, um pedido igual ao botão "Atualizar" (confere todas as fontes, busca o ProJuris pela API e roda
# o motor mesmo sem mudança), depois da releitura de madrugada. Com o notebook desligado às 05:00, roda quando ele voltar,
# até o meio-dia. Uma vez por dia.
ROTINA = "rotina das 05:00"
NOME_ROTINA = "(rotina das 05:00)"
HORA_ROTINA, ULTIMA_HORA_ROTINA = dt.time(5, 0), dt.time(12, 0)
ESPERA_RELEITURA_ATE = dt.time(5, 30)  # releitura ainda segurando o ProJuris às 05:00: a rodada espera por ela até 05:30
PEDIDO_PERDIDO_S = atualizacao.PEDIDO_VALIDADE_S + 600  # pedido sem rodada depois disso: perdeu-se (expirou, ou outro pedido tomou o lugar)


def rotina_devida(agora=None):
    """Hoje ainda não houve o pedido da rodada das 05:00 e já são 05:00 (até o meio-dia)?"""
    agora = timezone.localtime(agora or timezone.now())
    if not (HORA_ROTINA <= agora.time() < ULTIMA_HORA_ROTINA):
        return False
    return not Conferencia.objects.filter(fonte_nome=NOME_ROTINA, detalhe__dia=agora.date().isoformat()).exists()


def situacao_rotina():
    """Para a tela Atualizar: o último pedido da rodada das 05:00 e como terminou (data de cada fonte que o motor leu)."""
    ped = Conferencia.objects.filter(fonte_nome=NOME_ROTINA).order_by("-quando").first()
    if ped is None:
        return None
    reg = RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.RODADA_MOTOR, usuario_nome=ROTINA,
                                           quando__gte=ped.quando).order_by("quando").first()
    s = {"pedida_em": ped.quando, "dia": ped.detalhe.get("dia", ""), "resultado": None}
    if reg is None and (timezone.now() - ped.quando).total_seconds() > PEDIDO_PERDIDO_S:
        s.update(resultado="perdida", erro="o pedido não virou rodada (expirou ou outro pedido tomou o lugar); "
                                           "as rodadas por mudança nas fontes seguiram normalmente")
    if reg is not None:
        d = reg.detalhe or {}
        s.update(resultado=d.get("resultado"), terminou_em=reg.quando, erro=d.get("erro", ""),
                 bases=sorted((d.get("bases") or {}).items()), projuris_api=d.get("projuris_api"))
    return s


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

    rotina = False  # a rodada das 05:00 só vale no laço de verdade (handle): passada() solta, nos testes, não pede rodada

    def handle(self, *args, **op):
        self.rotina = not op["uma_vez"]  # --uma-vez (testes, conferência à mão) nunca pede a rodada das 05:00
        self._trava_presa = None
        self._ultima_falha = (None, None)  # (mensagem, quando registrou): a mesma falha vai ao registro 1 vez por hora
        self._ocupar()
        try:
            while True:
                close_old_connections()
                try:
                    self.passada(esperar_s=0 if op["sem_espera"] else fontes.ESPERA_ESTAVEL_S)
                except Exception as e:  # o agendador não pode morrer por uma falha: registra (se der) e segue
                    msg, agora = f"{type(e).__name__}: {e}"[:500], time.monotonic()
                    if msg != self._ultima_falha[0] or agora - self._ultima_falha[1] >= 3600:
                        try:
                            registrar(None, RegistroAuditoria.Evento.CARGA, usuario_nome=QUEM, resultado="falhou", erro=msg)
                            self._ultima_falha = (msg, agora)
                        except Exception:
                            self.stderr.write(f"{dt.datetime.now():%d/%m %H:%M} falha: {msg}")
                else:
                    self._ultima_falha = (None, None)
                try:
                    self._sinal()
                except OSError:
                    pass  # arquivo sendo lido pela tela neste instante: o sinal vai na próxima passada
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
        if base_projuris.carregando():  # a carga das tabelas pj_* da rodada que acabou (1 a 2 min): a próxima passada cuida do resto
            return
        agora = timezone.now()
        if self.rotina and rotina_devida(agora) and atualizacao.ler_pedido() is None:  # rodada das 05:00: um pedido como o do botão
            if projuris_api.releitura_em_curso() and timezone.localtime(agora).time() < ESPERA_RELEITURA_ATE:
                pass  # a releitura de madrugada ainda segura o ProJuris: espera por ela (até 05:30)
            else:
                marca = Conferencia.objects.create(fonte_nome=NOME_ROTINA, resultado="pedida",
                                                   detalhe={"dia": timezone.localtime(agora).date().isoformat()})
                try:
                    p = atualizacao.pedir(ROTINA)
                except BaseException:
                    marca.delete()  # sem o pedido, a marca do dia não vale: tenta na passada seguinte
                    raise
                if (p or {}).get("usuario") != ROTINA:
                    marca.delete()  # alguém clicou Atualizar no mesmo instante: o dele vale; a rotina pede depois
                self.stdout.write(f"{timezone.localtime(agora):%d/%m %H:%M} rodada das 05:00 pedida")
        pedido = atualizacao.ler_pedido()  # botão "Atualizar agora": confere todas as fontes e roda o motor em seguida
        ativas = list(Fonte.objects.filter(ativa=True))
        vencidas = ativas if pedido else [f for f in ativas if f.vencida(agora)]
        conferiu = False
        if (vencidas or fontes.publicacao_pendente() is not None) and atualizacao.ler_trava() is None:
            conferiu = self._conferir(vencidas, esperar_s)
        if pedido and (conferiu or not vencidas) and atualizacao.ler_trava() is None:
            # a rodada das 05:00 sempre busca (uma busca "ocupado" pela releitura há pouco não conta)
            # e com o prazo da busca de hora em hora: ninguém espera na tela, e de madrugada a releitura segurou o ProJuris
            # (até uns 6 min no pior caso)
            da_rotina = pedido.get("usuario") == ROTINA
            if da_rotina or not projuris_api.buscou_ha_pouco():  # incremental do ProJuris antes (nunca impede)
                self._projuris_api(projuris_api.PRAZO_S if da_rotina else projuris_api.PRAZO_ANTES_DA_RODADA_S)
            self._rodar_pedido(pedido)
        elif self._rodada_devida(agora) and atualizacao.ler_trava() is None:
            if not projuris_api.buscou_ha_pouco():
                self._projuris_api(projuris_api.PRAZO_ANTES_DA_RODADA_S)
            self._rodar_motor()
        elif not pedido and projuris_api.incremental_devido(agora) and atualizacao.ler_trava() is None:
            self._projuris_api()  # de hora em hora, para a base da API não ficar para trás
        try:  # releitura completa do ProJuris de madrugada, em outro processo (nunca segura a passada)
            pendente = projuris_api.releitura_pendente(agora) if atualizacao.ler_trava() is None else None
            if pendente == "":
                pid = projuris_api.iniciar_releitura()
                self.stdout.write(f"{timezone.localtime():%d/%m %H:%M} ProJuris (API): releitura iniciada (processo {pid})")
            elif pendente:
                projuris_api.registrar_releitura_adiada(pendente, agora)
        except Exception as e:
            self.stdout.write(f"{timezone.localtime():%d/%m %H:%M} ProJuris (API): releitura não iniciou ({type(e).__name__})")
        if agora.minute < 2:  # uma vez por hora, mais ou menos
            fontes.limpar_copias_antigas()
            try:
                exportar.arrumar()  # pacotes vencidos e restos de exportação interrompida
            except Exception as e:
                self.stdout.write(f"exportações: não arrumei ({type(e).__name__})")
            if atualizacao.ler_trava() is None:  # nunca durante uma rodada
                fontes.limpar_rodadas_antigas()

    def _rodada_devida(self, agora):
        """Há fonte aguardando e nenhuma rodada começou depois da última mudança, ou a última começou e falhou há mais de
        NOVA_TENTATIVA_MIN minutos (a fonte só deixa de aguardar quando uma rodada termina bem)."""
        esperando = Fonte.objects.filter(aguardando_rodada=True)
        if not esperando.exists():
            return False
        if not fontes.area_pronta()[0]:
            return False  # a área não tem todos os sistemas: o motor leria a consolidação (a tela de fontes avisa)
        mudanca = max((f.ultima_mudanca for f in esperando if f.ultima_mudanca), default=None)
        ultima = Conferencia.objects.filter(resultado="rodada_iniciada").order_by("-quando").first()
        if ultima is None or mudanca is None or ultima.quando < mudanca:
            return True
        return ultima.quando < agora - dt.timedelta(minutes=NOVA_TENTATIVA_MIN)

    def _conferir(self, vencidas, esperar_s):
        """Confere com a trava do motor: nenhuma rodada começa no meio de uma conversão (e vice-versa)."""
        codigo = secrets.token_hex(8)
        try:
            atualizacao._criar({"codigo": codigo, "pid": os.getpid(), "usuario": f"{QUEM} (conferindo as fontes)",
                                "desde": dt.datetime.now().isoformat(timespec="seconds")})
        except atualizacao.JaRodando:
            return False  # começou uma rodada agora: confere na próxima passada
        try:
            # publicação que parou no meio: desfaz (a área volta ao conjunto anterior) e confere essas fontes primeiro
            refazer = fontes.recuperar_publicacao()
            ids = {f.pk for f in refazer}
            for f in refazer + [f for f in vencidas if f.pk not in ids]:
                try:
                    f.refresh_from_db()  # o administrador pode ter mudado a fonte durante a conferência anterior
                except Fonte.DoesNotExist:
                    continue
                if not f.ativa and f.pk not in ids:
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
        return True

    def _projuris_api(self, prazo_s=None):
        """Incremental do ProJuris pela API. Ocupado (a extração da outra frente) ou fora do ar: aviso, e segue."""
        try:
            conf = projuris_api.atualizar_antes_do_motor(prazo_s=prazo_s or projuris_api.PRAZO_S)
        except Exception as e:  # nunca impede a rodada
            self.stdout.write(f"{timezone.localtime():%d/%m %H:%M} ProJuris (API): falhou ({type(e).__name__})")
            return
        if conf is not None:
            self.stdout.write(f"{timezone.localtime(conf.quando):%d/%m %H:%M} {conf.fonte_nome}: {conf.resultado}")
            if conf.resultado in ("atualizada", "erro", "sem_config"):
                try:
                    registrar(None, RegistroAuditoria.Evento.CARGA, usuario_nome=QUEM, fonte=conf.fonte_nome,
                              resultado=conf.resultado, **{k: v for k, v in conf.detalhe.items() if k in ("recebidos", "erro")})
                except Exception:
                    pass

    def _rodar_pedido(self, pedido):
        """Pedido da tela: as fontes acabaram de ser conferidas; roda o motor em nome de quem pediu, mesmo sem mudança
        (quem clica quer a rodada) e mesmo com a área incompleta (aí o motor lê a consolidação, como o botão sempre fez)."""
        mudaram = list(Fonte.objects.filter(aguardando_rodada=True).values_list("nome", flat=True))
        pedido = atualizacao.tomar_pedido()  # tomado antes de iniciar: um pedido nunca vira duas rodadas
        if pedido is None:
            return
        try:
            atualizacao.iniciar(pedido["usuario"])
        except atualizacao.JaRodando:
            atualizacao.devolver_pedido()  # outra rodada começou antes: o pedido volta a valer
            return
        except BaseException:
            atualizacao.devolver_pedido()
            raise
        atualizacao.concluir_pedido()
        Conferencia.objects.create(fonte_nome="(motor)", resultado="rodada_iniciada",
                                   detalhe={"fontes": mudaram, "pedido_por": pedido["usuario"]})
        self.stdout.write(f"{timezone.localtime():%d/%m %H:%M} rodada pedida por {pedido['usuario']} iniciada")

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
                try:
                    recente = time.time() - a.stat().st_mtime < 30 and not a.read_text(encoding="utf-8").strip()
                except OSError:
                    recente = True
                if recente or agendador_vivo():  # recém-criado por outro agendador (ainda sem conteúdo) conta como vivo
                    raise CommandError("Já há um agendador rodando nesta máquina.")
                try:
                    a.unlink()  # sobra de um agendador que não existe mais
                except OSError:
                    pass
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid(), "criado": _inicio_do_processo(os.getpid()), "atende_pedidos": True,
                           "desde": dt.datetime.now().isoformat(timespec="seconds")}, f)
            return
        raise CommandError("Não consegui marcar o agendador como ativo.")

    def _sinal(self):
        a = arq_agendador()
        try:
            d = json.loads(a.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # leitura falhou (a página lendo o arquivo neste instante): o sinal fica para a próxima passada. Regravar sem
            # "criado" faria as telas acharem que o agendador está parado
            return
        if d.get("pid") != os.getpid():
            raise CommandError("Outro agendador assumiu nesta máquina; este sai.")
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

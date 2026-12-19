"""Refaz as tabelas pj_* (motor/base_projuris.py), ao lado do banco do dinheiro. O rodar_motor chama com --rodada depois de cada
rodada, em qualquer horário; na mão, não roda durante uma atualização nem na janela da rotina da madrugada."""
import datetime as dt
import json
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import OperationalError

from motor import atualizacao, base_projuris

JANELA = (dt.time(1, 0), dt.time(6, 0))  # releitura do ProJuris e rodada das 05:00
ESPERA_CONFERENCIA_S = 5 * 60


def _agora():
    return dt.datetime.now().time()


class Command(BaseCommand):
    help = "Carrega a base relacional do ProJuris (pj_*) no banco do FarolJud"

    def add_arguments(self, parser):
        parser.add_argument("--rodada", default="", help="uso do rodar_motor: a rodada que acabou de ficar pronta (vale em qualquer horário)")

    def handle(self, *args, **o):
        rodada, t = o["rodada"], time.time()
        if not rodada and JANELA[0] <= _agora() < JANELA[1]:
            raise CommandError("entre 01:00 e 06:00 a máquina é da rotina da madrugada: rode depois")
        try:
            self._esperar_a_vez(rodada)
            try:
                r = base_projuris.carregar()
            except base_projuris.ConferenciaFalhou as e:
                if len(e.args) > 1:
                    self.stderr.write(json.dumps(e.args[1], ensure_ascii=False))  # o detalhe fica no registro da execução
                raise CommandError(f"nada foi trocado: {e.args[0]}")
            except OperationalError as e:
                raise CommandError(f"nada foi trocado: o banco não respondeu a tempo ou as tabelas estavam em uso ({type(e).__name__})")
        except BaseException as e:
            if rodada:  # na tela, só o texto próprio; de erro inesperado, o tipo (a mensagem pode trazer dado)
                base_projuris.anotar_resultado(rodada, situacao="falhou", erro=str(e)[:300] if isinstance(e, CommandError) else type(e).__name__)
            raise
        base_projuris.anotar_resultado(r["rodada"], situacao="carregada", segundos=round(time.time() - t))
        for nome, v in r["conferencia"].items():
            self.stdout.write(f"{nome}: ok {({k: x for k, x in v.items() if k != 'ok'})}")
        self.stdout.write(f"pronto em {time.time() - t:.0f} s (rodada {r['rodada']})")

    def _esperar_a_vez(self, rodada):
        """Na mão, recusa com a trava em vigor. Depois da rodada, a trava pode ser só o agendador conferindo as fontes: espera."""
        fim = time.monotonic() + ESPERA_CONFERENCIA_S
        while (trava := atualizacao.ler_trava()) is not None:
            if not rodada:
                raise CommandError("há uma atualização em andamento: rode quando ela terminar")
            if "conferindo" not in str(trava.get("usuario", "")) or time.monotonic() > fim:
                raise CommandError("outra atualização começou antes da carga: fica para a próxima que terminar bem")
            time.sleep(2)

"""Refaz as tabelas pj_* (motor/base_projuris.py), ao lado do banco do dinheiro. Não roda junto com a rodada do motor nem na
janela da rotina da madrugada."""
import datetime as dt
import time

from django.core.management.base import BaseCommand, CommandError

from motor import atualizacao, base_projuris

JANELA = (dt.time(1, 0), dt.time(6, 0))  # releitura do ProJuris e rodada das 05:00


def _agora():
    return dt.datetime.now().time()


class Command(BaseCommand):
    help = "Carrega a base relacional do ProJuris (pj_*) no banco do FarolJud"

    def handle(self, *args, **o):
        if JANELA[0] <= _agora() < JANELA[1]:
            raise CommandError("entre 01:00 e 06:00 a máquina é da rotina da madrugada: rode depois")
        if atualizacao.ler_trava() is not None:
            raise CommandError("há uma atualização em andamento: rode quando ela terminar")
        t = time.time()
        try:
            r = base_projuris.carregar()
        except base_projuris.ConferenciaFalhou as e:
            raise CommandError(f"nada foi trocado: {e}")
        for nome, v in r["conferencia"].items():
            self.stdout.write(f"{nome}: ok {({k: x for k, x in v.items() if k != 'ok'})}")
        self.stdout.write(f"pronto em {time.time() - t:.0f} s (rodada {r['rodada']})")

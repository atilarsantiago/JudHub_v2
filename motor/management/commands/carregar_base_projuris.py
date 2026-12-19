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

    def add_arguments(self, parser):
        parser.add_argument("--rodada", default="", help="uso do rodar_motor: a rodada que acabou de ficar pronta (vale em qualquer horário)")

    def handle(self, *args, **o):
        rodada, t = o["rodada"], time.time()
        if not rodada and JANELA[0] <= _agora() < JANELA[1]:
            raise CommandError("entre 01:00 e 06:00 a máquina é da rotina da madrugada: rode depois")
        try:
            if atualizacao.ler_trava() is not None:
                raise CommandError("há uma atualização em andamento: a carga vem depois dela" if rodada
                                   else "há uma atualização em andamento: rode quando ela terminar")
            try:
                r = base_projuris.carregar()
            except base_projuris.ConferenciaFalhou as e:
                raise CommandError(f"nada foi trocado: {e}")
        except BaseException as e:
            if rodada:  # na tela, só o texto próprio; de erro inesperado, o tipo (a mensagem pode trazer dado)
                base_projuris.anotar_resultado(rodada, carregado=False, erro=str(e)[:300] if isinstance(e, CommandError) else type(e).__name__)
            raise
        base_projuris.anotar_resultado(r["rodada"], carregado=True, segundos=round(time.time() - t))
        for nome, v in r["conferencia"].items():
            self.stdout.write(f"{nome}: ok {({k: x for k, x in v.items() if k != 'ok'})}")
        self.stdout.write(f"pronto em {time.time() - t:.0f} s (rodada {r['rodada']})")

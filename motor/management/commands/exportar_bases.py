"""python manage.py exportar_bases <id>: gera em segundo plano o pacote pedido na tela Exportar bases."""
from django.core.management.base import BaseCommand, CommandError

from motor import exportar
from motor.models import Exportacao


class Command(BaseCommand):
    help = "Gera o pacote de uma exportação pedida pela tela."

    def add_arguments(self, parser):
        parser.add_argument("id", type=int)

    def handle(self, *args, **o):
        exp = Exportacao.objects.filter(pk=o["id"], situacao="fila").first()
        if exp is None:
            raise CommandError("pedido não encontrado ou já atendido")
        try:
            exportar.gerar(exp)
        except Exception as e:
            raise CommandError(f"não gerou: {type(e).__name__}") from None
        self.stdout.write(f"{exp.arquivo}: {exp.tamanho / 1e6:.1f} MB")

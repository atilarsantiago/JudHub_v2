"""Baixa do ProJuris os desdobramentos que faltam (motor/projuris_api_desdobramentos_completo.py). Pode parar e chamar de novo."""
import json

from django.core.management.base import BaseCommand, CommandError

from motor import projuris_api as api
from motor import projuris_api_desdobramentos_completo as completo


class Command(BaseCommand):
    help = "Completa os desdobramentos pela API do ProJuris, cedendo a vez às buscas e à rotina da madrugada"

    def handle(self, *args, **o):
        def dizer(t):
            self.stdout.write(t)
            self.stdout.flush()
        try:
            e = completo.completar(dizer=dizer)
        except (api.FalhaApi, api.ApiIndisponivel) as erro:
            raise CommandError(f"parei: {erro}. Chame de novo para continuar")
        self.stdout.write(json.dumps(e))

"""python manage.py projuris_api_converter_processos PRONTAS SAIDA.parquet RELATORIO.json --pasta-dados PASTA

Converte a base de processos da API para o formato do relatório e confere com ele (converter_processos e
conferir_processos). Roda num processo à parte, chamado pela preparação da rodada: a conversão ocupa uns 3 GB que,
no processo da rodada, ficariam presos até o fim (o motor roda logo depois). Grava o parquet só se a conferência
passar; o relatório (problemas, conferência, registros) sempre.
"""
import json
import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Converte e confere a base de processos da API (processo à parte da rodada)."

    def add_arguments(self, parser):
        parser.add_argument("prontas")
        parser.add_argument("saida")
        parser.add_argument("relatorio")
        parser.add_argument("--pasta-dados", required=True)

    def handle(self, prontas, saida, relatorio, pasta_dados, **op):
        settings.PASTA_DADOS = Path(pasta_dados)  # a mesma pasta de dados de quem chamou
        from motor import projuris_api_motor as pm
        rel = {"problemas": [], "conferencia": {}, "registros": 0}
        try:
            conv, _ = pm.converter_processos(prontas)
            rel["problemas"], rel["conferencia"] = pm.conferir_processos(prontas, conv)
            rel["registros"] = len(conv)
            if not rel["problemas"]:
                tmp = Path(saida).with_name(Path(saida).name + ".parcial")
                conv.to_parquet(tmp, index=False)
                os.replace(tmp, saida)
        except pm.SemDados as e:
            rel["problemas"] = [str(e)[:600]]
        Path(relatorio).write_text(json.dumps(rel, ensure_ascii=False, default=str), encoding="utf-8")

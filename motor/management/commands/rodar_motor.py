"""python manage.py rodar_motor [--historico ARQ_OU_PASTA] [--usuario LOGIN]

Roda o motor gerencial (motor/nucleo) sobre as bases prontas mais recentes e o histórico do painel de auditoria mais
recente. Grava em JUDHUB_PASTA_DADOS/motor/<data_hora>/dados.json e registra a rodada na auditoria.
"""
import datetime as dt
import getpass
import json
import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from auditoria.models import RegistroAuditoria, registrar
from motor import execucao as ex


class Command(BaseCommand):
    help = "Roda o motor gerencial sobre as bases prontas e grava dados.json em C:\\JudHub\\dados\\motor."

    def add_arguments(self, parser):
        parser.add_argument("--historico", help="historico.csv.gz do painel de auditoria (ou a pasta dele)")
        parser.add_argument("--usuario", help="quem pediu a rodada (vai para o registro de auditoria)")

    def handle(self, *args, **op):
        quem = op.get("usuario") or f"linha de comando ({getpass.getuser()})"
        inicio = dt.datetime.now()
        detalhe = {"comando": "rodar_motor", "inicio": inicio.isoformat(timespec="seconds")}
        tmp = None
        try:
            hist = ex.achar_historico(op.get("historico"))
            detalhe["historico"] = {"arquivo": hist.name,
                                    "alterado_em": dt.datetime.fromtimestamp(hist.stat().st_mtime).isoformat(timespec="seconds")}
            pasta = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "motor" / f"{ex.carimbo()}_{os.getpid()}")
            saida = pasta / "dados.json"
            tmp = ex.criar_tmp("motor")
            resumo, segundos = ex.rodar(ex.SCRIPT_APP, saida, hist, tmp)
            dados = json.loads(saida.read_text(encoding="utf-8"))
            tot = ex.totais(dados, hist)
            detalhe.update(resultado="ok", duracao_s=segundos, bases=resumo.get("bases", {}), saida=str(saida), totais=tot)
            (pasta / "resumo.json").write_text(json.dumps({"resumo_do_motor": resumo, "totais": tot}, ensure_ascii=False, indent=1),
                                              encoding="utf-8")
            registrar(None, RegistroAuditoria.Evento.RODADA_MOTOR, usuario_nome=quem, **detalhe)
        except BaseException as e:  # toda falha (inclusive Ctrl+C) vai para o registro
            detalhe.update(resultado="falhou", erro=ex.descrever_falha(e),
                           duracao_s=round((dt.datetime.now() - inicio).total_seconds(), 1))
            registrar(None, RegistroAuditoria.Evento.RODADA_MOTOR, usuario_nome=quem, **detalhe)
            raise
        finally:
            if tmp is not None:
                ex.apagar_tmp(tmp)
        self.stdout.write(self.style.SUCCESS(f"Motor rodou em {segundos} s. Saída: {saida}"))
        self.stdout.write(json.dumps(tot, ensure_ascii=False, indent=1))

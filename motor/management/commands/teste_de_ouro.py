"""python manage.py teste_de_ouro [--historico ARQ_OU_PASTA] [--usuario LOGIN] [--manter]

Roda o motor do JudHub (motor/nucleo) e o script original (JUDHUB_PASTA_BASES/codigo/gerencial_dados.py) sobre as
mesmas bases e o mesmo histórico, e compara os dois JSON chave por chave (só o horário de geração é ignorado).
Passa só se forem idênticos. Saídas e temporários ficam em JUDHUB_PASTA_DADOS/tmp (apagados no fim, salvo --manter);
o relatório fica em JUDHUB_PASTA_DADOS/teste_de_ouro/<data_hora>.json.
"""
import datetime as dt
import getpass
import json
import os
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from auditoria.models import RegistroAuditoria, registrar
from judhub.desempenho import FilhosEmVelocidadeNormal
from motor import execucao as ex


class Command(BaseCommand):
    help = "Compara o motor do FarolJud com o script original sobre as mesmas bases (teste de ouro)."

    def add_arguments(self, parser):
        parser.add_argument("--historico", help="historico.csv.gz do painel de auditoria (ou a pasta dele)")
        parser.add_argument("--usuario", help="quem pediu o teste (vai para o registro de auditoria)")
        parser.add_argument("--manter", action="store_true", help="não apaga os dois JSON gerados")

    def handle(self, *args, **op):
        quem = op.get("usuario") or f"linha de comando ({getpass.getuser()})"
        inicio = dt.datetime.now()
        detalhe = {"comando": "teste_de_ouro", "inicio": inicio.isoformat(timespec="seconds")}
        tmp = None
        try:
            hist = ex.achar_historico(op.get("historico"))
            original = ex.script_original()
            detalhe["md5"] = {"judhub": ex.md5(ex.SCRIPT_APP), "original": ex.md5(original)}
            detalhe["historico"] = {"arquivo": hist.name,
                                    "alterado_em": dt.datetime.fromtimestamp(hist.stat().st_mtime).isoformat(timespec="seconds")}
            tmp = ex.criar_tmp("teste_de_ouro")
            self.stdout.write("Rodando o motor do FarolJud...")
            # os dois lados leem as mesmas bases: as prontas da consolidação (o original sempre lê as dele)
            with FilhosEmVelocidadeNormal():
                res_app, seg_app = ex.rodar(ex.SCRIPT_APP, tmp / "judhub.json", hist, tmp, prontas=ex.prontas_da_consolidacao())
                self.stdout.write(f"  {seg_app} s. Rodando o script original...")
                res_ori, seg_ori = ex.rodar(original, tmp / "original.json", hist, tmp, prontas=ex.prontas_da_consolidacao())
            self.stdout.write(f"  {seg_ori} s. Comparando...")
            app = json.loads((tmp / "judhub.json").read_text(encoding="utf-8"))
            ori = json.loads((tmp / "original.json").read_text(encoding="utf-8"))
            difs = ex.comparar(app, ori)
            tot_app, tot_ori = ex.totais(app, hist), ex.totais(ori, hist)
            identico = difs["total"] == 0
            detalhe.update(resultado="idêntico" if identico else "diferente", diferencas=difs["total"],
                           diferencas_por_bloco=difs["por_bloco"], duracao_s={"judhub": seg_app, "original": seg_ori},
                           bases=res_app.get("bases", {}), totais=tot_app)
            relatorio = dict(detalhe, todas_listadas=difs["itens"], totais_original=tot_ori)
            pasta_rel = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "teste_de_ouro")
            pasta_rel.mkdir(parents=True, exist_ok=True)
            (pasta_rel / f"{ex.carimbo()}_{os.getpid()}.json").write_text(json.dumps(relatorio, ensure_ascii=False, indent=1), encoding="utf-8")
            registrar(None, RegistroAuditoria.Evento.RODADA_MOTOR, usuario_nome=quem, **detalhe)
        except BaseException as e:  # toda falha (inclusive Ctrl+C) vai para o registro
            detalhe.update(resultado="falhou", erro=ex.descrever_falha(e),
                           duracao_s=round((dt.datetime.now() - inicio).total_seconds(), 1))
            registrar(None, RegistroAuditoria.Evento.RODADA_MOTOR, usuario_nome=quem, **detalhe)
            raise
        finally:
            if tmp is not None and not op.get("manter"):
                ex.apagar_tmp(tmp)
        self.stdout.write(json.dumps(tot_app, ensure_ascii=False, indent=1))
        if not identico:
            for d in difs["itens"]:
                self.stdout.write("  " + d)
            raise CommandError(f"Teste de ouro FALHOU: {difs['total']} diferença(s) entre o motor do FarolJud e o original.")
        self.stdout.write(self.style.SUCCESS("Teste de ouro PASSOU: os dois JSON são idênticos (fora o horário de geração)."))

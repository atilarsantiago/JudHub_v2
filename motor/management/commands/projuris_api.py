"""ProJuris pela API (fase 1, base à parte; o motor ainda usa as prontas).

  manage.py projuris_api importar      carga inicial a partir da extração completa (só as tabelas que ela terminou)
  manage.py projuris_api importar processo   carga inicial dos processos (a extração em dois trechos, juntos)
  manage.py projuris_api incremental   busca no ProJuris o que é novo (recusa se a extração da outra frente estiver rodando)
  manage.py projuris_api conferir      contagens da base da API x bases prontas do ProJuris
  manage.py projuris_api reler         releitura completa das tabelas (o agendador roda de madrugada, uma vez por dia)
"""
import json

from django.core.management.base import BaseCommand, CommandError

from auditoria.models import RegistroAuditoria, registrar
from motor import execucao as ex
from motor import projuris_api as api


class Command(BaseCommand):
    help = "ProJuris pela API: importar a extração completa, buscar o incremental ou conferir com as prontas."

    def add_arguments(self, parser):
        parser.add_argument("acao", choices=["importar", "incremental", "conferir", "reler"])
        parser.add_argument("servicos", nargs="*", help="serviços (padrão: todos)")
        parser.add_argument("--max-paginas", type=int, default=200)
        parser.add_argument("--inteira", action="store_true",
                            help="reler: a releitura inteira (a que tira os apagados) mesmo em dia de semana")
        parser.add_argument("--so-modificados", action="store_true",
                            help="reler: só as passadas pela ordem de modificação das tabelas pedidas (sem a inteira)")

    def handle(self, acao, servicos, max_paginas, inteira=False, so_modificados=False, **op):
        for s in servicos:
            if s not in api.SERVICOS:
                raise CommandError(f"serviço desconhecido: {s} (use: {', '.join(api.SERVICOS)})")
        if not servicos:  # padrão: os de sempre; processo só depois da carga inicial pedida pelo nome
            servicos = [s for s in api.SERVICOS if s not in api.OPCIONAIS] if acao == "importar" else None
        if acao == "importar":
            try:
                r = {s: api.importar_extracao(s) for s in servicos}
            except api.ApiIndisponivel as e:
                registrar(None, RegistroAuditoria.Evento.CARGA, usuario_nome="(ProJuris API)", fonte="ProJuris API",
                          resultado="nao_importou", erro=str(e)[:300])
                raise CommandError(str(e))
        elif acao == "reler":
            if inteira and so_modificados:
                raise CommandError("--inteira e --so-modificados não vão juntos")
            if so_modificados and (not servicos or "processo" in servicos):
                raise CommandError("--so-modificados pede as tabelas financeiras pelo nome (sem processo)")
            conf = api.reler_e_registrar(servicos=servicos,
                                         inteira=True if inteira else (False if so_modificados else None))  # registra na tela (Conferencia) mesmo se o ProJuris estiver ocupado
            r = conf.detalhe.get("servicos") or conf.detalhe
            registrar(None, RegistroAuditoria.Evento.CARGA, usuario_nome="(ProJuris API)", fonte=api.NOME_RELEITURA,
                      resultado=conf.resultado, resumo=r)
            self.stdout.write(json.dumps(r, ensure_ascii=False, indent=1, default=str))
            if conf.resultado in ("erro", "ocupado"):
                raise CommandError(conf.detalhe.get("erro") or conf.detalhe.get("motivo") or conf.resultado)
            return
        elif acao == "incremental":
            try:
                r = api.incremental(servicos, max_paginas=max_paginas)
            except (api.ApiIndisponivel, api.FalhaApi) as e:
                registrar(None, RegistroAuditoria.Evento.CARGA, usuario_nome="(ProJuris API)", fonte="ProJuris API",
                          resultado="nao_rodou", erro=str(e)[:300])
                raise CommandError(str(e))
        else:
            r = api.conferir_com_prontas(ex.pasta_prontas())
        if acao != "conferir":
            registrar(None, RegistroAuditoria.Evento.CARGA, usuario_nome="(ProJuris API)", fonte="ProJuris API",
                      resultado=acao, resumo=r)
        self.stdout.write(json.dumps(r, ensure_ascii=False, indent=1, default=str))
        erros = [v["erro"] for v in r.values() if isinstance(v, dict) and v.get("erro")]
        if erros:
            raise CommandError("; ".join(erros))  # quem roda à mão vê que algum serviço não veio

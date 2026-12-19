"""python manage.py rodar_motor [--historico ARQ_OU_PASTA] [--usuario LOGIN]

Roda o motor gerencial (motor/nucleo) sobre as bases prontas mais recentes e o histórico do painel de auditoria mais
recente. Grava em JUDHUB_PASTA_DADOS/motor/<data_hora>/: dados.json (interno), dados_externo.json (sem casos
identificados), painel_interno.html, painel_externo.html e resumo.json (por último). Registra a rodada na auditoria.
"""
import datetime as dt
import getpass
import json
import os
import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from judhub.desempenho import FilhosEmVelocidadeNormal

from auditoria.models import RegistroAuditoria, registrar
from motor import execucao as ex
from motor import acompanhamento, atualizacao, banco_dinheiro, base_projuris, base_projuris_fontes, consulta, fontes, foto, ia_tabelas, mudancas, painel, pbl_no_motor, projuris_api_motor
from motor.models import AcompanhamentoRodada


class Command(BaseCommand):
    help = "Roda o motor gerencial sobre as bases prontas e grava dados.json em C:\\JudHub\\dados\\motor."

    def add_arguments(self, parser):
        parser.add_argument("--historico", help="historico.csv.gz do painel de auditoria (ou a pasta dele)")
        parser.add_argument("--usuario", help="quem pediu a rodada (vai para o registro de auditoria)")

    def handle(self, *args, **op):
        with FilhosEmVelocidadeNormal():  # o motor e as conversões são processos filhos
            return self._rodar(**op)

    def _rodar(self, **op):
        quem = op.get("usuario") or f"linha de comando ({getpass.getuser()})"
        inicio = dt.datetime.now()
        inicio_tz = timezone.now()  # fontes que mudaram até aqui entram nesta rodada
        detalhe = {"comando": "rodar_motor", "inicio": inicio.isoformat(timespec="seconds")}
        tmp = None
        trava = None
        try:
            try:
                trava = atualizacao.assumir(quem)  # uma rodada de cada vez (tela ou linha de comando)
            except atualizacao.JaRodando as e:
                raise CommandError(str(e))
            hist = ex.achar_historico(op.get("historico"))
            detalhe["historico"] = {"arquivo": hist.name,
                                    "alterado_em": dt.datetime.fromtimestamp(hist.stat().st_mtime).isoformat(timespec="seconds")}
            pasta = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "motor" / f"{ex.carimbo()}_{os.getpid()}")
            saida = pasta / "dados.json"
            tmp = ex.criar_tmp("motor")
            prontas = ex.pasta_prontas()  # fixada no início: a rodada inteira lê das mesmas bases
            detalhe["origem_das_bases"] = "área das fontes" if prontas != ex.prontas_da_consolidacao() else "consolidação"
            # ProJuris pela API (quando ligado): garantias e liberações da API numa cópia das bases (links); se a
            # conferência com as prontas falhar, a rodada segue com as prontas e a tela avisa
            prontas, detalhe["projuris_api"] = projuris_api_motor.preparar_para_rodada(prontas, tmp)
            # PBL: a extração completa mais os relatórios diários (cópia exata do pbl_diarios.py da consolidação, noutra
            # cópia por links); sem relatório novo, ou se algo falhar, as bases como estão (o motivo vai no detalhe)
            prontas, detalhe["pbl_diarios"] = pbl_no_motor.preparar_para_rodada(prontas, tmp)
            # foto caso a caso de hoje, com as bases desta rodada (quando ligada); se não passar nas conferências, vale a anterior
            hist, detalhe["foto"] = foto.preparar_para_rodada(prontas, hist, tmp)
            detalhe["historico"]["foto"] = detalhe["foto"].get("data", "")
            bases_antes = ex.retrato_das_bases(hist, prontas)
            try:
                resumo, seg_int = ex.rodar(ex.SCRIPT_APP, saida, hist, tmp, prontas=prontas, dump_processos=tmp / "ia")
            except CommandError as e:
                # a gravação da situação por processo (só para as tabelas para IA) não pode derrubar a rodada: de novo sem
                # ela. A conferência da leitura do número do processo e o tempo-limite valem para a rodada inteira.
                if "conferência da leitura" in str(e) or "minutos e foi interrompido" in str(e):
                    raise
                primeira = ex.descrever_falha(e)
                detalhe["tabelas_ia_erro"] = "a 1ª tentativa do motor (com a situação por processo) falhou, pode não ter sido por ela: " + primeira
                shutil.rmtree(tmp / "ia", ignore_errors=True)  # dentro da pasta temporária desta rodada
                try:
                    resumo, seg_int = ex.rodar(ex.SCRIPT_APP, saida, hist, tmp, prontas=prontas)
                except CommandError as e2:  # as duas falharam: a mensagem leva as duas
                    raise CommandError(f"{e2} (1ª tentativa: {primeira})"[:900])
            # versão externa (sem casos identificados), em seguida e não ao mesmo tempo: a máquina tem pouca memória livre
            _, seg_ext = ex.rodar(ex.SCRIPT_APP, pasta / "dados_externo.json", hist, tmp, externo=True, prontas=prontas)
            if ex.retrato_das_bases(hist, prontas) != bases_antes:  # interna e externa têm que sair das mesmas bases
                raise CommandError("As bases prontas mudaram durante a rodada (chegou base nova). Rode de novo.")
            segundos = round(seg_int + seg_ext, 1)
            dados = json.loads(saida.read_text(encoding="utf-8"))
            tot = ex.totais(dados, hist)
            try:  # o mesmo total em três quadros do painel tem que ser um número só; é aviso, nunca derruba a rodada
                difs = ex.bloqueios_diferentes(dados)
                if difs:
                    detalhe["bloqueios_diferentes"] = difs
                    self.stderr.write("aviso: " + "; ".join(difs))
            except Exception as e:
                detalhe["bloqueios_diferentes_erro"] = ex.descrever_falha(e)
            # tabelas por processo para IA (só no painel interno): se falharem, o painel sai sem elas e a rodada vale
            ia = None
            if "tabelas_ia_erro" not in detalhe:
                try:
                    r_ia = ia_tabelas.gerar(prontas, tmp / "ia", tmp)
                    ia, detalhe["tabelas_ia"] = r_ia["marcadores"], r_ia["resumo"]
                except Exception as e:
                    detalhe["tabelas_ia_erro"] = ex.descrever_falha(e)
                # a lista de processos e as requisições são lidas de novo das bases: têm que ser as mesmas da rodada
                if ia is not None and ex.retrato_das_bases(hist, prontas) != bases_antes:
                    ia = None
                    detalhe.pop("tabelas_ia", None)
                    detalhe["tabelas_ia_erro"] = "as bases mudaram enquanto as tabelas para IA eram montadas"
            try:
                painel.gravar_paineis(pasta, tmp, ia=ia)
            except Exception as e:
                if ia is None:
                    raise
                # o painel com as tabelas não saiu (memória, por exemplo): sai sem elas, e a rodada vale
                detalhe.pop("tabelas_ia", None)
                detalhe["tabelas_ia_erro"] = "o painel com as tabelas para IA não foi gravado: " + ex.descrever_falha(e)
                ia = None
                painel.gravar_paineis(pasta, tmp)
            # base de consulta da busca e da ficha (só leitura das bases; números do motor desta mesma rodada)
            consulta.construir(prontas, saida, pasta / consulta.ARQUIVO, tmp / "duckdb")
            # acompanhamento da Judicialização: retrato por processo, mudanças desde a rodada anterior e conferência com
            # o painel. Se falhar, a rodada vale do mesmo jeito (a tela de acompanhamento mostra que esta rodada não tem)
            acomp = None
            try:
                acomp = acompanhamento.construir(prontas, saida, pasta, anterior=acompanhamento.anterior_com_acompanhamento(pasta.parent, pasta))
                detalhe["acompanhamento"] = {"conferencia_ok": acomp["conferencia"]["ok"], "anterior": acomp["anterior"]}
            except Exception as e:
                detalhe["acompanhamento_erro"] = ex.descrever_falha(e)
            # banco do dinheiro, das liminares e dos processos (PostgreSQL): montado agora, carregado só com a rodada completa.
            # Se falhar ou não bater com o painel, a rodada vale e o banco fica com a rodada anterior
            if ex.retrato_das_bases(hist, prontas) != bases_antes:
                raise CommandError("As bases prontas mudaram durante a rodada (chegou base nova). Rode de novo.")
            banco = None
            if ia is not None:
                try:
                    banco = banco_dinheiro.montar(tmp / "ia", saida, prontas, tmp)
                    detalhe["banco_dinheiro"] = {"conferencia_ok": banco[1].get("conferencia_ok"), "linhas": banco[1].get("linhas"),
                                                 "universo": banco[1].get("universo"), "universo_erro": banco[1].get("universo_erro")}
                except Exception as e:
                    detalhe["banco_dinheiro_erro"] = ex.descrever_falha(e)
                # base nova chegando enquanto o banco era montado: o painel desta rodada vale; o banco espera a próxima
                if banco is not None and ex.retrato_das_bases(hist, prontas) != bases_antes:
                    banco = None
                    detalhe.pop("banco_dinheiro", None)
                    detalhe["banco_dinheiro_erro"] = "chegou base nova enquanto o banco era montado: fica para a próxima rodada"
            else:
                detalhe["banco_dinheiro_erro"] = "sem as tabelas para IA nesta rodada: o banco segue com a rodada anterior"
            detalhe.update(resultado="ok", duracao_s=segundos, bases=resumo.get("bases", {}), saida=str(saida), totais=tot)
            # resumo.json por último: é ele que marca a rodada como completa para as telas
            # o registro vem antes: rodada que não ficou registrada não é servida
            registrar(None, RegistroAuditoria.Evento.RODADA_MOTOR, usuario_nome=quem, **detalhe)
            parcial = pasta / "resumo.json.parcial"
            parcial.write_text(json.dumps({"resumo_do_motor": resumo, "totais": tot, "historico": detalhe["historico"],
                                           "concluida_em": dt.datetime.now().isoformat(timespec="seconds"),
                                           "tabelas_ia": detalhe.get("tabelas_ia") or {"erro": detalhe.get("tabelas_ia_erro", "")},
                                           "duracao_s": segundos}, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(parcial, pasta / "resumo.json")
            if banco is not None:  # resultado da carga em banco_dinheiro.json na pasta da rodada (o registro da rodada já foi feito)
                try:
                    antes = mudancas.retrato()
                    res_banco = {"carregado": True, **banco_dinheiro.carregar(*banco, rodada=pasta.name)}
                    try:
                        mudancas.gravar(pasta, antes, mudancas.retrato())
                    except Exception as e:  # só a comparação da tela
                        self.stderr.write(f"aviso: não gravei o que mudou: {ex.descrever_falha(e)}")
                except Exception as e:
                    res_banco = {"carregado": False, "erro": ex.descrever_falha(e)}
                    self.stderr.write(f"aviso: o banco do dinheiro não foi carregado: {res_banco['erro']}")
                res_banco["conferencia"] = banco[1].get("conferencia")
                res_banco["universo"] = banco[1].get("universo")  # o que o universo ligou (ou por que ficou a ligação anterior)
                res_banco["universo_erro"] = banco[1].get("universo_erro")
            elif "banco_dinheiro_erro" in detalhe:
                res_banco = {"carregado": False, "erro": detalhe["banco_dinheiro_erro"]}
            else:
                res_banco = None
            if res_banco is not None:
                try:
                    (pasta / "banco_dinheiro.json").write_text(json.dumps(res_banco, ensure_ascii=False, indent=1), encoding="utf-8")
                except Exception as e:  # a rodada já está completa e registrada: só avisa
                    self.stderr.write(f"aviso: não gravei banco_dinheiro.json: {e}")
            try:  # requisições e andamentos desta rodada, para as tabelas pj_* (as bases da rodada somem com a pasta temporária)
                base_projuris_fontes.guardar(prontas, pasta.name, tmp)
            except Exception as e:
                self.stderr.write(f"aviso: não guardei requisições e andamentos para a base do ProJuris: {ex.descrever_falha(e)}")
            if acomp is not None:
                try:
                    AcompanhamentoRodada.objects.update_or_create(rodada=pasta.name, defaults={
                        "concluida_em": timezone.now(), "data_planilha": acomp["datas"].get("esteira_geral", ""),
                        "totais": acomp["totais"], "mudancas": acomp["mudancas"],
                        "conferencia_ok": acomp["conferencia"]["ok"]})
                except Exception as e:
                    self.stderr.write(f"aviso: não consegui gravar o histórico do acompanhamento: {e}")
            # rodada completa: as fontes que mudaram até o início dela não aguardam mais (falha não chega aqui)
            # só vale se a rodada leu as bases do JudHub (lendo as da consolidação, a mudança da fonte não entrou)
            try:
                if detalhe["origem_das_bases"] == "área das fontes":
                    fontes.rodada_concluida(inicio_tz)
            except Exception as e:  # não desfaz a rodada; no pior caso o agendador roda de novo
                self.stderr.write(f"aviso: não consegui marcar as fontes como atualizadas: {e}")
        except BaseException as e:  # toda falha (inclusive Ctrl+C) vai para o registro
            if detalhe.get("resultado") == "ok":  # falhou depois do registro de sucesso: o registro fica, a falha é anotada
                detalhe["registro_anterior"] = "ok"
            detalhe.update(resultado="falhou", erro=ex.descrever_falha(e),
                           duracao_s=round((dt.datetime.now() - inicio).total_seconds(), 1))
            registrar(None, RegistroAuditoria.Evento.RODADA_MOTOR, usuario_nome=quem, **detalhe)
            raise
        finally:
            try:
                if tmp is not None:
                    ex.apagar_tmp(tmp)
            finally:
                if trava is not None:
                    atualizacao.soltar(trava)
        if not (res_banco and res_banco.get("carregado")):
            base_projuris.anotar_resultado(pasta.name, situacao="falhou", erro="o banco do dinheiro não foi carregado nesta atualização")
        else:  # tabelas pj_*: depois de tudo, em outro processo; falha lá não muda a rodada
            try:
                base_projuris.iniciar_depois_da_rodada(pasta)
            except Exception as e:
                self.stderr.write(f"aviso: não iniciei a carga da base do ProJuris: {ex.descrever_falha(e)}")
        self.stdout.write(self.style.SUCCESS(f"Motor rodou em {segundos} s. Saída: {saida}"))
        self.stdout.write(json.dumps(tot, ensure_ascii=False, indent=1))

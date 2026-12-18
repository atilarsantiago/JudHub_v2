"""Fontes de dados, agendador e tela "Fontes de dados"."""
import datetime as dt
import os
import shutil
import tempfile
import time
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from auditoria.models import RegistroAuditoria
from contas.perfis import ADMINISTRADOR, ANALISTA, GESTAO
from motor import atualizacao, fontes
from motor import execucao as ex
from motor.management.commands import agendador as cmd_agendador
from motor.models import Conferencia, Fonte


class _Pastas:
    """PASTA_DADOS e AREA_FONTES temporárias (dentro de C:\\JudHub\\dados\\tmp) e uma pasta de origem (só lida)."""

    def __enter__(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_fontes_", dir=base))
        self.dados = self.raiz / "dados"
        self.origem = self.raiz / "origem"
        self.dados.mkdir()
        self.origem.mkdir()
        self.ov = override_settings(PASTA_DADOS=self.dados, AREA_FONTES=self.dados / "consolidacao",
                                    PASTA_BASES_CONSOLIDADAS=self.raiz / "consolidacao_original")
        self.ov.enable()
        return self

    def __exit__(self, *a):
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)


def _fonte(**kw):
    d = {"nome": "Planilha", "tipo": Fonte.Tipo.PLANILHA, "formato": Fonte.Formato.PLANILHA, "caminho": "", "padrao": "*.xlsx",
         "intervalo_min": 30}
    d.update(kw)
    return Fonte.objects.create(**d)


def _tocar(p, conteudo, quando=None):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(conteudo)
    if quando:
        os.utime(p, (quando, quando))


def _conversao(*tabelas, conteudo=b"pq"):
    """converter_planilha falso: monta a área de preparo com um .parquet por tabela, como a conversão de verdade."""
    def conv(fonte, copia, data_base):
        preparo = Path(settings.AREA_FONTES) / "preparo"
        for t in tabelas:
            _tocar(preparo / "prontas" / "planilha_judicializacao" / t / f"{data_base}.parquet", conteudo)
        return [{"tabela": t, "linhas": 5} for t in tabelas], preparo
    return conv


def _publicada(tabela, data):
    return Path(settings.AREA_FONTES) / "prontas" / "planilha_judicializacao" / tabela / f"{data}.parquet"


class PlanilhaTest(TestCase):
    def test_sem_mudanca_mudanca_e_conteudo_igual(self):
        with _Pastas() as t:
            arq = t.origem / "Base V7.xlsx"
            # duas datas do mesmo dia, no passado (ontem ao meio-dia): a data da base vem da data do arquivo, e
            # "agora - 1 h" e "agora" caem em dias diferentes entre 00:00 e 01:00
            t0 = dt.datetime.combine(dt.date.today() - dt.timedelta(days=1), dt.time(12)).timestamp()
            _tocar(arq, b"versao 1", t0)
            _tocar(t.origem / "~$Base V7.xlsx", b"trava do excel")  # temporário do Office é ignorado
            f = _fonte(caminho=str(t.origem))
            with mock.patch.object(fontes, "converter_planilha", side_effect=_conversao("esteira_geral", "kanban")) as conv:
                c1 = fontes.conferir(f, esperar_s=0)
                self.assertEqual(c1.resultado, "atualizada")
                self.assertEqual(c1.detalhe["linhas"], 10)
                self.assertTrue(f.aguardando_rodada)
                data = c1.detalhe["data_base"]
                self.assertEqual(_publicada("kanban", data).read_bytes(), b"pq")  # publicada para o motor
                self.assertFalse((t.dados / "consolidacao" / "preparo").exists())  # o preparo some
                self.assertIsNone(fontes.publicacao_pendente())  # terminou: sem marca de publicação
                copia = conv.call_args[0][1]
                self.assertTrue(Path(copia).is_relative_to(t.dados / "fontes"))
                self.assertEqual(Path(copia).read_bytes(), b"versao 1")
                self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "sem_mudanca")  # nada mudou: nem copia
                os.utime(arq, (t0 + 60, t0 + 60))  # só a hora mudou, no mesmo dia: conteúdo igual
                self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "sem_mudanca")
                _tocar(arq, b"versao 2 maior")
                self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "atualizada")
                self.assertEqual(conv.call_count, 2)
            self.assertEqual(arq.read_bytes(), b"versao 2 maior")  # a fonte nunca é alterada
            self.assertIsNotNone(f.proxima)
            self.assertAlmostEqual((f.proxima - f.ultima_conferencia).total_seconds(), 30 * 60, delta=1)

    def test_arquivo_mudando_espera(self):
        with _Pastas() as t:
            arq = t.origem / "p.xlsx"
            _tocar(arq, b"a")
            f = _fonte(caminho=str(arq))
            estados = iter([{"tamanho": 1, "mtime_ns": 1}, {"tamanho": 1, "mtime_ns": 1}, {"tamanho": 2, "mtime_ns": 2}])
            with mock.patch.object(fontes, "_estat", side_effect=lambda p: next(estados)):
                c = fontes.conferir(f, esperar_s=0)
            self.assertEqual(c.resultado, "aguardando")
            self.assertFalse(f.aguardando_rodada)
            self.assertLess((f.proxima - timezone.now()).total_seconds(), 120)  # tenta de novo em 1 minuto

    def test_pasta_inexistente_e_erro_de_conversao_ficam_registrados(self):
        with _Pastas() as t:
            f = _fonte(caminho=str(t.origem / "nao_existe"))
            c = fontes.conferir(f, esperar_s=0)
            self.assertEqual((c.resultado, f.situacao), ("erro", Fonte.Situacao.ERRO))
            self.assertIn("não encontrado", f.erro)
            _tocar(t.origem / "p.xlsx", b"x")
            f.caminho = str(t.origem)
            f.save()
            with mock.patch.object(fontes, "converter_planilha", side_effect=RuntimeError("a conversão falhou")):
                c = fontes.conferir(f, esperar_s=0)
            self.assertEqual(c.resultado, "erro")
            self.assertFalse(f.aguardando_rodada)
            self.assertEqual(list((t.dados / "fontes" / str(f.pk)).iterdir()), [])  # cópia que não converteu sai
            self.assertIsNone(fontes.publicacao_pendente())
            self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "erro")  # não marcou como copiada: tenta de novo

    def test_conversao_que_falha_nao_mexe_nas_bases_do_motor(self):
        with _Pastas() as t:
            arq = t.origem / "p.xlsx"
            _tocar(arq, b"v1", time.time() - 3600)
            f = _fonte(caminho=str(t.origem))
            with mock.patch.object(fontes, "converter_planilha", side_effect=_conversao("esteira_geral", "kanban")):
                data = fontes.conferir(f, esperar_s=0).detalhe["data_base"]
            _tocar(arq, b"v2 nova", time.time() - 3600)

            def parcial(fonte, copia, data_base):  # converteu uma tabela e caiu na outra
                _tocar(Path(settings.AREA_FONTES) / "preparo" / "prontas" / "planilha_judicializacao" / "kanban" /
                       f"{data_base}.parquet", b"novo")
                raise RuntimeError("a conversão falhou na esteira geral")
            with mock.patch.object(fontes, "converter_planilha", side_effect=parcial):
                self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "erro")
            self.assertEqual(_publicada("kanban", data).read_bytes(), b"pq")  # o motor segue com o conjunto anterior

    def test_caminho_trocado_durante_a_conferencia(self):
        with _Pastas() as t:
            _tocar(t.origem / "p.xlsx", b"v1", time.time() - 3600)
            f = _fonte(caminho=str(t.origem))
            conv = _conversao("kanban")

            def mudar_no_meio(fonte, copia, data_base):
                Fonte.objects.filter(pk=fonte.pk).update(caminho=str(t.origem / "nova"), intervalo_min=99, nome="Nova")
                return conv(fonte, copia, data_base)
            with mock.patch.object(fontes, "converter_planilha", side_effect=mudar_no_meio):
                fontes.conferir(f, esperar_s=0)
            f.refresh_from_db()
            self.assertEqual((f.caminho, f.intervalo_min, f.nome), (str(t.origem / "nova"), 99, "Nova"))  # fica o do admin
            self.assertEqual(f.assinatura, {})  # o caminho novo é conferido do zero, já
            self.assertLessEqual(f.proxima, timezone.now())

    def test_escolhe_o_mais_recente_que_casa_com_o_padrao(self):
        with _Pastas() as t:
            _tocar(t.origem / "a" / "planilha_judicializacao" / "velha.xlsx", b"1", time.time() - 7200)
            _tocar(t.origem / "b" / "planilha_judicializacao" / "nova.xlsx", b"2", time.time() - 60)
            _tocar(t.origem / "b" / "outra" / "maisnova.xlsx", b"3", time.time())
            f = _fonte(caminho=str(t.origem), padrao="*/planilha_judicializacao/*.xlsx")
            self.assertEqual(fontes.achar_arquivo(f).name, "nova.xlsx")


class ProntasTest(TestCase):
    @mock.patch.object(fontes, "CONFIRMA_REMOCAO_S", 0)
    def test_espelha_novos_nao_apaga_e_nao_passa_por_cima_do_convertido(self):
        with _Pastas() as t:
            orig = t.origem / "projuris"
            _tocar(orig / "processos" / "2026-12-10.parquet", b"p1", time.time() - 3600)
            f = _fonte(nome="ProJuris", tipo=Fonte.Tipo.PROJURIS, formato=Fonte.Formato.PRONTAS, caminho=str(orig))
            c = fontes.conferir(f, esperar_s=0)
            self.assertEqual((c.resultado, c.detalhe["copiados"]), ("atualizada", 1))
            alvo = t.dados / "consolidacao" / "prontas" / "projuris" / "processos" / "2026-12-10.parquet"
            self.assertEqual(alvo.read_bytes(), b"p1")
            self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "sem_mudanca")
            _tocar(orig / "processos" / "2026-12-16.parquet", b"p2")
            c = fontes.conferir(f, esperar_s=0)
            self.assertEqual(c.detalhe["copiados"], 1)
            # a origem voltou um arquivo para uma versão mais antiga: copia de novo (vale a origem, não a data)
            _tocar(orig / "processos" / "2026-12-10.parquet", b"p1 de volta", time.time() - 86400)
            self.assertEqual(fontes.conferir(f, esperar_s=0).detalhe["copiados"], 1)
            self.assertEqual(alvo.read_bytes(), b"p1 de volta")
            # a origem tirou um arquivo: sai da área também (arquivado em dados\fontes\removidos, não apagado)
            (orig / "processos" / "2026-12-16.parquet").unlink()
            c = fontes.conferir(f, esperar_s=0)
            self.assertEqual((c.resultado, c.detalhe["removidos"]), ("atualizada", 1))
            self.assertFalse((alvo.parent / "2026-12-16.parquet").exists())
            self.assertEqual(len(list((t.dados / "fontes" / "removidos").rglob("2026-12-16.parquet"))), 1)

    def test_convertido_pelo_judhub_nao_e_substituido_nem_removido_pela_copia(self):
        with _Pastas() as t:
            _tocar(t.origem / "p.xlsx", b"v1", time.time() - 3600)
            fp = _fonte(caminho=str(t.origem))
            with mock.patch.object(fontes, "converter_planilha", side_effect=_conversao("kanban", conteudo=b"convertido")):
                data = fontes.conferir(fp, esperar_s=0).detalhe["data_base"]
            pl = t.origem / "consolidacao_planilha"
            _tocar(pl / "kanban" / f"{data}.parquet", b"da consolidacao", time.time() - 7200)
            _tocar(pl / "kanban" / "2026-01-01.parquet", b"antiga", time.time() - 7200)
            f = _fonte(nome="Planilha prontas", formato=Fonte.Formato.PRONTAS, caminho=str(pl))
            c = fontes.conferir(f, esperar_s=0)
            self.assertEqual(c.detalhe["copiados"], 1)
            self.assertEqual(_publicada("kanban", data).read_bytes(), b"convertido")
            (pl / "kanban" / f"{data}.parquet").unlink()
            fontes.conferir(f, esperar_s=0)
            self.assertTrue(_publicada("kanban", data).is_file())

    def test_espera_a_pasta_ficar_quieta(self):
        with _Pastas() as t:
            orig = t.origem / "pbl"
            _tocar(orig / "liminares" / "2026-12-16.parquet", b"x")  # acabou de mudar
            f = _fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(orig))
            with mock.patch.object(fontes.time, "sleep"):
                self.assertEqual(fontes.conferir(f, esperar_s=5).resultado, "aguardando")
                _tocar(orig / "liminares" / "2026-12-16.parquet", b"x", time.time() - fontes.QUIETO_PRONTAS_S - 5)
                self.assertEqual(fontes.conferir(f, esperar_s=5).resultado, "atualizada")

    def test_publicacao_interrompida_bloqueia_o_motor_e_e_refeita(self):
        with _Pastas() as t:
            for s in ("projuris", "pbl", "planilha_judicializacao", "deliberacao"):
                _tocar(t.origem / s / "t" / "2026-12-15.parquet", b"x", time.time() - 3600)
                tipo = {"planilha_judicializacao": "planilha"}.get(s, s)
                fontes.conferir(_fonte(nome=s, tipo=tipo, formato=Fonte.Formato.PRONTAS, caminho=str(t.origem / s)),
                                esperar_s=0)
            self.assertEqual(ex.pasta_prontas(), t.dados / "consolidacao" / "prontas")
            f = Fonte.objects.get(nome="pbl")
            f.aguardando_rodada = False
            f.save()
            # o agendador morreu no meio da cópia (um arquivo novo já copiado, outro substituído pela metade do conjunto)
            area = t.dados / "consolidacao" / "prontas"
            _tocar(t.origem / "pbl" / "t" / "2026-12-16.parquet", b"y", time.time() - 3600)
            pub = fontes.Publicacao(f)
            pub.substituir(t.origem / "pbl" / "t" / "2026-12-16.parquet", "pbl/t/2026-12-16.parquet")
            _tocar(t.dados / "novo_conteudo", b"z")
            pub.substituir(t.dados / "novo_conteudo", "projuris/t/2026-12-15.parquet")
            from django.core.management.base import CommandError
            with self.assertRaises(CommandError):
                ex.pasta_prontas()  # conjunto possivelmente incompleto: o motor não roda
            with mock.patch.object(atualizacao, "iniciar"), \
                    mock.patch("motor.management.commands.agendador.close_old_connections"):
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=open(os.devnull, "w"))
            f.refresh_from_db()
            self.assertTrue(f.aguardando_rodada)  # a mudança não se perdeu: desfeita e conferida de novo
            self.assertIsNone(fontes.publicacao_pendente())
            self.assertEqual(ex.pasta_prontas(), area)
            self.assertEqual((area / "projuris" / "t" / "2026-12-15.parquet").read_bytes(), b"x")  # voltou o anterior
            self.assertEqual((area / "pbl" / "t" / "2026-12-16.parquet").read_bytes(), b"y")  # e o novo entrou inteiro
            self.assertFalse((t.dados / "consolidacao" / "reserva").exists())

    def test_falha_no_meio_da_copia_volta_ao_conjunto_anterior(self):
        with _Pastas() as t:
            orig = t.origem / "projuris"
            _tocar(orig / "a" / "2026-12-10.parquet", b"a1", time.time() - 3600)
            _tocar(orig / "b" / "2026-12-10.parquet", b"b1", time.time() - 3600)
            f = _fonte(nome="ProJuris", tipo=Fonte.Tipo.PROJURIS, formato=Fonte.Formato.PRONTAS, caminho=str(orig))
            fontes.conferir(f, esperar_s=0)
            area = t.dados / "consolidacao" / "prontas"
            controle = (area / "controle.json").read_bytes()
            _tocar(orig / "a" / "2026-12-10.parquet", b"a2 nova", time.time() - 1800)
            _tocar(orig / "c" / "2026-12-16.parquet", b"c1", time.time() - 1800)
            copia = shutil.copy2
            chamadas = []

            def falha_na_segunda(o, d, *a, **k):
                chamadas.append(o)
                if len(chamadas) == 2:
                    raise OSError("OneDrive: arquivo indisponível")
                return copia(o, d, *a, **k)
            with mock.patch.object(fontes.shutil, "copy2", side_effect=falha_na_segunda):
                c = fontes.conferir(f, esperar_s=0)
            self.assertEqual(c.resultado, "erro")
            self.assertEqual((area / "projuris" / "a" / "2026-12-10.parquet").read_bytes(), b"a1")
            self.assertFalse((area / "projuris" / "c").exists() and any((area / "projuris" / "c").iterdir()))
            self.assertEqual((area / "controle.json").read_bytes(), controle)
            self.assertIsNone(fontes.publicacao_pendente())
            self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "atualizada")  # na próxima, entra inteiro
            self.assertEqual((area / "projuris" / "a" / "2026-12-10.parquet").read_bytes(), b"a2 nova")

    def _pbl_publicada(self, t):
        orig = t.origem / "pbl"
        _tocar(orig / "t" / "a.parquet", b"v1", time.time() - 3600)
        f = _fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(orig))
        fontes.conferir(f, esperar_s=0)
        _tocar(orig / "t" / "a.parquet", b"v2", time.time() - 1800)
        return f, orig, t.dados / "consolidacao" / "prontas" / "pbl" / "t" / "a.parquet"

    def test_conclusao_interrompida_e_terminada_e_nao_desfeita(self):
        with _Pastas() as t:
            f, orig, alvo = self._pbl_publicada(t)
            with mock.patch.object(fontes, "_terminar_conclusao", side_effect=OSError("antivírus segurando a pasta")):
                with self.assertRaises(OSError):
                    fontes.conferir(f, esperar_s=0)  # gravou a conferência; parou ao guardar a reserva
            f.refresh_from_db()
            self.assertTrue(f.aguardando_rodada)
            self.assertTrue(fontes.publicacao_pendente()["concluida"])
            self.assertEqual(fontes.recuperar_publicacao(), [])  # termina, não desfaz, não confere de novo
            self.assertEqual(alvo.read_bytes(), b"v2")
            self.assertIsNone(fontes.publicacao_pendente())
            self.assertFalse((t.dados / "consolidacao" / "reserva").exists())
            self.assertEqual(len(list((t.dados / "fontes" / "removidos").rglob("a.parquet"))), 1)  # v1 guardada
            f.refresh_from_db()
            self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "sem_mudanca")

    def test_erro_depois_da_copia_desfaz_e_confere_de_novo(self):
        with _Pastas() as t:
            f, orig, alvo = self._pbl_publicada(t)
            reg = fontes._registrar
            chamadas = []

            def falha_ao_registrar_atualizada(fonte, resultado, *a, **k):
                chamadas.append(resultado)
                if resultado == "atualizada":
                    raise RuntimeError("banco caiu por um instante")
                return reg(fonte, resultado, *a, **k)
            with mock.patch.object(fontes, "_registrar", side_effect=falha_ao_registrar_atualizada):
                self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "erro")
            self.assertEqual(alvo.read_bytes(), b"v1")  # desfeito
            f.refresh_from_db()
            self.assertEqual(f.assinatura, {})  # e a próxima confere do zero: a mudança não se perde
            self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "atualizada")
            self.assertEqual(alvo.read_bytes(), b"v2")

    def test_copia_para_a_reserva_pela_metade_nao_estraga_o_controle(self):
        with _Pastas() as t:
            f, orig, alvo = self._pbl_publicada(t)
            controle = t.dados / "consolidacao" / "prontas" / "controle.json"
            bom = controle.read_bytes()
            copia = shutil.copy2

            def trunca(o, d, *a, **k):
                if str(o).endswith("controle.json"):
                    Path(d).write_bytes(b"{pela met")
                    raise OSError("disco cheio")
                return copia(o, d, *a, **k)
            with mock.patch.object(fontes.shutil, "copy2", side_effect=trunca):
                self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "erro")
            self.assertEqual(controle.read_bytes(), bom)
            self.assertEqual(alvo.read_bytes(), b"v1")
            self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "atualizada")

    def test_origem_mudando_durante_a_copia_espera_e_desfaz(self):
        with _Pastas() as t:
            f, orig, alvo = self._pbl_publicada(t)
            substituir = fontes.Publicacao.substituir

            def muda_depois(pub, origem, rel):
                substituir(pub, origem, rel)
                _tocar(orig / "t" / "a.parquet", b"v3", time.time())  # alguém gravou de novo bem agora
            with mock.patch.object(fontes.Publicacao, "substituir", muda_depois):
                self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "aguardando")
            self.assertEqual(alvo.read_bytes(), b"v1")
            self.assertIsNone(fontes.publicacao_pendente())
            f.refresh_from_db()
            self.assertEqual(f.assinatura, {})

    def test_conclusao_um_por_um_interrompida_termina_depois(self):
        with _Pastas() as t:
            f, orig, alvo = self._pbl_publicada(t)
            _tocar(orig / "t" / "b.parquet", b"novo", time.time() - 1800)
            troca = os.replace
            vezes = {"n": 0}

            def falha(a, b):
                if Path(a).name == "reserva":
                    raise PermissionError("pasta presa")
                if "removidos" in str(b):
                    vezes["n"] += 1
                    if vezes["n"] == 2:
                        raise PermissionError("arquivo preso")
                return troca(a, b)
            with mock.patch.object(fontes.os, "replace", side_effect=falha), self.assertRaises(OSError):
                fontes.conferir(f, esperar_s=0)
            self.assertEqual(fontes.recuperar_publicacao(), [])
            self.assertEqual(alvo.read_bytes(), b"v2")  # não desfez
            self.assertIsNone(fontes.publicacao_pendente())
            self.assertFalse((t.dados / "consolidacao" / "reserva").exists())

    def test_desfazer_nunca_desfaz_publicacao_concluida(self):
        with _Pastas() as t:
            f, orig, alvo = self._pbl_publicada(t)
            with mock.patch.object(fontes, "_terminar_conclusao", side_effect=OSError("preso")), \
                    self.assertRaises(OSError):
                fontes.conferir(f, esperar_s=0)
            fontes.desfazer()
            self.assertEqual(alvo.read_bytes(), b"v2")
            self.assertIsNone(fontes.publicacao_pendente())

    def test_recuperacao_de_fonte_desativada_nao_publica_de_novo(self):
        with _Pastas() as t:
            f, orig, alvo = self._pbl_publicada(t)
            pub = fontes.Publicacao(f)
            pub.substituir(orig / "t" / "a.parquet", "pbl/t/a.parquet")  # parou aqui
            Fonte.objects.filter(pk=f.pk).update(ativa=False)
            self.assertEqual(fontes.recuperar_publicacao(), [])
            self.assertEqual(alvo.read_bytes(), b"v1")

    def test_pasta_renomeada_so_na_maiuscula_nao_tira_bases(self):
        with _Pastas() as t:
            orig = t.origem / "pbl"
            _tocar(orig / "t" / "a.parquet", b"v1", time.time() - 3600)
            f = _fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(orig))
            fontes.conferir(f, esperar_s=0)
            os.rename(orig / "t", orig / "T")
            with mock.patch.object(fontes, "CONFIRMA_REMOCAO_S", 0):
                fontes.conferir(f, esperar_s=0)
                fontes.conferir(f, esperar_s=0)
            self.assertTrue((t.dados / "consolidacao" / "prontas" / "pbl" / "t" / "a.parquet").is_file())

    def test_listagem_parcial_da_origem_nao_tira_bases(self):
        with _Pastas() as t:
            orig = t.origem / "pbl"
            for d in ("2026-12-10", "2026-12-15"):
                _tocar(orig / "liminares" / f"{d}.parquet", b"x", time.time() - 3600)
            _tocar(orig / "bloqueios" / "2026-12-15.parquet", b"x", time.time() - 3600)
            f = _fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(orig))
            fontes.conferir(f, esperar_s=0)
            area = t.dados / "consolidacao" / "prontas" / "pbl"
            (orig / "liminares" / "2026-12-10.parquet").unlink()
            (orig / "bloqueios" / "2026-12-15.parquet").unlink()
            c = fontes.conferir(f, esperar_s=0)  # sumiu agora: espera confirmar
            self.assertEqual(c.detalhe.get("a_confirmar"), 2)
            self.assertTrue((area / "liminares" / "2026-12-10.parquet").is_file())
            with mock.patch.object(fontes, "CONFIRMA_REMOCAO_S", 0):
                c = fontes.conferir(f, esperar_s=0)
            self.assertEqual(c.detalhe["removidos"], 1)
            self.assertFalse((area / "liminares" / "2026-12-10.parquet").exists())
            self.assertTrue((area / "bloqueios" / "2026-12-15.parquet").is_file())  # a última base da tabela fica
            self.assertIn("pbl/bloqueios", c.detalhe["tabelas_mantidas"])

    @mock.patch.object(fontes, "CONFIRMA_REMOCAO_S", 0)
    def test_sumir_muita_coisa_de_uma_vez_e_erro(self):
        with _Pastas() as t:
            orig = t.origem / "pbl"
            for i in range(30):
                _tocar(orig / "t" / f"2026-11-{i % 28 + 1:02d}_{i}.parquet", b"x", time.time() - 3600)
            f = _fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(orig))
            fontes.conferir(f, esperar_s=0)
            for p in sorted((orig / "t").iterdir())[:25]:
                p.unlink()
            c = fontes.conferir(f, esperar_s=0)
            self.assertEqual(c.resultado, "erro")
            self.assertEqual(len(list((t.dados / "consolidacao" / "prontas" / "pbl" / "t").iterdir())), 30)

    def test_controle_ilegivel_e_erro_e_nao_passa_por_cima_do_convertido(self):
        with _Pastas() as t:
            _tocar(t.origem / "p.xlsx", b"v1", time.time() - 3600)
            fp = _fonte(caminho=str(t.origem))
            with mock.patch.object(fontes, "converter_planilha", side_effect=_conversao("kanban", conteudo=b"convertido")):
                data = fontes.conferir(fp, esperar_s=0).detalhe["data_base"]
            (t.dados / "consolidacao" / "prontas" / "controle.json").write_text("{quebrado", encoding="utf-8")
            pl = t.origem / "consolidacao_planilha"
            _tocar(pl / "kanban" / f"{data}.parquet", b"da consolidacao", time.time() - 7200)
            f = _fonte(nome="Planilha prontas", formato=Fonte.Formato.PRONTAS, caminho=str(pl))
            self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "erro")
            self.assertEqual(_publicada("kanban", data).read_bytes(), b"convertido")

    def test_motor_so_le_a_area_com_todos_os_sistemas(self):
        with _Pastas() as t:
            (Path(settings.PASTA_BASES_CONSOLIDADAS) / "prontas").mkdir(parents=True)
            self.assertEqual(ex.pasta_prontas(), ex.prontas_da_consolidacao())
            for s in ("projuris", "pbl", "planilha_judicializacao"):
                orig = t.origem / s
                _tocar(orig / "t" / "2026-12-15.parquet", b"x")
                fontes.conferir(_fonte(nome=s, tipo=s if s != "planilha_judicializacao" else "planilha",
                                       formato=Fonte.Formato.PRONTAS, caminho=str(orig)), esperar_s=0)
            self.assertEqual(ex.pasta_prontas(), ex.prontas_da_consolidacao())  # falta a deliberação
            _tocar(t.origem / "deliberacao" / "t" / "2026-12-10.parquet", b"x")
            fontes.conferir(_fonte(nome="d", tipo="deliberacao", formato=Fonte.Formato.PRONTAS,
                                   caminho=str(t.origem / "deliberacao")), esperar_s=0)
            self.assertEqual(ex.pasta_prontas(), t.dados / "consolidacao" / "prontas")


class LimpezaTest(TestCase):
    def test_apaga_so_copias_velhas_e_fica_a_mais_recente(self):
        with _Pastas() as t:
            velho = time.time() - 10 * 86400
            for nome in ("2026-12-01_080000", "2026-12-02_080000"):
                p = t.dados / "fontes" / "1" / nome
                p.mkdir(parents=True)
                os.utime(p, (velho, velho))
            novo = t.dados / "fontes" / "1" / "2026-12-16_080000"
            novo.mkdir()
            unica = t.dados / "fontes" / "2" / "2026-11-01_080000"
            unica.mkdir(parents=True)
            os.utime(unica, (velho, velho))
            self.assertEqual(fontes.limpar_copias_antigas(), 2)
            self.assertTrue(novo.is_dir() and unica.is_dir())  # a mais recente de cada fonte fica


@mock.patch("motor.management.commands.agendador.close_old_connections")  # no teste a conexão é a da transação do teste
class AgendadorTest(TestCase):
    def test_confere_vencidas_e_roda_o_motor_uma_vez(self, _fechar):
        with _Pastas() as t:
            orig = t.origem / "pbl"
            _tocar(orig / "liminares" / "2026-12-15.parquet", b"x")
            f = _fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(orig), intervalo_min=60)
            nulo = open(os.devnull, "w")
            with mock.patch.object(atualizacao, "iniciar") as iniciar:
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=nulo)
                iniciar.assert_not_called()  # a área ainda não tem todos os sistemas: o motor leria a consolidação
            with mock.patch.object(atualizacao, "iniciar") as iniciar, \
                    mock.patch.object(fontes, "area_pronta", return_value=(True, [])):
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=nulo)
                iniciar.assert_called_once_with("agendador")
                f.refresh_from_db()
                self.assertTrue(f.aguardando_rodada)  # só deixa de aguardar quando a rodada termina bem
                self.assertEqual(f.situacao, Fonte.Situacao.ATUALIZADA)
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=nulo)
                self.assertEqual(iniciar.call_count, 1)  # a rodada acabou de começar: não começa outra
                # a rodada falhou (a fonte segue aguardando): depois de NOVA_TENTATIVA_MIN, tenta de novo
                Conferencia.objects.filter(resultado="rodada_iniciada").update(
                    quando=timezone.now() - dt.timedelta(minutes=61))
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=nulo)
                self.assertEqual(iniciar.call_count, 2)
                # a rodada terminou bem: o rodar_motor desmarca as fontes que mudaram até o início dela
                self.assertEqual(fontes.rodada_concluida(timezone.now()), 1)
                Conferencia.objects.filter(resultado="rodada_iniciada").update(
                    quando=timezone.now() - dt.timedelta(minutes=61))
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=nulo)
                self.assertEqual(iniciar.call_count, 2)
            self.assertIsNone(atualizacao.ler_trava())  # a trava da conferência foi solta
            self.assertTrue(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.CARGA,
                                                             usuario_nome="agendador").exists())
            self.assertTrue(Conferencia.objects.filter(resultado="rodada_iniciada").exists())

    def test_nao_confere_nem_roda_durante_uma_rodada(self, _fechar):
        with _Pastas() as t:
            orig = t.origem / "pbl"
            _tocar(orig / "liminares" / "2026-12-15.parquet", b"x")
            f = _fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(orig))
            atualizacao._criar({"codigo": "c", "pid": os.getpid(), "usuario": "alguém", "desde": ""})
            try:
                with mock.patch.object(atualizacao, "iniciar") as iniciar:
                    call_command("agendador", "--uma-vez", "--sem-espera", stdout=open(os.devnull, "w"))
                    iniciar.assert_not_called()
            finally:
                atualizacao.soltar("c")
            f.refresh_from_db()
            self.assertEqual(f.situacao, Fonte.Situacao.NOVA)
            self.assertFalse(Conferencia.objects.exists())

    def test_pedido_da_tela_confere_todas_as_fontes_e_roda_em_nome_de_quem_pediu(self, _fechar):
        with _Pastas() as t:
            orig = t.origem / "pbl"
            _tocar(orig / "liminares" / "2026-12-15.parquet", b"x")
            futuro = timezone.now() + dt.timedelta(hours=1)  # nenhuma vencida: só o pedido faz conferir
            f1 = _fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(orig), proxima=futuro)
            f2 = _fonte(nome="Desligada", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(orig), ativa=False)
            nulo = open(os.devnull, "w")
            with mock.patch.object(atualizacao, "iniciar") as iniciar:
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=nulo)
                iniciar.assert_not_called()  # sem pedido e sem fonte vencida: nada
                atualizacao.pedir("a_analista")
                self.assertEqual(atualizacao.pedir("outro")["usuario"], "a_analista")  # pedido em aberto vale
                with mock.patch.object(fontes, "conferir", wraps=fontes.conferir) as conferir:
                    call_command("agendador", "--uma-vez", "--sem-espera", stdout=nulo)
                self.assertEqual([c.args[0].pk for c in conferir.call_args_list], [f1.pk])  # todas as ativas
                iniciar.assert_called_once_with("a_analista")  # mesmo com a área incompleta, como o botão sempre fez
                self.assertIsNone(atualizacao.ler_pedido())
                self.assertEqual(Conferencia.objects.get(resultado="rodada_iniciada").detalhe["pedido_por"], "a_analista")
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=nulo)
                self.assertEqual(iniciar.call_count, 1)  # pedido atendido uma vez só
            f2.refresh_from_db()
            self.assertEqual(f2.situacao, Fonte.Situacao.NOVA)

    def test_pedido_espera_rodada_em_andamento_e_pedido_velho_sai(self, _fechar):
        with _Pastas():
            atualizacao.pedir("a_analista")
            atualizacao._criar({"codigo": "c", "pid": os.getpid(), "usuario": "alguém", "desde": ""})
            try:
                with mock.patch.object(atualizacao, "iniciar") as iniciar:
                    call_command("agendador", "--uma-vez", "--sem-espera", stdout=open(os.devnull, "w"))
                    iniciar.assert_not_called()
                self.assertIsNotNone(atualizacao.ler_pedido())  # fica para depois da rodada
            finally:
                atualizacao.soltar("c")
            velho = (dt.datetime.now() - dt.timedelta(hours=3, minutes=1)).isoformat(timespec="seconds")
            atualizacao.arq_pedido().write_text('{"usuario": "x", "quando": "%s"}' % velho, encoding="utf-8")
            self.assertIsNone(atualizacao.ler_pedido())
            self.assertFalse(atualizacao.arq_pedido().exists())

    def test_pedido_tomado_antes_de_iniciar_e_devolvido_se_outra_rodada_comecou(self, _fechar):
        with _Pastas():
            atualizacao.pedir("a_analista")
            cmd = cmd_agendador.Command()
            with mock.patch.object(atualizacao, "iniciar", side_effect=atualizacao.JaRodando("outra")):
                cmd._rodar_pedido(atualizacao.ler_pedido())
            self.assertEqual(atualizacao.ler_pedido()["usuario"], "a_analista")  # volta a valer
            self.assertFalse(Conferencia.objects.exists())
            def apagar_falha(*a, **k):
                raise PermissionError("arquivo aberto pela página")
            with mock.patch.object(atualizacao, "iniciar") as iniciar, mock.patch.object(atualizacao.time, "sleep"), \
                    mock.patch.object(atualizacao.Path, "unlink", apagar_falha):
                cmd._rodar_pedido(atualizacao.ler_pedido())
                cmd._rodar_pedido(atualizacao.ler_pedido())
            self.assertEqual(iniciar.call_count, 1)  # mesmo sem conseguir apagar, o pedido não gera segunda rodada
            self.assertIsNone(atualizacao.ler_pedido())
            self.assertEqual(Conferencia.objects.get(resultado="rodada_iniciada").detalhe["pedido_por"], "a_analista")

    def test_tela_com_agendador_parado_roda_direto_e_descarta_pedido(self, _fechar):
        self.client.force_login(_usuario("a_analista", ANALISTA))
        with _Pastas(), mock.patch("motor.management.commands.agendador.agendador_vivo", return_value=None), \
                mock.patch.object(atualizacao, "iniciar") as iniciar:
            atualizacao.pedir("a_analista")
            r = self.client.get(reverse("motor:atualizar"))
            self.assertNotContains(r, "Pedido recebido")
            self.assertContains(r, "atualização automática está desligada")
            self.assertEqual(self.client.post(reverse("motor:atualizar")).status_code, 302)
            iniciar.assert_called_once_with("a_analista")
            self.assertIsNone(atualizacao.ler_pedido())

    def test_tela_com_agendador_antigo_sem_pedidos_roda_direto(self, _fechar):
        self.client.force_login(_usuario("a_analista", ANALISTA))
        with _Pastas(), mock.patch("motor.management.commands.agendador.agendador_vivo", return_value={"pid": 1}), \
                mock.patch.object(atualizacao, "iniciar") as iniciar:
            self.assertEqual(self.client.post(reverse("motor:atualizar")).status_code, 302)
            iniciar.assert_called_once_with("a_analista")  # agendador de antes desta versão não atende pedidos
            self.assertIsNone(atualizacao.ler_pedido())

    def test_tela_com_agendador_ligado_grava_pedido_sem_rodar_direto(self, _fechar):
        self.client.force_login(_usuario("a_analista", ANALISTA))
        with _Pastas(), mock.patch("motor.management.commands.agendador.agendador_vivo", return_value={"pid": 1, "atende_pedidos": True}), \
                mock.patch.object(atualizacao, "iniciar") as iniciar:
            f = _fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS,
                       proxima=timezone.now() + dt.timedelta(hours=1))
            self.assertEqual(self.client.post(reverse("motor:atualizar")).status_code, 302)
            iniciar.assert_not_called()
            self.assertEqual(atualizacao.ler_pedido()["usuario"], "a_analista")
            f.refresh_from_db()
            self.assertTrue(f.vencida())
            self.assertContains(self.client.get(reverse("motor:atualizar")), "Pedido recebido")

    def test_um_agendador_por_maquina(self, _fechar):
        with _Pastas() as t:
            a = t.dados / "motor" / "agendador.json"
            a.parent.mkdir(parents=True)
            import psutil
            from django.core.management.base import CommandError
            criado = psutil.Process().create_time()
            a.write_text('{"pid": %d, "criado": %r}' % (os.getpid(), criado), encoding="utf-8")
            with self.assertRaises(CommandError):
                call_command("agendador", "--uma-vez", stdout=open(os.devnull, "w"))
            # mesmo número, outro processo (o Windows reaproveitou o número depois de reiniciar): não conta
            a.write_text('{"pid": %d, "criado": %r}' % (os.getpid(), criado - 3600), encoding="utf-8")
            from motor.management.commands.agendador import agendador_vivo
            self.assertIsNone(agendador_vivo())
            a.write_text('{"pid": 999999999}', encoding="utf-8")  # sobra de um agendador que morreu
            call_command("agendador", "--uma-vez", stdout=open(os.devnull, "w"))
            self.assertFalse(a.exists())


def _usuario(login, perfil):
    u = User.objects.create_user(login)
    u.groups.add(Group.objects.get(name=perfil))
    return u


class TelaFontesTest(TestCase):
    def test_so_administrador(self):
        f = _fonte(caminho="C:/qualquer")
        for perfil in (ANALISTA, GESTAO):
            self.client.force_login(_usuario("u_" + perfil[:4], perfil))
            self.assertEqual(self.client.get(reverse("motor:fontes")).status_code, 403)
            self.assertEqual(self.client.post(reverse("motor:fonte", args=[f.pk]), {"acao": "conferir"}).status_code, 403)
            self.assertNotContains(self.client.get(reverse("inicio")), reverse("motor:fontes"))
        self.client.force_login(_usuario("u_adm", ADMINISTRADOR))
        self.assertContains(self.client.get(reverse("motor:fontes")), "Planilha")
        self.assertContains(self.client.get(reverse("inicio")), reverse("motor:fontes"))

    def test_alterar_registra_e_recusa_caminho_dentro_dos_dados(self):
        with _Pastas() as t:
            f = _fonte(caminho=str(t.origem), proxima=timezone.now() + dt.timedelta(hours=1),
                       assinatura={"sha256": "x"})
            self.client.force_login(_usuario("u_adm", ADMINISTRADOR))
            url = reverse("motor:fonte", args=[f.pk])
            base = {"nome": "Planilha", "tipo": "planilha", "formato": "planilha", "padrao": "*.xlsx", "ativa": "on"}
            r = self.client.post(url, {**base, "caminho": str(t.dados / "x"), "intervalo_min": 30})
            self.assertEqual(r.status_code, 200)
            r = self.client.post(url, {**base, "caminho": str(t.origem), "intervalo_min": 2})
            self.assertEqual(r.status_code, 200)  # menos de 5 minutos: recusado
            novo = t.origem / "sharepoint"
            r = self.client.post(url, {**base, "caminho": str(novo), "intervalo_min": 30})
            self.assertRedirects(r, reverse("motor:fontes"), fetch_redirect_response=False)
            f.refresh_from_db()
            self.assertEqual((f.caminho, f.assinatura), (str(novo), {}))  # caminho novo: confere do zero, já
            self.assertLessEqual(f.proxima, timezone.now())
            ev = RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.FONTE).latest("id")
            self.assertEqual(ev.detalhe["acao"], "alterou fonte de dados")
            self.assertEqual(ev.detalhe["depois"]["caminho"], str(novo))
            self.assertEqual(ev.detalhe["antes"]["caminho"], str(t.origem))  # o antes é o valor antigo
            self.client.post(url, {"acao": "conferir"})
            self.assertEqual(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.FONTE).latest("id")
                             .detalhe["acao"], "pediu conferência agora")


class RegrasTest(TestCase):
    def test_rodada_concluida_so_desmarca_o_que_mudou_antes_do_inicio(self):
        inicio = timezone.now()
        antes = _fonte(nome="a", caminho="C:/a", aguardando_rodada=True, ultima_mudanca=inicio - dt.timedelta(minutes=5))
        depois = _fonte(nome="b", tipo="pbl", caminho="C:/b", aguardando_rodada=True,
                        ultima_mudanca=inicio + dt.timedelta(minutes=1))
        fontes.rodada_concluida(inicio)
        antes.refresh_from_db()
        depois.refresh_from_db()
        self.assertEqual((antes.aguardando_rodada, depois.aguardando_rodada), (False, True))

    def test_caminho_de_rede_para_esta_maquina_e_recusado(self):
        with _Pastas() as t:
            self.assertFalse(fontes.caminho_permitido(str(t.dados / "x")))
            self.assertFalse(fontes.caminho_permitido(r"\\localhost\C$\JudHub\dados"))
            self.assertFalse(fontes.caminho_permitido(r"\\127.0.0.1\c$\qualquer"))
            self.assertTrue(fontes.caminho_permitido(str(t.origem)))

    def test_uma_fonte_ativa_por_tipo_e_formato(self):
        from motor.fontes_views import FonteForm
        _fonte(caminho="C:/a")
        d = {"nome": "Outra", "tipo": "planilha", "formato": "planilha", "caminho": "C:/b", "padrao": "*.xlsx",
             "intervalo_min": 30, "ativa": "on"}
        self.assertFalse(FonteForm(d).is_valid())
        self.assertTrue(FonteForm({**d, "formato": "prontas"}).is_valid())
        self.assertTrue(FonteForm({k: v for k, v in d.items() if k != "ativa"}).is_valid())


@mock.patch("motor.management.commands.agendador.close_old_connections")
class AgendadorFalhaTest(TestCase):
    def test_mesma_falha_vai_ao_registro_uma_vez(self, _fechar):
        from motor.management.commands import agendador
        with _Pastas():
            dormidas = {"n": 0}

            def dorme(_s):
                dormidas["n"] += 1
                if dormidas["n"] >= 3:
                    raise KeyboardInterrupt
            with mock.patch.object(agendador.Command, "passada", side_effect=RuntimeError("disco preso")), \
                    mock.patch.object(agendador.time, "sleep", side_effect=dorme), self.assertRaises(KeyboardInterrupt):
                call_command("agendador", "--sem-espera", stdout=open(os.devnull, "w"))
            erros = [r for r in RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.CARGA)
                     if "disco preso" in r.detalhe.get("erro", "")]
            self.assertEqual(len(erros), 1)


class TelaFontesMaisTest(TestCase):
    def test_trocar_o_tipo_confere_do_zero_e_nao_apaga_o_que_o_agendador_gravou(self):
        with _Pastas() as t:
            f = _fonte(nome="X", tipo="projuris", formato="prontas", caminho=str(t.origem), assinatura={"lista": "x"},
                       aguardando_rodada=True, proxima=timezone.now() + dt.timedelta(hours=1))
            self.client.force_login(_usuario("u_adm", ADMINISTRADOR))
            d = {"nome": "X", "tipo": "pbl", "formato": "prontas", "caminho": str(t.origem), "padrao": "*.xlsx",
                 "intervalo_min": 60, "ativa": "on"}
            self.client.post(reverse("motor:fonte", args=[f.pk]), d)
            f.refresh_from_db()
            self.assertEqual((f.tipo, f.assinatura), ("pbl", {}))
            self.assertTrue(f.aguardando_rodada)  # o que o agendador marcou fica
            self.assertLessEqual(f.proxima, timezone.now())

    def test_conferir_agora_pedido_durante_a_conferencia_vale(self):
        with _Pastas() as t:
            _tocar(t.origem / "pbl" / "t" / "2026-12-15.parquet", b"x", time.time() - 3600)
            f = _fonte(nome="PBL", tipo="pbl", formato="prontas", caminho=str(t.origem / "pbl"), intervalo_min=60,
                       proxima=timezone.now() - dt.timedelta(minutes=1))
            espelhar = fontes.espelhar
            pedido = timezone.now()

            def com_pedido(*a, **k):
                Fonte.objects.filter(pk=f.pk).update(proxima=pedido)  # alguém clicou "Conferir agora"
                return espelhar(*a, **k)
            with mock.patch.object(fontes, "espelhar", side_effect=com_pedido):
                fontes.conferir(f, esperar_s=0)
            f.refresh_from_db()
            self.assertEqual(f.proxima, pedido)


class RodadasAntigasTest(TestCase):
    def test_ficam_as_recentes_e_uma_por_dia(self):
        with _Pastas() as t:
            from motor import painel
            raiz = t.dados / "motor"
            agora = dt.datetime(2026, 12, 20, 12, 0)
            nomes = [f"2026-12-20_{h:02d}0000_1" for h in range(1, 10)] + ["2026-12-19_230000_1", "2026-12-19_100000_1",
                                                                           "2026-11-01_100000_1"]
            for n in nomes:
                (raiz / n).mkdir(parents=True)
                (raiz / n / "resumo.json").write_text("{}", encoding="utf-8")
            incompleta = raiz / "2026-12-20_110000_9"
            incompleta.mkdir()
            os.utime(incompleta, (agora.timestamp(), agora.timestamp()))  # começou há pouco
            with mock.patch.object(painel, "rodada_completa", side_effect=lambda p: p.name != incompleta.name):
                apagadas = fontes.limpar_rodadas_antigas(agora)
            ficaram = sorted(p.name for p in raiz.iterdir())
            self.assertIn(incompleta.name, ficaram)  # pode estar rodando
            self.assertEqual([n for n in ficaram if n.startswith("2026-12-20_0")],
                             [f"2026-12-20_{h:02d}0000_1" for h in range(4, 10)])  # as 6 mais recentes
            self.assertIn("2026-12-19_230000_1", ficaram)  # a última do dia
            self.assertNotIn("2026-12-19_100000_1", ficaram)
            self.assertNotIn("2026-11-01_100000_1", ficaram)  # mais de 14 dias
            self.assertEqual(apagadas, 3 + 1 + 1)

    def test_erros_do_motor_saem_depois_de_7_dias(self):
        with _Pastas() as t:
            erros = t.dados / "motor" / "erros"
            erros.mkdir(parents=True)
            agora = dt.datetime(2026, 12, 20, 12, 0)
            velho, novo = erros / "2026-12-10_100000_1.txt", erros / "2026-12-18_100000_1.txt"
            for arq, dias in ((velho, 8), (novo, 2)):
                arq.write_text("detalhe", encoding="utf-8")
                os.utime(arq, (agora.timestamp() - dias * 86400,) * 2)
            self.assertEqual(fontes.limpar_rodadas_antigas(agora), 1)
            self.assertEqual([p.name for p in erros.iterdir()], [novo.name])

    def test_rodada_de_versao_antiga_nao_sai_so_por_ser_antiga(self):
        with _Pastas() as t:
            from motor import painel
            raiz = t.dados / "motor"
            agora = dt.datetime(2026, 12, 20, 12, 0)
            nomes = ["2026-12-20_100000_1", "2026-12-19_100000_1"]
            for n in nomes:
                (raiz / n).mkdir(parents=True)
                (raiz / n / "resumo.json").write_text("{}", encoding="utf-8")
                os.utime(raiz / n, (agora.timestamp() - 3 * 86400,) * 2)
            with mock.patch.object(painel, "rodada_completa", side_effect=lambda p: p.name == nomes[0]):
                self.assertEqual(fontes.limpar_rodadas_antigas(agora), 0)
            self.assertEqual(sorted(p.name for p in raiz.iterdir()), sorted(nomes))


class FontesPadraoTest(TestCase):
    def test_cria_uma_vez(self):
        call_command("criar_fontes_padrao", stdout=open(os.devnull, "w"))
        n = Fonte.objects.count()
        self.assertEqual(n, 6)
        self.assertEqual(Fonte.objects.filter(formato=Fonte.Formato.DIARIOS, tipo=Fonte.Tipo.PBL).count(), 1)
        self.assertEqual(Fonte.objects.get(nome="Planilha da Judicialização").intervalo_min, 30)
        call_command("criar_fontes_padrao", stdout=open(os.devnull, "w"))
        self.assertEqual(Fonte.objects.count(), n)


class ConversaoCopiasTest(TestCase):
    def test_rotinas_de_conversao_sao_copias_exatas(self):
        import hashlib
        import re
        texto = (Path(__file__).resolve().parent / "ORIGEM.md").read_text(encoding="utf-8")
        for nome in fontes.ROTINAS:
            m = re.search(rf"\| `conversao/{re.escape(nome)}` \| `([0-9a-f]{{32}})` \|", texto)
            self.assertIsNotNone(m, f"{nome} sem linha no ORIGEM.md")
            self.assertEqual(hashlib.md5((fontes.CONVERSAO / nome).read_bytes()).hexdigest(), m.group(1), nome)


class ConversaoRealTest(TestCase):
    """Converte de verdade a planilha V7 da consolidação (se estiver nesta máquina) e confere com as bases prontas dela."""

    def test_v7_igual_a_consolidacao(self):
        base = Path(settings.PASTA_BASES_CONSOLIDADAS)
        v7 = sorted(base.glob("brutas/*/planilha_judicializacao/*V7*.xlsx"))
        if not v7:
            self.skipTest("planilha V7 da consolidação não está nesta máquina")
        import duckdb
        arq = v7[-1]
        data = arq.parent.parent.name
        ref = base / "prontas" / "planilha_judicializacao" / "esteira_geral" / f"{data}.parquet"
        if not ref.is_file():
            self.skipTest("a consolidação não tem a esteira geral dessa data")
        with _Pastas() as t:
            f = _fonte(caminho=str(arq))
            tabelas, preparo = fontes.converter_planilha(f, arq, data)
            nomes = {x["tabela"] for x in tabelas}
            self.assertTrue({"esteira_geral", "kanban"} <= nomes, nomes)
            self.assertFalse((t.dados / "consolidacao" / "prontas" / "planilha_judicializacao").exists())  # só no preparo
            fontes.publicar_conversao(f, preparo)
            novo = t.dados / "consolidacao" / "prontas" / "planilha_judicializacao" / "esteira_geral" / f"{data}.parquet"
            c = duckdb.connect()
            q = "SELECT count(*), count(DISTINCT chave_processo), sum(hash(chave_processo)) FROM '{}'"
            self.assertEqual(c.execute(q.format(novo.as_posix())).fetchone(), c.execute(q.format(ref.as_posix())).fetchone())

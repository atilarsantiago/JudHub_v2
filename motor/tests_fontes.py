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


class PlanilhaTest(TestCase):
    def test_sem_mudanca_mudanca_e_conteudo_igual(self):
        with _Pastas() as t:
            arq = t.origem / "Base V7.xlsx"
            _tocar(arq, b"versao 1", time.time() - 3600)
            _tocar(t.origem / "~$Base V7.xlsx", b"trava do excel")  # temporário do Office é ignorado
            f = _fonte(caminho=str(t.origem))
            with mock.patch.object(fontes, "converter_planilha", return_value=[{"tabela": "esteira_geral", "linhas": 5}]) as conv:
                c1 = fontes.conferir(f, esperar_s=0)
                self.assertEqual(c1.resultado, "atualizada")
                self.assertEqual(c1.detalhe["linhas"], 5)
                self.assertTrue(f.aguardando_rodada)
                copia = conv.call_args[0][1]
                self.assertTrue(Path(copia).is_relative_to(t.dados / "fontes"))
                self.assertEqual(Path(copia).read_bytes(), b"versao 1")
                self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "sem_mudanca")  # nada mudou: nem copia
                os.utime(arq, (time.time(), time.time()))  # só a data mudou: conteúdo igual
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
            with mock.patch.object(fontes, "converter_planilha", side_effect=RuntimeError("a conversão falhou")):
                c = fontes.conferir(f, esperar_s=0)
            self.assertEqual(c.resultado, "erro")
            self.assertFalse(f.aguardando_rodada)
            self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "erro")  # não marcou como copiada: tenta de novo

    def test_escolhe_o_mais_recente_que_casa_com_o_padrao(self):
        with _Pastas() as t:
            _tocar(t.origem / "a" / "planilha_judicializacao" / "velha.xlsx", b"1", time.time() - 7200)
            _tocar(t.origem / "b" / "planilha_judicializacao" / "nova.xlsx", b"2", time.time() - 60)
            _tocar(t.origem / "b" / "outra" / "maisnova.xlsx", b"3", time.time())
            f = _fonte(caminho=str(t.origem), padrao="*/planilha_judicializacao/*.xlsx")
            self.assertEqual(fontes.achar_arquivo(f).name, "nova.xlsx")


class ProntasTest(TestCase):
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
            # arquivo na área mais novo que o da origem (ex.: convertido agora da planilha nova): fica
            pl = t.origem / "planilha_judicializacao"
            _tocar(pl / "kanban" / "2026-12-15.parquet", b"da consolidacao", time.time() - 7200)
            area = t.dados / "consolidacao" / "prontas" / "planilha_judicializacao" / "kanban" / "2026-12-15.parquet"
            _tocar(area, b"convertido agora")
            fp = _fonte(nome="Planilha prontas", formato=Fonte.Formato.PRONTAS, caminho=str(pl))
            fontes.conferir(fp, esperar_s=0)
            self.assertEqual(area.read_bytes(), b"convertido agora")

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
            with mock.patch.object(atualizacao, "iniciar") as iniciar:
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=open(os.devnull, "w"))
                iniciar.assert_called_once_with("agendador")
                f.refresh_from_db()
                self.assertFalse(f.aguardando_rodada)
                self.assertEqual(f.situacao, Fonte.Situacao.ATUALIZADA)
                call_command("agendador", "--uma-vez", "--sem-espera", stdout=open(os.devnull, "w"))
                self.assertEqual(iniciar.call_count, 1)  # não venceu de novo, nada mudou: não roda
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

    def test_um_agendador_por_maquina(self, _fechar):
        with _Pastas() as t:
            a = t.dados / "motor" / "agendador.json"
            a.parent.mkdir(parents=True)
            a.write_text('{"pid": %d}' % os.getpid(), encoding="utf-8")
            from django.core.management.base import CommandError
            with self.assertRaises(CommandError):
                call_command("agendador", "--uma-vez", stdout=open(os.devnull, "w"))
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


class FontesPadraoTest(TestCase):
    def test_cria_uma_vez(self):
        call_command("criar_fontes_padrao", stdout=open(os.devnull, "w"))
        n = Fonte.objects.count()
        self.assertEqual(n, 5)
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
            tabelas = fontes.converter_planilha(f, arq, data)
            nomes = {x["tabela"] for x in tabelas}
            self.assertTrue({"esteira_geral", "kanban"} <= nomes, nomes)
            novo = t.dados / "consolidacao" / "prontas" / "planilha_judicializacao" / "esteira_geral" / f"{data}.parquet"
            c = duckdb.connect()
            q = "SELECT count(*), count(DISTINCT chave_processo), sum(hash(chave_processo)) FROM '{}'"
            self.assertEqual(c.execute(q.format(novo.as_posix())).fetchone(), c.execute(q.format(ref.as_posix())).fetchone())

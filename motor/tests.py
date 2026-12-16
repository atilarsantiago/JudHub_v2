"""Testes do motor. Os que vão ao GitHub não leem dados: só conferem as cópias, os comandos e as regras de pasta.
Os que leem as bases reais são pulados quando a pasta das bases não existe (no GitHub ela não existe)."""
import hashlib
import importlib
import io
import re
import tempfile
import unittest
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from auditoria.models import RegistroAuditoria
from motor import execucao as ex

ORIGEM = Path(__file__).resolve().parent / "ORIGEM.md"
def _pasta_teste():
    """Pasta temporária dos testes: dentro de C:\\JudHub\\dados\\tmp quando ela existe (na máquina); no GitHub, a padrão."""
    dados = Path(settings.PASTA_DADOS)
    if dados.is_dir():
        (dados / "tmp").mkdir(exist_ok=True)
        return tempfile.TemporaryDirectory(dir=dados / "tmp")
    return tempfile.TemporaryDirectory()


TEM_BASES = (Path(settings.PASTA_BASES_CONSOLIDADAS) / "prontas").is_dir() and ex.SCRIPT_APP.is_file()


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


class CopiasTest(TestCase):
    def test_md5_das_copias_bate_com_origem_md(self):
        """regras.py e areas.py são cópias exatas; gerencial_dados.py tem o md5 registrado depois do encaixe."""
        texto = ORIGEM.read_text(encoding="utf-8")
        for nome in ("regras.py", "areas.py", "gerencial_dados.py"):
            m = re.search(rf"\| `{re.escape(nome)}` \| `([0-9a-f]{{32}})` \| `([0-9a-f]{{32}})` \|", texto)
            self.assertIsNotNone(m, f"{nome} sem linha no ORIGEM.md")
            self.assertEqual(_md5(ex.NUCLEO / nome), m.group(2), f"{nome} mudou sem atualizar o ORIGEM.md")
            if nome != "gerencial_dados.py":
                self.assertEqual(m.group(1), m.group(2), f"{nome} deveria ser cópia exata")

    def test_regras_importam(self):
        import sys
        sys.path.insert(0, str(ex.NUCLEO))
        try:
            regras = importlib.import_module("regras")
            areas = importlib.import_module("areas")
        finally:
            sys.path.remove(str(ex.NUCLEO))
        self.assertTrue(callable(regras.classe_evento) and callable(regras.bloqueios))
        self.assertTrue(hasattr(areas, "grp"))

    def test_encaixe_sem_caminhos_fixos(self):
        s = ex.SCRIPT_APP.read_text(encoding="utf-8")
        for proibido in ("~/conv_tmp", "~/mnt", "~/py", "Downloads/Painel", "pickle"):
            self.assertNotIn(proibido + "'", s.replace('"', "'"), proibido)
        self.assertIn("os.environ['JUDHUB_MOTOR_PRONTAS']", s)
        self.assertIn("os.environ['JUDHUB_MOTOR_TMP']", s)


class PastasTest(TestCase):
    def test_nao_grava_fora_da_pasta_de_dados(self):
        with _pasta_teste() as d, override_settings(PASTA_DADOS=Path(d) / "dados",
                                                                   PASTA_BASES_CONSOLIDADAS=Path(d) / "bases"):
            ex.pasta_gravavel(Path(d) / "dados" / "motor")
            for ruim in (Path(d) / "bases" / "x", Path(d) / "outra", Path(d) / "dados" / "OneDrive" / "x",
                         Path(d) / "dados" / "Downloads" / "x"):
                with self.assertRaises(CommandError):
                    ex.pasta_gravavel(ruim)

    def test_comparar(self):
        a = {"meta": {"gerado": "1", "x": 1.0}, "L": [1, 2, [3, None]]}
        self.assertEqual(ex.comparar(a, {"meta": {"gerado": "2", "x": 1.0}, "L": [1, 2, [3, None]]})["total"], 0)
        self.assertEqual(ex.comparar(a, {"meta": {"gerado": "1", "x": 1.0000001}, "L": [1, 2, [3, None]]})["total"], 1)
        self.assertEqual(ex.comparar(a, {"meta": {"gerado": "1", "x": 1.0}, "L": [1, 2]})["total"], 1)
        self.assertEqual(ex.comparar(a, {"meta": {"x": 1.0}, "L": [1, 2, [3, None]]})["total"], 1)  # 'gerado' só ignora o valor
        self.assertEqual(ex.comparar({"v": 1}, {"v": 1.0})["total"], 1)  # tipo diferente conta
        self.assertEqual(ex.comparar({"v": float("nan")}, {"v": float("nan")})["total"], 0)

    def test_historico_ausente_falha_e_registra(self):
        with _pasta_teste() as d, override_settings(PASTA_DADOS=Path(d)):
            with self.assertRaises(CommandError):
                call_command("rodar_motor", historico=str(Path(d) / "nao_existe.csv.gz"), usuario="teste", stdout=io.StringIO())
        r = RegistroAuditoria.objects.get(evento=RegistroAuditoria.Evento.RODADA_MOTOR)
        self.assertEqual(r.usuario_nome, "teste")
        self.assertEqual(r.detalhe["resultado"], "falhou")


@unittest.skipUnless(TEM_BASES, "sem a pasta das bases (só roda na máquina)")
class BasesReaisTest(TestCase):
    def test_rodar_motor_com_bases_reais(self):
        base = Path(settings.PASTA_DADOS) / "tmp"  # dados reais só dentro de C:\JudHub\dados
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as d, override_settings(PASTA_DADOS=Path(d)):
            call_command("rodar_motor", usuario="teste", stdout=io.StringIO())
            self.assertEqual(len(list((Path(d) / "motor").glob("*/dados.json"))), 1)
            self.assertEqual(list((Path(d) / "tmp").iterdir()), [])  # temporários apagados
        r = RegistroAuditoria.objects.get(evento=RegistroAuditoria.Evento.RODADA_MOTOR)
        self.assertEqual(r.detalhe["resultado"], "ok")
        self.assertGreater(r.detalhe["totais"]["casos"], 0)


class DeterministaTest(TestCase):
    def test_involucro_troca_para_um_nucleo(self):
        import duckdb
        from motor import determinista
        c = determinista._Conexao(duckdb.connect())
        c.execute("SET memory_limit='200MB'; SET threads=4; SET preserve_insertion_order=false")
        self.assertEqual(c.execute("SELECT current_setting('threads')").fetchone()[0], 1)
        self.assertTrue(c.execute("SELECT current_setting('preserve_insertion_order')").fetchone()[0])


class FalhaRegistradaTest(TestCase):
    def test_qualquer_falha_vai_ao_registro_sem_valores(self):
        from unittest import mock
        with _pasta_teste() as d, override_settings(PASTA_DADOS=Path(d)):
            hist = Path(d) / "historico.csv.gz"
            hist.write_bytes(b"")
            with mock.patch.object(ex, "rodar", side_effect=KeyError("valor secreto")), \
                    mock.patch.object(ex, "retrato_das_bases", return_value=[]), self.assertRaises(KeyError):
                call_command("rodar_motor", historico=str(hist), usuario="teste", stdout=io.StringIO())
        r = RegistroAuditoria.objects.get(evento=RegistroAuditoria.Evento.RODADA_MOTOR)
        self.assertEqual(r.detalhe["resultado"], "falhou")
        self.assertEqual(r.detalhe["erro"], "KeyError")
        self.assertNotIn("valor secreto", str(r.detalhe))

    def test_registro_nao_leva_chaves_internas(self):
        a = {"SF": {"123456-7": [1, 2], "a765432-b": [0]}, "L": [1]}
        b = {"SF": {"123456-7": [1, 9], "a765432-b": [3]}, "L": [1, 2]}
        cont = ex.comparar(a, b, limite=1)["por_bloco"]
        self.assertEqual(cont, {"SF": 2, "L": 1})  # conta todas, não só as listadas
        self.assertNotIn("123456", str(cont))


class SempreDeterministicoTest(TestCase):
    def test_rodar_usa_sempre_o_involucro(self):
        from unittest import mock
        with _pasta_teste() as d, override_settings(PASTA_DADOS=Path(d), PASTA_BASES_CONSOLIDADAS=Path(d) / "bases"):
            (Path(d) / "bases" / "prontas").mkdir(parents=True)  # sem bases reais (também roda no GitHub)
            tmp = ex.criar_tmp("t")
            with mock.patch.object(ex.subprocess, "run", side_effect=RuntimeError("parar")) as run, \
                 self.assertRaises(RuntimeError):
                ex.rodar(ex.SCRIPT_APP, Path(d) / "s.json", Path(d) / "h.csv.gz", tmp)
            comando, amb = run.call_args.args[0], run.call_args.kwargs["env"]
            self.assertEqual(comando[2], str(ex.DETERMINISTA))
            self.assertEqual(comando[3], str(ex.SCRIPT_APP))
            self.assertEqual(amb["PYTHONHASHSEED"], "0")
            ex.apagar_tmp(tmp)

    def test_motor_tem_o_set_que_o_involucro_corrige(self):
        # O invólucro age logo depois do "SET threads" do motor; se essa linha sumir, o modo determinístico não liga.
        self.assertIn("SET threads", ex.SCRIPT_APP.read_text(encoding="utf-8"))

    def test_involucro_falha_se_o_motor_nao_pedir_o_set(self):
        import subprocess
        import sys
        with _pasta_teste() as d:
            falso = Path(d) / "sem_set.py"
            falso.write_text("import duckdb\nduckdb.connect().execute('SELECT 1')\n", encoding="utf-8")
            r = subprocess.run([sys.executable, "-B", str(ex.DETERMINISTA), str(falso)], capture_output=True)
        self.assertEqual(r.returncode, 3)


# ----------------------------------------------------------------------------------------------------------------------
# Painel gerencial (motor/painel.py e motor/views.py). Rodadas de teste com um JSON mínimo, sem nenhum dado de processo.
import base64 as _b64  # noqa: E402
import gzip as _gzip  # noqa: E402
import json as _json  # noqa: E402

from django.contrib.auth.models import Group, User  # noqa: E402
from django.urls import reverse  # noqa: E402

from contas.perfis import ADMINISTRADOR, ANALISTA, GESTAO  # noqa: E402
from motor import painel  # noqa: E402


def _dados_do_html(html):
    m = re.search(r'<script id="dados" type="application/octet-stream">([^<]+)</script>', html)
    return _json.loads(_gzip.decompress(_b64.b64decode(m.group(1))))


# HTML fixo que passa na conferência da versão externa (sem scripts nem dados; data e totais desenhados)
_EXTERNA_FIXA = ('<!DOCTYPE html><html><body><p>versao externa so com totais. Situação em 15/12/2026</p>'
                 '<section id="s1">' + "<b>R$ 1</b>" * 10 + '</section><section id="s6"></section></body></html>')


def _rodada_de_teste(raiz, nome="2026-12-16_090000_1", completa=True):
    pasta = Path(raiz) / "motor" / nome
    pasta.mkdir(parents=True)
    (pasta / "dados.json").write_text(_json.dumps({"meta": {"versao": "interna"}, "EXT": False}), encoding="utf-8")
    (pasta / painel.ARQ_INTERNO).write_text(painel.montar_html(b'{"meta": {"versao": "interna"}}', externo=False), encoding="utf-8")
    # versão externa só com totais: aqui um HTML fixo sem scripts (a geração de verdade precisa de navegador; veja EstaticoTest)
    (pasta / painel.ARQ_EXTERNO).write_text(_EXTERNA_FIXA, encoding="utf-8")
    (pasta / painel.ARQ_EXTERNO_INTERATIVO).write_text(painel.montar_html(b'{"x": 1}', externo=True), encoding="utf-8")
    (pasta / painel.MARCA).write_text(_json.dumps({"versao_montagem": painel.VERSAO_MONTAGEM}), encoding="utf-8")
    if completa:
        (pasta / "resumo.json").write_text(_json.dumps({"resumo_do_motor": {"gerado": "16/12/2026 09:00", "bases": {
            "projuris/andamentos": "2026-12-15", "pbl/liminares": "2026-12-11", "planilha": "2026-12-15"}}}), encoding="utf-8")
    return pasta


class PainelCopiasTest(TestCase):
    def test_modelo_e_excel_sao_copias_exatas(self):
        texto = ORIGEM.read_text(encoding="utf-8")
        for nome, arq in (("gerencial_template.html", painel.MODELO), ("gerencial_xlsx.js", painel.XLSX),
                          ("externo_estatico.py", painel.ESTATICO)):
            m = re.search(rf"\| `{re.escape(nome)}` \| `([0-9a-f]{{32}})` \| `([0-9a-f]{{32}})` \|", texto)
            self.assertIsNotNone(m, f"{nome} sem linha no ORIGEM.md")
            self.assertEqual(m.group(1), m.group(2), f"{nome} deveria ser cópia exata")
            self.assertEqual(_md5(arq), m.group(2), f"{nome} mudou sem atualizar o ORIGEM.md")


class PainelMontagemTest(TestCase):
    def test_interna_tem_casos_e_excel(self):
        html = painel.montar_html(b'{"x": 1}', externo=False)
        self.assertEqual(_dados_do_html(html), {"x": 1})
        self.assertIn('id="s7"', html)
        self.assertIn("CRC_T", html)             # gerador de Excel embutido
        for marca in ("__DADOS__", "__XLSX__", "<!--INT-->", "/*INT*/"):
            self.assertNotIn(marca, html)

    def test_externa_sem_casos_busca_nem_excel(self):
        html = painel.montar_html(b'{"x": 2}', externo=True)
        self.assertEqual(_dados_do_html(html), {"x": 2})
        self.assertNotIn('id="s7"', html)        # seção 7 (casos)
        self.assertNotIn('id="f_busca"', html)   # busca de processo ou pasta
        self.assertNotIn('id="modal"', html)     # lista de casos ao clicar
        self.assertNotIn("CRC_T", html)          # gerador de Excel fica de fora
        self.assertNotIn("painel de auditoria", html)

    def test_rodada_incompleta_nao_conta(self):
        with _pasta_teste() as t, override_settings(PASTA_DADOS=t):
            self.assertIsNone(painel.ultima_rodada())
            antiga = _rodada_de_teste(t, "2026-12-15_080000_1")
            _rodada_de_teste(t, "2026-12-16_080000_2", completa=False)  # ainda rodando: sem resumo.json
            self.assertEqual(painel.ultima_rodada(), antiga)


def _usuario(login, perfil):
    u = User.objects.create_user(login)  # sem senha: os testes entram com force_login
    if perfil:
        u.groups.add(Group.objects.get(name=perfil))
    return u


class PainelTelaTest(TestCase):
    def setUp(self):
        self._t = _pasta_teste()
        t = self._t.__enter__()
        self._ov = override_settings(PASTA_DADOS=t)
        self._ov.enable()
        self.pasta = _rodada_de_teste(t)

    def tearDown(self):
        self._ov.disable()
        self._t.__exit__(None, None, None)

    def _entrar(self, perfil):
        self.client.force_login(_usuario(f"u_{perfil or 'sem'}"[:30], perfil))

    def _conteudo(self, url):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        return b"".join(r.streaming_content).decode("utf-8"), r

    def test_exige_login(self):
        r = self.client.get(reverse("motor:painel_conteudo"))
        self.assertEqual(r.status_code, 302)

    def test_sem_perfil_nao_ve(self):
        self._entrar(None)
        for nome in ("painel", "painel_conteudo", "painel_baixar"):
            self.assertEqual(self.client.get(reverse(f"motor:{nome}")).status_code, 403, nome)

    def test_analista_e_administrador_veem_a_interna(self):
        for perfil in (ANALISTA, ADMINISTRADOR):
            self._entrar(perfil)
            html, _ = self._conteudo(reverse("motor:painel_conteudo"))
            self.assertEqual(_dados_do_html(html)["meta"]["versao"], "interna", perfil)
            self.assertIn('id="s7"', html)

    def test_gestao_ve_so_a_externa(self):
        self._entrar(GESTAO)
        html, _ = self._conteudo(reverse("motor:painel_conteudo"))
        self.assertIn("so com totais", html)
        self.assertNotIn("<script", html)
        pagina = self.client.get(reverse("motor:painel")).content.decode("utf-8")
        self.assertIn("Versão externa", pagina)
        self.assertIn("15/12/2026", pagina)  # data das bases visível
        self.assertIn("Uso interno · Átila Rodrigues Santiago · versão", pagina)

    def test_baixar_registra_exportacao_da_versao_vista(self):
        for perfil, versao in ((GESTAO, "externa"), (ANALISTA, "interna")):
            self._entrar(perfil)
            html, r = self._conteudo(reverse("motor:painel_baixar"))
            self.assertIn("attachment", r["Content-Disposition"])
            if versao == "externa":
                self.assertIn("so com totais", html)
                self.assertNotIn("<script", html)
            else:
                self.assertEqual(_dados_do_html(html)["meta"]["versao"], "interna")
            reg = RegistroAuditoria.objects.get(evento=RegistroAuditoria.Evento.EXPORTACAO, usuario_nome=f"u_{perfil}"[:30])
            self.assertEqual(reg.detalhe["versao"], versao)

    def test_sem_permissao_de_exportar_nao_baixa(self):
        u = _usuario("so_painel", None)
        from django.contrib.auth.models import Permission
        u.user_permissions.add(Permission.objects.get(codename="ver_paineis"))
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("motor:painel_baixar")).status_code, 403)
        self.assertNotIn("Baixar HTML", self.client.get(reverse("motor:painel")).content.decode("utf-8"))
        self.assertFalse(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.EXPORTACAO).exists())

    def test_interna_so_baixa_com_permissao_de_exportar_com_nomes(self):
        from django.contrib.auth.models import Permission
        u = _usuario("sem_nomes", None)
        for cod in ("ver_paineis", "ver_dados_pessoais", "exportar"):
            u.user_permissions.add(Permission.objects.get(codename=cod))
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("motor:painel_baixar")).status_code, 403)
        self.assertFalse(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.EXPORTACAO).exists())

    def test_resumo_corrompido_nao_conta(self):
        (self.pasta / "resumo.json").write_text("{pela metade", encoding="utf-8")
        self.assertIsNone(painel.ultima_rodada())

    def test_conteudo_abre_em_quadro_so_no_proprio_site(self):
        self._entrar(ANALISTA)
        _, r = self._conteudo(reverse("motor:painel_conteudo"))
        self.assertEqual(r["X-Frame-Options"], "SAMEORIGIN")
        self.assertIn("sandbox", r["Content-Security-Policy"])
        self.assertIn("no-store", r["Cache-Control"])

    def test_interativo_externo_nunca_e_servido(self):
        """A base interativa externa ainda tem uma linha por caso: nenhum perfil recebe esse arquivo."""
        for perfil in (GESTAO, ANALISTA, ADMINISTRADOR):
            self._entrar(perfil)
            for nome in ("painel_conteudo", "painel_baixar"):
                html, _ = self._conteudo(reverse(f"motor:{nome}") + "?rodada=" + self.pasta.name)
                if perfil == GESTAO:
                    self.assertNotIn('id="dados"', html)
                else:
                    self.assertEqual(_dados_do_html(html)["meta"]["versao"], "interna")

    def test_externa_ruim_nao_e_servida(self):
        """Se o arquivo da versão externa tiver dados ou scripts (ou sair sem os totais), a Gestão não o recebe."""
        self._entrar(GESTAO)
        for ruim in (painel.montar_html(b'{"x": 1}', externo=True), "<html><body>Situação em .</body></html>"):
            (self.pasta / painel.ARQ_EXTERNO).write_text(ruim, encoding="utf-8")
            for nome in ("painel_conteudo", "painel_baixar"):
                self.assertEqual(self.client.get(reverse(f"motor:{nome}")).status_code, 403, nome)
        self.assertFalse(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.EXPORTACAO).exists())

    def test_rodada_sem_marca_da_montagem_nao_conta(self):
        (self.pasta / painel.MARCA).unlink()
        self.assertIsNone(painel.ultima_rodada())

    def test_rodada_pedida_invalida_cai_na_ultima(self):
        self._entrar(ANALISTA)
        for pedido in ("../../segredo", "2026-12-16_090000_9", "x"):
            html, _ = self._conteudo(reverse("motor:painel_conteudo") + "?rodada=" + pedido)
            self.assertEqual(_dados_do_html(html)["meta"]["versao"], "interna")

    def test_sem_rodada(self):
        import shutil
        shutil.rmtree(self.pasta)
        self._entrar(ANALISTA)
        self.assertEqual(self.client.get(reverse("motor:painel_conteudo")).status_code, 404)
        self.assertIn("Ainda não há rodada", self.client.get(reverse("motor:painel")).content.decode("utf-8"))


RODADA_REAL = painel.ultima_rodada() if Path(settings.PASTA_DADOS).is_dir() else None


@unittest.skipUnless(RODADA_REAL is not None and (RODADA_REAL / painel.ARQ_EXTERNO_INTERATIVO).is_file(),
                     "sem rodada real do motor nesta máquina (no GitHub não há)")
class EstaticoTest(TestCase):
    def test_externa_so_com_totais_sem_scripts_nem_dados(self):
        """Gera de novo a versão externa só com totais a partir da base interativa da última rodada real."""
        with _pasta_teste() as t:
            saida = Path(t) / "externo.html"
            painel.gerar_estatico(RODADA_REAL / painel.ARQ_EXTERNO_INTERATIVO, saida, Path(t))
            html = saida.read_text(encoding="utf-8")
            self.assertNotIn("<script", html)
            self.assertNotIn('id="dados"', html)
            self.assertIn("Versão para leitura externa, só com totais", html)
            self.assertIsNone(painel.problema_da_externa(html))  # data e totais desenhados
            self.assertIsNone(re.search(r"\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}", html))  # nenhum número de processo


class RetratoTest(TestCase):
    def test_bases_que_mudam_no_meio_fazem_a_rodada_falhar(self):
        """Interna e externa têm que sair das mesmas bases: se o retrato mudar, a rodada falha e nada fica servível."""
        from unittest import mock
        retratos = iter([[("a", 1, 1)], [("a", 2, 2)]])
        with _pasta_teste() as d, override_settings(PASTA_DADOS=Path(d)):
            hist = Path(d) / "historico.csv.gz"
            hist.write_bytes(b"")

            def rodar(script, saida, historico, tmp, externo=False):
                Path(saida).parent.mkdir(parents=True, exist_ok=True)
                Path(saida).write_text("{}", encoding="utf-8")
                return {}, 0.1
            with mock.patch.object(ex, "rodar", side_effect=rodar), \
                    mock.patch.object(ex, "retrato_das_bases", side_effect=lambda h=None: next(retratos)), \
                    self.assertRaises(CommandError):
                call_command("rodar_motor", historico=str(hist), usuario="teste", stdout=io.StringIO())
            self.assertIsNone(painel.ultima_rodada())
            self.assertEqual(list((Path(d) / "motor").glob("*/resumo.json")), [])
        r = RegistroAuditoria.objects.get(evento=RegistroAuditoria.Evento.RODADA_MOTOR)
        self.assertEqual(r.detalhe["resultado"], "falhou")

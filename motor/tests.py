"""Testes do motor. Os que vão ao GitHub não leem dados: só conferem as cópias, os comandos e as regras de pasta.
Os que leem as bases reais são pulados quando a pasta das bases não existe (no GitHub ela não existe)."""
import hashlib
import importlib
import io
import os
import re
import tempfile
import unittest

from django.utils.html import escape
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


class BloqueiosIguaisTest(TestCase):
    """O bloqueio total é um número só nos três quadros do painel interno."""

    def _dados(self, visao=((2025, "lim", 1, 50.0, 0.0), (2026, "lim", 1, 100.4, 0.0), (2026, "sem", 1, 30.0, 0.0))):
        def linha(*b):
            return [None] * 19 + [[[m, v] for m, v in b]] + [None] * 3
        return {"meta": {"y0": 2022, "funil_blq": {"2022": {"final": [3, 180.4]}, "2026": {"final": [2, 130.4]}}},
                "L": [linha((47, 50), (48, 100)), [None] * 23], "LX": [linha((59, 30))], "TOT": {"blq": [list(r) for r in visao]}}

    def test_iguais(self):
        self.assertEqual(ex.bloqueios_diferentes(self._dados()), [])

    def test_visao_total_sem_um_bloqueio(self):
        d = ex.bloqueios_diferentes(self._dados(visao=((2025, "lim", 1, 50.0, 0.0), (2026, "lim", 1, 100.4, 0.0))))
        self.assertEqual(len(d), 2)
        self.assertIn("visao_total 1 / 100.40 x 2 / 130.40", d[1])

    def test_quanto_custa_sem_um_bloqueio(self):
        dados = self._dados()
        dados["LX"] = []
        self.assertTrue(all("quanto_custa" in x for x in ex.bloqueios_diferentes(dados)))
        self.assertEqual(len(ex.bloqueios_diferentes(dados)), 2)

    def test_bloqueio_de_mes_depois_da_ultima_decisao_vira_aviso(self):
        dados = self._dados()
        dados["meta"]["ultima_decisao"] = "2026-12-31"
        self.assertEqual(ex.bloqueios_diferentes(dados), [])
        dados["meta"]["ultima_decisao"] = "2026-11-30"  # o bloqueio de dezembro some de "Quanto custa"
        self.assertTrue(all("quanto_custa" in x for x in ex.bloqueios_diferentes(dados)))
        self.assertEqual(len(ex.bloqueios_diferentes(dados)), 2)

    def test_sem_data_de_decisao(self):
        dados = self._dados()
        for vazia in (None, "", "NaT"):
            dados["meta"]["ultima_decisao"] = vazia
            self.assertEqual(ex.bloqueios_diferentes(dados), [])

    def test_ouro_aceita_so_a_data_dos_bloqueios_a_mais(self):
        novo = {"TOT": {"blq_data": "2026-12-17", "blq": []}, "meta": {"tot": {"blq_data": "2026-12-17"}}}
        self.assertEqual(ex.comparar(novo, {"TOT": {"blq": []}, "meta": {"tot": {}}})["total"], 0)
        self.assertEqual(ex.comparar({"TOT": {"outra": 1}}, {"TOT": {}})["total"], 1)
        self.assertEqual(ex.comparar(novo, {"TOT": {"blq_data": "2026-12-15", "blq": []}, "meta": {"tot": {}}})["total"], 1)

    def test_motor_corta_bloqueios_pela_data_das_garantias(self):
        s = ex.SCRIPT_APP.read_text(encoding="utf-8")
        self.assertNotIn("<= DATE '{_B}'", s)
        self.assertIn("_BG = data_de(F['projuris/garantias'])", s)


# rotina da foto caso a caso, copiada do painel de auditoria (motor/foto.py)
FOTO = ("comum.py", "e1c_consolidado.py", "e2b_pbl_caminhos.py", "e3_planilha.py", "e4_casos.py")


class CopiasTest(TestCase):
    def test_md5_das_copias_bate_com_origem_md(self):
        """regras.py, areas.py e ia_processos.py são cópias exatas; gerencial_dados.py tem o md5 registrado depois do encaixe."""
        texto = ORIGEM.read_text(encoding="utf-8")
        for nome in ("regras.py", "areas.py", "gerencial_dados.py", "ia_processos.py", "pbl_diarios.py", *FOTO):
            m = re.search(rf"\| `{re.escape(nome)}` \| `([0-9a-f]{{32}})` \| `([0-9a-f]{{32}})` \|", texto)
            self.assertIsNotNone(m, f"{nome} sem linha no ORIGEM.md")
            self.assertEqual(_md5(ex.NUCLEO / nome), m.group(2), f"{nome} mudou sem atualizar o ORIGEM.md")
            if nome not in ("gerencial_dados.py", "pbl_diarios.py", "e1c_consolidado.py", "e4_casos.py"):
                self.assertEqual(m.group(1), m.group(2), f"{nome} deveria ser cópia exata")

    def test_originais_da_consolidacao_nao_mudaram_depois_da_copia(self):
        """Nesta máquina, com a consolidação: o original de cada cópia ainda é o registrado no ORIGEM.md (senão a cópia
        ficou para trás e precisa ser refeita)."""
        codigo = Path(settings.PASTA_BASES_CONSOLIDADAS) / "codigo"
        if not codigo.is_dir():
            self.skipTest("originais da consolidação não estão nesta máquina")
        texto = ORIGEM.read_text(encoding="utf-8")
        for nome in ("regras.py", "areas.py", "gerencial_dados.py", "ia_processos.py", "pbl_diarios.py",
                     "gerencial_template.html", "gerencial_xlsx.js", "externo_estatico.py"):
            m = re.search(rf"\| `{re.escape(nome)}` \| `([0-9a-f]{{32}})` \|", texto)
            if m and (codigo / nome).is_file():
                self.assertEqual(_md5(codigo / nome), m.group(1), f"o original de {nome} mudou: refazer a cópia")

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


class LeituraNumeroTest(TestCase):
    """Leitura do número do processo na movimentação judicial (regras.numero_processo, 16/12/2026): a conferência da própria
    consolidação (21 formatos montados no código, sem número real) passa aqui e roda em toda rodada do motor."""

    def _regras(self):
        import sys
        sys.path.insert(0, str(ex.NUCLEO))
        try:
            return importlib.import_module("regras")
        finally:
            sys.path.remove(str(ex.NUCLEO))

    def test_confere_leitura_passa(self):
        regras = self._regras()
        self.assertEqual(regras.confere_leitura(), 21)

    def test_leituras_de_exemplo(self):
        regras = self._regras()
        n = regras._N1  # número montado pelo próprio regras.py (dígito verificador certo, não é de processo real)
        m = f"{n[:7]}-{n[7:9]}.{n[9:13]}.{n[13]}.{n[14:16]}.{n[16:]}"
        self.assertTrue(regras.dv_cnj(n))
        self.assertEqual(regras.numero_processo("REG RESGATE JUDICIAL\u00a0" + m + " REF"), n)  # espaço invisível, no meio
        self.assertEqual(regras.numero_processo(m.replace("-", "\u2013")), n)  # traço trocado
        self.assertEqual(regras.numero_processo("RESGATE JUDICIAL"), "")
        self.assertFalse(regras.parece_ter_numero("APLICACAO 123"))

    def test_motor_confere_a_leitura_em_toda_rodada(self):
        s = ex.SCRIPT_APP.read_text(encoding="utf-8")
        self.assertIn("confere_leitura()", s)
        self.assertIn("leitura nova perdeu", s)  # e para a rodada se a leitura nova perder um número que a antiga lia
        # as duas frases que o JudHub reconhece na saída de erro (motor/execucao.py)
        self.assertIn("leitura do número do processo com erro", (ex.NUCLEO / "regras.py").read_text(encoding="utf-8"))

    def test_conferencia_que_falha_para_a_rodada_e_nao_publica(self):
        with _pasta_teste() as d, override_settings(PASTA_DADOS=Path(d), PASTA_BASES_CONSOLIDADAS=Path(d) / "bases",
                                                    AREA_FONTES=Path(d) / "consolidacao"):
            (Path(d) / "bases" / "prontas").mkdir(parents=True)  # sem bases reais (também roda no GitHub)
            falso = Path(d) / "motor_falso.py"  # um motor que para como o gerencial_dados para na conferência
            falso.write_text("raise AssertionError('leitura do número do processo com erro: [(\"x\", \"\", \"y\")]')\n",
                             encoding="utf-8")
            hist = Path(d) / "historico.csv.gz"
            hist.write_bytes(b"")
            with self.assertRaises(CommandError) as cm:
                ex.rodar(falso, Path(d) / "s.json", hist, ex.criar_tmp("t"))
            self.assertIn("conferência da leitura do número do processo", str(cm.exception))
            self.assertIn("continua na rodada anterior", str(cm.exception))
            from unittest import mock
            with mock.patch.object(ex, "SCRIPT_APP", falso), \
                    mock.patch.object(ex, "retrato_das_bases", return_value=[]), self.assertRaises(CommandError):
                call_command("rodar_motor", historico=str(hist), usuario="teste", stdout=io.StringIO())
            self.assertIsNone(painel.ultima_rodada())  # nada publicado: o painel segue na rodada anterior
            self.assertEqual(list((Path(d) / "motor").glob("*/resumo.json")), [])
        r = RegistroAuditoria.objects.get(evento=RegistroAuditoria.Evento.RODADA_MOTOR)
        self.assertEqual(r.detalhe["resultado"], "falhou")
        self.assertIn("conferência da leitura", r.detalhe["erro"])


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
        # bases da consolidação (a área das fontes do JudHub pode receber base nova do agendador no meio do teste); o caminho
        # da área das fontes é coberto pelos testes de motor/tests_fontes.py e pela rodada automática
        with tempfile.TemporaryDirectory(dir=base) as d, \
                override_settings(PASTA_DADOS=Path(d), AREA_FONTES=Path(d) / "consolidacao"):
            call_command("rodar_motor", usuario="teste", stdout=io.StringIO())
            self.assertEqual(len(list((Path(d) / "motor").glob("*/dados.json"))), 1)
            from motor import painel as _p
            self.assertIsNotNone(_p.ultima_rodada())  # completa: painéis, versão externa conferida e base de consulta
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
        with _pasta_teste() as d, override_settings(PASTA_DADOS=Path(d), PASTA_BASES_CONSOLIDADAS=Path(d) / "bases"):
            (Path(d) / "bases" / "prontas").mkdir(parents=True)  # sem bases reais (também roda no GitHub)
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
    _consulta_vazia(pasta)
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
            if nome != "gerencial_template.html":
                self.assertEqual(m.group(1), m.group(2), f"{nome} deveria ser cópia exata")
            self.assertEqual(_md5(arq), m.group(2), f"{nome} mudou sem atualizar o ORIGEM.md")

    def test_modelo_so_difere_do_original_no_exemplo_documentado(self):
        original = Path(settings.PASTA_BASES_CONSOLIDADAS) / "codigo" / "gerencial_template.html"
        if not original.is_file():
            self.skipTest("original da consolidação não está nesta máquina")
        b = original.read_bytes()
        if hashlib.md5(b).hexdigest() != "0be88f4fd61458c8af97bf11502eea59":
            self.skipTest("o original da consolidação mudou depois da cópia (o CopiasTest acusa se a cópia ficar para trás)")
        trocado = re.sub(rb'placeholder="ex\.: [^"]*"', 'placeholder="um número de processo por linha (com ou sem pontuação)"'.encode(), b)
        self.assertEqual(trocado, painel.MODELO.read_bytes())


class PainelMontagemTest(TestCase):
    def test_filtro_decisao_abre_no_ano_corrente_nas_duas_versoes(self):
        for externo in (False, True):
            html = painel.montar_html(b'{"x": 1}', externo=externo)
            self.assertIn(painel.DE_JUDHUB, html)
            self.assertNotIn(painel.DE_MODELO, html)
            self.assertIn(painel.MAXM_JUDHUB, html)
            self.assertIn("periodo_padrao", html)  # aviso do período fora da barra de filtros (fica na versão da Gestão)
            self.assertNotIn("2026", painel.DE_JUDHUB)  # calculado pela data do dia, não fixo
        self.assertIn("new Date().getFullYear() - Y0", painel.DE_JUDHUB)

    def test_cabecalho_com_a_data_da_rodada_nas_duas_versoes(self):
        import datetime as dt
        from unittest import mock
        with _pasta_teste() as d:
            pasta = Path(d) / "2031-02-03_235959_7"
            pasta.mkdir()
            for n in ("dados.json", "dados_externo.json"):
                (pasta / n).write_bytes(b'{"x": 1}')
            with mock.patch.object(painel, "gerar_estatico"):
                painel.gravar_paineis(pasta, Path(d))
            for arq in (painel.ARQ_INTERNO, painel.ARQ_EXTERNO_INTERATIVO):
                html = (pasta / arq).read_text(encoding="utf-8")
                self.assertEqual(re.findall(r"versão de (\d\d/\d\d/\d{4})", html), ["03/02/2031"], arq)
            ruim = Path(d) / "sem_data"
            ruim.mkdir()
            with self.assertRaises(painel.PainelInvalido):
                painel.gravar_paineis(ruim, Path(d))
        self.assertIn(f"versão de {dt.date.today():%d/%m/%Y}</span>", painel.montar_html(b"{}", externo=False))

    def test_modelo_fora_do_formato_nao_monta(self):
        from unittest import mock
        modelo = painel.MODELO.read_text(encoding="utf-8")
        for trecho in (painel.DE_MODELO, painel.MAXM_MODELO, painel.FOOT_MODELO, painel.VERSAO_MODELO):
            with _pasta_teste() as d:
                falso = Path(d) / "modelo.html"
                falso.write_text(modelo.replace(trecho, "/* sem o trecho */"), encoding="utf-8")
                with mock.patch.object(painel, "MODELO", falso), self.assertRaises(painel.PainelInvalido):
                    painel.montar_html(b"{}", externo=False)

    def test_interna_tem_casos_e_excel(self):
        html = painel.montar_html(b'{"x": 1}', externo=False)
        self.assertEqual(_dados_do_html(html), {"x": 1})
        self.assertIn('id="s7"', html)
        self.assertIn("CRC_T", html)             # gerador de Excel embutido
        for marca in ("__DADOS__", "__XLSX__", "<!--INT-->", "/*INT*/", "__IA_A__", "__IA_B__", "__IA_NA__", "__IA_NB__",
                      "__IA_BASES__", 'id="s9"', 'href="#s9"'):
            self.assertNotIn(marca, html)
        # só a seção de consulta sai: o resto do painel fica inteiro
        modelo = painel.MODELO.read_text(encoding="utf-8")
        for parte in ('id="s0c"', 'id="s8"', 'id="modal"', 'href="#s7"', 'id="s7"', 'id="s6"'):
            self.assertIn(parte, html)
        sem_secao = painel.SECAO_CONSULTA.sub("", modelo).replace(painel.LINK_CONSULTA, "")
        self.assertEqual(len(modelo) - len(sem_secao), len(painel.SECAO_CONSULTA.search(modelo).group(0)) + len(painel.LINK_CONSULTA))

    def test_externa_sem_casos_busca_nem_excel(self):
        html = painel.montar_html(b'{"x": 2}', externo=True)
        self.assertEqual(_dados_do_html(html), {"x": 2})
        self.assertNotIn('id="s7"', html)        # seção 7 (casos)
        self.assertNotIn('id="f_busca"', html)   # busca de processo ou pasta
        self.assertNotIn('id="modal"', html)     # lista de casos ao clicar
        self.assertNotIn("CRC_T", html)          # gerador de Excel fica de fora
        self.assertNotIn("painel de auditoria", html)
        for marca in ("__IA_", 'id="s9"', 'id="q9"', "ia_proc_"):
            self.assertNotIn(marca, html)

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

            def rodar(script, saida, historico, tmp, **k):
                Path(saida).parent.mkdir(parents=True, exist_ok=True)
                Path(saida).write_text("{}", encoding="utf-8")
                return {}, 0.1
            with mock.patch.object(ex, "rodar", side_effect=rodar), \
                    mock.patch.object(ex, "retrato_das_bases", side_effect=lambda *a, **k: next(retratos)), \
                    self.assertRaises(CommandError):
                call_command("rodar_motor", historico=str(hist), usuario="teste", stdout=io.StringIO())
            self.assertIsNone(painel.ultima_rodada())
            self.assertEqual(list((Path(d) / "motor").glob("*/resumo.json")), [])
        r = RegistroAuditoria.objects.get(evento=RegistroAuditoria.Evento.RODADA_MOTOR)
        self.assertEqual(r.detalhe["resultado"], "falhou")

# ----------------------------------------------------------------------------------------------------------------------
# Busca e ficha (motor/consulta.py e motor/busca_views.py)
from motor import consulta  # noqa: E402


def _consulta_vazia(pasta):
    """Base de consulta só com a estrutura (sem nenhuma linha): testa permissões e validações sem dado de processo."""
    import duckdb
    c = duckdb.connect(str(Path(pasta) / consulta.ARQUIVO))
    c.execute("CREATE TABLE indice (chave VARCHAR, numero VARCHAR, pastas VARCHAR, projuris BOOLEAN, pbl BOOLEAN, "
              "planilha BOOLEAN, motor BOOLEAN)")
    c.execute("CREATE TABLE processos (chave VARCHAR, pasta VARCHAR, numero VARCHAR)")
    c.execute("CREATE TABLE motor_liminares (cnj VARCHAR, pasta VARCHAR, liminar_n INTEGER)")
    c.execute("CREATE TABLE motor_meta AS SELECT '2026-12-15' AS foto, '15/12/2026 21:51' AS gerado")
    c.execute("CREATE TABLE planilha (chave VARCHAR, aba VARCHAR)")
    c.execute("CREATE TABLE fontes (base VARCHAR, data VARCHAR)")
    c.close()


class TermoTest(TestCase):
    def test_so_numero_e_pontuacao(self):
        mascara = "%07d-%02d.%04d.%d.%02d.%04d" % (0, 0, 0, 0, 0, 0)  # só o formato, com zeros (nenhum processo real)
        for ok in (mascara, "123456", "12.345", "1234/2026"):
            self.assertTrue(consulta.termo_valido(ok), ok)
        for ruim in ("", "12", "Maria", "123 Silva", "1" * 41, "12%34", "'; drop"):
            self.assertFalse(consulta.termo_valido(ruim), ruim)


class BuscaTelaTest(TestCase):
    def setUp(self):
        self._t = _pasta_teste()
        t = self._t.__enter__()
        self._ov = override_settings(PASTA_DADOS=t)
        self._ov.enable()
        self.pasta = _rodada_de_teste(t)

    def tearDown(self):
        self._ov.disable()
        self._t.__exit__(None, None, None)

    def test_gestao_e_sem_perfil_nao_buscam(self):
        for perfil in (GESTAO, None):
            self.client.force_login(_usuario(f"b_{perfil or 'sem'}"[:30], perfil))
            self.assertEqual(self.client.get(reverse("motor:busca") + "?q=12345").status_code, 403)
            self.assertEqual(self.client.get(reverse("motor:ficha", args=["12345678"])).status_code, 403)
        self.assertFalse(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.BUSCA).exists())

    def test_busca_por_nome_recusada_sem_registro(self):
        self.client.force_login(_usuario("b_analista", ANALISTA))
        r = self.client.get(reverse("motor:busca") + "?q=Maria")
        self.assertContains(r, "Nomes não são aceitos")
        self.assertFalse(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.BUSCA).exists())

    def test_busca_registra_so_os_digitos(self):
        self.client.force_login(_usuario("b_analista", ANALISTA))
        r = self.client.get(reverse("motor:busca") + "?q=0001234-56.2026")
        self.assertContains(r, "Nenhum processo encontrado")
        reg = RegistroAuditoria.objects.get(evento=RegistroAuditoria.Evento.BUSCA)
        self.assertEqual(reg.detalhe["termo"], "0001234562026")
        self.assertEqual(reg.detalhe["resultados"], 0)

    def test_ficha_inexistente_e_chave_invalida(self):
        self.client.force_login(_usuario("b_analista", ANALISTA))
        self.assertEqual(self.client.get(reverse("motor:ficha", args=["12345678"])).status_code, 404)
        self.assertEqual(self.client.get(reverse("motor:ficha", args=["12ab"])).status_code, 404)
        self.assertFalse(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.FICHA).exists())

    def test_sem_base_de_consulta(self):
        (self.pasta / consulta.ARQUIVO).unlink()
        self.client.force_login(_usuario("b_analista", ANALISTA))
        self.assertContains(self.client.get(reverse("motor:busca") + "?q=12345"), "Ainda não há rodada")


RODADA_CONSULTA = RODADA_REAL if RODADA_REAL is not None and (RODADA_REAL / consulta.ARQUIVO).is_file() else None


@unittest.skipUnless(RODADA_CONSULTA is not None, "sem rodada real com base de consulta nesta máquina (no GitHub não há)")
class BuscaRealTest(TestCase):
    """Com a última rodada real: busca rápida, ficha completa e dados pessoais só para quem pode. Nada é impresso."""

    def setUp(self):
        con = consulta.abrir(RODADA_CONSULTA)
        try:
            self.chave = con.execute("""SELECT m.cnj FROM motor_liminares m JOIN processos p ON p.chave = m.cnj
                                        WHERE p.autor IS NOT NULL AND m.cnj <> '' ORDER BY m.cnj LIMIT 1""").fetchone()[0]
            self.autor = con.execute("SELECT autor FROM processos WHERE chave = ? AND autor IS NOT NULL LIMIT 1",
                                     [self.chave]).fetchone()[0]
        finally:
            con.close()

    def test_busca_rapida_e_acha(self):
        import time
        self.client.force_login(_usuario("r_analista", ANALISTA))
        for termo in (self.chave, self.chave[-9:], self.chave[:7]):
            t = time.monotonic()
            r = self.client.get(reverse("motor:busca") + "?q=" + termo)
            self.assertLess(time.monotonic() - t, 2.0)
            esperado = reverse("motor:ficha", args=[self.chave]) if termo == self.chave else "<table"
            self.assertEqual(r.status_code, 200)
            self.assertTrue(esperado in r.content.decode(), "a busca não achou")  # sem imprimir a página

    def test_ficha_e_dados_pessoais(self):
        from django.contrib.auth.models import Permission
        self.client.force_login(_usuario("r_analista", ANALISTA))
        r = self.client.get(reverse("motor:ficha", args=[self.chave]))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode("utf-8")
        for secao in ("ProJuris", "Liminares no painel", "Bloqueios e garantias", "Últimos andamentos", "PBL", "Planilha"):
            self.assertIn(secao, html)
        self.assertTrue(escape(self.autor) in html, "o nome do autor não aparece para quem pode ver")
        self.assertTrue(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.FICHA, usuario_nome="r_analista").exists())
        so_busca = _usuario("r_so_busca", None)
        so_busca.user_permissions.add(Permission.objects.get(codename="buscar_processos"))
        self.client.force_login(so_busca)
        r = self.client.get(reverse("motor:ficha", args=[self.chave]))
        self.assertEqual(r.status_code, 403)  # a ficha exige ver_dados_pessoais
        self.assertFalse(self.autor in r.content.decode("utf-8") or escape(self.autor) in r.content.decode("utf-8"),
                         "o nome do autor aparece para quem não pode ver")  # sem imprimir o nome


# ----------------------------------------------------------------------------------------------------------------------
# Atualizar os dados pela tela (motor/atualizacao.py)
from motor import atualizacao  # noqa: E402


class AtualizacaoTest(TestCase):
    def setUp(self):
        self._t = _pasta_teste()
        t = self._t.__enter__()
        self._ov = override_settings(PASTA_DADOS=t)
        self._ov.enable()

    def tearDown(self):
        self._ov.disable()
        self._t.__exit__(None, None, None)

    def test_uma_de_cada_vez_e_trava_abandonada_some(self):
        import os
        cod = atualizacao.assumir("a")  # este processo (vivo) é o dono
        with self.assertRaises(atualizacao.JaRodando):
            atualizacao.assumir("b")
        atualizacao.soltar(cod)
        self.assertIsNone(atualizacao.ler_trava())
        # trava de processo que não existe mais é descartada
        atualizacao.arq_trava().write_text(_json.dumps({"codigo": "x", "pid": 999999999}), encoding="utf-8")
        self.assertIsNone(atualizacao.ler_trava())
        cod = atualizacao.assumir("c")
        self.assertEqual(atualizacao.ler_trava()["pid"], os.getpid())
        atualizacao.soltar(cod)

    def test_trava_corrompida_antiga_nao_prende(self):
        import time as _time
        a = atualizacao.arq_trava()
        a.parent.mkdir(parents=True, exist_ok=True)
        a.write_text("", encoding="utf-8")  # o processo morreu entre criar e gravar
        self.assertIsNotNone(atualizacao.ler_trava())  # recém-criada: ainda pode estar sendo gravada
        velho = _time.time() - atualizacao.ILEGIVEL_S - 5
        os.utime(a, (velho, velho))
        self.assertIsNone(atualizacao.ler_trava())
        atualizacao.soltar(atualizacao.assumir("c"))

    def test_trava_velha_vale_como_abandonada(self):
        """Número de processo reaproveitado pelo Windows: a trava mais velha que a validade não prende para sempre."""
        import time as _time
        cod = atualizacao.assumir("a")  # dono vivo (este processo)
        velho = _time.time() - atualizacao.VALIDADE_S - 60
        os.utime(atualizacao.arq_trava(), (velho, velho))
        self.assertIsNone(atualizacao.ler_trava())
        cod2 = atualizacao.assumir("b")
        self.assertNotEqual(cod, cod2)
        atualizacao.soltar(cod2)

    def test_linha_de_comando_recusa_com_rodada_em_andamento(self):
        cod = atualizacao.assumir("tela")
        try:
            with self.assertRaises(CommandError):
                call_command("rodar_motor", usuario="outro", stdout=io.StringIO())
            self.assertIsNotNone(atualizacao.ler_trava())  # a trava de quem está rodando continua
        finally:
            atualizacao.soltar(cod)

    def test_tela_inicia_uma_vez_e_so_quem_carrega_bases(self):
        from unittest import mock
        self.client.force_login(_usuario("a_gestao", GESTAO))
        self.assertEqual(self.client.get(reverse("motor:atualizar")).status_code, 403)
        self.assertEqual(self.client.post(reverse("motor:atualizar")).status_code, 403)
        self.client.force_login(_usuario("a_analista", ANALISTA))
        processo = mock.Mock(pid=os.getpid())  # "processo" vivo: a trava fica de pé
        with mock.patch.object(atualizacao.subprocess, "Popen", return_value=processo) as popen:
            self.assertEqual(self.client.post(reverse("motor:atualizar")).status_code, 302)
            self.assertEqual(popen.call_count, 1)
            comando, amb = popen.call_args.args[0], popen.call_args.kwargs["env"]
            self.assertEqual(comando[2:4], ["rodar_motor", "--usuario=a_analista"])
            self.assertEqual(amb["JUDHUB_TRAVA"], atualizacao.ler_trava()["codigo"])
            r = self.client.post(reverse("motor:atualizar"))
            self.assertContains(r, "Já há uma atualização")
            self.assertEqual(popen.call_count, 1)
            self.assertContains(self.client.get(reverse("motor:atualizar")), "Rodando")

    def test_inicio_mostra_atalhos_conforme_o_perfil(self):
        _rodada_de_teste(settings.PASTA_DADOS)
        casos = {GESTAO: ({"motor:painel"}, {"motor:busca", "motor:atualizar"}),
                 ANALISTA: ({"motor:painel", "motor:busca", "motor:atualizar"}, set())}
        for perfil, (tem, nao) in casos.items():
            self.client.force_login(_usuario(f"i_{perfil}"[:30], perfil))
            html = self.client.get(reverse("inicio")).content.decode("utf-8")
            self.assertIn("15/12/2026", html)  # data das bases
            for n in tem:
                self.assertIn(f'href="{reverse(n)}"', html, (perfil, n))
            for n in nao:
                self.assertNotIn(f'href="{reverse(n)}"', html, (perfil, n))


class TotaisTest(TestCase):
    def test_despesamento_2026_segue_o_ano_do_corte(self):
        from motor import execucao as ex
        lib = [[24, "Cível", "p", 0, 0, 100.0], [48, "Cível", "p", 0, 0, 7e6], [59, "Cível", "p", 0, 0, 1e6],
               [60, "Cível", "p", 0, 0, 5.0], [48, "Cível", "p", 1, 0, 9e6]]
        dados = {"meta": {"y0": 2022, "tot": {"lib": {"r": lib}}}, "C": {}}
        self.assertEqual(ex.totais(dados, "inexistente.csv.gz")["despesamento_civel_2026_milhoes"], 8.0)
        dados["meta"]["y0"] = 2024  # rodadas antigas: mês 24 = janeiro de 2026
        self.assertEqual(ex.totais(dados, "inexistente.csv.gz")["despesamento_civel_2026_milhoes"], 0.0)
        dados["meta"]["tot"]["lib"]["r"] = [[24, "Cível", "p", 0, 0, 3e6], [48, "Cível", "p", 0, 0, 7e6]]
        self.assertEqual(ex.totais(dados, "inexistente.csv.gz")["despesamento_civel_2026_milhoes"], 3.0)
        del dados["meta"]["y0"]  # sem y0 (rodadas antes de 16/12/2026): vale 2024
        self.assertEqual(ex.totais(dados, "inexistente.csv.gz")["despesamento_civel_2026_milhoes"], 3.0)

    def test_corte_e_dump_proc_do_ambiente_nao_chegam_ao_motor(self):
        from unittest import mock
        visto = {}

        def falso(cmd, **kw):
            visto.update(kw["env"])
            raise subprocess.TimeoutExpired(cmd, 1)
        import subprocess
        tmp = ex.criar_tmp("teste_amb")
        try:
            with mock.patch.dict(os.environ, {"CORTE": "2024-01-01", "DUMP_PROC": "C:/x.pkl"}), \
                    mock.patch("motor.execucao.pasta_prontas", return_value=tmp), \
                    mock.patch("motor.execucao.subprocess.run", side_effect=falso):
                with self.assertRaises(CommandError):
                    ex.rodar(ex.SCRIPT_APP, tmp / "x.json", "h.csv.gz", tmp)
        finally:
            ex.apagar_tmp(tmp)
        self.assertIn("PYTHONHASHSEED", visto)  # o motor foi mesmo chamado
        self.assertFalse({k.upper() for k in visto} & {"CORTE", "DUMP_PROC"})

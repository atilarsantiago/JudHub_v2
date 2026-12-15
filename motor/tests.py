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
            with mock.patch.object(ex, "rodar", side_effect=KeyError("valor secreto")), self.assertRaises(KeyError):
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

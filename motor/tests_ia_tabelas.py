"""Tabelas por processo para IA no painel interno (ia_proc_A/B), pasta do Pulso e o DUMP_PROC da rodada. Sem dados reais."""
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from motor import execucao as ex
from motor import ia_tabelas, painel

IA = {"__IA_A__": "QUJD", "__IA_B__": "REVG", "__IA_NA__": "3", "__IA_NB__": "2",
      "__IA_BASES__": "ProJuris (processos) de 10/12/2026; Pulso de 15/12/2026"}


class PainelComTabelasTest(TestCase):
    def test_interna_leva_as_tabelas_e_a_consulta(self):
        html = painel.montar_html(b'{"x": 1}', externo=False, ia=IA)
        self.assertIn(">QUJD</script>", html)
        self.assertIn("REVG", html)
        self.assertIn('id="s9"', html)
        self.assertIn('href="#s9"', html)
        self.assertIn("Pulso de 15/12/2026", html)
        self.assertNotIn("__IA_", html)

    def test_externa_nunca_leva_as_tabelas(self):
        html = painel.montar_html(b'{"x": 1}', externo=True, ia=IA)
        for marca in ("QUJD", "REVG", "__IA_", 'id="s9"', "ia_proc_", "Pulso de 15/12/2026"):
            self.assertNotIn(marca, html)

    def test_sem_tabelas_como_antes(self):
        html = painel.montar_html(b'{"x": 1}', externo=False, ia=None)
        for marca in ("__IA_", 'id="s9"', 'href="#s9"'):
            self.assertNotIn(marca, html)

    def test_marcadores_incompletos_param_a_montagem(self):
        with self.assertRaises(painel.PainelInvalido):
            painel.montar_html(b'{"x": 1}', externo=False, ia={"__IA_A__": "x"})


class PulsoTest(TestCase):
    def test_situacao_da_pasta_do_pulso(self):
        d = Path(tempfile.mkdtemp(dir=ex.criar_tmp("teste_pulso")))
        try:
            with override_settings(PASTA_PULSO=d):
                self.assertFalse(ia_tabelas.situacao_pulso()["ok"])
                (d / "casos-abertos-completo.csv").write_text("a;b\n", encoding="utf-8")
                self.assertFalse(ia_tabelas.situacao_pulso()["ok"])  # falta a de obrigações
                (d / "base-obrigacoes-2026-12-10-0800.csv").write_text("a;b\n", encoding="utf-8")
                (d / "base-obrigacoes-2026-12-15-0810.csv").write_text("a;b\n", encoding="utf-8")
                s = ia_tabelas.situacao_pulso()
                self.assertTrue(s["ok"])
                self.assertEqual(s["data"], "2026-12-15")  # a mais nova pelo nome
                self.assertEqual(s["obrigacoes"]["arquivo"], "base-obrigacoes-2026-12-15-0810.csv")
        finally:
            shutil.rmtree(d.parent, ignore_errors=True)

    def test_so_o_nome_padrao_da_exportacao_entra(self):
        d = Path(tempfile.mkdtemp(dir=ex.criar_tmp("teste_pulso")))
        try:
            with override_settings(PASTA_PULSO=d):
                (d / "casos-abertos-completo.csv").write_text("a;b\n", encoding="utf-8")
                (d / "base-obrigacoes-2026-12-15-0810.csv").write_text("a;b\n", encoding="utf-8")
                (d / "base-obrigacoes-2026-12-20-0900 (1).csv").write_text("a;b\n", encoding="utf-8")  # baixado de novo
                (d / "base-obrigacoes-2026-12-21.csv").write_text("a;b\n", encoding="utf-8")  # sem a hora
                (d / "base-obrigacoes-abcd-ef-gh-ijkl.csv").write_text("a;b\n", encoding="utf-8")  # fora do padrão
                self.assertEqual(ia_tabelas.situacao_pulso()["data"], "2026-12-15")
        finally:
            shutil.rmtree(d.parent, ignore_errors=True)

    def test_adaptacao_do_montar_registrada(self):
        import hashlib
        import re
        texto = (Path(ex.__file__).parent / "ORIGEM.md").read_text(encoding="utf-8")
        m = re.search(r"\| `processos_por_base.py` \| `([0-9a-f]{32})` \| `([0-9a-f]{32})` \|", texto)
        self.assertIsNotNone(m)
        self.assertEqual(hashlib.md5(ia_tabelas.MONTAR.read_bytes()).hexdigest(), m.group(2),
                         "processos_por_base.py mudou sem atualizar o ORIGEM.md")
        self.assertIn("base-obrigacoes-????-??-??-????.csv", ia_tabelas.MONTAR.read_text(encoding="utf-8"))

    def test_descrever_falha_leva_a_mensagem_das_tabelas(self):
        self.assertEqual(ex.descrever_falha(ia_tabelas.SemTabelas("o motor não gravou pp.pkl")), "o motor não gravou pp.pkl")

    def test_sem_o_dump_do_motor_nao_gera(self):
        tmp = ex.criar_tmp("teste_ia")
        try:
            with self.assertRaises(ia_tabelas.SemTabelas):
                ia_tabelas.gerar(tmp, tmp / "ia", tmp)
        finally:
            ex.apagar_tmp(tmp)


class DumpDaRodadaTest(TestCase):
    def _amb(self, **kw):
        visto = {}

        def falso(cmd, **k):
            visto.update(k["env"])
            raise subprocess.TimeoutExpired(cmd, 1)
        tmp = ex.criar_tmp("teste_dump")
        try:
            with mock.patch.dict(os.environ, {"DUMP_PROC": "C:/x.pkl", "JUDHUB_DUMP_H": "C:/y.pkl"}), \
                    mock.patch("motor.execucao.pasta_prontas", return_value=tmp), \
                    mock.patch("motor.execucao.subprocess.run", side_effect=falso):
                with self.assertRaises(CommandError):
                    ex.rodar(ex.SCRIPT_APP, tmp / "x.json", "h.csv.gz", tmp, **{k: (tmp / v if v else v) if k == "dump_processos" else v for k, v in kw.items()})
        finally:
            ex.apagar_tmp(tmp)
        return visto, tmp

    def test_so_a_interna_com_pasta_definida_pelo_judhub_grava_o_dump(self):
        visto, tmp = self._amb(dump_processos="ia")
        self.assertEqual(visto["DUMP_PROC"], str(tmp / "ia" / "pp.pkl"))
        self.assertEqual(visto["JUDHUB_DUMP_H"], str(tmp / "ia" / "h.pkl"))
        self.assertEqual(visto["JUDHUB_DUMP_DINHEIRO"], str(tmp / "ia" / "dinheiro.pkl"))
        visto, _ = self._amb(dump_processos="ia", externo=True)  # versão externa: nunca
        self.assertNotIn("DUMP_PROC", visto)
        self.assertNotIn("JUDHUB_DUMP_H", visto)
        self.assertNotIn("JUDHUB_DUMP_DINHEIRO", visto)
        visto, _ = self._amb()  # sem pedir: nada, nem o que vier do ambiente
        self.assertNotIn("DUMP_PROC", visto)
        self.assertNotIn("JUDHUB_DUMP_H", visto)

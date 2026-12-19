"""Leitura dos desdobramentos que faltam: do mais novo para baixo, até emendar com a extração, cedendo a vez."""
import datetime as dt
import gzip
import json
from unittest import mock

from django.test import TestCase, override_settings

from motor import projuris_api as api
from motor import projuris_api_desdobramentos_completo as dc
from motor.tests import _pasta_teste


class _Cliente:
    """Tabela com os IDs 1..total; pagina() como a do ProJuris, em ordem decrescente."""
    total, falhar_em, sessoes, abertas = 1000, (), 0, 0

    def entrar(self):
        type(self).sessoes += 1
        type(self).abertas += 1

    def sair(self):
        type(self).abertas -= 1

    def pagina(self, servico, start=0, decrescente=False, inteiro=False):
        assert servico == "desdobramento" and decrescente and inteiro
        if start in type(self).falhar_em:
            type(self).falhar_em = ()
            raise api.FalhaApi("rede")
        self.ultimo_total = self.total
        return [{"id-processo-desdobramento": str(i), "numero": str(i), "segredo": "x"}
                for i in range(self.total - start, max(0, self.total - start - 50), -1)]


class CompletarTest(TestCase):
    def setUp(self):
        t = _pasta_teste()
        ov = override_settings(PASTA_DADOS=t.__enter__())
        ov.enable()
        self.addCleanup(t.__exit__, None, None, None)
        self.addCleanup(ov.disable)
        ext = api.pasta_extracao()
        ext.mkdir(parents=True)
        with gzip.open(ext / "desdobramento.parcial.jsonl.gz", "wt", encoding="utf-8") as f:
            f.writelines(json.dumps({"id-processo-desdobramento": str(i)}) + "\n" for i in range(1, 301))
        self.cli = type("C", (_Cliente,), {})
        for alvo, valor in (("extracao_rodando", None), ("incremental_devido", False)):
            p = mock.patch.object(api, alvo, return_value=valor)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(dc, "SILENCIO", (dt.time(0, 0), dt.time(0, 0)))
        p.start()
        self.addCleanup(p.stop)

    def _ids(self):
        linhas = [json.loads(x) for a in dc.partes() for x in gzip.open(a, "rt", encoding="utf-8")]
        self.assertTrue(all(set(x) == set(dc.CAMPOS) for x in linhas))  # só os campos escolhidos
        return {int(x["id-processo-desdobramento"]) for x in linhas}

    def _completar(self, **k):
        return dc.completar(cliente=self.cli, dormir=lambda s: None, dizer=lambda t: None, **k)

    def test_emenda_com_a_extracao(self):
        e = self._completar()
        self.assertTrue(e["fim"])
        self.assertLessEqual(set(range(301, 1001)), self._ids())
        self.assertFalse(api.arq_sessao().exists())
        self.assertEqual(self._completar(), e)  # chamar de novo não lê nada

    def test_falha_no_meio_retoma_sem_buraco(self):
        self.cli.falhar_em = (450,)
        with mock.patch.object(dc, "LOTES_POR_PARTE", 1):
            self.assertTrue(self._completar()["fim"])
        self.assertLessEqual(set(range(301, 1001)), self._ids())
        self.assertEqual((self.cli.sessoes, self.cli.abertas), (2, 0))
        self.assertFalse(api.arq_sessao().exists())

    def test_cede_a_vez_e_solta_a_sessao(self):
        vezes = iter(["", "", "atualização pedida no botão", "atualização pedida no botão"])
        with mock.patch.object(dc, "ceder", side_effect=lambda: next(vezes, "")):
            self.assertTrue(self._completar()["fim"])
        self.assertEqual((self.cli.sessoes, self.cli.abertas), (2, 0))
        self.assertLessEqual(set(range(301, 1001)), self._ids())

    def test_falha_que_nao_passa_para_e_avisa(self):
        self.cli.pagina = mock.Mock(side_effect=api.FalhaApi("fora do ar"))
        with self.assertRaises(api.FalhaApi):
            self._completar()
        self.assertFalse(api.arq_sessao().exists())

    def test_quando_ceder(self):
        meio_dia = dt.datetime(2026, 1, 5, 12)
        self.assertEqual(dc.ceder(meio_dia), "")
        with mock.patch.object(dc, "SILENCIO", (dt.time(1, 20), dt.time(5, 40))):
            self.assertIn("madrugada", dc.ceder(dt.datetime(2026, 1, 5, 3)))
        with mock.patch.object(dc.atualizacao, "ler_pedido", return_value={"usuario": "x"}):
            self.assertIn("botão", dc.ceder(meio_dia))
        api.pausar(True, "x")
        self.assertIn("pausado", dc.ceder(meio_dia))

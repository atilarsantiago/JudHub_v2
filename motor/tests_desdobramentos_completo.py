"""Leitura dos desdobramentos que faltam: do mais novo para baixo, até emendar com a extração, cedendo a vez."""
import datetime as dt
import gzip
import json
import threading
from unittest import mock

from django.test import TestCase, override_settings

from motor import projuris_api as api
from motor import projuris_api_desdobramentos_completo as dc
from motor.tests import _pasta_teste


class _Cliente:
    """Tabela com os IDs 1..1000; pagina() como a do ProJuris, em ordem decrescente. mudar: {nº da chamada: função(ids)}."""
    sessoes, abertas = 0, 0

    def entrar(self):
        type(self).sessoes += 1
        type(self).abertas += 1

    def sair(self):
        type(self).abertas -= 1

    def pagina(self, servico, start=0, decrescente=False, inteiro=False):
        assert servico == "desdobramento" and decrescente and inteiro
        k = type(self)
        with k.um:
            k.chamadas += 1
            muda = k.mudar.pop(k.chamadas, None)
            if muda:
                muda(k.ids)
            if start in k.falhar_em:
                k.falhar_em = ()
                raise api.FalhaApi("rede")
            if k.chamadas in k.vazias:
                self.ultimo_total = None
                return []
            self.ultimo_total = len(k.ids)
            ids = sorted(k.ids, reverse=True)[start:start + 50]
            return [{"id-processo-desdobramento": str(i), "numero": str(i), "segredo": "x"} for i in ids]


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
        self.cli = type("C", (_Cliente,), {"ids": set(range(1, 1001)), "mudar": {}, "vazias": (), "falhar_em": (), "chamadas": 0,
                                       "um": threading.Lock()})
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
        self.assertEqual((e["completo_ate"], self.cli.abertas), (1000, 0))
        self.cli.ids |= {1001, 1002}
        antes = self.cli.chamadas
        e = self._completar()  # de novo: só os criados depois
        self.assertEqual((e["completo_ate"], self.cli.chamadas - antes), (1002, 4))
        self.assertLessEqual(set(range(301, 1003)), self._ids())

    def test_tabela_muda_no_meio_sem_buraco(self):
        """Registro criado ou apagado em qualquer ponto, também entre as páginas de um lote: nada que existe fica sem ler."""
        novos = iter(range(2000, 3000))
        for nome, muda in (("cria", lambda ids: ids.add(next(novos))), ("apaga um do alto", lambda ids: ids.discard(max(ids))),
                           ("apaga 120 do alto", lambda ids: ids.difference_update(sorted(ids)[-120:])),
                           ("apaga o último lido", lambda ids: ids.discard(sorted(ids)[-50]))):
            for quando in range(2, 13):
                with self.subTest(nome, quando=quando):
                    for a in dc.pasta().glob("*"):
                        a.unlink()
                    self.cli.ids, self.cli.chamadas, self.cli.mudar = set(range(1, 1001)), 0, {quando: muda, quando + 3: muda}
                    self.assertTrue(self._completar()["fim"])
                    self.assertLessEqual({i for i in self.cli.ids if 300 < i <= 1000}, self._ids())

    def test_pagina_vazia_nao_e_o_fim(self):
        self.cli.vazias = (6,)
        self.assertTrue(self._completar()["fim"])
        self.assertLessEqual(set(range(301, 1001)), self._ids())

    def test_posicao_sempre_vazia_para_com_erro(self):
        """Nada de reler o mesmo trecho para sempre."""
        pagina = self.cli.pagina
        self.cli.pagina = lambda c, s, start=0, **k: [] if start >= 490 else pagina(c, s, start, **k)
        self.cli.ultimo_total = 1000
        with self.assertRaisesMessage(api.FalhaApi, "não emenda"):
            self._completar()
        self.assertLess(self.cli.chamadas, 1500)

    def test_sessao_que_cai_nao_e_renovada_pelas_copias(self):
        vistos = []

        def pagina(c, s, start=0, **k):
            vistos.append((c.curto, c.antes_de_repetir is dc._livre))
            c.entrar()
        self.cli.pagina = pagina
        with self.assertRaisesMessage(api.FalhaApi, "a sessão do ProJuris caiu"):
            self._completar()
        self.assertEqual((set(vistos), self.cli.sessoes, self.cli.abertas), ({(True, True)}, dc.FALHAS_SEGUIDAS, 0))

    def test_estado_que_nao_abre_nao_recomeca(self):
        self._completar()
        arq, ler = dc.pasta() / "estado.json", dc.pasta().__class__.read_text
        antes, vezes = arq.read_bytes(), []

        def ocupado(p, *a, **k):
            if p == arq and len(vezes) < quantas:
                vezes.append(1)
                raise PermissionError("em troca")
            return ler(p, *a, **k)
        with mock.patch.object(type(arq), "read_text", ocupado), mock.patch.object(dc.time, "sleep"):
            quantas = 3
            self.assertTrue(dc.estado()["fim"])  # abriu na nova tentativa
            quantas = 99
            with self.assertRaises(PermissionError):
                self._completar()
        self.assertEqual(arq.read_bytes(), antes)

    def test_parte_gravada_sem_estado(self):
        with mock.patch.object(dc, "LOTES_POR_PARTE", 1), mock.patch.object(dc, "_gravar_estado", side_effect=[None] + [OSError("disco")] * 5):
            with self.assertRaises(OSError):
                self._completar()
        self.assertFalse(api.arq_sessao().exists())
        self.assertTrue(self._completar()["fim"])
        self.assertLessEqual(set(range(301, 1001)), self._ids())

    def test_falha_no_meio_retoma_sem_buraco(self):
        self.cli.falhar_em = (49 * 9,)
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
        self.assertEqual((self.cli.sessoes, self.cli.abertas), (dc.FALHAS_SEGUIDAS, 0))

    def test_quem_precisa_espera_a_trava(self):
        api._pegar_trava(dc.QUEM)
        with mock.patch.object(api.time, "sleep", side_effect=lambda s: api._soltar_trava()):
            api._pegar_trava("FarolJud (incremental da API)")  # espera, em vez de ficar sem a busca
        self.assertFalse(api.esperando_a_trava())
        api.arq_espera().touch()
        self.assertIn("outra busca", dc.ceder(dt.datetime(2026, 1, 5, 12)))
        api.arq_espera().unlink()
        with self.assertRaises(api.ApiIndisponivel):
            api._pegar_trava("outra")
        api._soltar_trava()

    def test_quando_ceder(self):
        meio_dia = dt.datetime(2026, 1, 5, 12)
        self.assertEqual(dc.ceder(meio_dia), "")
        with mock.patch.object(dc, "SILENCIO", (dt.time(1, 20), dt.time(5, 40))):
            self.assertIn("madrugada", dc.ceder(dt.datetime(2026, 1, 5, 3)))
        with mock.patch.object(dc.atualizacao, "ler_pedido", return_value={"usuario": "x"}):
            self.assertIn("botão", dc.ceder(meio_dia))
        api.pausar(True, "x")
        self.assertIn("pausado", dc.ceder(meio_dia))
        api.pausar(False, "x")
        with mock.patch.object(api, "incremental_devido", return_value=True):
            self.assertEqual(dc.ceder(meio_dia), "")  # agendador parado: ninguém vai buscar, não há por que esperar
            with mock.patch("motor.management.commands.agendador.agendador_vivo", return_value={"pid": 1}):
                self.assertIn("hora em hora", dc.ceder(meio_dia))

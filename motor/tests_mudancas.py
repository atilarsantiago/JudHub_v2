"""O que mudou entre as rodadas e o aviso de atualização em andamento."""
import datetime as dt
import json
import os
from unittest import mock

from django.conf import settings
from django.db import connection
from django.test import TestCase, override_settings
from django.urls import reverse

from contas.perfis import ANALISTA, GESTAO
from motor import atualizacao, mudancas
from motor import banco_dinheiro as bd
from motor.tests import _pasta_teste, _rodada_de_teste, _usuario
from motor import tests_banco_dinheiro as _tb

VIVO = "motor.management.commands.agendador.agendador_vivo"


def _retrato(rodada, liminares=10, bloqueio=(2, 100.0)):
    d = {nome: [1, 5.0] for nome, _ in mudancas.DINHEIRO}
    return {"rodada": rodada, "liminares": liminares, "com_desfecho": 4, "processos": 7, "dinheiro": {**d, "Bloqueios": list(bloqueio)}}


class RetratoTest(TestCase):
    def setUp(self):
        self.b = _tb.BancoDinheiroTest("test_carga_e_visoes")
        self.b.setUp()
        self.addCleanup(self.b.tearDown)

    def test_sem_banco_nao_falha_e_com_banco_traz_os_totais(self):
        import pandas as pd
        self.assertIsNone(mudancas.retrato())
        pd.DataFrame({"numero_processo": ["1", "2"], "desfecho": ["Cumprida", "Nenhum registro"]}).to_parquet(
            self.b.p / "liminares.parquet", index=False)
        bd.carregar(self.b.p, dict(self.b.resumo, bases={"planilha": "2026-12-18"}), rodada="r1")
        with connection.cursor() as cur:  # condenação e garantia antiga ficam de fora, como no painel
            cur.execute("SELECT * FROM dados_dinheiro WHERE id = 1")
            cols = [c[0] for c in cur.description]
            base = dict(zip(cols, cur.fetchone()))
            for k in ({"tipo": "garantia ProJuris"}, {"tipo": "garantia ProJuris", "condenacao": True},
                      {"tipo": "garantia ProJuris", "ano": 2021}, {"tipo": "liberação ProJuris", "fonte": "ProJuris (liberações)"},
                      {"tipo": "liberação ProJuris", "fonte": "ProJuris (liberações)", "condenacao": True}):
                x = {**base, "condenacao": False, "valor": 7.0, **k}
                cur.execute("INSERT INTO dados_dinheiro VALUES (" + ", ".join(["%s"] * len(cols)) + ")", [x[c] for c in cols])
        r = mudancas.retrato()
        self.assertEqual((r["rodada"], r["liminares"], r["com_desfecho"], r["processos"]), ("r1", 2, 1, 1))
        d = r["dinheiro"]
        self.assertEqual(d["Bloqueios"], [1, 100.0])
        self.assertEqual(d["Depósitos judiciais (DJO)"], [1, 20.0])  # sem o DJO que repete o desbloqueio
        self.assertEqual(d["Garantias de liminar no ProJuris, desde 2022"], [1, 7.0])
        self.assertEqual(d["Liberações de liminar no ProJuris (com o despesamento)"], [2, 12.0])

    def test_falha_do_banco_nao_derruba_a_rodada(self):
        from django.db import InterfaceError
        with mock.patch.object(mudancas.connection, "cursor", side_effect=InterfaceError("x")):
            self.assertIsNone(mudancas.retrato())


class TelaTest(TestCase):
    def setUp(self):
        self._t = _pasta_teste()
        self._ov = override_settings(PASTA_DADOS=self._t.__enter__())
        self._ov.enable()
        self.addCleanup(self._t.__exit__, None, None, None)
        self.addCleanup(self._ov.disable)
        self.pasta = _rodada_de_teste(settings.PASTA_DADOS)
        r = json.loads((self.pasta / "resumo.json").read_text(encoding="utf-8"))
        r["concluida_em"] = "2026-12-16T09:14:00"
        (self.pasta / "resumo.json").write_text(json.dumps(r), encoding="utf-8")

    def _linhas(self, antes, depois):
        for r, dia in ((antes, "2026-12-14"), (depois, "2026-12-15")):
            p = self.pasta.parent / (r or {}).get("rodada", "x")
            if r and not p.is_dir() and r["rodada"].startswith("2026"):
                p.mkdir()
                (p / "resumo.json").write_text(json.dumps({"concluida_em": "2026-12-15T08:20:00", "resumo_do_motor": {"bases": {
                    "projuris/andamentos": "2026-12-15", "pbl/liminares": "2026-12-11", "planilha": dia}}}), encoding="utf-8")
        mudancas.gravar(self.pasta, antes, depois)
        return mudancas.para_tela(self.pasta)

    def test_diferencas(self):
        m = self._linhas(_retrato("2026-12-15_080000_1"), _retrato("2026-12-16_090000_1", 1012, (1, 2_000_100.0)))
        por = {x["nome"]: x for x in m["linhas"]}
        self.assertEqual((por["Liminares"]["agora"], por["Liminares"]["dif"]), ("1.012", "+1.002"))
        self.assertEqual(por["Processos nas bases"]["dif"], "sem mudança")
        self.assertEqual(por["Bloqueios"]["dif"], "−1 · R$ +2.000.000,00")
        self.assertEqual(por["Depósitos judiciais (DJO)"]["dif"], "sem mudança")
        self.assertEqual([x for x in m["bases"] if x["mudou"]],
                         [{"nome": "planilha da Judicialização", "agora": "15/12/2026", "antes": "14/12/2026", "mudou": True}])
        self.assertEqual(len(m["bases"]), 3)
        self.assertTrue(m["mudou"])
        self.assertEqual(m["anterior"], dt.datetime(2026, 12, 15, 8, 20))

    def test_sem_comparacao(self):
        self.assertIsNone(mudancas.para_tela(self.pasta))  # rodada de antes desta versão
        self.assertIsNone(self._linhas(None, _retrato("r2")))  # primeira rodada no banco
        self.assertIsNone(self._linhas(_retrato("r2"), _retrato("r2")))  # o banco não trocou
        (self.pasta / mudancas.ARQ).write_text("{", encoding="utf-8")
        self.assertIsNone(mudancas.para_tela(self.pasta))
        self.client.force_login(_usuario("m_sem", ANALISTA))
        self.assertContains(self.client.get(reverse("motor:atualizar")), "Sem comparação")

    def test_telas_mostram_o_que_mudou_e_a_hora(self):
        self._linhas(_retrato("2026-12-15_080000_1"), _retrato("2026-12-16_090000_1", 12))
        for perfil in (GESTAO, ANALISTA):
            self.client.force_login(_usuario(f"m_{perfil}"[:30], perfil))
            r = self.client.get(reverse("motor:painel"))
            self.assertContains(r, "painel de 16/12 09:14")
            self.assertContains(r, "O que mudou")
            self.assertContains(r, "+2")
        self.assertContains(self.client.get(reverse("motor:atualizar")), "Painel de 16/12 09:14")

    def test_andamento(self):
        url = reverse("motor:andamento")
        self.assertEqual(self.client.get(url).status_code, 302)  # sem entrar, não responde
        self.client.force_login(_usuario("m_and", GESTAO))
        d = self.client.get(url).json()
        self.assertEqual((d["fase"], d["rodada"], d["pronto_em"]), ("", self.pasta.name, "09:14"))
        atualizacao.pedir("fulano")
        with mock.patch(VIVO, return_value=None):  # agendador parado: o pedido não seria atendido
            self.assertEqual(self.client.get(url).json()["fase"], "")
        with mock.patch(VIVO, return_value={"atende_pedidos": True}):
            self.assertEqual(self.client.get(url).json()["fase"], "pedido")
            atualizacao._criar({"codigo": "x", "pid": os.getpid(), "usuario": "fulano", "desde": "2026-12-16T21:14:43"})
            self.assertContains(self.client.get(reverse("motor:painel")), "Sem comparação")
            d = self.client.get(url)
            self.assertEqual(d.json()["fase"], "rodando")
            self.assertIn("começou às 21:14", d.json()["texto"])
            self.assertNotIn("fulano", d.content.decode())
            self.assertContains(self.client.get(reverse("inicio")), "começou às 21:14")
            self.assertContains(self.client.get(reverse("motor:painel")), "começou às 21:14")
            # a rodada em andamento já publicou o painel, mas ainda carrega o banco: não anuncia nem diz "sem comparação"
            atualizacao._gravar({"codigo": "x", "pid": os.getpid(), "usuario": "fulano", "desde": "2026-12-16T08:59:58"})
            self.assertEqual(self.client.get(url).json()["fase"], "terminando")
            self.assertNotContains(self.client.get(reverse("motor:painel")), "Sem comparação")
            atualizacao._gravar({"codigo": "x", "pid": os.getpid(), "usuario": "agendador (conferindo as fontes)", "desde": ""})
            self.assertEqual(self.client.get(url).json()["fase"], "pedido")

    def test_botao_do_inicio_pede_na_hora(self):
        self.client.force_login(_usuario("m_bot", ANALISTA))
        html = self.client.get(reverse("inicio")).content.decode()
        self.assertIn(f'<form method="post" action="{reverse("motor:atualizar")}"', html)
        with mock.patch(VIVO, return_value={"atende_pedidos": True}):
            self.assertRedirects(self.client.post(reverse("motor:atualizar")), reverse("motor:atualizar"))
            self.assertEqual(atualizacao.ler_pedido()["usuario"], "m_bot")
        self.client.force_login(_usuario("m_ges", GESTAO))
        self.assertNotIn("Atualizar agora", self.client.get(reverse("inicio")).content.decode())

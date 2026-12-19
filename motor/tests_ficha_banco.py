"""Ficha do processo pelo banco novo: dinheiro por ligação, linha do tempo, números, e a ficha antiga quando o banco não responde."""
from unittest import mock

from django.conf import settings
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from motor import base_projuris as bp
from motor import busca_views, consulta, ficha_banco
from motor import tests as tm
from motor import tests_base_projuris as tbp


class FichaBancoTest(TestCase):
    def setUp(self):
        self.base = tbp.BaseProjurisTest("test_comando_respeita_a_rotina")
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.base._bases_da_rodada()
        bp.carregar()
        self.chave = tbp._n(1)

    def _abrir(self, nome="2026-12-16_090000_1"):
        pasta = tm._rodada_de_teste(settings.PASTA_DADOS, nome)
        import duckdb
        with duckdb.connect(str(pasta / consulta.ARQUIVO)) as c:
            c.execute("INSERT INTO indice VALUES (?, ?, '11', true, false, false, false)", [self.chave, self.chave])
            c.execute("INSERT INTO processos VALUES (?, '11', ?)", [self.chave, self.chave])
        self.client.force_login(tm._usuario("f_" + nome[-1], tm.ANALISTA))
        with mock.patch.object(busca_views, "_rodada", return_value=pasta):
            r = self.client.get(reverse("motor:ficha", args=[self.chave]))
        self.assertEqual(r.status_code, 200)
        return r.content.decode("utf-8")

    def _resumo(self, f):
        return {(r["origem"], r["tipo"]): {g: (n, float(v)) for g, (n, v) in r["grupos"].items() if n} for r in f["resumo"]}

    def test_dinheiro_so_conta_o_que_entra_em_soma(self):
        f = ficha_banco.ler(self.chave, ["11"])
        r = self._resumo(f)
        self.assertEqual(r[("garantia", "BLOQUEIO JUDICIAL")], {"Ligado": (1, 100.5)})  # duplicidade e R$ 60 mi ficam fora da soma
        self.assertEqual(r[("pagamento", "CONDENACAO JUDICIAL CIVEL")], {"Ligado": (1, 100.5)})
        fora = [d["motivo_fora"] for d in f["dinheiro"] if d["origem"] == "garantia" and not d["soma"]]
        self.assertEqual(len(fora), 2)  # mas aparecem, com o motivo
        self.assertTrue(all(fora))
        self.assertEqual({d["pasta"] for d in f["dinheiro"]} - {""}, {"11"})  # nada de outra pasta

    def test_grupos_de_ligacao(self):
        with connection.cursor() as c:
            c.execute("DELETE FROM pj_banco_pasta")
            c.execute("DELETE FROM pj_banco")
            for i, (lig, numero, valor, pasta) in enumerate((("ligado", "", 10, 1), ("ligado por inferência", "", 20, 1), ("ligado pelo universo", "", 30, 1),
                                                             ("não ligado", self.chave, 40, None), ("não ligado", tbp._n(77), 50, None),
                                                             ("ligado", self.chave, 60, 2))):
                c.execute("INSERT INTO pj_banco (id_lancamento, tipo, data, valor, numero_lido, ligacao, como_ligou, soma) VALUES (%s, 'bloqueio', '2026-01-01', %s, %s, %s, 'x', %s)",
                          [i, valor, numero, lig, True])
                if pasta:
                    c.execute("INSERT INTO pj_banco_pasta VALUES (%s, %s, %s, 0.5)", [i, f"1{pasta}", pasta])
        r = self._resumo(ficha_banco.ler(self.chave, ["11"]))[("banco", "bloqueio")]
        # metade de cada aviso é desta pasta; o de outro número e o ligado a outra pasta não entram
        self.assertEqual(r, {"Ligado": (1, 5.0), "Ligável": (2, 25.0), "Sem ligação": (1, 40.0)})

    def test_linha_do_tempo_junta_andamento_e_dinheiro(self):
        f = ficha_banco.ler(self.chave, ["11"])
        datas = [ficha_banco._dia(x["data"]) for x in f["linha"]]
        self.assertEqual(datas, sorted(datas, reverse=True))
        self.assertEqual(sum(x["o_que"] == "Andamento" for x in f["linha"]), 5)  # 6 linhas, uma repetida
        self.assertEqual(len(f["linha"]), 5 + len(f["dinheiro"]))

    def test_tela_com_o_banco_novo_e_sem_ele(self):
        html = self._abrir()
        for x in ("Dinheiro do processo", "Linha do tempo", "Números do processo", "Ligável", "Sentença", "100,50"):
            self.assertIn(x, html)
        self.assertNotIn("Bloqueios e garantias (ProJuris)", html)  # não repete a tabela antiga
        self.assertNotIn("NOME DE PESSOA", html)
        with mock.patch.object(ficha_banco, "ler", return_value=None):
            html = self._abrir("2026-12-16_090000_2")
        self.assertIn("Bloqueios e garantias (ProJuris)", html)
        self.assertNotIn("Dinheiro do processo", html)

    def test_sem_tabelas_ou_pasta_nova_usa_a_ficha_antiga(self):
        self.assertIsNone(ficha_banco.ler(self.chave, ["11", "98765"]))  # pasta criada depois da carga
        self.assertIsNotNone(ficha_banco.ler(self.chave, []))
        with connection.cursor() as c:
            bp._apagar(c)
        self.assertIsNone(ficha_banco.ler(self.chave, ["11"]))

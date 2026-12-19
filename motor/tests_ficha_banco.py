"""Ficha do processo pelo banco novo: dinheiro por ligação, linha do tempo, números, e a ficha antiga quando o banco não responde."""
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import TestCase
from django.urls import reverse

from auditoria.models import RegistroAuditoria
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

    def _rodada(self, nome):
        pasta = tm._rodada_de_teste(settings.PASTA_DADOS, nome)
        import duckdb
        with duckdb.connect(str(pasta / consulta.ARQUIVO)) as c:
            c.execute("INSERT INTO indice VALUES (?, ?, '11', true, false, false, false)", [self.chave, self.chave])
            c.execute("INSERT INTO processos VALUES (?, '11', ?)", [self.chave, self.chave])
        return pasta

    def _abrir(self, nome="2026-12-16_090000_1"):
        pasta = self._rodada(nome)
        self.client.force_login(tm._usuario("f_" + nome[-1], tm.ANALISTA))
        with mock.patch.object(busca_views, "_rodada", return_value=pasta):
            r = self.client.get(reverse("motor:ficha", args=[self.chave]))
        self.assertEqual(r.status_code, 200)
        return r.content.decode("utf-8")

    def _resumo(self, f):
        return {(r["origem"], r["tipo"]): {g: (n, float(v)) for g, (n, v) in r["grupos"].items() if n} for r in f["resumo"]}

    def test_dinheiro_so_conta_o_que_entra_em_soma(self):
        with connection.cursor() as c:
            c.execute("UPDATE pj_garantia SET no_motor = %s WHERE id_garantia = 10", [True])
        f = ficha_banco.ler(self.chave, ["11"])
        r = self._resumo(f)
        self.assertEqual(r[("garantia", "BLOQUEIO JUDICIAL")], {"Ligado": (1, 100.5), "painel": (1, 100.5)})  # duplicidade e R$ 60 mi ficam fora da soma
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
                                                             ("ligado", self.chave, 60, 2), ("não ligado", tbp._n(88), 70, 1))):
                c.execute("INSERT INTO pj_banco (id_lancamento, tipo, data, valor, numero_lido, ligacao, como_ligou, soma) VALUES (%s, 'bloqueio', '2026-01-01', %s, %s, %s, 'x', %s)",
                          [i, valor, numero, lig, True])
                if pasta:
                    c.execute("INSERT INTO pj_banco_pasta VALUES (%s, %s, %s, 0.5)", [i, f"1{pasta}", pasta])
        r = self._resumo(ficha_banco.ler(self.chave, ["11"]))[("banco", "bloqueio")]
        # o de número digitado com erro tem pasta (só provável): ligável. Metade de cada aviso é desta pasta; o de outro número e o ligado a outra pasta não entram
        self.assertEqual(r, {"Ligado": (1, 5.0), "Ligável": (3, 60.0), "Sem ligação": (1, 40.0)})
        with connection.cursor() as c:  # o aviso 0 dividido entre duas pastas do mesmo processo: um aviso, o valor inteiro
            c.execute("INSERT INTO pj_banco_pasta VALUES (0, '12', 2, 0.5)")
        self.assertEqual(self._resumo(ficha_banco.ler(self.chave, ["11", "12"]))[("banco", "bloqueio")]["Ligado"], (2, 40.0))

    def test_linha_do_tempo_junta_andamento_e_dinheiro(self):
        f = ficha_banco.ler(self.chave, ["11"])
        datas = [ficha_banco._dia(x["data"]) for x in f["linha"]]
        self.assertEqual(datas, sorted(datas, reverse=True))
        self.assertEqual(sum(x["o_que"] == "Andamento" for x in f["linha"]), 5)  # 6 linhas, uma repetida
        self.assertEqual(len(f["linha"]), 5 + len(f["dinheiro"]))

    def test_datas_dos_andamentos(self):
        with connection.cursor() as c:
            c.execute("DELETE FROM pj_andamento")
            for i, (data, feito_em, feito) in enumerate((("2026-03-10", "2025-01-05", True), ("2015-04-01", None, False), ("2999-01-01", None, False))):
                c.execute("INSERT INTO pj_andamento (id_andamento, id_processo, id_evento, data, realizado_em, realizado, repetido, data_a_conferir) "
                          "VALUES (%s, 1, (SELECT min(id_evento) FROM pj_evento), %s, %s, %s, %s, %s)", [i, data, feito_em, feito, False, False])
        a = [(ficha_banco._dia(x["data"]), x["situacao"]) for x in ficha_banco.ler(self.chave, ["11"])["linha"] if x["o_que"] == "Andamento"]
        self.assertEqual(a, [("2999-01-01", "a realizar"), ("2025-01-05", "realizado (previsto para 10/03/2026)"), ("2015-04-01", "sem marca de realizado")])

    def test_o_que_a_lista_diz_de_cada_valor(self):
        with connection.cursor() as c:
            c.execute("UPDATE pj_garantia SET no_motor = %s WHERE id_garantia = 10", [False])
            c.execute("UPDATE pj_liberacao SET valor_lancado = 999 WHERE id_liberacao = 20")
        f = ficha_banco.ler(self.chave, ["11"])
        self.assertNotIn("painel", {g for (o, _), x in self._resumo(f).items() if o == "garantia" for g in x})
        obs = {(d["origem"], d["id_origem"]): busca_views._observacao(d) for d in f["dinheiro"]}
        self.assertIn("o painel não conta", obs[("garantia", 10)])
        self.assertTrue(obs[("garantia", 10)].startswith("liberada"))
        self.assertIn("duplicidade", obs[("garantia", 11)])
        self.assertIn("libera BLOQUEIO JUDICIAL de 01/02/2025, R$ 100,50", obs[("liberação", 20)])
        self.assertIn("lançada no ProJuris com R$ 999,00, limitada", obs[("liberação", 20)])
        # no PostgreSQL o valor da visão vem em ponto flutuante e o lançado, exato: iguais não são "limitada"
        lib = next(d for d in f["dinheiro"] if d["id_origem"] == 20 and d["origem"] == "liberação")
        self.assertNotIn("limitada", busca_views._observacao({**lib, "valor_lancado": Decimal("100.10"), "valor": 100.1}))
        gar = next(d for d in f["dinheiro"] if d["id_origem"] == 10 and d["origem"] == "garantia")
        self.assertIn("sem a marca de liberada, mas com R$ 7,00", busca_views._observacao({**gar, "liberada": False, "valor_liberado": 7}))
        self.assertTrue(busca_views._observacao({**gar, "liberada": False, "valor_liberado": None}).startswith("não liberada"))

    def test_avisa_se_a_carga_e_de_outra_rodada(self):
        self.assertIn("ainda não são as da última atualização", self._abrir())  # a carga do teste é da rodada r1
        with connection.cursor() as c:
            c.execute("UPDATE pj_carga SET data_da_base = '2026-12-16_090000_2' WHERE base = 'pj_banco'")
        self.assertNotIn("ainda não são as da última atualização", self._abrir("2026-12-16_090000_2"))

    def test_so_com_permissao_de_dados_pessoais(self):
        u = tm._usuario("f_busca", None)
        u.user_permissions.add(Permission.objects.get(codename="buscar_processos"))
        self.client.force_login(u)
        with mock.patch.object(ficha_banco, "ler") as ler:
            self.assertEqual(self.client.get(reverse("motor:ficha", args=[self.chave])).status_code, 403)
        ler.assert_not_called()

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

    def _buscar(self, termo, nome, perfil=tm.ANALISTA):
        pasta = self._rodada(nome)
        self.client.force_login(tm._usuario("b_" + nome[-1], perfil))
        with mock.patch.object(busca_views, "_rodada", return_value=pasta):
            return self.client.get(reverse("motor:busca") + "?q=" + termo)

    def test_busca_pelo_numero_do_desdobramento(self):
        outro = next(n["numero"] for n in ficha_banco.ler(self.chave, ["11"])["numeros"] if n["papel"] == "desdobramento" and n["numero"] != self.chave)
        r = self._buscar(outro, "2026-12-16_090000_1")
        self.assertContains(r, reverse("motor:ficha", args=[self.chave]), count=1)
        self.assertContains(r, f"achado pelo desdobramento {busca_views._mascara(outro)}, da pasta 11")
        reg = RegistroAuditoria.objects.get(evento=RegistroAuditoria.Evento.BUSCA)
        self.assertEqual((reg.detalhe["termo"], reg.detalhe["resultados"]), (outro, 1))
        # o número do próprio processo não é "achado por" nada, e o processo aparece uma vez só
        r = self._buscar(self.chave, "2026-12-16_090000_2")
        self.assertContains(r, reverse("motor:ficha", args=[self.chave]), count=1)
        self.assertNotContains(r, "achado pelo")
        # parte do número: só a partir de 5 dígitos
        self.assertEqual({a["pasta"] for a in ficha_banco.pastas_do_numero(outro[2:9])["achados"]}, {"11"})
        self.assertFalse(any(a["exato"] for a in ficha_banco.pastas_do_numero(outro[2:9])["achados"]))
        self.assertEqual(ficha_banco.pastas_do_numero(outro[5:9])["achados"], [])
        # sem o banco novo, a busca segue como antes
        with connection.cursor() as c:
            bp._apagar(c)
        self.assertContains(self._buscar(outro, "2026-12-16_090000_3"), "Não foi possível procurar agora nos números de desdobramento")
        self.assertTrue(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.BUSCA).order_by("pk").last().detalhe["sem_outros_numeros"])

    def test_carga_parcial_avisa_quando_nao_acha(self):
        aviso = "ainda não estão todos carregados"
        for i, obs in ((6, "parcial: faltam os números"), (7, "extração dos números completa")):
            with connection.cursor() as c:
                c.execute("UPDATE pj_carga SET observacao = %s WHERE base = 'pj_desdobramento'", [obs])
            r = self._buscar(tbp._n(7654321), f"2026-12-16_090000_{i}")
            self.assertContains(r, "Nenhum processo encontrado")
            self.assertEqual(aviso in r.content.decode("utf-8"), i == 6)

    def test_ordem_rotulos_e_repeticao(self):
        import duckdb
        con = duckdb.connect()
        self.addCleanup(con.close)
        con.execute("CREATE TABLE indice (chave VARCHAR, pastas VARCHAR)")
        con.execute("INSERT INTO indice VALUES ('100', '1'), ('200', '2, 3'), ('300', '4')")
        con.execute("CREATE TABLE processos (chave VARCHAR, pasta VARCHAR)")
        con.execute("INSERT INTO processos VALUES ('100', '1'), ('200', '2'), ('200', '3'), ('300', '4')")
        def a(pasta, exato):
            return {"pasta": pasta, "numero": "9", "papel": "origem", "como_ligou": "x", "exato": exato}
        def junta(achados, *res):
            return [(x["chave"], (x.get("por") or {}).get("pasta")) for x in consulta.por_outro_numero(con, achados, [{"chave": c, "exato": e} for c, e in res])]
        self.assertEqual(junta([a("2", True), a("3", True), a("4", True)]), [("200", "2"), ("300", "4")])  # um processo, duas pastas: uma vez
        self.assertEqual(junta([a("1", False)], ("300", True)), [("300", None)])  # achou inteiro: parte de outro número não entra
        self.assertEqual(junta([a("1", False)], ("300", False)), [("300", None), ("100", "1")])
        self.assertEqual(junta([a("4", True)], ("100", False), ("300", False)), [("300", "4"), ("100", None)])  # sobe, com o motivo
        self.assertEqual(junta([a("99", True)]), [])  # pasta que não está nesta base

    def test_numero_guardado_sem_zeros_e_rotulo_a_conferir(self):
        with connection.cursor() as c:
            c.execute("INSERT INTO pj_pasta_numero VALUES (1, %s, 'PBL', 'universo da judicialização (pasta da PBL)')", [tbp._n(4321).lstrip("0")])
        r = self._buscar(tbp._n(4321), "2026-12-16_090000_8")
        self.assertContains(r, "achado pelo número na PBL")
        self.assertContains(r, "(ligação a conferir)")

    def test_limite_de_50_avisa(self):
        achados = [{"pasta": "11", "numero": "9", "papel": "origem", "como_ligou": "", "exato": False}]
        with mock.patch.object(ficha_banco, "pastas_do_numero", return_value={"achados": achados, "cortado": True, "parcial": False}):
            self.assertContains(self._buscar("98765", "2026-12-16_090000_9"), "Mostrando os 50 primeiros")

    def test_busca_sem_permissao_nao_consulta(self):
        with mock.patch.object(ficha_banco, "pastas_do_numero") as m:
            self.assertEqual(self._buscar(self.chave, "2026-12-16_090000_4", tm.GESTAO).status_code, 403)
        m.assert_not_called()

    def test_busca_sem_dados_pessoais_acha_sem_abrir_a_ficha(self):
        outro = next(n["numero"] for n in ficha_banco.ler(self.chave, ["11"])["numeros"] if n["papel"] == "desdobramento" and n["numero"] != self.chave)
        u = tm._usuario("b_so", None)
        u.user_permissions.add(Permission.objects.get(codename="buscar_processos"))
        pasta = self._rodada("2026-12-16_090000_5")
        self.client.force_login(u)
        with mock.patch.object(busca_views, "_rodada", return_value=pasta):
            r = self.client.get(reverse("motor:busca") + "?q=" + outro)
        self.assertContains(r, "achado pelo desdobramento")
        self.assertNotContains(r, reverse("motor:ficha", args=[self.chave]))

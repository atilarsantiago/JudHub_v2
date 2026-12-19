"""Base relacional do ProJuris (pj_*): números ligados à pasta, regras do que entra em soma e conferência com o banco atual."""
import datetime as dt
import gzip
import io
import json
from unittest import mock, skipUnless

import duckdb
import pandas as pd
from django.conf import settings
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase, override_settings

from motor import atualizacao, universo
from motor import banco_dinheiro as bd
from motor import base_projuris as bp
from motor import base_projuris_fontes as bfontes
from motor import projuris_api as api
from motor import projuris_api_desdobramentos_completo as completo
from motor import tests_banco_dinheiro as tb
from motor.tests import _pasta_teste


def _n(i):  # 20 dígitos montados aqui (não é processo real)
    return str(i).zfill(7) + "0" * 13


def _quadro(servico, linhas, vazias=()):
    df = pd.DataFrame(linhas)
    for c in vazias:
        if c not in df:
            df[c] = ""
    api.arq_base(servico).parent.mkdir(parents=True, exist_ok=True)
    df.astype("string").to_parquet(api.arq_base(servico), index=False)


class BaseProjurisTest(TestCase):
    def setUp(self):
        self._t = _pasta_teste()
        self._ov = override_settings(PASTA_DADOS=self._t.__enter__())
        self._ov.enable()
        self.addCleanup(self._t.__exit__, None, None, None)
        self.addCleanup(self._ov.disable)
        self.banco = tb.BancoDinheiroTest("test_carga_e_visoes")
        self.banco.setUp()
        self.addCleanup(self.banco.tearDown)
        self.addCleanup(self._apagar)
        bd.carregar(self.banco.p, self.banco.resumo, rodada="r1")
        with connection.cursor() as cur:  # a liberação do banco atual precisa existir na base nova, na mesma pasta
            cur.execute("UPDATE dados_dinheiro SET pasta_ligada = '11', valor = 5, data = '2026-03-01', "
                        "detalhe_tipo = 'despesamento (foi para o adverso) · Alvara' WHERE tipo = 'despesamento'")
        _quadro("processo", [
            {"id-processo": 1, "pasta": "11", "numero-sem-mascara": _n(1), "status": "A", "id-natureza-natureza": "CÃ­vel", "data-cadastro": "2026-01-02 10:00:00.0"},
            {"id-processo": 2, "pasta": "12", "numero-sem-mascara": _n(2), "status": "E"},
            {"id-processo": 3, "pasta": "13", "numero-sem-mascara": _n(2), "status": "E"},
            {"id-processo": 4, "pasta": "14", "numero-sem-mascara": "123", "status": "E"}],
            ("id-natureza-natureza", "id-tipo-acao-tipo-acao", "id-gestao-escritorio-nome", "id-unidade-organizacional-cent", "id-assunto-custom-nome",
             "id-causa-raiz-nome", "data-cadastro", "data-encerramento", "data-receb-liminar-custom", "valor-multa-custom",
             "id-periodicidade-custom-nome", "ultima-modificacao"))
        g = {"id-garantia-garantia": "BLOQUEIO JUDICIAL", "data-cadastro": "2026-04-10 00:00:00.0", "data-inclusao": "2025-02-01 00:00:00.0", "liberada": "T"}
        _quadro("garantia", [
            {"id-processo-garantia": 10, "id-processo": 1, "valor": "100.50", **g},
            {"id-processo-garantia": 11, "id-processo": 1, "valor": "100.50", "id-bloqueio-custom-nome": "DUPLICIDADE BLOQUEADA", **g},
            {"id-processo-garantia": 12, "id-processo": 1, "valor": "60000000", **g},
            {"id-processo-garantia": 13, "id-processo": 2, "valor": "5", "id-bloqueio-custom-nome": "ESTORNADO", **g},
            {"id-processo-garantia": 14, "id-processo": 2, "valor": "7", **{**g, "liberada": "F", "data-inclusao": "6201-02-01"}},
            {"id-processo-garantia": 15, "id-processo": 999, "valor": "8", **g}],
            ("id-bloqueio-custom-nome", "id-tipo-bloqueio-custom-nome", "valor-liberado", "numerosap"))
        lib = {"data-liberacao": "2026-03-01", "data-cadastro": "2026-03-01"}
        _quadro("liberacao-garantia", [
            {"id-processo-garantia-liberacao": 20, "id-processo-garantia": 10, "valor-resgatado": "5", "id-motivo-liberacao-motivo-lib": "Alvara", **lib},
            {"id-processo-garantia-liberacao": 21, "id-processo-garantia": 10, "valor-resgatado": "999", "id-motivo-liberacao-motivo-lib": "Alvara", **lib},
            {"id-processo-garantia-liberacao": 22, "id-processo-garantia": 11, "valor-resgatado": "5", "id-motivo-liberacao-motivo-lib": "Alvara", **lib},
            {"id-processo-garantia-liberacao": 23, "id-processo-garantia": 14, "valor-resgatado": "7", "id-motivo-liberacao-motivo-lib": "Alvara", **lib},
            {"id-processo-garantia-liberacao": 24, "id-processo-garantia": 14, "valor-resgatado": "7",
             "id-motivo-liberacao-motivo-lib": "TransferÃªncia - DJO", **lib},
            {"id-processo-garantia-liberacao": 25, "id-processo-garantia": 777, "valor-resgatado": "9", "id-motivo-liberacao-motivo-lib": "Alvara", **lib},
            # mesma pasta, valor e data da 20, com outro motivo: não é a que o motor conta
            {"id-processo-garantia-liberacao": 19, "id-processo-garantia": 10, "valor-resgatado": "5", "id-motivo-liberacao-motivo-lib": "Resgate Judicial", **lib}])
        _quadro("quitacao", [
            {"id-processo-quitacao": 30, "id-processo": 1, "valor-pago": "40", "valor-devido": "40", "pago": "T", "estornado": "F", "data-pagamento": "2026-04-01"},
            {"id-processo-quitacao": 31, "id-processo": 1, "valor-pago": "90332201982600.20", "valor-devido": "1", "pago": "T", "estornado": "F"},
            {"id-processo-quitacao": 32, "id-processo": 1, "valor-pago": "8", "valor-devido": "8", "pago": "T", "estornado": "T"},
            {"id-processo-quitacao": 33, "id-processo": 1, "valor-pago": "", "valor-devido": "9", "pago": "F", "estornado": "F"}],
            ("id-tipo-pagamento-custom-nome", "id-forma-pagamento-forma-pag", "data-vencimento", "data-cadastro", "numerosap", "data-pagamento"))
        _quadro("lancamento", [
            {"id-processo-lancamento": 40, "id-processo": 2, "valor-realizado": "3", "valor-devido": "3", "pago": "T", "data": "2026-05-01"},
            {"id-processo-lancamento": 41, "id-processo": 2, "valor-realizado": "", "valor-devido": "3", "pago": "F", "data": "2026-05-01"}],
            ("id-conta-nome-tipo-conta", "data-pagamento", "data-cadastro"))
        ext = universo.pasta_extracao()
        ext.mkdir(parents=True)
        with gzip.open(ext / "desdobramento.parcial.jsonl.gz", "wt", encoding="utf-8") as f:
            for i, (idp, numero, fase) in enumerate([(1, _n(1), "Recursal"), (1, _n(50), "Conhecimento"), (1, _n(51), "Recursal")]):
                f.write(json.dumps({"id-processo-desdobramento": str(100 + i), "id-processo": str(idp), "numero": numero, "id-fase-fase": fase,
                                    "atual": "T", "outro-campo": "x"}) + "\n")
        original = bp.conferir

        def confere(*a):
            r = original(*a)
            for k in ("pj_garantia sem pasta", "pj_liberacao sem pasta"):
                assert r[k]["sem_pasta"] == 1 and not r[k]["ok"]
                r[k]["ok"] = True
            return r
        p = mock.patch.object(bp, "conferir", confere)
        p.start()
        self.addCleanup(p.stop)
        self._consulta()
        universo.pasta_saida().mkdir(parents=True)
        pd.DataFrame({"chave_processo": [_n(60)], "como_casou": ["pasta da PBL"], "pastas": ["13"], "achado": [True]}).to_parquet(
            universo.pasta_saida() / "universo.parquet", index=False)

    def _consulta(self):
        import duckdb
        pasta = bp.Path(settings.PASTA_DADOS) / "rodada"
        pasta.mkdir()
        c = duckdb.connect(str(pasta / "consulta.duckdb"))
        c.execute("CREATE TABLE pbl_processos AS SELECT unnest(?) chave", [[_n(51), _n(60), "123", _n(70)]])
        c.execute("CREATE TABLE planilha AS SELECT unnest(?) chave", [[_n(2)]])
        c.close()
        p = mock.patch.object(bp.painel, "ultima_rodada", return_value=pasta)
        p.start()
        self.addCleanup(p.stop)

    def _apagar(self):
        with connection.cursor() as cur:
            for v in reversed(list(bp.VISOES)):
                cur.execute(f"DROP VIEW IF EXISTS {v}")
            for t in reversed(list(bp.TABELAS)):
                cur.execute(f"DROP TABLE IF EXISTS {t}")

    def _um(self, sql):
        with connection.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    def test_numeros_da_pasta(self):
        bp.carregar()
        self.assertEqual(self._um("SELECT numero, papel FROM pj_pasta_numero WHERE id_processo = 1 ORDER BY numero, papel"),
                         [(_n(1), "atual"), (_n(50), "origem"), (_n(51), "PBL"), (_n(51), "desdobramento")])
        self.assertEqual(self._um("SELECT id_processo, como_ligou FROM pj_pasta_numero WHERE papel = 'PBL' AND id_processo = 3"),
                         [(3, "universo da judicialização (pasta da PBL)")])
        # o número que está em duas pastas aparece nas duas
        self.assertEqual(self._um(f"SELECT qtd_pastas FROM pj_numero WHERE numero = '{_n(2)}'"), [(2,)])
        self.assertEqual({p for p, in self._um("SELECT DISTINCT pasta FROM pj_numeros_em_varias_pastas")}, {"12", "13"})
        # número curto não casa por acaso; número que não achou pasta fica registrado
        self.assertEqual(self._um("SELECT papel FROM pj_pasta_numero WHERE numero = '123'"), [("atual",)])
        self.assertEqual(self._um(f"SELECT qtd_pastas FROM pj_numero WHERE numero = '{_n(70)}'"), [(0,)])
        self.assertEqual(self._um("SELECT natureza, situacao FROM pj_pasta WHERE pasta = '11'"), [("Cível", "Em Andamento")])

    def test_o_que_entra_em_soma(self):
        bp.carregar()

        def somam(tab):
            chave = bp.TABELAS[tab][0][0]
            return {i: (float(v), m) for i, v, m in self._um(f"SELECT {chave}, coalesce(valor, 0), motivo_fora FROM {tab}")}
        g = somam("pj_garantia")
        self.assertEqual(g[10], (100.5, ""))
        self.assertIn("duplicidade", g[11][1])
        self.assertEqual(g[12][1], bp.MOTIVO_LIMITE)
        self.assertIn("estornada", g[13][1])
        lib = somam("pj_liberacao")
        self.assertEqual((lib[20], lib[21]), ((5.0, ""), (100.5, "")))  # limitada ao valor da garantia, como no motor
        self.assertIn("duplicidade", lib[22][1])
        self.assertIn("sem a marca", lib[23][1])
        self.assertEqual(lib[24], (7.0, ""))  # a transferência para depósito vale com qualquer marca
        # a base de garantias ou de processos ainda não tem o registro: fica guardado, fora das somas e sem pasta
        self.assertIn("ainda não está", lib[25][1])
        self.assertIn("ainda não está", g[15][1])
        self.assertEqual(self._um("SELECT id_garantia FROM pj_garantia WHERE id_processo IS NULL"), [(15,)])
        self.assertEqual({x for x, in self._um("SELECT ligacao FROM pj_dinheiro WHERE origem <> 'banco' AND id_processo IS NULL")}, {"não ligado"})
        # data da garantia: a de inclusão, como no motor, não a do cadastro em massa; a impossível fica marcada
        self.assertEqual([(str(d), bool(x)) for d, x in self._um("SELECT data, data_a_conferir FROM pj_garantia WHERE id_garantia IN (10, 14) ORDER BY id_garantia")],
                         [("2025-02-01", False), ("6201-02-01", True)])
        self.assertEqual(self._um("SELECT id_liberacao FROM pj_liberacao WHERE no_motor"), [(20,)])
        q = somam("pj_quitacao")
        self.assertEqual((q[30], q[31][1], q[32][1], q[33][1]), ((40.0, ""), bp.MOTIVO_LIMITE, "estornada", "não paga"))
        self.assertEqual([x[1] for x in somam("pj_custa").values()], ["", "não paga"])
        self.assertEqual(float(self._um("SELECT sum(valor) FROM pj_dinheiro_por_pasta WHERE pasta = '11' AND origem = 'quitação'")[0][0]), 40.0)

    def test_banco_mantem_o_total_com_mais_de_uma_pasta(self):
        bp.carregar()
        self.assertEqual({(x, float(f)) for x, f in self._um("SELECT valor_inteiro, fracao FROM pj_dinheiro WHERE origem = 'banco' AND id_origem = 1")},
                         {(100.0, 0.5)})
        a = self._um("SELECT sum(valor) FROM dados_dinheiro WHERE visao = 'banco'")[0][0]
        self.assertAlmostEqual(self._um("SELECT sum(valor) FROM pj_dinheiro WHERE origem = 'banco'")[0][0], a, places=2)
        self.assertEqual(self._um("SELECT count(*) FROM pj_dinheiro WHERE origem = 'banco' AND id_origem = 1"), [(2,)])
        self.assertEqual(self._um("SELECT count(*) FROM dados_dinheiro"), [(6,)])  # o banco atual não muda

    def test_conferencia_que_nao_bate_nao_troca_nada(self):
        bp.carregar()
        antes = self._um("SELECT count(*) FROM pj_garantia")
        with connection.cursor() as cur:
            cur.execute("UPDATE dados_dinheiro SET valor = 6 WHERE tipo = 'despesamento'")  # não existe na base do ProJuris
        with self.assertRaisesMessage(bp.ConferenciaFalhou, "liberações do banco atual"):
            bp.carregar()
        self.assertEqual(self._um("SELECT count(*) FROM pj_garantia"), antes)
        with connection.cursor() as cur:
            cur.execute("UPDATE dados_dinheiro SET valor = 5, data = '2026-03-02' WHERE tipo = 'despesamento'")  # só a data difere
        with self.assertRaisesMessage(bp.ConferenciaFalhou, "liberações do banco atual"):
            bp.carregar()
        api.arq_base("garantia").unlink()
        with self.assertRaisesMessage(bp.ConferenciaFalhou, "garantia"):
            bp.carregar()

    def test_rodada_do_motor_segue_trocando_as_tabelas_dela(self):
        bp.carregar()
        bd.carregar(self.banco.p, self.banco.resumo, rodada="r2")  # nenhuma visão nova prende as tabelas dados_*
        self.assertEqual(self._um("SELECT rodada FROM dados_rodada"), [("r2",)])
        self.assertEqual(self._um("SELECT count(*) FROM pj_garantia"), [(6,)])

    def test_rodada_que_entra_no_meio_da_carga_cancela(self):
        bp.carregar()
        with mock.patch.object(bp, "_rodada_no_banco", side_effect=["r1", "r2"]), self.assertRaisesMessage(bp.ConferenciaFalhou, "r2"):
            bp.carregar()
        self.assertEqual(self._um("SELECT DISTINCT data_da_base FROM pj_carga WHERE base = 'pj_banco'"), [("r1",)])

    def test_depois_da_rodada(self):
        pasta = bp.Path(settings.PASTA_DADOS) / "motor" / "r1"
        pasta.mkdir(parents=True)
        self.assertIsNone(bp.para_tela(pasta))
        self.assertIsNone(bp.iniciar_depois_da_rodada(pasta))  # nos testes nunca abre processo (usaria o banco de verdade)
        with mock.patch("motor.management.commands.carregar_base_projuris._agora", return_value=dt.time(5, 0)):
            call_command("carregar_base_projuris", "--rodada=r1", stdout=io.StringIO())  # a das 05:00 também carrega
            self.assertEqual(bp.para_tela(pasta)["situacao"], "carregada")
            with mock.patch.object(bp, "carregar", side_effect=bp.ConferenciaFalhou("x")), self.assertRaises(CommandError):
                call_command("carregar_base_projuris", "--rodada=r1")
            self.assertEqual(bp.para_tela(pasta)["situacao"], "carregada")  # a mesma rodada já tinha sido carregada
            (pasta / bp.ARQ_RESULTADO).unlink()
            with mock.patch.object(bp, "carregar", side_effect=ValueError("dado secreto")), self.assertRaises(ValueError):
                call_command("carregar_base_projuris", "--rodada=r1")
        self.assertEqual((bp.para_tela(pasta)["situacao"], bp.para_tela(pasta)["erro"]), ("falhou", "ValueError"))
        with mock.patch.object(bp.connection, "settings_dict", {"NAME": "x"}), mock.patch.object(bp.sys, "argv", ["manage.py", "rodar_motor"]), \
                mock.patch.dict(bp.os.environ, {"JUDHUB_TRAVA": "t"}), mock.patch.object(bp.subprocess, "Popen") as popen:
            bp.iniciar_depois_da_rodada(pasta)
            self.assertEqual(popen.call_args.args[0][2:], ["carregar_base_projuris", "--rodada=r1"])
            self.assertNotIn("JUDHUB_TRAVA", popen.call_args.kwargs["env"])
            self.assertEqual(bp.para_tela(pasta)["situacao"], "carregando")
            with mock.patch.object(bp.painel, "ultima_rodada", return_value=pasta):
                self.assertTrue(bp.carregando())  # o agendador espera
            popen.side_effect = OSError("x")
            with self.assertRaises(OSError):
                bp.iniciar_depois_da_rodada(pasta)
        self.assertIn("não começou", bp.para_tela(pasta)["erro"])
        (pasta / bp.ARQ_RESULTADO).write_text(json.dumps({"situacao": "carregando", "quando": "2026-01-01T10:00:00"}), encoding="utf-8")
        self.assertIn("parou no meio", bp.para_tela(pasta)["erro"])  # o processo morreu

    def test_depois_da_rodada_espera_a_conferencia_das_fontes(self):
        travas = [{"usuario": "atualização automática (conferindo as fontes)"}, None]
        with mock.patch.object(atualizacao, "ler_trava", side_effect=travas), \
                mock.patch("motor.management.commands.carregar_base_projuris.time.sleep"):
            call_command("carregar_base_projuris", "--rodada=r1", stdout=io.StringIO())
        with mock.patch.object(atualizacao, "ler_trava", return_value={"usuario": "x"}), self.assertRaisesMessage(CommandError, "outra atualização"):
            call_command("carregar_base_projuris", "--rodada=r1")

    def test_partes_lidas_pela_api_entram_sem_repetir(self):
        pasta = completo.pasta()
        pasta.mkdir(parents=True)
        # o 102 já veio da extração (vale o modificado por último) e o 103 é novo
        linhas = [{"id-processo-desdobramento": "102", "id-processo": "1", "numero": _n(51), "id-fase-fase": "Cumprimento", "ultima-modificacao": "2026-12-01 00:00:00.0"},
                  {"id-processo-desdobramento": "103", "id-processo": "2", "numero": _n(52), "id-fase-fase": "Recursal"}]
        with gzip.open(pasta / "parte_00001.jsonl.gz", "wt", encoding="utf-8") as f:
            f.writelines(json.dumps({**dict.fromkeys(completo.CAMPOS, ""), **x}) + "\n" for x in linhas)
        (pasta / "parte_00002.jsonl.gz.parcial").write_bytes(b"gravando")  # parte pela metade não é lida
        (pasta / "estado.json").write_text(json.dumps({"fim": True, "ate_id": 90, "completo_ate": 110, "em": "2026-12-18 23:00"}), encoding="utf-8")
        bp.carregar()
        self.assertEqual(self._um("SELECT id_desdobramento, fase FROM pj_desdobramento WHERE id_desdobramento >= 102 ORDER BY 1"),
                         [(102, "Cumprimento"), (103, "Recursal")])
        self.assertEqual(self._um(f"SELECT id_processo FROM pj_pasta_numero WHERE numero = '{_n(52)}'"), [(2,)])
        self.assertIn("completos até o desdobramento 110", self._um("SELECT observacao FROM pj_carga WHERE base = 'pj_desdobramento'")[0][0])

    def _bases_da_rodada(self, extra=()):
        """Guarda requisições e andamentos como a rodada faz, e o total de pagamentos do painel dela."""
        pr = bp.Path(settings.PASTA_DADOS) / "prontas"
        dia = pd.Timestamp("2026-02-03")
        fin = [("1", "FINANCEIRO - FLUXO NORMAL", "EXECUTADA", "CONDENACAO JUDICIAL CIVEL", 100.5, dia, None),
               ("2", "FINANCEIRO - FLUXO NORMAL", "FINALIZADA", "CUSTAS PROCESSUAIS", 10.0, dia, pd.Timestamp("2026-03-04")),
               ("3", "FINANCEIRO - FLUXO NORMAL", "REPROVADA", "CUSTAS PROCESSUAIS", 7.0, dia, None),
               ("4", "FINANCEIRO - FLUXO ESPECIAL", "EXECUTADA", "ACORDO", 6e7, dia, None),
               ("5", "RESULTADOS - MOVIMENTAÇÃO FINANCEIRA", "EXECUTADA", None, 9.0, dia, None),
               ("6", "CADASTRO", "EXECUTADA", None, None, dia, None), *extra]
        tabs = {"requisicoes_financeiras": pd.DataFrame([dict(zip(("numero_requisicao", "tipo_requisicao", "status", "tipo_de_pagamento", "valor",
                    "data_de_cadastro", "data_de_lancamento_sap"), x), data_efetiva=dia, registro_sap="1234" if x[0] == "1" else "relançar NOME DE PESSOA") for x in fin]),
                "requisicoes": pd.DataFrame([{"numero_requisicao": n, "pasta": p, "tipo_requisicao": "CADASTRO", "status_2": "EXECUTADA",
                    "data_de_cadastro": dia, "ultima_modificacao": dia, "titulo": "NOME DE PESSOA"} for n, p in (("1", "11"), ("2", "12"), ("3", "11"), ("6", "11"))]),
                "andamentos": pd.DataFrame([{"pasta": "11", "evento": e, "data": dia, "data_da_realizacao": None, "data_de_cadastro": dia, "realizado": "Sim",
                    "atual": "Não", "proximo": "Não", "situacao": None, "resultado": None, "fase": "NOME DE PESSOA"} for e in ["Sentença"] * 5 + ["digitado à mão, NOME DE PESSOA"]])}
        tabs["andamentos"].loc[[1, 2, 3], "data_de_cadastro"] += pd.to_timedelta([1, 2, 3], "D")  # 5 sentenças, a última repete a primeira
        for t, df in tabs.items():
            (pr / "projuris" / t).mkdir(parents=True, exist_ok=True)
            for col in ("data_de_lancamento_sap", "data_da_realizacao"):
                if col in df:
                    df[col] = pd.to_datetime(df[col])
            df.to_parquet(pr / "projuris" / t / "2026-12-15.parquet", index=False)
        bfontes.guardar(pr, "r1", bp.Path(settings.PASTA_DADOS) / "tmp")
        m = bp.Path(settings.PASTA_DADOS) / "motor" / "r1"
        m.mkdir(parents=True, exist_ok=True)
        (m / "dados.json").write_text(json.dumps({"TOT": {"fin": {"data": "2026-12-15", "r": [[1, "Cível", "c", 1, 1, 100.5], [2, "Cível", "u", 0, 1, 10.0]]}}}), encoding="utf-8")

    def test_requisicoes_pagamentos_e_andamentos(self):
        bp.carregar()
        self.assertEqual(self._um("SELECT count(*) FROM pj_andamento"), [(0,)])  # nenhuma rodada guardou ainda: vazias, sem falhar
        self._bases_da_rodada()
        for p in bfontes.ler()["arquivos"].values():
            self.assertNotIn("NOME", " ".join(str(v) for linha in duckdb.sql(f"SELECT * FROM '{p.as_posix()}'").fetchall() for v in linha))
        conf = bp.carregar()["conferencia"]
        self.assertTrue(conf["pagamentos iguais aos do painel"]["ok"])
        pg = {i: (p, g, float(v), bool(s), m) for i, p, g, v, s, m in self._um("SELECT id_requisicao, id_processo, grupo, valor, soma, motivo_fora FROM pj_pagamento")}
        self.assertEqual(pg[1], (1, "condenação", 100.5, True, ""))
        self.assertEqual([str(d) for d, in self._um("SELECT data FROM pj_pagamento WHERE id_requisicao = 2")], ["2026-03-04"])  # a do SAP
        self.assertIn("reprovada", pg[3][4])
        self.assertIn("50 milhões", pg[4][4])
        self.assertNotIn(5, pg)  # aviso do banco não é pagamento
        self.assertEqual(self._um("SELECT count(*), count(id_processo) FROM pj_requisicao"), [(6, 4)])
        self.assertEqual(self._um("SELECT count(*) FROM pj_requisicao WHERE financeira"), [(4,)])
        self.assertEqual(self._um("SELECT id_requisicao, registro_sap FROM pj_pagamento WHERE registro_sap IS NOT NULL"), [(1, "1234")])
        self.assertEqual(self._um("SELECT count(*) FROM pj_andamento WHERE repetido"), [(1,)])
        self.assertEqual(dict(self._um("SELECT nome, quantidade FROM pj_evento")), {"Sentença": 4, "outro evento (raro)": 1})
        self.assertEqual(dict(self._um("SELECT e.nome, count(*) FROM pj_andamento a JOIN pj_evento e ON e.id_evento = a.id_evento GROUP BY e.nome")),
                         {"Sentença": 5, "outro evento (raro)": 1})
        self.assertEqual(self._um("SELECT count(*), sum(valor) FROM pj_dinheiro WHERE origem = 'pagamento' AND soma"), [(2, 110.5)])
        self.assertEqual([(str(m), n, float(v)) for m, n, v in self._um("SELECT mes, quantidade, valor FROM pj_resumo_dinheiro WHERE origem = 'pagamento' AND soma ORDER BY 1")],
                         [("2026-02-01", 1, 100.5), ("2026-03-01", 1, 10.0)])
        self.assertEqual(self._um("SELECT sum(quantidade) FROM pj_resumo_andamento"), [(5,)])
        # rodada que não guardou as bases: valem as da anterior, com aviso; cópia perdida: erro, e não tabelas vazias
        self.assertIn("rodada anterior" if self._um("SELECT rodada FROM dados_rodada") != [("r1",)] else "não some entre",
                      self._um("SELECT observacao FROM pj_carga WHERE base = 'pj_pagamento'")[0][0])
        (bfontes.pasta() / "fontes.json").rename(bfontes.pasta() / "outro.json")
        with self.assertRaisesMessage(bp.ConferenciaFalhou, "sumiu"):
            bp.carregar()
        self.assertEqual(self._um("SELECT count(*) FROM pj_andamento"), [(6,)])

    @skipUnless(connection.vendor == "postgresql", "troca por esquema e carga em lote: só no PostgreSQL")
    def test_troca_no_postgresql(self):
        self._bases_da_rodada()
        bp.carregar()
        bp.carregar()  # por cima da anterior
        self.assertEqual(self._um("SELECT count(*) FROM pg_namespace WHERE nspname = 'pj_novo'"), [(0,)])
        self.assertEqual(self._um("SELECT count(*) FROM pj_dinheiro_por_pasta WHERE origem = 'pagamento'"), [(2,)])
        self.assertEqual(self._um("SELECT DISTINCT schemaname FROM pg_indexes WHERE tablename LIKE 'pj\\_%%'"), [("public",)])
        with mock.patch.object(bp, "conferir", return_value={"x": {"ok": False}}), self.assertRaises(bp.ConferenciaFalhou):
            bp.carregar()
        self.assertEqual(self._um("SELECT count(*) FROM pj_requisicao"), [(6,)])

    @skipUnless(connection.vendor == "postgresql", "carga em lote: só no PostgreSQL")
    def test_textos_dificeis_na_carga_em_lote(self):
        textos = ['com "aspas"', "duas\nlinhas", "\\N", "", None, "vírgula, e ; acento é"]
        c = duckdb.connect()
        c.execute("CREATE TABLE pj_lote (a BIGINT, b VARCHAR)")
        c.executemany("INSERT INTO pj_lote VALUES (?, ?)", list(enumerate(textos)))
        with connection.cursor() as cur:
            cur.execute("CREATE TEMP TABLE pj_lote (a BIGINT, b TEXT)")
            tmp = bp.Path(settings.PASTA_DADOS) / "tmp"
            tmp.mkdir(exist_ok=True)
            bp._copiar_em_lote(cur, c, "pj_lote", ["a", "b"], tmp)
        self.assertEqual([b for _, b in self._um("SELECT a, b FROM pj_lote ORDER BY a")], textos)

    def test_pagamento_diferente_do_painel_nao_troca_nada(self):
        self._bases_da_rodada(extra=[("8", "FINANCEIRO - FLUXO NORMAL", "EXECUTADA", "ACORDO", 1.0, pd.Timestamp("2026-02-03"), None)])
        with self.assertRaisesMessage(bp.ConferenciaFalhou, "pagamentos iguais"):
            bp.carregar()

    def test_comando_respeita_a_rotina(self):
        with mock.patch("motor.management.commands.carregar_base_projuris._agora") as agora:
            agora.return_value = dt.time(5, 0)
            with self.assertRaisesMessage(CommandError, "madrugada"):
                call_command("carregar_base_projuris")
            agora.return_value = dt.time(10, 0)
            with mock.patch.object(atualizacao, "ler_trava", return_value={"usuario": "x"}), self.assertRaisesMessage(CommandError, "andamento"):
                call_command("carregar_base_projuris")
            saida = io.StringIO()
            call_command("carregar_base_projuris", stdout=saida)
        self.assertIn("pronto em", saida.getvalue())

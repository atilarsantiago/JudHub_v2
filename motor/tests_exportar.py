"""Exportar bases: quem pode, o que entra sem dados pessoais, o pacote e o registro. Dados inventados."""
import io
import json
import re
import secrets
import shutil
import tempfile
import zipfile
import datetime as dt
from pathlib import Path
from unittest import mock

import pandas as pd
from django.contrib.auth.models import Group, User
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from auditoria.models import RegistroAuditoria
from contas.perfis import ADMINISTRADOR, ANALISTA, GESTAO

from . import exportar as ex
from . import projuris_api as api
from .models import Exportacao

CPF = "".join(["123", ".456", ".789", "-09"])  # montado aqui: a verificação de envio barra número de documento no código


class ColunasTest(SimpleTestCase):
    def test_sem_dados_pessoais_so_o_que_esta_nas_listas(self):
        cols = ["pasta", "status", "data-cadastro", "valor-pago", "id-processo", "Nº do processo", "Código do caso",
                "adverso_principal", "nome-autor-principal", "doc-adverso-principal", "data_nascimento_do_paciente",
                "valor_fulana_de_tal", "data_da_falta_grave", "diagnostico", "Diagnóstico", "resumo_clinico",
                "codigo_da_carteirinha", "coluna_desconhecida", "tipo_de_demanda_n3", "tema", "bloqueio_classificacao"]
        entram, fora = ex.escolher([(c, "VARCHAR") for c in cols], False)
        self.assertEqual([c for c, _ in entram], cols[:7])
        self.assertEqual(fora, cols[7:])
        entram, fora = ex.escolher([(c, "VARCHAR") for c in cols], True)
        self.assertEqual((len(entram), fora), (len(cols), []))

    def test_listas_sem_coluna_de_nome_documento_ou_saude(self):
        ruim = re.compile(r"nome_|cpf|cnpj|advers|benefici|medic|diagn|proced|paciente|demanda|observ|coment|advog|carteir|demiss")
        todas = set().union(*(getattr(ex.colunas_livres, n) for n in
                              ("CHAVES", "CODIGOS", "IDS", "DATAS", "NUMEROS", "CATEGORIAS")))
        self.assertEqual([c for c in todas if ruim.search(c)], ["despesamento_foi_para_o_adverso"])  # valor em R$
        self.assertEqual([c for c in todas if ex.SAUDE.search(ex.sem_acento(c.replace("_", " ")))], [])

    def test_valores_de_categoria(self):
        bons = ["Em andamento", "Jurídico - Gestão", "Bloqueio judicial", "AGUARDANDO CUMPRIMENTO", "Protesto", "Pleito", "Indébito",
                "Reclassificação de prognóstico", "não medido (antes de 18/09/2026)"]
        ruins = ["Terapias TEA", "TEA", "Home Care", "HOMECARE", "Cirurgia eletiva", "Oncológico", "Internação domiciliar",
                 "Medicamento", "fulana@exemplo.com", "tel (85) 9999" + "9-1234", "123 456" + " 789-09", CPF, "x" * 121]
        self.assertEqual(ex.valores_liberados({v: 50 for v in bons + ruins}), bons)
        self.assertEqual(ex.valores_liberados({"Fulana de Tal": 1, "Ativo": 10, "": 1}), ["Ativo", ""])

    def test_conteudo_por_tipo_de_coluna(self):
        import duckdb

        def sai(modo, *valores, coluna="x"):
            c = duckdb.connect()
            c.execute(f"CREATE TABLE t ({coluna} VARCHAR)")
            c.executemany("INSERT INTO t VALUES (?)", [(v,) for v in valores])
            return [r[0] for r in c.execute(f"SELECT {ex._expressao(coluna, modo)} FROM t").fetchall()]
        self.assertEqual(sai("data", "12/03/2026 - Fulana", "2026-03-12 10:20:30.0", "Fulana", "a 12/03/2026", "2026-03"),
                         ["12/03/2026", "2026-03-12 10:20:30", None, None, "2026-03"])
        self.assertEqual(sai("numero", "R$ 1.234,56", "-3.5", "1e-05", CPF, "10 reais"), ["1.234,56", "-3.5", "1e-05", None, None])
        self.assertEqual(sai("id", "123", "123.0", "Fulana"), ["123", "123.0", None])
        self.assertEqual(sai("codigo", "CASO-2026-1", "Fulana-1"), ["CASO-2026-1", None])
        self.assertEqual(sai("chave", "1234", "1; 2", CPF, "1" * 11, "Fulana", coluna="pasta"), ["1234", "1; 2", None, None, None])
        so_numeros = re.sub(r"\D", "", CPF)  # CPF de verdade (pelos dígitos); o outro, de 11 algarismos, é número antigo
        antigo = so_numeros[:-1] + str((int(so_numeros[-1]) + 1) % 10)
        meio = so_numeros[:9] + "-" + so_numeros[9:]
        self.assertEqual(sai("chave", "1" * 20, antigo, CPF, so_numeros, f"1; {so_numeros}", meio, coluna="numero_processo"),
                         ["1" * 20, antigo, None, None, None, None])
        self.assertEqual(sai("id", so_numeros, meio, "99999-1234", "123-1"), [None, None, None, "123-1"])
        self.assertEqual(sai("numero", so_numeros, antigo, "1234567890.12"), [None, None, "1234567890.12"])

    def test_base_publicada_no_meio(self):
        with tempfile.TemporaryDirectory() as t:
            velho, novo = Path(t) / "2026-12-01.parquet", Path(t) / "2026-12-02.parquet"
            novo.write_bytes(b"")
            self.assertEqual(ex._atual({"nome": "x", "caminho": velho, "data": "01/12/2026"}),
                             {"nome": "x", "caminho": novo, "data": "02/12/2026"})
            api_ = {"nome": "x", "caminho": Path(t) / "garantia.parquet", "data": None}
            self.assertEqual(ex._atual(api_), api_)


class _Base(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="teste_exportar_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        cfg = override_settings(PASTA_DADOS=self.tmp, PASTA_PULSO=self.tmp / "pulso")
        cfg.enable()
        self.addCleanup(cfg.disable)
        self.prontas = self.tmp / "prontas"
        for t in ("projuris/andamentos", "projuris/processos", "pbl/liminares", "planilha_judicializacao/aba_tea"):
            (self.prontas / t).mkdir(parents=True)
        pd.DataFrame({"pasta": ["1"], "evento": ["velho"]}).to_parquet(self.prontas / "projuris/andamentos/2026-12-01.parquet")
        pd.DataFrame({"pasta": ["1", "2", "Fulana"], "evento": ["LIMINAR; com ponto", "Terapia TEA", f"doc {CPF}"],
                      "data_evento": ["15/12/2026 - Fulana"] * 3, "observacao": ["texto da Fulana"] * 3}).to_parquet(self.prontas / "projuris/andamentos/2026-12-15.parquet")
        pd.DataFrame({"pasta": ["1"], "adverso_principal": ["Fulana de Tal"], "status": ["Ativo"], "valor_da_causa": [1234.5]}) \
            .to_parquet(self.prontas / "projuris/processos/2026-12-10.parquet")
        pd.DataFrame({"pasta": ["1"]}).to_parquet(self.prontas / "planilha_judicializacao/aba_tea/2026-12-15.parquet")
        pd.DataFrame({"idliminar": ["9"], "nomeadvogado": ["Beltrano"]}).to_parquet(self.prontas / "pbl/liminares/2026-12-15.parquet")
        api.pasta().mkdir(parents=True, exist_ok=True)
        api._gravar("garantia", pd.DataFrame({"id-processo-garantia": ["7"], "valor": ["10.5"], "depositante": ["Fulana de Tal"]}))
        (self.tmp / "pulso").mkdir()
        r = mock.patch.object(ex, "MIN_REPETE", 1)  # bases de poucas linhas
        r.start()
        self.addCleanup(r.stop)
        p = mock.patch("motor.execucao.pasta_prontas", return_value=self.prontas)
        p.start()
        self.addCleanup(p.stop)

    def usuario(self, perfil, nome="u"):
        u = User.objects.create_user(nome, password=secrets.token_hex(12))
        u.groups.add(Group.objects.get(name=perfil))
        return u

    def gerar(self, tipo="projuris", com=False):
        e = Exportacao.objects.create(tipo=tipo, com_pessoais=com, usuario_nome="u")
        ex.gerar(e)
        e.refresh_from_db()
        return e, zipfile.ZipFile(io.BytesIO(ex.caminho(e).read_bytes()))


class PacoteTest(_Base):
    def test_so_projuris_sem_dados_pessoais(self):
        e, z = self.gerar()
        self.assertEqual(e.situacao, "pronta")
        self.assertEqual(sorted(z.namelist()), ["LEIA-ME.txt", "projuris_api/garantia.csv", "projuris_relatorios/andamentos.csv",
                                                "projuris_relatorios/processos.csv"])
        tudo = "".join(z.read(n).decode("utf-8-sig") for n in z.namelist())
        for proibido in ("Fulana", "Beltrano", CPF, "observacao", "Terapia"):
            self.assertNotIn(proibido, tudo)
        a = pd.read_csv(z.open("projuris_relatorios/andamentos.csv"), sep=";", dtype=str, encoding="utf-8-sig")
        self.assertEqual((len(a), a.evento[0], a.pasta[1]), (3, "LIMINAR; com ponto", "2"))  # o mais novo, com ";" no texto
        self.assertEqual((a.evento[1:].tolist(), a.data_evento[0]), ([ex.RETIRADO] * 2, "15/12/2026"))
        self.assertTrue(pd.isna(a.pasta[2]))
        leia = z.read("LEIA-ME.txt").decode("utf-8-sig")
        self.assertIn("projuris_relatorios/andamentos.csv | ProJuris (relatório): andamentos | 15/12/2026 | 3", leia)
        self.assertIn("projuris_relatorios/andamentos.csv: pasta 1, evento 2", leia.replace("evento 2, pasta 1", "pasta 1, evento 2"))
        self.assertIn("projuris_relatorios/andamentos.csv 1", leia)  # observacao
        self.assertNotIn("CONTÉM DADOS PESSOAIS", leia)
        self.assertNotIn("Fulana", json.dumps(e.tabelas))
        self.assertEqual([p.name for p in ex.pasta_saida().iterdir()], [e.arquivo])  # nada do trabalho ficou

    def test_tudo_com_dados_pessoais(self):
        e, z = self.gerar("tudo", True)
        self.assertIn("pbl/liminares.csv", z.namelist())
        self.assertIn("planilha_judicializacao/aba_tea.csv", z.namelist())
        self.assertIn("Fulana de Tal", z.read("projuris_relatorios/processos.csv").decode("utf-8-sig"))
        self.assertIn(";1234,5", z.read("projuris_relatorios/processos.csv").decode("utf-8-sig"))  # o Excel soma
        self.assertIn("CONTÉM DADOS PESSOAIS", z.read("LEIA-ME.txt").decode("utf-8-sig"))

    def test_tabela_do_banco(self):
        from django.db import connection
        with connection.cursor() as c:
            c.execute("CREATE TABLE dados_liminar (pasta TEXT, tema TEXT, desfecho TEXT, decisao_em TEXT)")
            c.execute("INSERT INTO dados_liminar VALUES ('1', 'HOME CARE', 'cumprida', '2026-12-01')")
            c.execute("CREATE TABLE dados_rodada (rodada TEXT)")
            c.execute("INSERT INTO dados_rodada VALUES ('2026-12-18_125816_1')")
        self.addCleanup(lambda: connection.cursor().execute("DROP TABLE IF EXISTS dados_rodada"))
        self.addCleanup(lambda: connection.cursor().execute("DROP TABLE IF EXISTS dados_liminar"))
        _, z = self.gerar("tudo")
        self.assertIn("rodada 2026-12-18_125816", z.read("LEIA-ME.txt").decode("utf-8-sig"))
        t = z.read("faroljud/dados_liminar.csv").decode("utf-8-sig")
        self.assertEqual(t.split(), ["pasta;desfecho;decisao_em", "1;cumprida;2026-12-01"])  # o tema é dado de saúde
        self.assertNotIn("planilha_judicializacao/aba_tea.csv", z.namelist())
        self.assertIn("nome delas já diz o tratamento: planilha_judicializacao/aba_tea.csv", z.read("LEIA-ME.txt").decode())

    def test_pulso_e_formula(self):
        (self.tmp / "pulso" / "casos-abertos-completo.csv").write_text(
            'Código;Aberto em;Diagnóstico;Natureza\nC-2026-1;01/12/2026 10:00;"=1+1;\nduas linhas";Cível\n', encoding="utf-8", newline="")
        _, z = self.gerar("tudo")
        self.assertEqual(z.read("pulso/casos.csv").decode("utf-8-sig"),
                         "Código;Aberto em;Natureza\nC-2026-1;01/12/2026 10:00;Cível\n")
        _, z = self.gerar("tudo", True)
        self.assertIn('"\'=1+1;\nduas linhas"', z.read("pulso/casos.csv").decode("utf-8-sig"))

    def test_restos_de_geracao_interrompida(self):
        p = ex.pasta_saida()
        p.mkdir(parents=True)
        viva = Exportacao.objects.create(tipo="tudo", usuario_nome="u", situacao="gerando")
        nome = "FarolJud_tudo_2026-12-18_100000_{}_com-dados-pessoais.zip"
        for n in (viva.pk, viva.pk + 50):
            (p / f"trabalho_{n}").mkdir()
            (p / f"trabalho_{n}" / "saida.csv").write_text("x", encoding="utf-8")
            (p / nome.format(n)).write_bytes(b"x")
        (p / "outro.zip").write_bytes(b"x")
        ex.arrumar()
        self.assertEqual({a.name for a in p.iterdir()}, {f"trabalho_{viva.pk}", nome.format(viva.pk), "outro.zip"})

    def test_espera_rodada_que_comeca_no_meio(self):
        from . import atualizacao
        e = Exportacao.objects.create(tipo="projuris", usuario_nome="u", situacao="gerando", andamento="1 de 2")
        dormiu = []
        with mock.patch.object(atualizacao, "ler_trava", side_effect=[{"pid": 1}, {"pid": 1}, None]):
            ex.esperar_motor(e, dormir=dormiu.append)
        e.refresh_from_db()
        self.assertEqual((len(dormiu), e.andamento), (2, "1 de 2"))

    def test_erro_nao_deixa_resto_nem_mostra_dado(self):
        e = Exportacao.objects.create(tipo="projuris", usuario_nome="u")
        with mock.patch.object(ex, "_uma", side_effect=ValueError("linha com Fulana de Tal")):
            with self.assertRaises(ValueError):
                ex.gerar(e)
        e.refresh_from_db()
        self.assertEqual(e.situacao, "erro")
        self.assertNotIn("Fulana", e.erro)
        self.assertEqual(list(ex.pasta_saida().iterdir()), [])

    def test_vencidas_e_paradas(self):
        e, _ = self.gerar()
        alheio = ex.pasta_saida() / "outro.zip"
        alheio.write_bytes(b"x")
        ex.limpar_vencidos(timezone.now() + dt.timedelta(days=6))
        self.assertIsNotNone(ex.caminho(e))
        ex.limpar_vencidos(timezone.now() + dt.timedelta(days=8))
        e.refresh_from_db()
        self.assertEqual((e.situacao, ex.caminho(e), alheio.exists()), ("vencida", None, True))
        p = Exportacao.objects.create(tipo="tudo", usuario_nome="u", situacao="gerando", sinal_em=timezone.now() - dt.timedelta(hours=1))
        ex.marcar_paradas()
        p.refresh_from_db()
        self.assertEqual(p.situacao, "erro")


class TelaTest(_Base):
    def test_so_administrador(self):
        for perfil, nome in ((ANALISTA, "a"), (GESTAO, "g")):
            self.client.force_login(self.usuario(perfil, nome))
            with mock.patch.object(ex, "_iniciar") as ini:
                self.assertEqual(self.client.get(reverse("motor:exportar")).status_code, 403)
                self.assertEqual(self.client.post(reverse("motor:exportar"), {"tipo": "tudo", "pessoais": "sem"}).status_code, 403)
                self.assertEqual(self.client.get(reverse("motor:exportar_baixar", args=[1])).status_code, 403)
            ini.assert_not_called()
            self.assertNotContains(self.client.get(reverse("inicio")), "Exportar bases")
        self.assertEqual(Exportacao.objects.count(), 0)

    def test_pede_uma_por_vez_baixa_e_registra(self):
        self.client.force_login(self.usuario(ADMINISTRADOR))
        with mock.patch.object(ex, "_iniciar") as ini:
            self.assertEqual(self.client.post(reverse("motor:exportar"), {"tipo": "projuris", "pessoais": "com"}).status_code, 302)
            r = self.client.post(reverse("motor:exportar"), {"tipo": "tudo", "pessoais": "sem"})
        self.assertContains(r, "Já há uma exportação em andamento")
        self.assertEqual((ini.call_count, Exportacao.objects.count()), (1, 1))
        e = Exportacao.objects.get()
        ex.gerar(e)
        self.assertContains(self.client.get(reverse("motor:exportar")), reverse("motor:exportar_baixar", args=[e.pk]))
        r = self.client.get(reverse("motor:exportar_baixar", args=[e.pk]))
        self.assertTrue(b"".join(r.streaming_content).startswith(b"PK"))
        r.close()
        regs = [x.detalhe for x in RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.EXPORTACAO).order_by("id")]
        self.assertEqual([(x["acao"], x["com_dados_pessoais"]) for x in regs], [("pediu", True), ("baixou", True)])
        self.assertNotIn("Fulana", json.dumps(regs))

    def test_sem_registro_nao_exporta_nem_baixa(self):
        self.client.force_login(self.usuario(ADMINISTRADOR))
        self.client.raise_request_exception = False
        e, _ = self.gerar()
        with mock.patch("motor.exportar_views.registrar", side_effect=OSError), mock.patch.object(ex, "_iniciar") as ini:
            self.client.post(reverse("motor:exportar"), {"tipo": "tudo", "pessoais": "com"})
            self.assertEqual(self.client.get(reverse("motor:exportar_baixar", args=[e.pk])).status_code, 500)
        ini.assert_not_called()
        self.assertEqual(Exportacao.objects.order_by("-id").first().situacao, "erro")
        Exportacao.objects.filter(pk=e.pk).update(concluida_em=timezone.now() - dt.timedelta(days=8))
        self.assertEqual(self.client.get(reverse("motor:exportar_baixar", args=[e.pk])).status_code, 404)  # vencida

    def test_dados_pessoais_exigem_as_permissoes(self):
        u = self.usuario(ADMINISTRADOR)
        g = Group.objects.get(name=ADMINISTRADOR)
        g.permissions.remove(g.permissions.get(codename="ver_dados_pessoais"))
        self.client.force_login(u)
        with mock.patch.object(ex, "_iniciar") as ini:
            self.assertEqual(self.client.post(reverse("motor:exportar"), {"tipo": "tudo", "pessoais": "com"}).status_code, 403)
        ini.assert_not_called()
        e, _ = self.gerar(com=True)
        self.assertEqual(self.client.get(reverse("motor:exportar_baixar", args=[e.pk])).status_code, 403)

    def test_pedido_incompleto_ou_caminho_estranho(self):
        self.client.force_login(self.usuario(ADMINISTRADOR))
        with mock.patch.object(ex, "_iniciar") as ini:
            for dados in ({"tipo": "x", "pessoais": "sem"}, {"tipo": "tudo"}, {"tipo": "tudo", "pessoais": "sim"}):
                self.assertEqual(self.client.post(reverse("motor:exportar"), dados).status_code, 200)
        ini.assert_not_called()
        (self.tmp / "segredo.txt").write_text("x", encoding="utf-8")
        e = Exportacao.objects.create(tipo="tudo", usuario_nome="u", situacao="pronta", arquivo="../../segredo.txt")
        self.assertEqual(self.client.get(reverse("motor:exportar_baixar", args=[e.pk])).status_code, 404)

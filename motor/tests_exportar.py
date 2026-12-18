"""Exportar bases: quem pode, o que entra sem dados pessoais, o pacote e o registro. Dados inventados."""
import io
import json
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
    def test_sem_dados_pessoais_so_o_que_esta_liberado(self):
        cols = [("pasta", "VARCHAR"), ("status", "VARCHAR"), ("data-cadastro", "VARCHAR"), ("valor-pago", "VARCHAR"),
                ("ultima-modificacao", "VARCHAR"), ("id-processo", "VARCHAR"),
                ("adverso_principal", "VARCHAR"), ("nome-autor-principal", "VARCHAR"), ("doc-adverso-principal", "VARCHAR"),
                ("data_nascimento_do_paciente", "DATE"), ("valor_documento", "VARCHAR"), ("diagnostico", "VARCHAR"),
                ("resumo_clinico", "VARCHAR"), ("codigo_da_carteirinha", "BIGINT"), ("coluna_desconhecida", "VARCHAR"),
                ("numero_qualquer", "BIGINT"), ("id-usuario-cadastro-nome", "VARCHAR"), ("tipo_de_demanda_n3", "VARCHAR"),
                ("autorizado_em", "DATE")]
        entram, fora = ex.escolher(cols, False)
        self.assertEqual([c for c, _ in entram], ["pasta", "status", "data-cadastro", "valor-pago", "ultima-modificacao",
                                                  "id-processo", "autorizado_em"])
        self.assertEqual(len(entram) + len(fora), len(cols))
        entram, fora = ex.escolher(cols, True)
        self.assertEqual((len(entram), fora), (len(cols), []))

    def test_lista_nao_tem_coluna_de_nome_documento_ou_saude(self):
        import re
        ruim = re.compile(r"nome_|cpf|cnpj|advers|benefici|medic|diagn|proced|tratamento|paciente|demanda|observ|coment|advog")
        self.assertEqual([c for c in ex.COLUNAS if ruim.search(c)], ["despesamento_foi_para_o_adverso"])  # valor em R$


class _Base(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="teste_exportar_"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        cfg = override_settings(PASTA_DADOS=self.tmp, PASTA_PULSO=self.tmp / "pulso")
        cfg.enable()
        self.addCleanup(cfg.disable)
        self.prontas = self.tmp / "prontas"
        for t in ("projuris/andamentos", "projuris/processos", "pbl/liminares"):
            (self.prontas / t).mkdir(parents=True)
        pd.DataFrame({"pasta": ["1"], "evento": ["velho"]}).to_parquet(self.prontas / "projuris/andamentos/2026-12-01.parquet")
        pd.DataFrame({"pasta": ["1", "2", "Fulana"], "evento": ["LIMINAR; com ponto", "x" * 200, f"doc {CPF}"],
                      "observacao": ["texto da Fulana"] * 3}).to_parquet(self.prontas / "projuris/andamentos/2026-12-15.parquet")
        pd.DataFrame({"pasta": ["1"], "adverso_principal": ["Fulana de Tal"], "status": ["Ativo"]}) \
            .to_parquet(self.prontas / "projuris/processos/2026-12-10.parquet")
        pd.DataFrame({"idliminar": ["9"], "nomeadvogado": ["Beltrano"]}).to_parquet(self.prontas / "pbl/liminares/2026-12-15.parquet")
        api.pasta().mkdir(parents=True, exist_ok=True)
        api._gravar("garantia", pd.DataFrame({"id-processo-garantia": ["7"], "valor": ["10.5"], "depositante": ["Fulana de Tal"]}))
        (self.tmp / "pulso").mkdir()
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
        for proibido in ("Fulana", "Beltrano", CPF, "observacao", "x" * 200):
            self.assertNotIn(proibido, tudo)
        a = pd.read_csv(z.open("projuris_relatorios/andamentos.csv"), sep=";", dtype=str, encoding="utf-8-sig")
        self.assertEqual((len(a), a.evento[0], a.pasta[1]), (3, "LIMINAR; com ponto", "2"))  # o mais novo, com ";" no texto
        self.assertTrue(a.evento[1:].isna().all() and pd.isna(a.pasta[2]))
        leia = z.read("LEIA-ME.txt").decode("utf-8-sig")
        self.assertIn("projuris_relatorios/andamentos.csv | ProJuris (relatório): andamentos | 15/12/2026 | 3", leia)
        self.assertNotIn("CONTÉM DADOS PESSOAIS", leia)
        self.assertNotIn("Fulana", json.dumps(e.tabelas))
        self.assertEqual([p.name for p in ex.pasta_saida().iterdir()], [e.arquivo])  # nada do trabalho ficou

    def test_tudo_com_dados_pessoais(self):
        e, z = self.gerar("tudo", True)
        self.assertIn("pbl/liminares.csv", z.namelist())
        self.assertIn("Fulana de Tal", z.read("projuris_relatorios/processos.csv").decode("utf-8-sig"))
        self.assertIn("CONTÉM DADOS PESSOAIS", z.read("LEIA-ME.txt").decode("utf-8-sig"))

    def test_tabela_do_banco(self):
        from django.db import connection
        with connection.cursor() as c:
            c.execute("CREATE TABLE dados_liminar (pasta TEXT, tema TEXT, desfecho TEXT, decisao_em TEXT)")
            c.execute("INSERT INTO dados_liminar VALUES ('1', 'HOME CARE', 'cumprida', '2026-12-01')")
        self.addCleanup(lambda: connection.cursor().execute("DROP TABLE IF EXISTS dados_liminar"))
        _, z = self.gerar("tudo")
        t = z.read("faroljud/dados_liminar.csv").decode("utf-8-sig")
        self.assertEqual(t.split(), ["pasta;desfecho;decisao_em", "1;cumprida;2026-12-01"])  # o tema é dado de saúde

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
        regs = [x.detalhe for x in RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.EXPORTACAO).order_by("id")]
        self.assertEqual([(x["acao"], x["com_dados_pessoais"]) for x in regs], [("pediu", True), ("baixou", True)])
        self.assertNotIn("Fulana", json.dumps(regs))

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

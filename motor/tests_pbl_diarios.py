"""PBL - relatórios diários: leitura, filtro pela extração completa e duplicidades (dados inventados)."""
import datetime as dt
import io
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

import pandas as pd
from django.conf import settings
from django.test import SimpleTestCase, override_settings

from motor import pbl_diarios as pd_

CAB_LIM = ["Data de Recebimento da Liminar", "Data da Liminar (Data de Criação)", "Aging", "Número do Processo Principal",
           "Nome do Beneficiário (Parte Adversa)", "CPF", "Tipo de Solicitação", "Classificação", "Atualmente com", "ID"]
CAB_BLQ = ["Data do Bloqueio", "Data do Bloqueio (Data de Criação)", "Número do Processo Principal", "Valor Bloqueio",
           "Nome do Beneficiário (Parte Adversa)", "CPF", "Classificação", "Atualmente com", "ID"]


def _xlsm(cab, linhas, aba=pd_.ABA):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = aba
    ws.append(cab)
    for r in linhas:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _proc(seq, dv="00"):
    """Número de processo inventado no formato do CNJ (montado aqui: nenhum número fica escrito no código)."""
    return f"{seq:07d}-{dv}.{2026}.8.00.{1:04d}"


def _digitos(t):
    return "".join(c for c in t if c.isdigit())


CPF_FALSO = ".".join(["000"] * 3) + "-" + "00"


def _lim(i, proc=None, com="Jurídico"):
    proc = proc or _proc(1)
    return [dt.datetime(2026, 12, 15), dt.datetime(2026, 12, 15), 1, proc, "Fulano Inventado", CPF_FALSO,
            "Medicamento", "Ongoing", com, i]


def _blq(i, valor=100.5):
    return [dt.datetime(2026, 12, 15), dt.datetime(2026, 12, 15), _proc(2), valor, "Fulano Inventado",
            CPF_FALSO, "Ongoing", "Financeiro", i]


class PblDiariosTest(SimpleTestCase):
    def setUp(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_pbl_diarios_", dir=base))
        self.pasta = self.raiz / "relatorios"
        self.pasta.mkdir()
        self.prontas = self.raiz / "prontas"
        for tabela, ids in (("liminares", ["100", "105", "x"]), ("bloqueios", ["50"])):
            (self.prontas / "pbl" / tabela).mkdir(parents=True)
            pd.DataFrame({"id": ids}).to_parquet(self.prontas / "pbl" / tabela / "2026-12-15.parquet")
        self.ov = override_settings(PASTA_DADOS=self.raiz / "dados")
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)

    def _zip(self, nome, itens, quando):
        a = self.pasta / nome
        with zipfile.ZipFile(a, "w") as z:
            for n, conteudo in itens.items():
                z.writestr(n, conteudo)
        os.utime(a, (quando, quando))
        return a

    def test_so_ids_acima_da_extracao_sem_duplicidade_e_sem_dados_pessoais(self):
        t0 = 1_800_000_000
        self._zip("Relatorios_de_novas_liminares_e_bloqueios (1).zip", {
            "relatorio de novas liminares.xlsm": _xlsm(CAB_LIM, [_lim(104), _lim(106), _lim(107, com="Jurídico")]),
            "relatorio de novos bloqueios.xlsm": _xlsm(CAB_BLQ, [_blq(49), _blq(51, "R$ 1.234,56")])}, t0)
        # relatório mais novo repete o 107 com outra situação e traz o 108; um vazio e um subconjunto
        self._zip("Relatorios_de_novas_liminares_e_bloqueios (2).zip", {
            "relatorio de novas liminares.xlsm": _xlsm(CAB_LIM, [_lim(107, com="Área técnica"), _lim(108)]),
            "relatorio de novos bloqueios.xlsm": _xlsm(CAB_BLQ, [])}, t0 + 86400)
        (self.pasta / "outro.txt").write_text("ignorado", encoding="utf-8")
        r = pd_.consolidar(self.pasta, self.prontas)
        self.assertEqual((r["liminares"], r["bloqueios"]), (3, 1))  # 106, 107, 108 (acima de 105) e 51 (acima de 50)
        self.assertEqual(r["extracao"]["liminar"], {"maior_id": 105, "data": "2026-12-15"})
        self.assertEqual(r["avisos"], [])
        df = pd_.carregar()
        self.assertFalse(df.duplicated(["tipo", "id"]).any())
        self.assertEqual(df.set_index("id").loc[107, "atualmente_com"], "Área técnica")  # vale o relatório mais novo
        self.assertEqual(df.set_index("id").loc[51, "valor_bloqueio"], 1234.56)
        self.assertEqual(list(df.columns), pd_.COLUNAS)
        self.assertFalse({"CPF", "cpf", "nome", "beneficiario"} & set(df.columns))
        texto = pd_.arq_base().read_bytes()
        self.assertNotIn(CPF_FALSO.encode(), texto)
        self.assertNotIn(b"Fulano", texto)
        # a extração completa nova cobre o 106 e o 107: saem sozinhos
        pd.DataFrame({"id": ["107"]}).to_parquet(self.prontas / "pbl" / "liminares" / "2026-12-17.parquet")
        r = pd_.consolidar(self.pasta, self.prontas)
        self.assertEqual(sorted(pd_.carregar().query("tipo == 'liminar'").id), [108])

    def test_xlsm_solto_e_arquivo_ruim_vira_aviso_sem_parar_os_outros(self):
        (self.pasta / "relatorio de novas liminares.xlsm").write_bytes(_xlsm(CAB_LIM, [_lim(200)]))
        (self.pasta / "relatorio de novos bloqueios.xlsm").write_bytes(_xlsm(CAB_BLQ, [_blq(60)], aba="Outra"))
        (self.pasta / "quebrado.zip").write_bytes(b"isto nao e zip")
        r = pd_.consolidar(self.pasta, self.prontas)
        self.assertEqual((r["liminares"], r["bloqueios"]), (1, 0))
        self.assertEqual(len(r["avisos"]), 2)

    def test_formatos_de_id_e_linha_sem_id_vira_aviso(self):
        (self.pasta / "relatorio de novas liminares.xlsm").write_bytes(_xlsm(CAB_LIM, [
            _lim(106.0), _lim("107"), _lim("1.108"), _lim("109.0"), _lim(None)[:-1] + ["Total"], [None] * 10,
            _lim(_digitos(_proc(1234567, "89"))), _lim(int(_digitos(_proc(1234567, "89"))))]))
        r = pd_.consolidar(self.pasta, self.prontas)
        self.assertEqual(sorted(pd_.carregar().id), [106, 107, 109, 1108])
        self.assertEqual(len(r["avisos"]), 1)
        self.assertIn("3 linha(s)", r["avisos"][0])

    def test_vale_a_data_do_relatorio_no_zip_nao_a_hora_em_que_foi_salvo(self):
        import time as _t
        novo = self.pasta / "novo.zip"
        with zipfile.ZipFile(novo, "w") as z:
            z.writestr(zipfile.ZipInfo("relatorio de novas liminares.xlsm", (2026, 12, 16, 8, 0, 0)),
                       _xlsm(CAB_LIM, [_lim(107, com="Novo")]))
        velho = self.pasta / "velho.zip"
        with zipfile.ZipFile(velho, "w") as z:
            z.writestr(zipfile.ZipInfo("relatorio de novas liminares.xlsm", (2026, 12, 14, 8, 0, 0)),
                       _xlsm(CAB_LIM, [_lim(107, com="Velho")]))
        agora = _t.time()
        os.utime(novo, (agora - 3600, agora - 3600))
        os.utime(velho, (agora, agora))  # o e-mail velho foi salvo por último
        pd_.consolidar(self.pasta, self.prontas)
        self.assertEqual(pd_.carregar().set_index("id").loc[107, "atualmente_com"], "Novo")

    def test_entrada_ilegivel_no_zip_vira_aviso_e_o_resto_entra(self):
        self._zip("z.zip", {"relatorio de novas liminares.xlsm": _xlsm(CAB_LIM, [_lim(106)]),
                            "relatorio de novos bloqueios.xlsm": b"lixo"}, 1_800_000_000)
        real = pd_.ler_planilha

        def falha(conteudo, nome, *a, **k):
            if "bloqueios" in nome:
                raise RuntimeError("criptografado")
            return real(conteudo, nome, *a, **k)
        with mock.patch.object(pd_, "ler_planilha", falha):
            r = pd_.consolidar(self.pasta, self.prontas)
        self.assertEqual(r["liminares"], 1)
        self.assertEqual(len(r["avisos"]), 1)
        with mock.patch.object(pd_, "MAX_BYTES", 10):
            r = pd_.consolidar(self.pasta, self.prontas)
        self.assertEqual(r["novos"], 0)
        self.assertIn("grande demais", r["avisos"][0])

    def test_lista_sem_nan(self):
        (self.pasta / "relatorio de novas liminares.xlsm").write_bytes(_xlsm(CAB_LIM, [_lim(106)]))
        (self.pasta / "relatorio de novos bloqueios.xlsm").write_bytes(_xlsm(CAB_BLQ, [_blq(51)]))
        pd_.consolidar(self.pasta, self.prontas)
        lim = [x for x in pd_.resumo(com_lista=True)["linhas"] if x["tipo"] == "liminar"][0]
        self.assertIsNone(lim["valor_bloqueio"])

    def test_pasta_vazia_grava_base_vazia(self):
        r = pd_.consolidar(self.pasta, self.prontas)
        self.assertEqual(r["novos"], 0)
        self.assertTrue(pd_.arq_base().is_file())
        self.assertEqual(len(pd_.carregar()), 0)


from django.contrib.auth.models import Group, User  # noqa: E402
from django.test import TestCase  # noqa: E402
from django.urls import reverse  # noqa: E402

from contas.perfis import ANALISTA, GESTAO  # noqa: E402
from motor import fontes  # noqa: E402
from motor.models import Fonte  # noqa: E402


class FonteETelaPblDiariosTest(TestCase):
    def setUp(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_pbl_fonte_", dir=base))
        self.dados = self.raiz / "dados"
        self.pasta = self.dados / "pbl_diarios"
        self.pasta.mkdir(parents=True)
        consol = self.raiz / "consol"
        (consol / "prontas" / "pbl" / "liminares").mkdir(parents=True)
        (consol / "prontas" / "pbl" / "bloqueios").mkdir(parents=True)
        pd.DataFrame({"id": ["100"]}).to_parquet(consol / "prontas" / "pbl" / "liminares" / "2026-12-15.parquet")
        pd.DataFrame({"id": ["50"]}).to_parquet(consol / "prontas" / "pbl" / "bloqueios" / "2026-12-15.parquet")
        self.ov = override_settings(PASTA_DADOS=self.dados, AREA_FONTES=self.dados / "consolidacao",
                                    PASTA_BASES_CONSOLIDADAS=consol)
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)

    def _u(self, login, perfil):
        u = User.objects.create_user(login)
        u.groups.add(Group.objects.get(name=perfil))
        return u

    def test_conferencia_refaz_base_so_quando_muda_e_pede_rodada(self):
        f = Fonte.objects.create(nome="PBL – relatórios diários", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.DIARIOS,
                                 caminho=str(self.pasta), padrao="", intervalo_min=30)
        (self.pasta / "relatorio de novas liminares.xlsm").write_bytes(_xlsm(CAB_LIM, [_lim(101), _lim(99)]))
        # acabou de chegar (pode estar sendo gravado): a fonte espera e não pede rodada
        self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "aguardando")
        f.refresh_from_db()
        self.assertFalse(f.aguardando_rodada)
        velho = lambda a: os.utime(a, (a.stat().st_mtime - 600,) * 2)
        velho(self.pasta / "relatorio de novas liminares.xlsm")
        c = fontes.conferir(f, esperar_s=0)
        self.assertEqual(c.resultado, "atualizada")
        self.assertEqual(c.detalhe["liminares"], 1)
        f.refresh_from_db()
        self.assertTrue(f.aguardando_rodada)  # relatório novo: a rodada soma os registros novos ao painel
        self.assertFalse((self.dados / "consolidacao" / "prontas" / "publicando.json").exists())
        self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "sem_mudanca")
        (self.pasta / "relatorio de novos bloqueios.xlsm").write_bytes(_xlsm(CAB_BLQ, [_blq(51)]))
        velho(self.pasta / "relatorio de novos bloqueios.xlsm")
        self.assertEqual(fontes.conferir(f, esperar_s=0).detalhe["bloqueios"], 1)
        f.caminho = str(self.raiz / "nao_existe")
        self.assertEqual(fontes.conferir(f, esperar_s=0).resultado, "erro")

    def test_caixa_de_entrada_permitida_so_para_relatorios_diarios(self):
        self.assertTrue(fontes.caminho_permitido(self.pasta, Fonte.Formato.DIARIOS))
        self.assertFalse(fontes.caminho_permitido(self.pasta, Fonte.Formato.PRONTAS))
        self.assertFalse(fontes.caminho_permitido(self.dados / "fontes", Fonte.Formato.DIARIOS))

    def test_tela_numeros_para_todos_processos_so_com_dados_pessoais(self):
        (self.pasta / "relatorio de novas liminares.xlsm").write_bytes(
            _xlsm(CAB_LIM, [_lim(101, proc=_proc(1234567, "89"))]))
        pd_.consolidar(self.pasta, self.raiz / "consol" / "prontas")
        self.client.force_login(self._u("g", GESTAO))
        r = self.client.get(reverse("motor:pbl_diarios"))
        self.assertContains(r, "Liminares: 1 nova")
        self.assertContains(r, "Bloqueios: 0 novos")
        self.assertNotContains(r, "1234567-89")
        self.client.force_login(self._u("a", ANALISTA))
        self.assertContains(self.client.get(reverse("motor:pbl_diarios")), _proc(1234567, "89"))
        self.assertEqual(pd_.chaves(), {_digitos(_proc(1234567, "89"))})

    def test_tela_sem_base(self):
        self.client.force_login(self._u("g", GESTAO))
        self.assertContains(self.client.get(reverse("motor:pbl_diarios")), "Ainda não há relatórios diários lidos")

    def test_tela_fontes_aceita_caixa_de_entrada_e_recusa_outro_tipo(self):
        from contas.perfis import ADMINISTRADOR
        self.client.force_login(self._u("adm", ADMINISTRADOR))
        dados = {"nome": "Diários", "tipo": "pbl", "formato": "diarios", "caminho": str(self.pasta), "padrao": "",
                 "intervalo_min": 30, "ativa": "on"}
        self.assertEqual(self.client.post(reverse("motor:fonte_nova"), dados).status_code, 302)
        r = self.client.post(reverse("motor:fonte_nova"), {**dados, "nome": "Outro", "tipo": "projuris", "ativa": ""})
        self.assertContains(r, "só para a PBL")

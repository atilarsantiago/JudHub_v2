"""Rodada das 05:00 (pedido diário igual ao botão Atualizar) e releitura de madrugada terminando antes dela."""
import datetime as dt
import io
import shutil
import tempfile
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from auditoria.models import RegistroAuditoria, registrar
from motor import atualizacao
from motor import projuris_api as api
from motor.management.commands import agendador as cmd
from motor.models import Conferencia


def _hora(h, m=0, dia=18):
    return timezone.make_aware(dt.datetime(2026, 12, dia, h, m))


class RotinaTest(TestCase):
    def setUp(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_rotina_", dir=base))
        self.ov = override_settings(PASTA_DADOS=self.raiz)
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)

    def test_janela_e_uma_vez_por_dia(self):
        self.assertFalse(cmd.rotina_devida(_hora(4, 59)))
        self.assertTrue(cmd.rotina_devida(_hora(5, 0)))
        self.assertTrue(cmd.rotina_devida(_hora(11, 30)))  # notebook desligado às 05:00: roda quando voltar
        self.assertFalse(cmd.rotina_devida(_hora(12, 0)))
        Conferencia.objects.create(fonte_nome=cmd.NOME_ROTINA, resultado="pedida", detalhe={"dia": "2026-12-18"})
        self.assertFalse(cmd.rotina_devida(_hora(6, 0)))
        self.assertTrue(cmd.rotina_devida(_hora(5, 1, dia=19)))

    def _passada(self, c, agora):
        with mock.patch.object(cmd.timezone, "now", return_value=agora), \
                mock.patch.object(c, "_conferir", return_value=True), \
                mock.patch.object(c, "_projuris_api"), \
                mock.patch.object(c, "_rodar_pedido", side_effect=lambda p: atualizacao.apagar_pedido()), \
                mock.patch.object(cmd.projuris_api, "releitura_pendente", return_value=None), \
                mock.patch.object(cmd.fontes, "publicacao_pendente", return_value=None), \
                mock.patch.object(cmd.atualizacao, "ler_trava", return_value=None):
            c.stdout = io.StringIO()
            c._trava_presa = None
            c.passada(0)

    def test_passada_pede_a_rodada_das_5_uma_vez_e_so_no_laco(self):
        c = cmd.Command()
        self._passada(c, _hora(5, 2))  # passada solta (testes): nunca pede
        self.assertFalse(Conferencia.objects.filter(fonte_nome=cmd.NOME_ROTINA).exists())
        c.rotina = True
        pedidos = []
        real = atualizacao.pedir
        with mock.patch.object(cmd.atualizacao, "pedir", side_effect=lambda u: (pedidos.append(u), real(u))[1]):
            self._passada(c, _hora(5, 2))
            self._passada(c, _hora(5, 3))
        self.assertEqual(pedidos, [cmd.ROTINA])
        self.assertEqual(Conferencia.objects.filter(fonte_nome=cmd.NOME_ROTINA).count(), 1)

    def test_pedido_da_tela_em_aberto_vale_primeiro(self):
        c = cmd.Command()
        c.rotina = True
        atualizacao.pedir("alguem")
        with mock.patch.object(c, "_rodar_pedido"):  # o pedido de alguém fica em aberto nesta passada
            with mock.patch.object(cmd.timezone, "now", return_value=_hora(5, 2)), \
                    mock.patch.object(c, "_conferir", return_value=True), mock.patch.object(c, "_projuris_api"), \
                    mock.patch.object(cmd.projuris_api, "releitura_pendente", return_value=None), \
                    mock.patch.object(cmd.fontes, "publicacao_pendente", return_value=None), \
                    mock.patch.object(cmd.atualizacao, "ler_trava", return_value=None):
                c.stdout = io.StringIO()
                c._trava_presa = None
                c.passada(0)
        self.assertEqual(atualizacao.ler_pedido()["usuario"], "alguem")
        self.assertFalse(Conferencia.objects.filter(fonte_nome=cmd.NOME_ROTINA).exists())  # tenta na passada seguinte

    def test_situacao_e_tela(self):
        self.assertIsNone(cmd.situacao_rotina())
        Conferencia.objects.create(fonte_nome=cmd.NOME_ROTINA, resultado="pedida", detalhe={"dia": "2026-12-18"})
        self.assertIsNone(cmd.situacao_rotina()["resultado"])
        registrar(None, RegistroAuditoria.Evento.RODADA_MOTOR, usuario_nome=cmd.ROTINA, resultado="ok",
                  bases={"planilha": "2026-12-18", "pbl/liminares": "2026-12-17"},
                  projuris_api={"usada": False, "motivo": "teste"})
        s = cmd.situacao_rotina()
        self.assertEqual(s["resultado"], "ok")
        self.assertEqual(dict(s["bases"])["planilha"], "2026-12-18")
        u = User.objects.create_user("t_rotina", password="x")
        u.user_permissions.add(Permission.objects.get(codename="carregar_bases"))
        self.client.force_login(User.objects.get(pk=u.pk))
        tela = self.client.get(reverse("motor:atualizar")).content.decode()
        self.assertIn("Rodada das 05:00", tela)
        self.assertIn("planilha 2026-12-18", tela)


class ReleituraAntesDas5Test(TestCase):
    def test_janela_e_prazo(self):
        with mock.patch.object(api, "tem_carga_inicial", return_value=True), mock.patch.object(api, "pausa", return_value=None), \
                mock.patch.object(api, "extracao_rodando", return_value=None), \
                mock.patch.object(api, "arq_sessao", return_value=Path(tempfile.gettempdir()) / "nao_existe_sessao.json"):
            self.assertIsNone(api.releitura_pendente(_hora(1, 29)))
            self.assertEqual(api.releitura_pendente(_hora(1, 30)), "")
            self.assertEqual(api.releitura_pendente(_hora(3, 59)), "")
            self.assertIsNone(api.releitura_pendente(_hora(4, 0)))
        self.assertEqual(api.prazo_releitura(_hora(1, 30)), api.PRAZO_RELEITURA_S)  # 3 h cabem até 04:50
        self.assertEqual(api.prazo_releitura(_hora(3, 0)), 110 * 60)              # termina às 04:50
        self.assertEqual(api.prazo_releitura(_hora(15, 0)), api.PRAZO_RELEITURA_S)  # à mão, de dia
        with mock.patch.object(api, "releitura", return_value={}) as rel, \
                mock.patch("django.utils.timezone.now", return_value=_hora(4, 20)):
            api.reler_e_registrar()
        self.assertEqual(rel.call_args.kwargs["prazo_s"], 30 * 60)


class RotinaAuditoriaTest(RotinaTest):
    """Casos da auditoria: --uma-vez nunca pede; espera a releitura até 05:30; a rotina sempre busca; pedido perdido."""

    def test_uma_vez_nunca_pede_a_rodada(self):
        c = cmd.Command()
        with mock.patch.object(cmd.Command, "passada"), mock.patch.object(cmd.Command, "_ocupar"), \
                mock.patch.object(cmd, "close_old_connections"), \
                mock.patch.object(cmd.Command, "_soltar"), mock.patch.object(cmd.Command, "_sinal"):
            c.handle(uma_vez=True, sem_espera=True)
        self.assertFalse(c.rotina)
        with mock.patch.object(cmd.timezone, "now", return_value=_hora(6, 0)), \
                mock.patch.object(c, "_conferir", return_value=True), mock.patch.object(c, "_projuris_api"), \
                mock.patch.object(c, "_rodar_pedido"), \
                mock.patch.object(cmd.projuris_api, "releitura_pendente", return_value=None), \
                mock.patch.object(cmd.fontes, "publicacao_pendente", return_value=None), \
                mock.patch.object(cmd.atualizacao, "ler_trava", return_value=None):
            c.stdout = io.StringIO()
            c._trava_presa = None
            c.passada(0)
        self.assertIsNone(atualizacao.ler_pedido())
        self.assertFalse(Conferencia.objects.filter(fonte_nome=cmd.NOME_ROTINA).exists())

    def test_espera_a_releitura_ate_5_30(self):
        c = cmd.Command()
        c.rotina = True
        with mock.patch.object(cmd.projuris_api, "releitura_em_curso", return_value=True):
            self._passada(c, _hora(5, 10))
            self.assertFalse(Conferencia.objects.filter(fonte_nome=cmd.NOME_ROTINA).exists())
            self._passada(c, _hora(5, 31))  # passou de 05:30: roda mesmo assim (o motor segue com a última base)
        self.assertTrue(Conferencia.objects.filter(fonte_nome=cmd.NOME_ROTINA).exists())

    def test_rotina_busca_mesmo_com_busca_recente(self):
        # sem ninguém esperando: o prazo inteiro, para trazer tudo
        self._busca_do_pedido(cmd.ROTINA, True).assert_called_once_with(api.PRAZO_S)

    def test_pedido_da_tela_busca_com_prazo_curto(self):
        self._busca_do_pedido("t_ana", False).assert_called_once_with(api.PRAZO_ANTES_DA_RODADA_S)

    def _busca_do_pedido(self, quem, buscou):
        c = cmd.Command()
        atualizacao.pedir(quem)
        with mock.patch.object(cmd.projuris_api, "buscou_ha_pouco", return_value=buscou), \
                mock.patch.object(cmd.timezone, "now", return_value=_hora(14, 0)), \
                mock.patch.object(c, "_conferir", return_value=True), mock.patch.object(c, "_projuris_api") as busca, \
                mock.patch.object(c, "_rodar_pedido"), \
                mock.patch.object(cmd.projuris_api, "releitura_pendente", return_value=None), \
                mock.patch.object(cmd.fontes, "publicacao_pendente", return_value=None), \
                mock.patch.object(cmd.atualizacao, "ler_trava", return_value=None):
            c.stdout = io.StringIO()
            c._trava_presa = None
            c.passada(0)
        return busca

    def test_pedido_perdido_aparece(self):
        p = Conferencia.objects.create(fonte_nome=cmd.NOME_ROTINA, resultado="pedida", detalhe={"dia": "2026-12-18"})
        Conferencia.objects.filter(pk=p.pk).update(quando=timezone.now() - dt.timedelta(hours=5))
        self.assertEqual(cmd.situacao_rotina()["resultado"], "perdida")

    def test_releitura_em_curso_so_com_a_trava_da_releitura(self):
        a = api.arq_sessao()
        a.parent.mkdir(parents=True, exist_ok=True)
        import json
        import os
        a.write_text(json.dumps({"pid": os.getpid(), "criado": api._inicio(os.getpid()), "quem": api.QUEM_RELEITURA}),
                     encoding="utf-8")
        self.assertTrue(api.releitura_em_curso())
        a.write_text(json.dumps({"pid": os.getpid(), "criado": api._inicio(os.getpid()), "quem": "outra"}), encoding="utf-8")
        self.assertFalse(api.releitura_em_curso())
        a.unlink()
        self.assertFalse(api.releitura_em_curso())


class ReleituraPrazoNasEsperasTest(TestCase):
    def test_espera_de_nova_tentativa_respeita_o_prazo(self):
        import pandas as pd
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        raiz = Path(tempfile.mkdtemp(prefix="teste_rel_", dir=base))
        vistos = {}

        class Cli:
            ultimo_total = None

            def entrar(self):
                pass

            def sair(self):
                pass

            def pagina(self, s, start=0):
                vistos["antes"] = self.antes_de_repetir
                raise AssertionError("não deveria ler: o prazo acabou na espera")

        try:
            with override_settings(PASTA_DADOS=raiz), mock.patch.object(api, "pausa", return_value=None), \
                    mock.patch.object(api, "extracao_rodando", return_value=None):
                api._gravar("garantia", pd.DataFrame({api.chave("garantia"): ["1"]}).astype("string"))
                agora = [0.0]
                cli = Cli()

                def pagina(s, start=0):  # o ProJuris falha e, na espera de nova tentativa, o prazo passa
                    agora[0] = 10 ** 6
                    cli.antes_de_repetir()
                with mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}), \
                        mock.patch.object(api, "DIAS_RELEITURA_INTEIRA", tuple(range(7))), \
                        mock.patch.object(api.time, "monotonic", side_effect=lambda: agora[0]):
                    cli.pagina = pagina
                    with self.assertRaisesRegex(api.ApiIndisponivel, "prazo da releitura"):
                        api.releitura(cliente=cli, prazo_s=10)
                self.assertEqual(len(api.carregar("garantia")), 1)  # nada apagado; continua na próxima
        finally:
            shutil.rmtree(raiz, ignore_errors=True)


class ReleituraHoraDoDiaTest(TestCase):
    def test_comecou_de_madrugada_para_as_4_50_mesmo_com_relogio_do_processo_parado(self):
        import pandas as pd
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        raiz = Path(tempfile.mkdtemp(prefix="teste_relh_", dir=base))
        horas = iter([_hora(4, 0)] + [_hora(9, 0)] * 50)  # o notebook dormiu: o relógio do processo não andou

        class Cli:
            ultimo_total = None
            antes_de_repetir = None

            def entrar(self):
                pass

            def sair(self):
                pass

            def pagina(self, s, start=0):
                raise AssertionError("não deveria ler depois das 04:50")
        try:
            with override_settings(PASTA_DADOS=raiz), mock.patch.object(api, "pausa", return_value=None), \
                    mock.patch.object(api, "extracao_rodando", return_value=None), \
                    mock.patch("django.utils.timezone.localtime", side_effect=lambda *a: next(horas)), \
                    mock.patch.object(api.time, "monotonic", return_value=0.0):
                api._gravar("garantia", pd.DataFrame({api.chave("garantia"): ["1"]}).astype("string"))
                with mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}):
                    api.releitura(cliente=Cli(), prazo_s=3 * 3600)
        finally:
            shutil.rmtree(raiz, ignore_errors=True)

"""Botão "Pausar ProJuris": enquanto pausado, nenhum caminho do FarolJud chama o ProJuris (sem rede)."""
import datetime as dt
import io
import shutil
import tempfile
from pathlib import Path
from unittest import mock

import pandas as pd
from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from auditoria.models import RegistroAuditoria
from motor import projuris_api as api
from motor.models import Conferencia
from motor.tests_projuris_api import SEN, USU, _Servidor


class PausaTest(TestCase):
    def setUp(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_pjpausa_", dir=base))
        self.ov = override_settings(PASTA_DADOS=self.raiz)
        self.ov.enable()
        self.livre = mock.patch.object(api, "extracao_rodando", return_value=None)
        self.livre.start()
        for s in api.SERVICOS:  # carga inicial (bases mínimas)
            api._gravar(s, pd.DataFrame({api.chave(s): ["1"]}).astype("string"))

    def tearDown(self):
        self.livre.stop()
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)

    def _cli(self, srv):
        return api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)

    def test_pausado_nenhum_caminho_chama_o_projuris(self):
        srv = _Servidor([1, 2, 3])
        cli = self._cli(srv)  # criado antes da pausa (busca já em andamento)
        api.pausar(True, "alguem")
        self.assertTrue(api.pausa())
        madrugada = timezone.make_aware(dt.datetime(2026, 12, 18, 3, 0))
        self.assertFalse(api.incremental_devido())                 # busca de hora em hora
        self.assertIsNone(api.atualizar_antes_do_motor(cliente=cli))  # antes da rodada / Atualizar
        self.assertIsNone(api.releitura_pendente(madrugada))       # releitura de madrugada: nem tenta
        self.assertFalse(Conferencia.objects.exists())             # e não registra aviso de adiamento
        for chamada in (lambda: api.incremental(cliente=cli), lambda: api.releitura(cliente=cli),
                        lambda: self._cli(srv), cli.entrar, lambda: cli.pagina("garantia")):
            with self.assertRaises(api.ApiIndisponivel) as e:
                chamada()
            self.assertIn("pausado", str(e.exception))
        self.assertEqual(srv.pedidos, [])  # nenhuma chamada ao ProJuris
        self.assertFalse(api.arq_sessao().exists())

    def test_pausa_no_meio_da_busca_para_na_pagina_seguinte_e_encerra_a_sessao(self):
        srv = _Servidor(list(range(1, 200)))
        srv.antes_da_pagina = lambda start: api.pausar(True, "alguem") if start > 0 else None
        with mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}):
            with self.assertRaises(api.ApiIndisponivel) as e:
                api.incremental(["garantia"], cliente=self._cli(srv))
        self.assertIn("pausado", str(e.exception))
        paginas = [p for p in srv.pedidos if "LazyLista" in p]
        self.assertLessEqual(len(paginas), 2)  # a que já estava pedida, e nenhuma depois da pausa
        self.assertTrue(any("EncerrarSessao" in p for p in srv.pedidos))
        self.assertFalse(api.arq_sessao().exists())

    def test_pausa_durante_a_espera_do_fora_do_ar_nao_espera_os_20_minutos(self):
        import urllib.error
        fora = urllib.error.HTTPError("https://projuris.invalido/ws", 503, "fora", {}, io.BytesIO(b""))

        class Srv(_Servidor):  # entra; a 1ª página dá 503 (espera de 20 min fora do modo curto)
            def antes_da_pagina(self, start):
                if not getattr(self, "falhou", False):
                    self.falhou = True
                    raise fora
        srv = Srv([1])
        dormiu = []

        def dormir(s):
            dormiu.append(s)
            if len(dormiu) == 2:
                api.pausar(True, "alguem")
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=dormir)
        with mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}), \
                mock.patch.object(api, "DIAS_RELEITURA_INTEIRA", tuple(range(7))):  # a leitura inteira, todo dia
            with self.assertRaises(api.ApiIndisponivel):
                api.releitura(cliente=cli)
        self.assertLessEqual(sum(dormiu), 2 * api.FATIA_ESPERA_S)
        self.assertEqual(len([p for p in srv.pedidos if "LazyLista" in p]), 1)  # não tentou de novo

    def test_retomar_e_arquivo_ilegivel(self):
        api.pausar(True, "alguem")
        api.pausar(False, "alguem")
        self.assertIsNone(api.pausa())
        self.assertTrue(api.incremental_devido())
        api.arq_pausa().write_text("{quebrado", encoding="utf-8")
        self.assertTrue(api.pausa())  # na dúvida, não chama
        self.assertFalse(api.incremental_devido())

    def test_botao_na_tela_com_permissao_e_registro(self):
        u = User.objects.create_user("adm_teste", password="x")
        c = self.client
        c.force_login(u)
        url = reverse("motor:projuris_api_pausa")
        self.assertEqual(c.post(url, {"pausar": "1"}).status_code, 403)  # sem permissão
        self.assertIsNone(api.pausa())
        u.user_permissions.add(Permission.objects.get(codename="administrar_fontes"),
                               Permission.objects.get(codename="carregar_bases"))
        u = User.objects.get(pk=u.pk)
        c.force_login(u)
        self.assertEqual(c.post(url, {"pausar": "1"}).status_code, 302)
        self.assertEqual(api.pausa()["por"], "adm_teste")
        r = RegistroAuditoria.objects.filter(detalhe__acao="projuris_api_pausa").last()
        self.assertTrue(r.detalhe["pausado"])
        tela = c.get(reverse("motor:atualizar")).content.decode()
        self.assertIn("ProJuris pausado", tela)
        self.assertIn("Retomar ProJuris", tela)
        c.post(url, {"pausar": "0"})
        self.assertIsNone(api.pausa())
        self.assertIn("Pausar ProJuris", c.get(reverse("motor:atualizar")).content.decode())

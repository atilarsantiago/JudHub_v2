"""A sessão do ProJuris expira (~1 h): a leitura longa entra de novo uma vez e segue. Sem rede."""
import io
from unittest import mock

from django.test import SimpleTestCase

from motor import projuris_api as api
from motor.tests_projuris_api import SEN, USU, ProjurisApiTest, _resp


class _Base(SimpleTestCase):
    setUp, tearDown = ProjurisApiTest.setUp, ProjurisApiTest.tearDown  # só a pasta isolada (sem os testes de lá)


class SessaoTest(_Base):
    """A sessão do ProJuris expira (~1 h): a leitura longa entra de novo uma vez e segue."""

    def _srv(self, falhas_pj002):
        from motor.tests_projuris_api import _Servidor

        class Expira(_Servidor):
            def __call__(s, req, timeout=None, context=None):
                if b"LazyLista" in req.data and s.pj002:
                    s.pj002 -= 1
                    s.pedidos.append("pj002")
                    return io.BytesIO(_resp('<soapenv:Fault><faultstring>PJ002 sessão expirou</faultstring>'
                                            '</soapenv:Fault>'))
                return super().__call__(req, timeout, context)
        srv = Expira(list(range(1, 30)))
        srv.pj002 = falhas_pj002
        return srv

    def _cli(self, srv):
        c = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        c.entrar()
        return c

    def test_sessao_velha_entra_de_novo_e_segue(self):
        srv = self._srv(1)
        cli = self._cli(srv)
        with mock.patch.object(api, "RENOVAR_S", 0):
            regs = cli.pagina("garantia")
        self.assertEqual(len(regs), 29)
        self.assertEqual(cli.renovacoes, 1)
        self.assertEqual(sum("IniciarSessao" in p for p in srv.pedidos), 2)

    def test_sessao_nova_com_pj002_nao_entra_por_cima(self):
        cli = self._cli(self._srv(1))  # PJ002 logo depois de entrar: outra sessão do mesmo usuário
        with self.assertRaises(api.FalhaApi):
            cli.pagina("garantia")
        self.assertEqual(cli.renovacoes, 0)

    def test_extracao_rodando_nao_entra_de_novo(self):
        srv = self._srv(1)
        cli = self._cli(srv)

        def ocupado():
            raise api.ApiIndisponivel("a extração está rodando")
        cli.antes_de_repetir = ocupado
        with mock.patch.object(api, "RENOVAR_S", 0), self.assertRaises(api.ApiIndisponivel):
            cli.pagina("garantia")
        self.assertEqual(sum("IniciarSessao" in p for p in srv.pedidos), 1)

    def test_so_uma_vez_por_pagina(self):
        cli = self._cli(self._srv(2))
        with mock.patch.object(api, "RENOVAR_S", 0), self.assertRaises(api.FalhaApi):
            cli.pagina("garantia")

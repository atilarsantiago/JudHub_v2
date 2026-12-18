"""Eventos (andamentos) pela API do ProJuris: carga, novidades e releitura da janela. Sem rede: ProJuris falso que,
como o de verdade, ignora o filtro por ID e respeita a ordem (aqui só DESC)."""
import datetime as dt
import io
import json
import os
import re
import time
from unittest import mock

import pandas as pd

from motor import projuris_api as api
from motor import projuris_api_eventos as ev
from django.test import SimpleTestCase

from motor import tests_projuris_api as tpa
from motor.tests_projuris_api import SEN, USU, _resp

HOJE = dt.date.today()


def _dia(n):
    return (HOJE - dt.timedelta(days=n)).isoformat()


class _Eventos:
    """ProJuris falso só de eventos: {id: dia de cadastro}. antes_da_pagina(start) permite mexer na tabela no meio."""

    def __init__(self, eventos, mudar=None):
        self.ev, self.mudar, self.pedidos = dict(eventos), mudar, []

    def __call__(self, req, timeout=None, context=None):
        corpo = req.data.decode("utf-8")
        self.pedidos.append(corpo)
        if "IniciarSessao" in corpo:
            return io.BytesIO(_resp("<ns:IniciarSessaoResponse><session>sess-1</session></ns:IniciarSessaoResponse>"))
        if "EncerrarSessao" in corpo:
            return io.BytesIO(_resp('<soapenv:Fault><faultstring>PJ002 sessão inválida</faultstring></soapenv:Fault>'))
        assert "EventoProcessoWS" in req.full_url and "<dir>DESC</dir>" in corpo, corpo[:200]
        start = int(re.search(r"<start>(\d+)</start>", corpo).group(1))
        if self.mudar:
            self.mudar(self, start)
        sel = sorted(self.ev, reverse=True)[start:start + api.POR_PAGINA]
        if not sel:
            return io.BytesIO(_resp("<soapenv:Fault><faultstring>Consulta não retornou registros.</faultstring>"
                                    "</soapenv:Fault>"))
        regs = "".join(f"<evento-processo-response><id-processo-evento>{i}</id-processo-evento><pasta>P{i % 7}</pasta>"
                       f"<data-cadastro>{self.ev[i]} 10:00:00</data-cadastro><cumprido>{'S' if i % 2 else 'N'}"
                       f"</cumprido><total>{getattr(self, 'total_fixo', None) or len(self.ev)}</total></evento-processo-response>"
                       for i in sel)
        return io.BytesIO(_resp(f"<ns:LazyListaResponse>{regs}</ns:LazyListaResponse>"))


def _base(ids_dias, desde):
    df = pd.DataFrame([{"id-processo-evento": str(i), "pasta": f"P{i % 7}", "data-cadastro": f"{d} 10:00:00",
                        "cumprido": "N"} for i, d in ids_dias.items()]).reindex(columns=list(api.CAMPOS["evento"]))
    api._gravar("evento", df.astype("string"))
    ev._gravar_estado(desde=desde)


class _Base(SimpleTestCase):
    setUp, tearDown = tpa.ProjurisApiTest.setUp, tpa.ProjurisApiTest.tearDown  # só a pasta isolada (sem os testes de lá)


class EventosTest(_Base):
    def setUp(self):
        super().setUp()
        self.trava = mock.patch.object(api, "_renovar_trava")  # aqui as funções são chamadas sem a trava da busca
        self.trava.start()

    def tearDown(self):
        self.trava.stop()
        super().tearDown()

    def _cli(self, srv):
        c = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        c.entrar()
        return c

    def test_carga_comeca_no_primeiro_dia_inteiro(self):
        est = self.ext / "estado_evento-recentes.json"
        est.write_text(json.dumps({"fim": True, "total": 9}), encoding="utf-8")
        linhas = ["id-processo-evento;pasta;data-cadastro;cumprido;coluna-que-nao-uso"]
        linhas += [f"{i};P{i};{_dia(3 - i // 3)} 10:00:00;S;x" for i in range(1, 10)]
        csv = self.ext / "evento-recentes.csv"
        csv.write_text("\n".join(linhas), encoding="utf-8-sig")
        os.utime(csv, (time.time() + 5, time.time() + 5))
        r = api.importar_extracao("evento")
        self.assertTrue(r["importado"], r)
        b = api.carregar("evento")
        self.assertEqual(r["desde"], _dia(2))  # o 1º dia (só os IDs 1 e 2) pode estar pela metade: fica de fora
        self.assertEqual(sorted(b["id-processo-evento"].astype(int)), list(range(3, 10)))
        self.assertNotIn("coluna-que-nao-uso", b.columns)
        self.assertTrue(ev.tem_base())

    def test_carga_recusa_extracao_que_nao_terminou(self):
        (self.ext / "estado_evento-recentes.json").write_text(json.dumps({"fim": False}), encoding="utf-8")
        self.assertFalse(api.importar_extracao("evento")["importado"])
        self.assertFalse(ev.tem_base())

    def test_novidades_ate_o_ultimo_guardado(self):
        _base({i: _dia(2) for i in range(1, 61)}, _dia(2))
        srv = _Eventos({**{i: _dia(2) for i in range(1, 61)}, **{i: _dia(0) for i in range(61, 181)}})
        r = ev.buscar_novos(self._cli(srv))
        self.assertTrue(r["completo"], r)
        self.assertEqual((r["recebidos"], r["depois"], r["maior_id"]), (120, 180, 180))
        self.assertLessEqual(r["paginas"], 4)  # parou ao alcançar o último guardado (não leu a tabela toda)

    def test_novidades_com_eventos_entrando_durante_a_leitura(self):
        _base({i: _dia(1) for i in range(1, 11)}, _dia(1))

        def entra(srv, start):  # a cada página, 3 eventos novos no topo
            m = max(srv.ev)
            srv.ev.update({m + 1: _dia(0), m + 2: _dia(0), m + 3: _dia(0)})
        srv = _Eventos({**{i: _dia(1) for i in range(1, 11)}, **{i: _dia(0) for i in range(11, 131)}}, mudar=entra)
        r = ev.buscar_novos(self._cli(srv))
        self.assertTrue(r["completo"], r)
        ids = set(api.carregar("evento")["id-processo-evento"].astype(int))
        self.assertTrue(set(range(1, 131)) <= ids)  # nenhum buraco
        self.assertEqual(len(ids), r["depois"])

    def test_novidades_com_buraco_nao_gravam(self):
        _base({i: _dia(1) for i in range(1, 11)}, _dia(1))

        def apaga(srv, start):  # na 2ª página, some um evento já lido (a lista sobe)
            if start > 0 and 120 in srv.ev:
                del srv.ev[120]
                del srv.ev[119]
        srv = _Eventos({**{i: _dia(1) for i in range(1, 11)}, **{i: _dia(0) for i in range(11, 131)}}, mudar=apaga)
        with self.assertRaises(api.DadosInconsistentes):
            ev.buscar_novos(self._cli(srv))
        self.assertEqual(len(api.carregar("evento")), 10)

    def test_novidades_sem_tempo_nao_gravam(self):
        _base({i: _dia(1) for i in range(1, 11)}, _dia(1))
        srv = _Eventos({**{i: _dia(1) for i in range(1, 11)}, **{i: _dia(0) for i in range(11, 300)}})
        r = ev.buscar_novos(self._cli(srv), max_paginas=2)
        self.assertFalse(r["completo"])
        self.assertEqual((r["recebidos"], r["depois"]), (0, 10))

    def test_releitura_troca_a_janela(self):
        velhos = {i: _dia(30) for i in range(1, 101)}  # de antes da janela: não entram
        janela = {i: _dia(3) for i in range(101, 201)}
        _base({**janela, 5000: _dia(3)}, _dia(3))  # 5000: apagado no ProJuris
        srv = _Eventos({**velhos, **janela})
        r = ev.reler_janela(self._cli(srv))
        self.assertTrue(r["completo"], r)
        b = api.carregar("evento")
        self.assertEqual(sorted(b["id-processo-evento"].astype(int)), list(range(101, 201)))
        self.assertEqual(r["apagados"], 1)
        self.assertTrue((b["cumprido"].isin(["S", "N"])).all())
        self.assertGreater(r["mudados"], 0)  # cumprido veio diferente em metade
        self.assertIn("evento", api._releituras())

    def test_a_janela_anda(self):
        antigos = {i: _dia(ev.JANELA_DIAS + 5) for i in range(1, 51)}
        recentes = {i: _dia(2) for i in range(51, 101)}
        _base({**antigos, **recentes}, _dia(ev.JANELA_DIAS + 5))
        r = ev.reler_janela(self._cli(_Eventos({**antigos, **recentes})))
        self.assertTrue(r["completo"], r)
        self.assertEqual(r["apagados"], 0)  # saíram por a janela ter andado, não por sumirem
        self.assertEqual(sorted(api.carregar("evento")["id-processo-evento"].astype(int)), list(range(51, 101)))
        self.assertEqual(ev.estado()["desde"], _dia(ev.JANELA_DIAS))

    def test_releitura_que_tiraria_muito_nao_troca(self):
        janela = {i: _dia(3) for i in range(1, 201)}
        _base(janela, _dia(3))
        srv = _Eventos({i: d for i, d in janela.items() if i > 100})
        r = ev.reler_janela(self._cli(srv))
        self.assertFalse(r["completo"])
        self.assertIn("não troquei", r["aviso"])
        self.assertEqual(len(api.carregar("evento")), 200)

    def test_releitura_sem_tempo_nao_troca(self):
        _base({i: _dia(3) for i in range(1, 11)}, _dia(3))
        r = ev.reler_janela(self._cli(_Eventos({i: _dia(1) for i in range(1, 500)})), max_paginas=2)
        self.assertFalse(r["completo"])
        self.assertEqual(len(api.carregar("evento")), 10)


class EventosNaBuscaTest(_Base):
    """Eventos dentro da busca de hora em hora e da releitura, junto das outras tabelas."""

    def _cli(self, srv):
        return api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)

    def test_fora_das_listas_de_sempre(self):
        self.assertNotIn("evento", api._com_base())
        _base({1: _dia(1)}, _dia(1))
        self.assertNotIn("evento", api._com_base())  # só pelo caminho próprio (ordem decrescente)
        self.assertTrue(api._eventos_no_pedido(None))
        self.assertFalse(api._eventos_no_pedido(["garantia"]))
        self.assertTrue(api._eventos_no_pedido(["evento"]))

    def test_incremental_e_releitura_so_de_eventos(self):
        _base({i: _dia(1) for i in range(1, 11)}, _dia(1))
        srv = _Eventos({**{i: _dia(1) for i in range(1, 11)}, **{i: _dia(0) for i in range(11, 31)}})
        r = api.incremental(["evento"], cliente=self._cli(srv))
        self.assertEqual(list(r), ["evento"])
        self.assertEqual(r["evento"]["depois"], 30)
        r = api.releitura(["evento"], cliente=self._cli(srv))
        self.assertTrue(r["evento"]["completo"], r)

    def test_erro_nos_eventos_nao_segura_o_resto(self):
        _base({i: _dia(1) for i in range(1, 11)}, _dia(1))

        class Quebrado(_Eventos):
            def __call__(self, req, timeout=None, context=None):
                if b"LazyLista" in req.data:
                    raise api.FalhaApi("HTTP 503")
                return super().__call__(req, timeout, context)
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("evento",)}):
            r = api.incremental(cliente=self._cli(Quebrado({1: _dia(1)})))
        self.assertIn("erro", r["evento"])
        self.assertEqual(len(api.carregar("evento")), 10)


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


class PaginaCurtaTest(_Base):
    def setUp(self):
        super().setUp()
        self.trava = mock.patch.object(api, "_renovar_trava")
        self.trava.start()

    def tearDown(self):
        self.trava.stop()
        super().tearDown()

    def test_pagina_curta_antes_do_ultimo_nao_grava(self):
        _base({i: _dia(1) for i in range(1, 11)}, _dia(1))

        class Curta(_Eventos):
            def __call__(s, req, timeout=None, context=None):
                corpo = req.data.decode("utf-8")
                if "LazyLista" in corpo and "<start>0</start>" not in corpo:
                    s.ev_salvo, s.total_fixo = s.ev, len(s.ev)
                    s.ev = {i: d for i, d in s.ev.items() if i > 60}  # resposta curta espúria (o total não bate)
                    try:
                        return super().__call__(req, timeout, context)
                    finally:
                        s.ev = s.ev_salvo
                return super().__call__(req, timeout, context)
        srv = Curta({**{i: _dia(1) for i in range(1, 11)}, **{i: _dia(0) for i in range(11, 131)}})
        c = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        c.entrar()
        try:
            r = ev.buscar_novos(c)
        except api.DadosInconsistentes:
            r = {"completo": False}
        self.assertFalse(r["completo"], r)
        self.assertEqual(len(api.carregar("evento")), 10)

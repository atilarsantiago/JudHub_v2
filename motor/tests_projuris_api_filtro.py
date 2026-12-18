"""Processos pelo filtro de última modificação. Sem rede: ProjurisFalso que, como o de verdade (teste ao vivo de
18/12/2026), respeita o filtro sem ctx, com a data em DD/MM/AAAA e ">" excluindo o próprio dia."""
import datetime as dt
import io
import re
from unittest import mock

import pandas as pd
from django.test import SimpleTestCase, TestCase

from motor import projuris_api as api
from motor import projuris_api_eventos as ev
from motor import projuris_api_modificados as md
from motor import projuris_api_motor as pm
from motor import tests_projuris_api as tpa
from motor.tests_projuris_api import SEN, USU, _resp
from motor.tests_projuris_api_modificados import _com_modificados

HOJE = dt.datetime.combine(dt.date.today(), dt.time(0, 0))


def _t(horas):
    """'horas' antes da meia-noite de hoje (nunca no futuro, a qualquer hora em que o teste rode)."""
    return (HOJE - dt.timedelta(hours=horas)).strftime("%Y-%m-%d %H:%M:%S") + ".0"


class _Filtra:
    """{id: (data de modificação, valor)}; respeita o filtro por data, a ordem e a página."""

    def __init__(self, regs, mudar=None, cair=()):
        self.regs, self.mudar, self.cair, self.pedidos = dict(regs), mudar, cair, []
        self.ordem, self.so = (lambda i: (self.regs[i][0], i)), None

    def __call__(self, req, timeout=None, context=None):
        corpo = req.data.decode("utf-8").replace("&quot;", '"').replace("&gt;", ">")
        if "IniciarSessao" in corpo:
            return io.BytesIO(_resp("<ns:IniciarSessaoResponse><session>sess-1</session></ns:IniciarSessaoResponse>"))
        if "EncerrarSessao" in corpo:
            return io.BytesIO(_resp('<soapenv:Fault><faultstring>PJ002 sessão inválida</faultstring></soapenv:Fault>'))
        self.pedidos.append(corpo)
        if any(c in req.full_url for c in self.cair):
            raise api.FalhaApi("HTTP 503")
        start = int(re.search(r"<start>(\d+)</start>", corpo).group(1))
        lim = int(re.search(r"<limit>(\d+)</limit>", corpo).group(1))
        m = re.search(r'f:"ULTIMA_MODIFICACAO",o:">",v1:"(\d\d)/(\d\d)/(\d{4})"', corpo)
        ids = sorted(self.regs)
        if m:
            assert "ctx" not in corpo, "com o ctx o ProJuris ignora o filtro"
            if self.mudar:
                self.mudar(self, start)
            d = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
            ids = [i for i in self.regs if self.regs[i][0][:10] > d]
            ids.sort(key=self.ordem, reverse=True)
        sel = ids[start:start + lim][:self.so]
        if not sel:
            return io.BytesIO(_resp("<soapenv:Fault><faultstring>Consulta não retornou registros.</faultstring>"
                                    "</soapenv:Fault>"))
        x = "".join(f"<processo-response><id-processo>{i}</id-processo><ultima-modificacao>{self.regs[i][0]}"
                    f"</ultima-modificacao><status>{self.regs[i][1]}</status><total>{len(ids)}</total>"
                    "</processo-response>" for i in sel)
        return io.BytesIO(_resp(f"<ns:LazyListaResponse>{x}</ns:LazyListaResponse>"))


def _base(regs, **extra):
    api._gravar("processo", pd.DataFrame([{"id-processo": str(i), "ultima-modificacao": t, "status": str(v), **extra}
                                          for i, (t, v) in sorted(regs.items())]).astype("string"))


def _tabela(n):
    return {i: (_t(n - i + 1), f"v{i}") for i in range(1, n + 1)}  # o ID maior, o mais novo; um por hora


class FiltroTest(SimpleTestCase):
    setUp, tearDown = _com_modificados, tpa.ProjurisApiTest.tearDown

    def _cli(self, srv):
        c = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        c.entrar()
        return c

    def _buscar(self, srv, **k):
        with mock.patch.object(api, "_renovar_trava"):
            return md.buscar(self._cli(srv), "processo", **k)

    def test_traz_novos_e_mudados_sem_ler_a_tabela(self):
        regs = _tabela(2000)
        _base(regs)
        srv = _Filtra(regs)
        srv.regs[5] = (_t(0.5), "mudou")  # antigo mudado
        srv.regs[2001] = (_t(0.2), "novo")
        md._gravar_estado("processo", {"marca": _t(3)})
        r = self._buscar(srv)
        self.assertTrue(r["completo"], r)
        self.assertEqual(r["mudados"], 2)
        b = api.carregar("processo")
        self.assertEqual(b["id-processo"].astype(int).tolist(), list(range(1, 2002)))  # em ordem, um por ID
        b = b.set_index("id-processo")["status"]
        self.assertEqual((b["5"], b["2001"], b["6"]), ("mudou", "novo", "v6"))
        self.assertEqual(md.estado()["processo"]["marca"], _t(0.2)[:19])
        self.assertLessEqual(len(srv.pedidos), 3)  # uma página de mudanças e o total da tabela

    def test_varias_paginas_com_mudanca_no_meio_e_continuacao(self):
        regs = _tabela(400)
        _base({i: (_t(5000), "velho") for i in regs})

        def mudar(s, start):
            if start:
                s.regs[900 + start] = (_t(0.01), "no meio")  # chega durante a leitura: empurra a lista para baixo
        srv = _Filtra(regs, mudar=mudar)
        md._gravar_estado("processo", {"marca": _t(390)})
        r = self._buscar(srv, max_paginas=3)
        self.assertFalse(r["completo"])
        self.assertEqual(md.estado()["processo"]["marca"], _t(390))  # a marca só anda no fim
        r = self._buscar(srv)
        self.assertTrue(r["completo"], r)
        b = api.carregar("processo").set_index("id-processo")["status"]
        self.assertEqual([i for i in range(12, 401) if b[str(i)] != f"v{i}"], [])  # nenhum pulado

    def test_sem_novidade_e_resposta_vazia(self):
        regs = _tabela(50)
        _base(regs)
        md._gravar_estado("processo", {"marca": _t(1)[:19]})
        r = self._buscar(_Filtra(regs))
        self.assertTrue(r["completo"], r)
        self.assertEqual((r["mudados"], md.estado()["processo"]["marca"]), (0, _t(1)[:19]))
        r = self._buscar(_Filtra({}))  # o registro da marca teria de voltar: vazio é falha do ProJuris, não "em dia"
        self.assertFalse(r["completo"], r)
        self.assertEqual((len(api.carregar("processo")), md.estado()["processo"]["marca"]), (50, _t(1)[:19]))

    def test_coluna_so_da_carga_fica_e_tipos_iguais_aos_do_pandas(self):
        regs = _tabela(30)
        _base(regs, **{"so-da-carga": "x"})
        antes = api.carregar("processo")
        novos = [{"id-processo": "7", "status": "a", "ultima-modificacao": _t(0)},
                 {"id-processo": "31", "status": "b", "ultima-modificacao": _t(0), "coluna-nova": "z"}]
        md._juntar("processo", novos, ["id-processo", "status", "ultima-modificacao", "coluna-nova"])
        b = api.carregar("processo")
        self.assertEqual(b.dtypes[list(antes.columns)].astype(str).tolist(), antes.dtypes.astype(str).tolist())
        b = b.set_index("id-processo")
        self.assertEqual(b.loc["7", "so-da-carga"], "x")
        self.assertTrue(pd.isna(b.loc["31", "so-da-carga"]))
        self.assertEqual((b.loc["31", "coluna-nova"], b.loc["7", "status"], len(b)), ("z", "a", 31))

    def test_em_dia_so_com_cobertura_e_total(self):
        _base(_tabela(1000))
        bom = {"marca": _t(1), "cobre_desde": "2026-12-14 22:05:30", "carga_desde": "2026-12-15 19:04:21",
               "completa_em": "2026-12-18T10:00:00", "iniciada_em": "2026-12-18T09:59:00", "total_geral": 1000, "linhas_no_total": 1000,
               "total_geral_em": dt.date.today().isoformat()}
        md._gravar_estado("processo", bom)
        with mock.patch.object(pm, "releitura_feita", side_effect=pm.SemDados("nunca")):
            self.assertEqual(pm.em_dia("processo"), "2026-12-18")
            for ruim in ({"cobre_desde": "2026-12-15 18:30:00"}, {"total_geral": 900}, {"total_geral": None},
                         {"linhas_no_total": 990}, {"linhas_no_total": None},  # faltam 10: não é cadastro de agora
                         {"total_geral_em": (dt.date.today() - dt.timedelta(days=3)).isoformat()},
                         {"carga_desde": None}, {"completa_em": None}, {"incerta": True}):
                md._gravar_estado("processo", {**bom, **ruim})
                with self.assertRaises(pm.SemDados, msg=ruim):
                    pm.em_dia("processo")
            md._gravar_estado("processo", {**bom, "linhas_no_total": 1015})  # apagados lá
            self.assertEqual(pm.em_dia("processo"), "2026-12-18")

    def test_dia_com_pouca_mudanca_nao_deixa_incerta(self):
        for datas in ((1,), (2, 1), (2, 1, 1), (3, 2, 1), (1, 1, 1)):
            regs = {i: (_t(h), "v") for i, h in enumerate(datas, 1)}
            _base(regs)
            md._gravar_estado("processo", {"marca": _t(1)[:19], "carga_desde": HOJE.strftime("%Y-%m-%d 12:00:00")})
            r = self._buscar(_Filtra(regs))
            e = md.estado()["processo"]
            self.assertEqual((r["completo"], e["incerta"], bool(md.em_dia_pelo_filtro("processo"))), (True, False, True), datas)

    def test_lote_com_a_mesma_data_em_ordem_instavel(self):
        import random
        rnd = random.Random(7)
        for lote, resto in ((49, 30), (130, 80), (60, 0)):
            regs = {i: (_t(200 - i), f"v{i}") for i in range(1, resto + 1)}
            regs.update({1000 + i: (_t(1), "lote") for i in range(lote)})
            regs.update({3000 + i: (_t(0.5 - i / 100), "topo") for i in range(10)})
            _base({i: (_t(5000), "velho") for i in regs})
            md._gravar_estado("processo", {"marca": _t(190)})
            srv = _Filtra(regs)
            srv.ordem = lambda i: (srv.regs[i][0], rnd.random())
            for _ in range(5):
                if self._buscar(srv)["completo"]:
                    break
            e = md.estado()["processo"]
            self.assertEqual((e["passada"], e["incerta"]), (None, False), (lote, resto))
            b = api.carregar("processo").set_index("id-processo")["status"]
            self.assertEqual([i for i, (t, v) in regs.items() if t[:19] >= _t(190)[:19] and b[str(i)] != v], [], (lote, resto))

    def test_lote_que_nao_confere_nao_anda_a_marca(self):
        regs = {i: (_t(1), "v") for i in range(1, 131)}
        _base(regs)
        marca = _t(2)[:19]
        md._gravar_estado("processo", {"marca": marca})
        srv = _Filtra(regs)
        srv.ordem = lambda i: (srv.regs[i][0], i)

        def mudar(x, start):  # um cadastro a cada chamada: o total nunca para
            x.regs[10000 + len(x.pedidos)] = (_t(0.1), "novo")
        srv.mudar = mudar
        r = self._buscar(srv)
        e = md.estado()["processo"]
        self.assertEqual((r["completo"], e["marca"], e["incerta"]), (False, marca, False))
        srv.mudar = None
        self.assertTrue(self._buscar(srv)["completo"])
        self.assertEqual(len(api.carregar("processo")), len(srv.regs))

    def test_lote_que_nao_fecha_nao_segura_as_mudancas_novas(self):
        regs = {i: (_t(1), "lote") for i in range(1, 401)}
        _base({i: (_t(5000), "velho") for i in regs})
        md._gravar_estado("processo", {"marca": _t(2)[:19]})
        srv = _Filtra(regs)
        with mock.patch.object(md, "_ler_empate", side_effect=lambda cli, s, desde, t, pos, *a: ({"7": {"id-processo": "7",
                               "ultima-modificacao": _t(1), "status": "lote"}}, None, None, 3)):
            self.assertFalse(self._buscar(srv)["completo"])
            srv.regs[9000] = (_t(0.1), "novo")
            self.assertFalse(self._buscar(srv)["completo"])
        b = api.carregar("processo").set_index("id-processo")["status"]
        self.assertEqual((b["9000"], b["7"]), ("novo", "lote"))
        self.assertTrue(self._buscar(srv)["completo"])

    def test_resposta_curta_nao_deixa_incerta(self):
        regs = _tabela(67)
        _base(regs)
        marca = _t(60)[:19]
        md._gravar_estado("processo", {"marca": marca})
        srv = _Filtra(regs)
        srv.so = 1  # devolve 1 registro, com o total de 67
        r = self._buscar(srv)
        self.assertEqual((r["completo"], md.estado()["processo"]["marca"]), (False, marca))
        srv.so = None
        self.assertTrue(self._buscar(srv)["completo"])
        self.assertFalse(md.estado()["processo"]["incerta"])

    def test_continuacao_pula_o_que_entrou_no_comeco_e_recomeca_se_encolheu(self):
        regs = _tabela(1000)
        _base({i: (_t(5000), "velho") for i in regs})
        md._gravar_estado("processo", {"marca": _t(900)})
        srv = _Filtra(regs)
        self._buscar(srv, max_paginas=10)
        srv.regs.update({2000 + i: (_t(0.5), "novo") for i in range(40)} | {3000 + i: (_t(0.4), "novo") for i in range(160)})
        antes = len(srv.pedidos)
        r = self._buscar(srv)
        self.assertTrue(r["completo"], r)
        self.assertLessEqual(len(srv.pedidos) - antes, 13)  # sem reler as 200 posições novas
        self.assertTrue(self._buscar(srv)["completo"])
        b = api.carregar("processo").set_index("id-processo")["status"]
        self.assertEqual([i for i in srv.regs if i > 110 and b.get(str(i)) != srv.regs[i][1]], [])
        e = md.estado()["processo"]
        md._gravar_estado("processo", {**e, "passada": {"marca": e["marca"], "start": 700, "topo": _t(0.1)[:19], "ultima": _t(9)[:19]}})
        self.assertFalse(self._buscar(srv)["completo"])
        self.assertTrue(self._buscar(srv)["completo"])

    def test_data_futura_corrigida_la(self):
        regs = _tabela(20)
        _base({**regs, 5: ("2090-01-01 00:00:00.0", "errado")})
        md._gravar_estado("processo", {"marca": _t(1)[:19]})
        srv = _Filtra({**regs, 5: (_t(0.5), "certo")})
        self._buscar(srv)
        self.assertEqual(api.carregar("processo").set_index("id-processo")["status"]["5"], "certo")

    def test_total_relido_quando_nao_bate(self):
        regs = _tabela(50)
        _base({i: v for i, v in regs.items() if i > 10})  # faltam 10, que nunca mudam
        md._gravar_estado("processo", {"marca": _t(1)[:19]})
        srv = _Filtra(regs)
        for _ in range(2):
            self._buscar(srv)
            e = md.estado()["processo"]
            self.assertEqual((e["total_geral"], e["linhas_no_total"], md._total_confere(e)), (50, 40, False))
        self.assertEqual(sum("ULTIMA_MODIFICACAO" not in p for p in srv.pedidos), 2)
        _base(regs)
        self._buscar(srv)
        self._buscar(srv)
        self.assertTrue(md._total_confere(md.estado()["processo"]))
        self.assertEqual(sum("ULTIMA_MODIFICACAO" not in p for p in srv.pedidos), 3)  # batendo, uma vez por dia


class BuscaDeHoraEmHoraTest(TestCase):
    setUp, tearDown = _com_modificados, tpa.ProjurisApiTest.tearDown

    def _rodar(self, srv):
        api._gravar("evento", pd.DataFrame({"id-processo-evento": ["1"]}).astype("string"))
        ev._gravar_estado(desde="2026-12-10")
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        novos = {"antes": 1, "recebidos": 4, "esperados": 5, "depois": 5, "paginas": 1, "maior_id": 5, "completo": True,
                 "diferenca_total": None}
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("processo", "evento")}), \
                mock.patch.object(ev, "buscar_novos", return_value=novos) as b:
            c = api.atualizar_antes_do_motor(cliente=cli)
        self.assertEqual(b.call_count, 1)  # os eventos vêm, com ou sem os processos
        return c.detalhe["servicos"]

    def test_processo_fora_do_ar_nao_leva_os_eventos(self):
        _base(_tabela(10))
        s = self._rodar(_Filtra(_tabela(10), cair=("ProcessoWS",)))
        self.assertTrue(s["evento"]["completo"])
        self.assertIn("FalhaApi", s["processo"]["erro"])

    def test_base_de_processos_ilegivel_nao_leva_as_outras(self):
        api._gravar("garantia", pd.DataFrame({"id-processo-garantia": ["1"]}).astype("string"))
        (api.arq_base("processo")).write_bytes(b"estragado")
        self.assertTrue(md.pelo_filtro("processo"))
        s = self._rodar(_Filtra({}))
        self.assertTrue(s["evento"]["completo"])
        self.assertTrue(s["processo"]["erro"])

    def test_reler_so_processo_fora_do_ar_e_erro(self):
        _base(_tabela(10))
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=_Filtra(_tabela(10), cair=("ProcessoWS",)), dormir=lambda s: None)
        c = api.reler_e_registrar(cliente=cli, servicos=["processo"])
        self.assertNotEqual(c.resultado, "atualizada")

    def test_madrugada_com_base_de_processos_ilegivel(self):
        _base(_tabela(3))
        (api.arq_base("processo")).write_bytes(b"estragado")
        for inteira in (False, True):
            cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=_Filtra({}), dormir=lambda s: None)
            ok = {"lidos": 1, "completo": True}
            api._gravar("evento", pd.DataFrame({"id-processo-evento": ["1"]}).astype("string"))
            ev._gravar_estado(desde="2026-12-10")
            with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("processo", "evento")}), \
                    mock.patch.object(ev, "reler_janela", return_value=ok):
                r = api.releitura(cliente=cli, inteira=inteira)
            self.assertTrue(r["processo"]["erro"], inteira)
            self.assertTrue(r["evento"]["completo"], inteira)

    def _fim_de_semana(self, srv, **trocas):
        """A leitura inteira automática com processo, garantia e eventos: (registro, vezes que os eventos foram relidos)."""
        _base(_tabela(60))
        api._gravar("evento", pd.DataFrame({"id-processo-evento": ["1"]}).astype("string"))
        ev._gravar_estado(desde="2026-12-10")
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("processo", "evento")}), \
                mock.patch.object(ev, "reler_janela", return_value={"lidos": 1, "completo": True}) as b:
            if trocas:
                with mock.patch.multiple(api, **trocas):
                    c = api.reler_e_registrar(cliente=cli, inteira=True)
            else:
                c = api.reler_e_registrar(cliente=cli, inteira=True)
        return c, b.call_count

    def test_fim_de_semana_processos_so_pelas_modificacoes_e_depois_dos_eventos(self):
        srv = _Filtra(_tabela(60))
        c, eventos = self._fim_de_semana(srv)
        self.assertEqual(eventos, 1)
        self.assertNotIn("processo", c.detalhe["servicos"])  # não foi lido inteiro
        self.assertTrue(c.detalhe["servicos"]["processo (modificados)"]["completo"])

    def test_fim_de_semana_sem_memoria_nos_processos_nao_leva_os_eventos(self):
        c, eventos = self._fim_de_semana(_Filtra(_tabela(60)), _gravar=mock.Mock(side_effect=MemoryError("sem memória")))
        self.assertEqual(eventos, 1)
        self.assertTrue(c.detalhe["servicos"]["evento"]["completo"])

    def test_marca_inicial_nao_passa_do_comeco_da_extracao(self):
        _base(_tabela(5))
        with mock.patch.object(md, "inicio_da_carga_processos", return_value="2020-01-02 10:00:00"):
            self.assertLess(md._marca_inicial("processo"), "2020-01-02 10:00:00")

    def test_reler_processo_sem_terminar_nao_e_atualizada(self):
        _base(_tabela(10))
        for kw in ({"prazo_s": 1e-9}, {"inteira": False}):
            cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=_Filtra(_tabela(10)), dormir=lambda s: None)
            c = api.reler_e_registrar(cliente=cli, servicos=["processo"], **kw)
            self.assertEqual(c.resultado, "incompleto", kw)

    def _madrugada(self, inteira, cair):
        _base(_tabela(10))
        api._gravar("evento", pd.DataFrame({"id-processo-evento": ["1"]}).astype("string"))
        ev._gravar_estado(desde="2026-12-10")
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=_Filtra(_tabela(10), cair=cair), dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("processo", "evento")}), \
                mock.patch.object(ev, "reler_janela", return_value={"lidos": 3, "completo": True}) as b:
            r = api.releitura(cliente=cli, inteira=inteira)
        self.assertEqual(b.call_count, 1)  # os eventos vêm, com ou sem os processos
        return r

    def test_madrugada_processo_fora_do_ar_nao_leva_os_eventos(self):
        for inteira in (False, True):
            r = self._madrugada(inteira, ("ProcessoWS",))
            self.assertTrue(r["evento"]["completo"])
            nome = "processo" + api.SUFIXO_MODIFICADOS  # no fim de semana também: a leitura inteira automática não o inclui
            self.assertIn("desisti", r[nome].get("erro") or r[nome].get("aviso"))
            self.assertFalse(r[nome]["completo"])
        self.assertTrue(self._madrugada(False, ())["processo" + api.SUFIXO_MODIFICADOS]["completo"])

    def test_processo_completo_na_busca(self):
        regs = _tabela(10)
        _base(regs)
        srv = _Filtra({**regs, 11: (_t(0.1), "novo")})
        s = self._rodar(srv)
        self.assertEqual((s["processo"]["completo"], s["processo"]["recebidos"], s["processo"]["depois"]), (True, 1, 11))
        self.assertTrue(all("ULTIMA_MODIFICACAO" in p or "<start>0</start>" in p for p in srv.pedidos))  # nada no fim por ID

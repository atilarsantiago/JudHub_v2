"""Mudanças pela ordem de última modificação (projuris_api_modificados). Sem rede: ProJuris falso que, como o de
verdade (teste ao vivo de 18/12/2026), ignora o filtro, ordena por ULTIMA_MODIFICACAO DESC com os sem data primeiro."""
import datetime as dt
import io
import re
from unittest import mock

import pandas as pd
from django.test import SimpleTestCase, TestCase

from motor import projuris_api as api
from motor import projuris_api_modificados as md
from motor import tests_projuris_api as tpa
from motor.tests_projuris_api import SEN, USU, _resp

AGORA = dt.datetime.combine(dt.date.today(), dt.time())  # com dia fixo, as regras de "no máximo N dias" venciam


def _t(horas):
    return (AGORA - dt.timedelta(hours=horas)).strftime("%Y-%m-%d %H:%M:%S") + ".0"


class _Modif:
    """{id: (data de modificação ou None, valor)}; mudar(srv, start) mexe na tabela antes de cada página."""

    def __init__(self, regs, mudar=None, el="garantia", k="id-processo-garantia"):
        self.regs, self.mudar, self.el, self.k, self.pedidos = dict(regs), mudar, el, k, []

    def ordem(self):
        sem = sorted((i for i, (t, _) in self.regs.items() if not t), reverse=True)
        com = sorted((i for i, (t, _) in self.regs.items() if t), key=lambda i: (self.regs[i][0], i), reverse=True)
        return sem + com

    def __call__(self, req, timeout=None, context=None):
        corpo = req.data.decode("utf-8")
        self.pedidos.append(corpo)
        if "IniciarSessao" in corpo:
            return io.BytesIO(_resp("<ns:IniciarSessaoResponse><session>sess-1</session></ns:IniciarSessaoResponse>"))
        if "EncerrarSessao" in corpo:
            return io.BytesIO(_resp('<soapenv:Fault><faultstring>PJ002 sessão inválida</faultstring></soapenv:Fault>'))
        start = int(re.search(r"<start>(\d+)</start>", corpo).group(1))
        lim = int(re.search(r"<limit>(\d+)</limit>", corpo).group(1))
        if "<sort>ULTIMA_MODIFICACAO</sort>" not in corpo:  # a conferência da posição: por ID, crescente
            assert "<dir>ASC</dir>" in corpo, corpo[:300]
            sel = sorted(self.regs)[start:start + lim]
        else:
            assert "<dir>DESC</dir>" in corpo, corpo[:300]
            if self.mudar:
                self.mudar(self, start)
            sel = self.ordem()[start:start + lim]
        if not sel:  # como o de verdade: às vezes com o acento trocado
            return io.BytesIO(_resp("<soapenv:Fault><faultstring>Consulta nÃ£o retornou registros.</faultstring>"
                                    "</soapenv:Fault>"))
        x = "".join(f"<{self.el}-response><{self.k}>{i}</{self.k}><ultima-modificacao>{self.regs[i][0] or ''}"
                    f"</ultima-modificacao><valor>{self.regs[i][1]}</valor><total>{len(self.regs)}</total>"
                    f"</{self.el}-response>" for i in sel)
        return io.BytesIO(_resp(f"<ns:LazyListaResponse>{x}</ns:LazyListaResponse>"))

    def modificar(self, i, horas, valor):
        self.regs[i] = (_t(horas), valor)


def _base(regs):
    api._gravar("garantia", pd.DataFrame([{"id-processo-garantia": str(i), "ultima-modificacao": t or "",
                                           "valor": str(v)} for i, (t, v) in regs.items()]).astype("string"))


def _com_modificados(self):
    tpa.ProjurisApiTest.setUp(self)
    for p in self.so_por_id:  # aqui, a passada pelas modificações vale
        p.stop()
    self.so_por_id = []


class _Base(SimpleTestCase):
    setUp, tearDown = _com_modificados, tpa.ProjurisApiTest.tearDown

    def _cli(self, srv):
        c = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        c.entrar()
        return c


def _tabela(n_sem=30, n_com=300):
    """n_sem nunca modificados (IDs 1..n_sem) e n_com modificados, um por hora para trás (o ID maior, o mais novo)."""
    regs = {i: (None, i) for i in range(1, n_sem + 1)}
    regs.update({n_sem + j: (_t(n_com - j + 1), n_sem + j) for j in range(1, n_com + 1)})
    return regs


class ModificadosTest(_Base):
    def setUp(self):
        super().setUp()
        self.trava = mock.patch.object(api, "_renovar_trava")
        self.trava.start()

    def tearDown(self):
        self.trava.stop()
        super().tearDown()

    def test_traz_as_mudancas_e_anda_a_marca(self):
        regs = _tabela()
        _base(regs)
        srv = _Modif(regs)
        srv.modificar(40, 0.5, 999)  # registro antigo mudou agora há pouco
        srv.modificar(5, 0.2, 777)   # um que nunca tinha sido modificado
        md._gravar_estado("garantia", {"marca": _t(3)})
        r = md.buscar(self._cli(srv), "garantia")
        self.assertTrue(r["completo"], r)
        b = api.carregar("garantia").set_index("id-processo-garantia")
        self.assertEqual((b.loc["40", "valor"], b.loc["5", "valor"]), ("999", "777"))
        self.assertEqual(len(b), 330)
        self.assertEqual(md.estado()["garantia"]["marca"], md._ts(_t(0.2)))
        self.assertEqual(md.em_dia("garantia"), dt.date.today().isoformat())
        self.assertLessEqual(r["paginas"], 2)  # parou logo depois da marca (menos a folga de 1 h)
        self.assertEqual(r["sem_data"], 29)  # o bloco sem data encolheu (o 5 ganhou data)

    def test_primeira_passada_vai_dez_dias_para_tras(self):
        regs = _tabela(n_com=24 * 15)
        _base(regs)
        r = md.buscar(self._cli(_Modif(regs)), "garantia")
        self.assertTrue(r["completo"], r)
        self.assertGreaterEqual(r["lidos"], 24 * 10)
        self.assertLess(r["lidos"], 24 * 15)

    def test_passada_interrompida_continua_e_nao_pula(self):
        regs = _tabela(n_com=400)
        _base(regs)
        srv = _Modif(regs)
        md._gravar_estado("garantia", {"marca": _t(390)})
        r = md.buscar(self._cli(srv), "garantia", max_paginas=3)
        self.assertFalse(r["completo"])
        self.assertIsNone(md.em_dia("garantia"))
        self.assertEqual(md.estado()["garantia"]["marca"], _t(390))  # a marca não anda sem chegar a ela
        srv.modificar(300, 0.1, 5555)  # mudou entre uma vez e outra: sobe para o topo
        r = md.buscar(self._cli(srv), "garantia")
        self.assertTrue(r["completo"], r)
        self.assertEqual(md.estado()["garantia"]["marca"], md._ts(_t(1)))  # o topo do começo da passada
        self.assertEqual(len(api.carregar("garantia")), 430)
        md.buscar(self._cli(srv), "garantia")  # a mudança feita no meio, de data maior, vem na passada seguinte
        self.assertEqual(api.carregar("garantia").set_index("id-processo-garantia").loc["300", "valor"], "5555")

    def test_mudanca_e_exclusao_durante_a_leitura(self):
        regs = _tabela(n_com=300)
        _base(regs)
        md._gravar_estado("garantia", {"marca": _t(299)})

        def mexe(srv, start):
            if start > 60 and 200 in srv.regs:
                del srv.regs[200]          # apagado lá em cima: a lista sobe
                srv.modificar(100, 0.01, 4242)  # mudou: vai para o topo (entra na próxima passada)
        srv = _Modif(regs, mudar=mexe)
        r = md.buscar(self._cli(srv), "garantia")
        self.assertTrue(r["completo"], r)
        lidos_ids = set(api.carregar("garantia")["id-processo-garantia"].astype(int))
        self.assertTrue(set(range(31, 331)) - {200} <= lidos_ids)
        r = md.buscar(self._cli(srv), "garantia")
        self.assertEqual(api.carregar("garantia").set_index("id-processo-garantia").loc["100", "valor"], "4242")

    def test_palpite_do_bloco_sem_data_poupa_chamadas(self):
        regs = _tabela(n_sem=5000, n_com=10)
        _base(regs)
        srv = _Modif(regs)
        md.buscar(self._cli(srv), "garantia")
        n1 = len(srv.pedidos)
        srv.pedidos.clear()
        md.buscar(self._cli(srv), "garantia")
        self.assertLess(len(srv.pedidos), n1 - 8)  # sem a busca binária

    def test_fora_de_ordem_para(self):
        regs = _tabela(n_com=120)
        _base(regs)

        class Bagunca(_Modif):
            def ordem(s):
                o = super().ordem()
                return o[:40] + list(reversed(o[40:]))
        md._gravar_estado("garantia", {"marca": _t(110)})
        with self.assertRaises(api.DadosInconsistentes):
            md.buscar(self._cli(Bagunca(regs)), "garantia")
        self.assertIsNone(md.em_dia("garantia"))


class NaBuscaENaReleituraTest(TestCase):
    setUp, tearDown = _com_modificados, tpa.ProjurisApiTest.tearDown

    def _cli(self, srv):
        return api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)

    def test_dia_de_semana_so_os_modificados(self):
        regs = _tabela()
        _base(regs)
        srv = _Modif(regs)
        with mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}), \
                mock.patch.object(api, "DIAS_RELEITURA_INTEIRA", ()):
            r = api.releitura(cliente=self._cli(srv))
        self.assertEqual(list(r), ["garantia (modificados)"])
        self.assertTrue(r["garantia (modificados)"]["completo"], r)

    def test_erro_nos_modificados_nao_segura_a_busca(self):
        regs = _tabela()
        _base(regs)
        from motor.tests_projuris_api import _Servidor

        class SoPorId(_Servidor):  # a leitura por ID funciona; a por modificação dá erro de rede
            def __call__(s, req, timeout=None, context=None):
                if b"ULTIMA_MODIFICACAO" in req.data:
                    raise api.FalhaApi("HTTP 503")
                return super().__call__(req, timeout, context)
        with mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}):
            c = api.atualizar_antes_do_motor(cliente=self._cli(SoPorId(list(range(1, 331)))))
        self.assertIn(c.resultado, ("atualizada", "sem_mudanca"), c.detalhe)
        self.assertIn("erro", c.detalhe["servicos"]["garantia (modificados)"])

    def test_em_dia_vale_a_passada_ou_a_releitura_inteira(self):
        from motor import projuris_api_motor as pm
        with self.assertRaises(pm.SemDados):
            pm.em_dia("garantia")
        md._gravar_estado("garantia", {"marca": _t(1), "completa_em": "2026-12-18T03:10:00",
                                       "cobre_desde": "2026-12-08 00:00:00"})
        # a passada sozinha, sem base inteira em que emendar (releitura antes dela ou carga da extração): não vale
        with self.assertRaises(pm.SemDados):
            pm.em_dia("garantia")
        with mock.patch.object(pm, "releitura_feita", return_value="2026-12-12"):
            self.assertEqual(pm.em_dia("garantia"), "2026-12-18")  # emendada numa releitura inteira de antes
        md._gravar_estado("garantia", {"marca": _t(1), "completa_em": "2026-12-18T03:10:00",
                                       "cobre_desde": "2026-12-14 00:00:00"})
        with mock.patch.object(pm, "releitura_feita", return_value="2026-12-12"):
            self.assertEqual(pm.em_dia("garantia"), "2026-12-12")  # a passada começou depois: só a releitura


class ConferenciasDoFimTest(ModificadosTest):
    """Achados da auditoria de 18/12: fim só com o total; sem mudança não regrava; chegada sem buraco."""
    test_traz_as_mudancas_e_anda_a_marca = test_primeira_passada_vai_dez_dias_para_tras = None
    test_passada_interrompida_continua_e_nao_pula = test_mudanca_e_exclusao_durante_a_leitura = None
    test_palpite_do_bloco_sem_data_poupa_chamadas = test_fora_de_ordem_para = None

    def test_pagina_curta_no_meio_nao_anda_a_marca(self):
        regs = _tabela(n_com=300)
        _base(regs)

        class Curta(_Modif):
            def __call__(s, req, timeout=None, context=None):
                corpo = req.data.decode("utf-8")
                if "<limit>50</limit>" in corpo and int(re.search(r"<start>(\d+)</start>", corpo).group(1)) > 100:
                    s.regs = {i: v for i, v in s.regs.items()}  # nada muda: só a resposta vem curta
                    x = s.ordem()[130:140]
                    body = "".join(f"<garantia-response><id-processo-garantia>{i}</id-processo-garantia>"
                                   f"<ultima-modificacao>{s.regs[i][0]}</ultima-modificacao><valor>1</valor>"
                                   f"<total>{len(s.regs)}</total></garantia-response>" for i in x)
                    return io.BytesIO(_resp(f"<ns:LazyListaResponse>{body}</ns:LazyListaResponse>"))
                return super().__call__(req, timeout, context)
        md._gravar_estado("garantia", {"marca": _t(290)})
        r = md.buscar(self._cli(Curta(regs)), "garantia")
        self.assertFalse(r["completo"], r)
        self.assertIn("página curta", r["aviso"])
        self.assertEqual(md.estado()["garantia"]["marca"], _t(290))
        self.assertIsNone(md.em_dia("garantia"))

    def test_sem_mudanca_nao_regrava_a_base(self):
        regs = _tabela()
        _base(regs)
        md.buscar(self._cli(_Modif(regs)), "garantia")
        antes = api.arq_base("garantia").stat().st_mtime_ns
        r = md.buscar(self._cli(_Modif(regs)), "garantia")
        self.assertTrue(r["completo"], r)
        self.assertEqual(r["mudados"], 0)
        self.assertEqual(api.arq_base("garantia").stat().st_mtime_ns, antes)

    def test_tabela_sem_datas_fica_de_fora(self):
        api._gravar("garantia", pd.DataFrame({"id-processo-garantia": ["1"], "valor": ["1"]}).astype("string"))
        self.assertIsNone(md.buscar(self._cli(_Modif({1: (None, 1)})), "garantia"))


class RegrasDaMadrugadaTest(TestCase):
    setUp, tearDown = _com_modificados, tpa.ProjurisApiTest.tearDown

    def _cli(self, srv):
        return api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)

    def test_processo_incompleto_nao_segura_a_madrugada(self):
        _base(_tabela())
        api._gravar("processo", pd.DataFrame({"id-processo": ["1"], "ultima-modificacao": [_t(1)]}).astype("string"))

        class Srv(_Modif):
            def __call__(s, req, timeout=None, context=None):
                if "ProcessoWS" in req.full_url and b"LazyLista" in req.data:
                    raise api.DadosInconsistentes("processo: fora de ordem")
                return super().__call__(req, timeout, context)
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "processo")}), \
                mock.patch.object(api, "DIAS_RELEITURA_INTEIRA", ()):
            c = api.reler_e_registrar(cliente=self._cli(Srv(_tabela())), prazo_s=600)
        self.assertEqual(c.resultado, "atualizada", c.detalhe)
        self.assertIn("erro", c.detalhe["servicos"]["processo (modificados)"])

    def test_pedido_pelo_nome_nao_le_os_processos(self):
        _base(_tabela())
        api._gravar("processo", pd.DataFrame({"id-processo": ["1"], "ultima-modificacao": [_t(1)]}).astype("string"))
        srv = _Modif(_tabela())
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "processo")}), \
                mock.patch.object(api, "releitura", wraps=api.releitura):
            r = api.releitura(["garantia"], cliente=self._cli(srv), inteira=False)
        self.assertNotIn("processo (modificados)", r)

    def test_processo_so_com_com_processo(self):
        _base(_tabela())
        api._gravar("processo", pd.DataFrame({"id-processo": ["1"], "ultima-modificacao": [_t(1)]}).astype("string"))
        for com, esperado in ((False, ["garantia"]), (True, ["garantia", "processo"])):
            vistos = []
            with mock.patch.object(md, "buscar", side_effect=lambda cli, s, **k: vistos.append(s) or None):
                # 'processo' na lista (como _com_base() a devolve): só entra com com_processo
                api._modificados(None, ["garantia", "processo"], {}, None, None, com_processo=com)
            self.assertEqual(vistos, esperado)

    def test_financeiro_exige_releitura_inteira_recente(self):
        from motor import projuris_api_motor as pm
        md._gravar_estado("garantia", {"marca": _t(1), "completa_em": dt.datetime.now().isoformat(),
                                       "cobre_desde": "2000-01-01 00:00:00"})
        with mock.patch.object(pm, "releitura_feita", return_value="2026-12-01"), \
                mock.patch.object(pm, "inteira_completa", return_value="2026-12-01"):
            with self.assertRaises(pm.SemDados):
                pm.em_dia("garantia", inteira_ate=9)  # inteira velha e sem o atalho da carga: os apagados não saem
            self.assertEqual(pm.em_dia("garantia"), dt.date.today().isoformat())


class AuditoriaDoisTest(ModificadosTest):
    """Achados da 2ª auditoria de 18/12: galope do palpite, data no futuro, colunas da carga, NA, frescor."""
    test_traz_as_mudancas_e_anda_a_marca = test_primeira_passada_vai_dez_dias_para_tras = None
    test_passada_interrompida_continua_e_nao_pula = test_mudanca_e_exclusao_durante_a_leitura = None
    test_palpite_do_bloco_sem_data_poupa_chamadas = test_fora_de_ordem_para = None

    def _um(self, srv):
        return len([p for p in srv.pedidos if "<limit>1</limit>" in p])

    def test_palpite_que_cresceu_galopa(self):
        regs = _tabela(n_sem=40, n_com=2000)
        cli = self._cli(_Modif(regs))
        for palpite in (37, 45, 40):
            srv = _Modif(regs)
            cli = self._cli(srv)
            self.assertEqual(md._inicio_das_datas(cli, "garantia", len(regs), palpite), 40)
            self.assertLessEqual(self._um(srv), 9, palpite)  # a binária inteira seriam ~12

    def test_data_no_futuro_nao_vira_marca(self):
        regs = _tabela()
        _base(regs)
        regs[99999] = ((dt.datetime.now() + dt.timedelta(days=400)).strftime("%Y-%m-%d %H:%M:%S"), 7)
        r = md.buscar(self._cli(_Modif(regs)), "garantia")
        self.assertTrue(r["completo"], r)
        self.assertEqual(r.get("datas_no_futuro"), 1)
        self.assertLessEqual(md.estado()["garantia"]["marca"],
                             (dt.datetime.now() + md.FOLGA).strftime("%Y-%m-%d %H:%M:%S"))

    def test_coluna_da_carga_fica(self):
        regs = _tabela()
        api._gravar("garantia", pd.DataFrame([{"id-processo-garantia": str(i), "ultima-modificacao": t or "",
                                               "valor": str(v), "so_da_carga": f"c{i}"} for i, (t, v) in regs.items()]
                                             ).astype("string"))
        srv = _Modif(regs)
        alvo = sorted(i for i, (t, _) in regs.items() if t)[-1]
        srv.modificar(alvo, 0.5, 999)
        md.buscar(self._cli(srv), "garantia")
        b = api.carregar("garantia").set_index("id-processo-garantia")
        self.assertEqual(b.loc[str(alvo), "valor"], "999")
        self.assertEqual(b.loc[str(alvo), "so_da_carga"], f"c{alvo}")

    def test_ts_com_na(self):
        self.assertEqual(md._ts(pd.NA), "")
        self.assertEqual(md._ts(None), "")
        self.assertEqual(md._ts("2026-12-18 02:27:06.0"), "2026-12-18 02:27:06")

    def test_em_dia_e_o_dia_em_que_a_passada_comecou(self):
        md._gravar_estado("garantia", {"marca": _t(1), "completa_em": "2026-12-18T02:00:00",
                                       "iniciada_em": "2026-12-17T03:00:00"})
        self.assertEqual(md.em_dia("garantia"), "2026-12-17")


class AuditoriaTresTest(ModificadosTest):
    """Achados da 3ª auditoria de 18/12: cadastro durante a procura, continuação que não emenda, campo esvaziado."""
    test_traz_as_mudancas_e_anda_a_marca = test_primeira_passada_vai_dez_dias_para_tras = None
    test_passada_interrompida_continua_e_nao_pula = test_mudanca_e_exclusao_durante_a_leitura = None
    test_palpite_do_bloco_sem_data_poupa_chamadas = test_fora_de_ordem_para = None

    def test_cadastro_durante_a_procura_nao_e_erro(self):
        regs = _tabela()
        _base(regs)
        class Cadastro(_Modif):  # depois da procura (chamadas de 1), na 1ª página de 50 entra um cadastro sem data
            def __call__(s, req, timeout=None, context=None):
                if b"<limit>50</limit>" in req.data and 10 ** 6 not in s.regs:
                    s.regs[10 ** 6] = (None, 1)
                return super().__call__(req, timeout, context)
        srv = Cadastro(regs)
        r = md.buscar(self._cli(srv), "garantia")
        self.assertTrue(r["completo"], r)
        self.assertNotIn("erro", r)

    def test_continuacao_com_exclusoes_recua_e_emenda(self):
        regs = _tabela(n_com=600)
        _base(regs)
        srv = _Modif(regs)
        md._gravar_estado("garantia", {"marca": _t(590)})
        r1 = md.buscar(self._cli(srv), "garantia", max_paginas=3)
        self.assertFalse(r1["completo"])
        lidos1 = r1["lidos"]
        # entre uma vez e outra, 20 registros já lidos somem: a lista sobe 20 posições
        ordem = srv.ordem()
        for i in ordem[30:50]:
            del srv.regs[i]
        vistos = []
        orig = md._pagina

        def pag(cli, s, start, limite=None):
            regs_ = orig(cli, s, start, limite)
            if limite is None:
                vistos.extend(x["id-processo-garantia"] for x in regs_)
            return regs_
        with mock.patch.object(md, "_pagina", side_effect=pag):
            r2 = md.buscar(self._cli(srv), "garantia")
        self.assertTrue(r2["completo"], r2)
        faltam = {str(i) for i, (t, _) in srv.regs.items() if t and t >= _t(589)} - set(vistos)
        lidos_antes = {str(i) for i in ordem[30:30 + 3 * 50]}
        self.assertFalse(faltam - lidos_antes, (lidos1, sorted(faltam - lidos_antes)[:5]))

    def test_campo_esvaziado_num_lote_pequeno_fica_vazio(self):
        regs = _tabela()
        api._gravar("garantia", pd.DataFrame([{"id-processo-garantia": str(i), "ultima-modificacao": t or "",
                                               "valor": str(v), "so_da_carga": "c"} for i, (t, v) in regs.items()]
                                             ).astype("string"))
        md.buscar(self._cli(_Modif(regs)), "garantia")  # 1ª passada: aprende as colunas que a API devolve
        self.assertIn("valor", md.estado()["garantia"]["colunas_api"])

        class SemValor(_Modif):  # o WS omite o elemento vazio
            def __call__(s, req, timeout=None, context=None):
                r = super().__call__(req, timeout, context)
                corpo = r.getvalue().decode("utf-8")
                return io.BytesIO(re.sub(r"<valor>X</valor>", "", corpo).encode("utf-8"))
        srv = SemValor(regs)
        alvo = max(i for i, (t, _) in regs.items() if t)
        srv.regs[alvo] = (_t(0.2), "X")
        md.buscar(self._cli(srv), "garantia")
        b = api.carregar("garantia").set_index("id-processo-garantia")
        self.assertTrue(pd.isna(b.loc[str(alvo), "valor"]), b.loc[str(alvo)].to_dict())
        self.assertEqual(b.loc[str(alvo), "so_da_carga"], "c")

    def test_leitura_inteira_nao_passa_antes_pelas_modificacoes(self):
        _base(_tabela())
        vistos = []
        with mock.patch.object(md, "buscar", side_effect=lambda cli, s, **k: vistos.append(s) or None), \
                mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}), \
                mock.patch.object(api, "_linhas", return_value=1):
            try:
                api.releitura(["garantia"], cliente=self._cli(_Modif(_tabela())), prazo_s=1, inteira=True)
            except Exception:
                pass  # a leitura inteira com o falso de modificações não importa aqui
        self.assertEqual(vistos, [])


class AuditoriaQuatroTest(ModificadosTest):
    """4ª auditoria e o pedido de 18/12: emenda por ID entre páginas; em dia desde a carga da extração."""
    test_traz_as_mudancas_e_anda_a_marca = test_primeira_passada_vai_dez_dias_para_tras = None
    test_passada_interrompida_continua_e_nao_pula = test_mudanca_e_exclusao_durante_a_leitura = None
    test_palpite_do_bloco_sem_data_poupa_chamadas = test_fora_de_ordem_para = None

    def test_exclusoes_entre_paginas_recua(self):
        regs = _tabela(n_com=400)
        _base(regs)
        vez = []

        def mudar(srv, start):  # antes da 3ª página de 50, somem 12 registros já lidos (a lista sobe 12)
            grandes = [x for x in srv.pedidos if "<limit>50</limit>" in x]
            if len(grandes) == 3 and not vez:
                vez.append(1)
                for i in srv.ordem()[40:52]:
                    del srv.regs[i]
        srv = _Modif(regs, mudar)
        md._gravar_estado("garantia", {"marca": _t(390)})
        vistos = []
        orig = md._pagina

        def pag(cli, s, start, limite=None):
            r = orig(cli, s, start, limite)
            if limite is None:
                vistos.extend(x["id-processo-garantia"] for x in r)
            return r
        with mock.patch.object(md, "_pagina", side_effect=pag):
            r = md.buscar(self._cli(srv), "garantia")
        self.assertTrue(r["completo"], r)
        faltam = {str(i) for i, (t, _) in srv.regs.items() if t and t >= _t(389)} - set(vistos)
        self.assertEqual(faltam, set())

    def _carga(self, ini):
        with mock.patch.object(md, "inicio_da_carga", return_value=ini), \
                mock.patch.object(md, "_arquivos_da_carga", return_value=[]):
            md.registrar_carga("garantia")
        return mock.patch.object(md, "_arquivos_da_carga", return_value=[])

    def test_em_dia_desde_a_carga(self):
        from motor import projuris_api_motor as pm

        def nunca(s):
            raise pm.SemDados("sem releitura")
        regs = _tabela()
        _base(regs)
        with self._carga(_t(200)[:19]), mock.patch.object(pm, "releitura_feita", side_effect=nunca), \
                mock.patch.object(pm, "inteira_completa", return_value=None):
            self.assertIsNone(md.em_dia_desde_a_carga("garantia"))  # ainda sem passada
            e = md.estado()["garantia"]
            md._gravar_estado("garantia", {**e, "marca": _t(300)})  # a 1ª passada vai até antes da carga
            r = md.buscar(self._cli(_Modif(regs)), "garantia")
            self.assertTrue(r["completo"])
            self.assertTrue(md.estado()["garantia"]["total_confere"])
            self.assertEqual(md.em_dia_desde_a_carga("garantia"), dt.date.today().isoformat())
            self.assertEqual(pm.em_dia("garantia", inteira_ate=9), dt.date.today().isoformat())
            # a passada seguinte emenda: continua valendo desde a carga
            md.buscar(self._cli(_Modif(regs)), "garantia")
            self.assertEqual(md.em_dia_desde_a_carga("garantia"), dt.date.today().isoformat())
            # apagado no ProJuris: sai da base (achado por bissecção) e continua valendo
            menos = dict(regs)
            del menos[max(menos)]
            md.buscar(self._cli(_Modif(menos)), "garantia")
            self.assertTrue(md.estado()["garantia"]["total_confere"])
            self.assertEqual(len(api.carregar("garantia")), len(menos))
            self.assertIsNotNone(md.em_dia_desde_a_carga("garantia"))
            # lá tem um registro abaixo do maior ID que falta aqui (tirar não resolve): não vale mais
            b = api.carregar("garantia")
            api._gravar("garantia", b[b["id-processo-garantia"] != "77"].reset_index(drop=True))
            md.buscar(self._cli(_Modif(menos)), "garantia")
            self.assertFalse(md.estado()["garantia"]["total_confere"])
            self.assertIsNone(md.em_dia_desde_a_carga("garantia"))
            with self.assertRaises(pm.SemDados):
                pm.em_dia("garantia", inteira_ate=9)

    def test_passadas_que_comecaram_depois_da_carga_nao_valem(self):
        regs = _tabela()
        _base(regs)
        with self._carga(_t(200)[:19]):
            e = md.estado()["garantia"]
            md._gravar_estado("garantia", {**e, "marca": _t(50)})  # vai só até ~2 dias atrás; a carga, 8 dias
            md.buscar(self._cli(_Modif(regs)), "garantia")
            self.assertTrue(md.estado()["garantia"]["total_confere"])
            self.assertIsNone(md.em_dia_desde_a_carga("garantia"))
        with self._carga(None):  # sem a extração completa registrada
            self.assertIsNone(md.em_dia_desde_a_carga("garantia"))

    def test_extracao_refeita_nao_vale(self):
        regs = _tabela()
        _base(regs)
        with self._carga(_t(200)[:19]):
            e = md.estado()["garantia"]
            md._gravar_estado("garantia", {**e, "marca": _t(300)})
            md.buscar(self._cli(_Modif(regs)), "garantia")
            self.assertEqual(md.em_dia_desde_a_carga("garantia"), dt.date.today().isoformat())
        with mock.patch.object(md, "_identidade", return_value=[["garantia.csv", 1, 2]]):
            self.assertIsNone(md.em_dia_desde_a_carga("garantia"))

    def test_empate_de_datas_na_divisa_le_o_grupo_inteiro(self):
        regs = _tabela(n_com=300)
        for j in range(60, 90):  # 30 registros com o mesmo segundo, atravessando a divisa das páginas
            regs[30 + j] = (_t(129.5), 30 + j)
        _base(regs)
        md._gravar_estado("garantia", {"marca": _t(290)})

        class Instavel(_Modif):  # dentro do empate, a ordem muda a cada chamada
            def ordem(s):
                o = super().ordem()
                s.n = getattr(s, "n", 0) + 1
                grupo = [i for i in o if s.regs[i][0] == _t(129.5)]
                if s.n % 2:
                    grupo = grupo[::-1]
                it = iter(grupo)
                return [next(it) if s.regs[i][0] == _t(129.5) else i for i in o]
        vistos = []
        orig = md._pagina

        def pag(cli, s_, start, limite=None):
            r = orig(cli, s_, start, limite)
            if limite is None:
                vistos.extend(x["id-processo-garantia"] for x in r)
            return r
        with mock.patch.object(md, "_pagina", side_effect=pag):
            r = md.buscar(self._cli(Instavel(regs)), "garantia")
        self.assertTrue(r["completo"], r)
        grupo = {str(i) for i, (t, _) in regs.items() if t == _t(129.5)}
        self.assertEqual(grupo - set(vistos), set())


class AuditoriaSeisTest(ModificadosTest):
    """6ª auditoria de 18/12: amostra de posições, reimportação, empate grande na emenda com a inteira, sem data."""
    test_traz_as_mudancas_e_anda_a_marca = test_primeira_passada_vai_dez_dias_para_tras = None
    test_passada_interrompida_continua_e_nao_pula = test_mudanca_e_exclusao_durante_a_leitura = None
    test_palpite_do_bloco_sem_data_poupa_chamadas = test_fora_de_ordem_para = None

    def test_amostra_pega_exclusao_durante_a_extracao(self):
        regs = _tabela()
        ordem = sorted(regs)
        d, m = ordem[50], ordem[250]  # D lido e apagado lá quando a extração estava em M: M ficou de fora daqui
        la = {i: v for i, v in regs.items() if i != d}
        _base({i: v for i, v in regs.items() if i != m})
        n, ok = md._posicao_confere(self._cli(_Modif(la)), "garantia")
        self.assertTrue(ok)  # a contagem até o maior ID não muda: a posição n-1 não vê
        self.assertFalse(md._amostra_confere(self._cli(_Modif(la)), "garantia"))
        _base(regs)
        self.assertTrue(md._amostra_confere(self._cli(_Modif(regs)), "garantia"))

    def test_reimportacao_nao_registra_carga(self):
        md._gravar_estado("garantia", {"marca": _t(5), "cobre_desde": _t(100)[:19]})
        with mock.patch.object(md, "inicio_da_carga", return_value=_t(50)[:19]):
            md.registrar_carga("garantia")
        e = md.estado()["garantia"]
        self.assertEqual(e["marca"], _t(5))
        self.assertNotIn("carga_desde", e)

    def test_pagina_so_com_sem_data_nao_quebra(self):
        regs = _tabela(n_sem=30)
        _base(regs)

        class Muitos(_Modif):  # depois da procura, entram 60 cadastros sem data
            def __call__(s, req, timeout=None, context=None):
                if b"<limit>50</limit>" in req.data and 10 ** 6 not in s.regs:
                    for j in range(60):
                        s.regs[10 ** 6 + j] = (None, 1)
                return super().__call__(req, timeout, context)
        r = md.buscar(self._cli(Muitos(regs)), "garantia", max_paginas=50)
        self.assertNotIn("erro", r)

    def test_incerta_depois_da_inteira_nao_emenda(self):
        from motor import projuris_api_motor as pm
        md._gravar_estado("garantia", {"marca": _t(1), "completa_em": dt.datetime.now().isoformat(),
                                       "cobre_desde": "2026-12-01 00:00:00", "incerta": True,
                                       "incerta_em": "2026-12-15"})
        with mock.patch.object(pm, "releitura_feita", return_value="2026-12-12"):
            self.assertEqual(pm.em_dia("garantia"), "2026-12-12")
        with mock.patch.object(pm, "releitura_feita", return_value="2026-12-16"):
            self.assertEqual(pm.em_dia("garantia"), dt.date.today().isoformat())


class AuditoriaSeteTest(ModificadosTest):
    """7ª auditoria de 18/12: a amostra respeita o prazo e não se repete à toa; a incerteza mais recente vale."""
    test_traz_as_mudancas_e_anda_a_marca = test_primeira_passada_vai_dez_dias_para_tras = None
    test_passada_interrompida_continua_e_nao_pula = test_mudanca_e_exclusao_durante_a_leitura = None
    test_palpite_do_bloco_sem_data_poupa_chamadas = test_fora_de_ordem_para = None

    def test_amostra_sem_tempo_fica_para_depois(self):
        regs = _tabela()
        _base(regs)
        self.assertIsNone(md._amostra_confere(self._cli(_Modif(regs)), "garantia", prazo_fim=0))
        with mock.patch.object(md, "inicio_da_carga", return_value=_t(200)[:19]), \
                mock.patch.object(md, "_arquivos_da_carga", return_value=[]):
            md.registrar_carga("garantia")
            e = md.estado()["garantia"]
            md._gravar_estado("garantia", {**e, "marca": _t(300)})
            with mock.patch.object(md, "_amostra_confere", return_value=None) as am:
                md.buscar(self._cli(_Modif(regs)), "garantia")
            self.assertEqual(am.call_count, 1)
            self.assertIsNone(md.estado()["garantia"]["amostra_ok"])  # não tentada: tenta de novo
            with mock.patch.object(md, "_amostra_confere", return_value=False) as am:
                md.buscar(self._cli(_Modif(regs)), "garantia")
            self.assertFalse(md.estado()["garantia"]["amostra_ok"])
            with mock.patch.object(md, "_amostra_confere", return_value=True) as am:
                md.buscar(self._cli(_Modif(regs)), "garantia")
            self.assertEqual(am.call_count, 0)  # já conferida (não confere): não repete; o atalho fica desligado
            self.assertIsNone(md.em_dia_desde_a_carga("garantia"))

    def test_amostra_nao_roda_sem_a_carga(self):
        regs = _tabela()
        _base(regs)
        with mock.patch.object(md, "_amostra_confere") as am:
            md.buscar(self._cli(_Modif(regs)), "garantia")
        self.assertEqual(am.call_count, 0)

    def test_processo_nao_tem_atalho(self):
        self.assertIsNone(md.inicio_da_carga("processo"))


class AuditoriaOitoTest(TestCase):
    """8ª auditoria de 18/12: falha dos eventos (opcional) não segura as passadas das tabelas do motor."""
    setUp, tearDown = _com_modificados, tpa.ProjurisApiTest.tearDown

    def test_eventos_quebrados_nao_seguram_os_modificados(self):
        from motor import projuris_api_eventos as ev
        _base(_tabela())
        vistos = []
        with mock.patch.object(md, "buscar", side_effect=lambda cli, s, **k: vistos.append(s) or None), \
                mock.patch.object(ev, "tem_base", return_value=True), \
                mock.patch.object(ev, "buscar_novos", side_effect=api.DadosInconsistentes("evento: não emendou")), \
                mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "evento")}):
            r = api.incremental(cliente=api.Cliente("https://projuris.invalido/ws", USU, SEN,
                                                    abrir=_Modif(_tabela()), dormir=lambda s: None))
        self.assertEqual(vistos, ["garantia"])
        self.assertIn("erro", r["evento"])


class AuditoriaNoveTest(AuditoriaSeteTest):
    """9ª auditoria de 18/12: resposta vazia na amostra não decide; erro dos eventos não apaga a madrugada."""
    test_amostra_sem_tempo_fica_para_depois = test_amostra_nao_roda_sem_a_carga = test_processo_nao_tem_atalho = None

    def test_amostra_com_resposta_vazia_nao_decide(self):
        regs = _tabela()
        _base(regs)

        class Vazia(_Modif):
            def __call__(s, req, timeout=None, context=None):
                if b"<dir>ASC</dir>" in req.data:
                    return io.BytesIO(_resp("<soapenv:Fault><faultstring>Consulta não retornou registros."
                                            "</faultstring></soapenv:Fault>"))
                return super().__call__(req, timeout, context)
        self.assertIsNone(md._amostra_confere(self._cli(Vazia(regs)), "garantia"))

    def test_erro_dos_eventos_na_madrugada_fica_com_eles(self):
        from motor import projuris_api_eventos as ev
        _base(_tabela())
        with mock.patch.object(md, "buscar", side_effect=lambda cli, s, **k: {"lidos": 0, "completo": True}), \
                mock.patch.object(ev, "tem_base", return_value=True), \
                mock.patch.object(ev, "reler_janela", side_effect=OSError("disco cheio")), \
                mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "evento")}):
            r = api.releitura(cliente=self._cli(_Modif(_tabela())), inteira=False)
        self.assertIn("garantia (modificados)", r)
        self.assertIn("disco cheio", r["evento"]["erro"])


class ApagadosTest(ModificadosTest):
    """18/12: registros apagados no ProJuris depois da extração saem da base (achados por bissecção nas posições)."""
    test_traz_as_mudancas_e_anda_a_marca = test_primeira_passada_vai_dez_dias_para_tras = None
    test_passada_interrompida_continua_e_nao_pula = test_mudanca_e_exclusao_durante_a_leitura = None
    test_palpite_do_bloco_sem_data_poupa_chamadas = test_fora_de_ordem_para = None

    def _sem(self, regs, *ids):
        return _Modif({i: v for i, v in regs.items() if i not in ids})

    def test_acha_os_apagados(self):
        regs = _tabela()
        _base(regs)
        srv = self._sem(regs, 3, 37, 38, 200, 330)
        self.assertEqual(md._achar_apagados(self._cli(srv), "garantia"), [3, 37, 38, 200, 330])
        self.assertLess(len(srv.pedidos), 5 * 2 * 10 + 10)  # bissecção, não leitura inteira
        self.assertEqual(md._achar_apagados(self._cli(_Modif(regs)), "garantia"), [])

    def test_nao_conclui_quando_falta_aqui_ou_sao_muitos(self):
        regs = _tabela()
        _base({i: v for i, v in regs.items() if i != 50})  # lá tem o 50, aqui não: tirar não resolve
        self.assertIsNone(md._achar_apagados(self._cli(_Modif(regs)), "garantia"))
        _base(regs)
        self.assertIsNone(md._achar_apagados(self._cli(self._sem(regs, *range(100, 110))), "garantia", max_apagados=5))
        self.assertIsNone(md._achar_apagados(self._cli(self._sem(regs, 7)), "garantia", prazo_fim=0))

    def test_passada_tira_os_apagados_e_guarda_a_parte(self):
        regs = _tabela()
        _base(regs)
        with mock.patch.object(md, "inicio_da_carga", return_value=_t(200)[:19]), \
                mock.patch.object(md, "_arquivos_da_carga", return_value=[]):
            md.registrar_carga("garantia")
            md._gravar_estado("garantia", {**md.estado()["garantia"], "marca": _t(300)})
            with mock.patch.object(md, "_amostra_confere", return_value=True):
                md.buscar(self._cli(self._sem(regs, 12, 90)), "garantia")
            e = md.estado()["garantia"]
            self.assertTrue(e["total_confere"])
            self.assertEqual(e["apagados_tirados"], 2)
            self.assertEqual(len(api.carregar("garantia")), 328)
            guardados = pd.concat(pd.read_parquet(a) for a in (api.pasta() / "apagados").glob("garantia_*.parquet"))
            self.assertEqual(sorted(guardados["id-processo-garantia"].astype(int)), [12, 90])
            self.assertIsNotNone(md.em_dia_desde_a_carga("garantia"))

    def test_busca_de_hora_em_hora_nao_procura(self):
        regs = _tabela()
        _base(regs)
        with mock.patch.object(md, "inicio_da_carga", return_value=_t(200)[:19]), \
                mock.patch.object(md, "_arquivos_da_carga", return_value=[]):
            md.registrar_carga("garantia")
            md._gravar_estado("garantia", {**md.estado()["garantia"], "marca": _t(300)})
            with mock.patch.object(md, "_achar_apagados") as ach:
                md.buscar(self._cli(self._sem(regs, 12)), "garantia", com_amostra=False)
            self.assertEqual(ach.call_count, 0)
            self.assertFalse(md.estado()["garantia"]["total_confere"])


class ApagadosAuditoriaTest(ApagadosTest):
    """Auditoria de 18/12: resposta vazia por engano e registro apagado no meio da busca não tiram registro vivo."""
    test_acha_os_apagados = test_nao_conclui_quando_falta_aqui_ou_sao_muitos = None
    test_passada_tira_os_apagados_e_guarda_a_parte = test_busca_de_hora_em_hora_nao_procura = None

    def test_vazio_por_engano_nao_tira_nada(self):
        regs = _tabela()
        _base(regs)

        class Vazio(_Modif):
            def __call__(s, req, timeout=None, context=None):
                m = re.search(rb"<start>(\d+)</start>", req.data)
                if b"<dir>ASC</dir>" in req.data and m and int(m.group(1)) >= 320:
                    s.vazios = getattr(s, "vazios", 0) + 1
                    if s.vazios <= 3:  # as primeiras leituras do fim vêm vazias; a confirmação já vem certa
                        return io.BytesIO(_resp("<soapenv:Fault><faultstring>Consulta não retornou registros."
                                                "</faultstring></soapenv:Fault>"))
                return super().__call__(req, timeout, context)
        srv = Vazio(regs)
        self.assertIn(md._achar_apagados(self._cli(srv), "garantia"), (None, []))  # nunca tira o maior ID, que existe
        self.assertGreater(srv.vazios, 0)

    def test_apagado_no_meio_da_busca_nao_tira_o_vizinho(self):
        regs = _tabela()
        _base(regs)

        class Muda(_Modif):
            def __call__(s, req, timeout=None, context=None):
                s.n = getattr(s, "n", 0) + 1
                if s.n == 4:
                    s.regs.pop(20, None)  # apagado lá depois das primeiras leituras (a base ainda tem o 20)
                return super().__call__(req, timeout, context)
        r = md._achar_apagados(self._cli(Muda({i: v for i, v in regs.items() if i != 250})), "garantia")
        self.assertTrue(r is None or (set(r) <= {20, 250}), r)  # nunca um vivo


class ApagadosPisoTest(ApagadosTest):
    """Auditoria 2 de 18/12: com mais apagados lá do que o máximo pelo total, desiste logo (não gasta a madrugada)."""
    test_acha_os_apagados = test_nao_conclui_quando_falta_aqui_ou_sao_muitos = None
    test_passada_tira_os_apagados_e_guarda_a_parte = test_busca_de_hora_em_hora_nao_procura = None

    def test_desiste_pelo_total_sem_bisseccao(self):
        regs = _tabela()
        _base(regs)
        srv = _Modif({i: v for i, v in regs.items() if i % 10})  # 10% apagados lá, bem acima do máximo
        self.assertIsNone(md._achar_apagados(self._cli(srv), "garantia", max_apagados=5))
        self.assertLessEqual(len(srv.pedidos), 2)

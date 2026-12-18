"""Requisições pela API do ProJuris: carga, busca pelo filtro de modificação, conversão sobre os relatórios e conferência.
Sem rede e só com dados inventados."""
import datetime as dt
from pathlib import Path
from unittest import mock

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from django.test import SimpleTestCase, TestCase

from motor import projuris_api as api
from motor import projuris_api_modificados as md
from motor import projuris_api_motor as pm
from motor import projuris_api_requisicoes as rq
from motor import tests_projuris_api as tpa
from motor.tests_projuris_api_modificados import _com_modificados

HOJE = dt.date.today()
REL = HOJE - dt.timedelta(days=3)  # o relatório foi tirado neste dia
VESPERA = REL - dt.timedelta(days=1)
DESDE = f"{VESPERA} 00:00:00"
MOV, FIN, TIPO = "RESULTADOS - MOVIMENTAÇÃO FINANCEIRA", "FINANCEIRO - FLUXO NORMAL", "JUDICIALIZAÇÃO - DILIGÊNCIA"


def _reg(n, cad=VESPERA, status="A", tipo=FIN, **k):
    r = {"id-requisicao": str(n), "numero-requisicao": str(n), "ultima-modificacao": f"{REL} 12:00:{n % 60:02d}",
         "data-cadastro": f"{cad} 09:30:00", "status": status, "id-tipo-requisicao-titulo": tipo, "titulo": f"T{n}",
         "instrucao": f"detalhe {n}", "pasta-detail": f"P{n}", "id-processo-req-num-des-atu": f"{n:07d}-1",
         "data-historico-atual-rule": f"{REL} 15:00:00", "valor": f"{n}.5", "valor-ordem-mf": f"{n}.25",
         "id-obrigacao-custom-nome": "ACORDO", "contarazao": "11", "nr-documento": str(n), "data-efetiva": f"{cad}",
         "data-lanca-financ": ""}
    r.update({a.replace("_", "-"): v for a, v in k.items()})
    return r


def _relatorio(pasta, tabela, regs, dia=REL):
    """Um relatório com as colunas do de/para e mais uma que a API não traz."""
    d = Path(pasta) / "projuris" / tabela
    d.mkdir(parents=True, exist_ok=True)
    esquema = pa.schema([(c, pa.timestamp("us") if c.startswith("data") or c == "ultima_modificacao" else
                          pa.float64() if c.startswith("valor") else pa.string()) for c in rq.TABELAS[tabela]]
                        + [("so_do_relatorio", pa.string())])
    ref = d / f"{dia}.parquet"
    pq.write_table(esquema.empty_table(), ref)
    df = pd.DataFrame(regs).reindex(columns=list(rq.CAMPOS)).fillna("").astype("string")
    x = rq.converter(tabela, ref, df)
    x["so_do_relatorio"] = "fica"
    if tabela == "requisicoes":
        x["historico_atual"] = x["historico_atual"] + " "
    pq.write_table(pa.Table.from_pandas(x[esquema.names], schema=esquema, preserve_index=False), ref)
    return ref


class _Base(TestCase):
    def setUp(self):
        _com_modificados(self)
        self.prontas, self.tmp = self.ext / "prontas", self.ext / "rodada"
        self.tmp.mkdir(parents=True)
        self.velhos = {"requisicoes": [_reg(n, tipo=TIPO) for n in range(1, 41)],
                       "movimentacao_financeira": [_reg(n, tipo=MOV) for n in range(101, 141)],
                       "requisicoes_financeiras": [_reg(n) for n in range(201, 241)]}
        for t, regs in self.velhos.items():
            regs[-1]["data-cadastro"] = f"{REL} 08:00:00"  # o dia em que o relatório foi tirado (pela metade)
            _relatorio(self.prontas, t, regs)

    tearDown = tpa.ProjurisApiTest.tearDown

    def _carregar(self, extra=(), trocar=None, **k):
        regs = {r["id-requisicao"]: r for v in self.velhos.values() for r in v}
        regs.update({r["id-requisicao"]: r for r in extra})
        for n, v in (trocar or {}).items():
            regs[str(n)] = {**regs[str(n)], **v}
        rq.carga_inicial(list(regs.values()), **{"inicio_leitura": f"{HOJE} 00:30:00", "cobre_desde": DESDE, **k})

    def _preparar(self):
        pasta, info = rq.preparar(self.prontas, self.prontas, self.tmp)
        return Path(pasta), info

    def _ler(self, pasta, t):
        return pd.read_parquet(sorted((pasta / "projuris" / t).glob("*.parquet"))[-1]).set_index("numero_requisicao")


class NoMotorTest(_Base):
    def test_muda_a_que_existe_e_acrescenta_as_novas(self):
        self._carregar(trocar={201: {"status": "Z", "valor": "900.00", "data-lanca-financ": str(HOJE)},
                               101: {"status": "R"}, 1: {"status": "X"}},
                       extra=[_reg(500, cad=HOJE, status="X"), _reg(501, cad=HOJE, tipo=MOV),
                              _reg(502, cad=HOJE, tipo=TIPO), _reg(503, cad=HOJE, tipo=TIPO, pasta_detail="")])
        pasta, info = self._preparar()
        self.assertTrue(info["usada"], info)
        self.assertEqual(info["data"], HOJE.isoformat())
        f = self._ler(pasta, "requisicoes_financeiras")
        self.assertEqual((f.status["201"], f.valor["201"], f.so_do_relatorio["201"]), ("FINALIZADA", 900.0, "fica"))
        self.assertEqual(f.data_de_lancamento_sap["201"].date(), HOJE)
        self.assertEqual((f.status["500"], f.tipo_de_pagamento["500"]), ("EXECUTADA", "ACORDO"))
        self.assertTrue(pd.isna(f.so_do_relatorio["500"]))
        self.assertEqual(len(f), 41)  # os tipos que o relatório não traz (MOV, TIPO) não entram
        m = self._ler(pasta, "movimentacao_financeira")
        self.assertEqual((m.status["101"], m.valor_bloqueio["501"], len(m)), ("REPROVADA", 501.25, 41))
        r = self._ler(pasta, "requisicoes")
        self.assertEqual((r.status_2["1"], r.historico_atual["1"][:10]), ("Executada", REL.strftime("%d/%m/%Y")))
        self.assertEqual(r.numero_atual_sem_mascara["502"], "00005021")
        self.assertEqual(len(r), 41)  # a sem pasta fica fora: o relatório é por processo
        self.assertEqual(self._ler(self.prontas, "requisicoes").status_2["1"], "Aguardando aprovação")  # o relatório, intacto

    def test_acento_consertado(self):
        self._carregar(extra=[_reg(501, cad=HOJE, tipo=MOV.encode().decode("latin-1"))])
        pasta, info = self._preparar()
        self.assertIn("501", self._ler(pasta, "movimentacao_financeira").index, info)

    def test_valor_que_nao_bate_fica_o_relatorio_dos_tres(self):
        self._carregar(trocar={n: {"valor": "1"} for n in range(201, 221)})
        pasta, info = self._preparar()
        self.assertFalse(info["usada"])
        self.assertIn("requisicoes_financeiras.valor", info["motivo"])
        self.assertEqual(pasta, self.prontas)
        self.assertFalse((self.tmp / "prontas_api").exists())
        self.assertFalse((self.tmp / "requisicoes_api").exists())

    def test_finalizada_que_volta_atras_nao_passa(self):
        _relatorio(self.prontas, "requisicoes_financeiras", [{**r, "status": "Z"} for r in self.velhos["requisicoes_financeiras"]])
        self._carregar()
        _, info = self._preparar()
        self.assertIn("finalizadas ou canceladas", info["motivo"])

    def test_faltam_cadastradas_na_vespera(self):
        _relatorio(self.prontas, "requisicoes", self.velhos["requisicoes"]
                   + [_reg(n, tipo=TIPO) for n in range(1000, 1060)])
        self._carregar()
        _, info = self._preparar()
        self.assertIn("na API x 99 no relatório", info["motivo"])

    def test_base_que_comeca_depois_da_vespera(self):
        self._carregar(cobre_desde=f"{REL} 00:00:00")
        _, info = self._preparar()
        self.assertIn("depois da véspera", info["motivo"])

    def test_base_parada(self):
        self._carregar(inicio_leitura=f"{HOJE - dt.timedelta(days=4)} 00:00:00")
        _, info = self._preparar()
        self.assertIn("em dia só até", info["motivo"])

    def test_nada_depois_do_dia_da_base_e_a_antiga_que_ganhou_pasta(self):
        ontem = HOJE - dt.timedelta(days=1)
        self._carregar(inicio_leitura=f"{ontem} 12:00:00",
                       extra=[_reg(500, cad=HOJE), _reg(501, cad=ontem), _reg(502, cad=HOJE, tipo=TIPO),
                              _reg(503, cad=VESPERA - dt.timedelta(days=20), tipo=TIPO)])
        pasta, info = self._preparar()
        self.assertEqual(info.get("data"), ontem.isoformat(), info)
        f, r = self._ler(pasta, "requisicoes_financeiras"), self._ler(pasta, "requisicoes")
        self.assertEqual(("500" in f.index, "501" in f.index, "502" in r.index, "503" in r.index),
                         (False, True, False, True))

    def test_sem_base_e_junto_da_pasta_da_api(self):
        self.assertFalse(self._preparar()[1]["usada"])
        self._carregar()
        destino = self.tmp / "prontas_api"
        pm._ligar_arvore(self.prontas, destino)  # outra parte da API já tinha montado a cópia
        with mock.patch.object(rq, "montar", side_effect=OSError("disco")):
            pasta, info = rq.preparar(self.prontas, destino, self.tmp)
        self.assertEqual((pasta, info["usada"]), (destino, False))
        self.assertTrue(destino.exists())  # a cópia das outras partes fica
        pasta, info = rq.preparar(self.prontas, destino, self.tmp)
        self.assertTrue(info["usada"], info)


class BuscaTest(_Base):
    def test_carga_so_uma_vez_e_marca_no_comeco_da_leitura(self):
        self._carregar(extra=[_reg(900, ultima_modificacao=f"{HOJE} 23:59:59")])
        self.assertEqual(md.estado()[rq.S]["marca"], f"{HOJE} 00:30:00")
        with self.assertRaises(api.DadosInconsistentes):
            self._carregar()

    def test_fora_da_releitura_e_sem_total_da_tabela(self):
        self._carregar()
        self.assertTrue(md.pelo_filtro(rq.S))
        self.assertIn(rq.S, api._com_base())
        pagina = mock.Mock(return_value=[])
        novo = _reg(901, cad=HOJE, ultima_modificacao=f"{HOJE} 00:40:00")

        class Cli:
            ultimo_total = 2

            def pagina(self, s, **k):
                pagina(s, **k)
                velha = _reg(1, tipo=TIPO, ultima_modificacao=f"{VESPERA} 00:00:01")
                return [{c: r.get(c, "") for c in rq.CAMPOS} for r in (novo, velha)]
        with mock.patch.object(api, "_renovar_trava"):
            r = md.buscar(Cli(), rq.S, com_amostra=False)
        self.assertTrue(r["completo"], r)
        self.assertEqual(api._linhas(rq.S), 121)
        self.assertTrue(all(c.kwargs.get("mod_desde") for c in pagina.call_args_list))  # nunca a tabela inteira
        self.assertEqual(md.em_dia(rq.S), HOJE.isoformat())


    def test_tempo_proprio_na_busca_e_na_madrugada(self):
        self._carregar()
        prazos = []

        def buscar(cli, s, prazo_fim=None, **k):
            prazos.append(None if prazo_fim is None else prazo_fim - api.time.monotonic())
            return {"mudados": 0, "completo": True, "lidos": 0}
        cli = mock.Mock(ultimo_total=0)
        with mock.patch.object(md, "buscar", buscar), mock.patch.object(api, "_com_base", return_value=[rq.S]), \
                mock.patch.object(api, "_eventos_no_pedido", return_value=False):
            api.incremental(cliente=cli, prazo_s=api.PRAZO_S)
            api.incremental(cliente=cli, prazo_s=45)  # antes de uma rodada: sem tempo a mais
            self.assertGreater(prazos[0], api.PRAZO_PARCIAIS_S - 5)
            self.assertLess(prazos[1], 46)
            r = api.releitura(cliente=cli, inteira=False)
            self.assertTrue(r[rq.S + api.SUFIXO_MODIFICADOS]["completo"])
        with self.assertRaises(api.ApiIndisponivel):
            api.releitura([rq.S], cliente=cli)


class CamposTest(SimpleTestCase):
    def test_o_cliente_guarda_os_campos_usados(self):
        self.assertEqual(set(api.CAMPOS[rq.S]), set(rq.CAMPOS))
        self.assertIn(rq.S, api.OPCIONAIS & api.PARCIAIS & md.FILTRADOS)

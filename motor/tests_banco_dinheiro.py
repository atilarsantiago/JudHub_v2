"""(TestCase, não TransactionTestCase: o registro de auditoria não se apaga, e o PostgreSQL desfaz as tabelas criadas.)
Banco do dinheiro: carga em uma transação, visões, conferência que segura a troca, e (só na máquina, com uma rodada
de verdade montada) carga das bases reais no PostgreSQL com consultas típicas em menos de 1 segundo."""
import datetime as dt
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import pandas as pd
from django.conf import settings
from django.db import connection
from django.test import TestCase

from motor import banco_dinheiro as bd

REAL = os.environ.get("JUDHUB_TESTE_BANCO_REAL")  # pasta "saida" de um banco_dinheiro_montar.py rodado nas bases reais


def _proc(i):  # número montado aqui (não é processo real)
    return f"{i:07d}" + "00" + "2026" + "8" + "06" + "0001"


def _lanc(**k):
    base = {"tipo": "bloqueio", "detalhe_tipo": "", "codigo_motor": "B", "data": dt.date(2026, 3, 2), "mes": "2026-03",
            "valor": 100.0, "natureza": "Cível", "fonte": "banco (movimentação judicial, requisições do ProJuris)", "id_fonte": "d1",
            "numero_lido": _proc(1), "processo_ligado": _proc(1), "pasta_ligada": "11", "camada": 1, "camada_sem_documento": 1,
            "como_ligou": "x", "soma": True, "ainda_sem_pasta": False, "condenacao": False, "valor_liberado": float("nan"), "visao": "banco"}
    base.update(k)
    return base


class BancoDinheiroTest(TestCase):
    def setUp(self):
        raiz = Path(settings.PASTA_DADOS) / "tmp"
        raiz.mkdir(parents=True, exist_ok=True)
        self.p = Path(tempfile.mkdtemp(prefix="teste_banco_", dir=raiz))
        L = pd.DataFrame([
            _lanc(),
            _lanc(tipo="excesso", codigo_motor="e", valor=30.0),
            _lanc(tipo="DJO sem bloqueio antes", codigo_motor="j", valor=20.0, camada=5, processo_ligado="", pasta_ligada=""),
            _lanc(tipo="resgatado", codigo_motor="rp", valor=10.0, camada=3),
            _lanc(tipo="DJO do mesmo dinheiro do desbloqueio", codigo_motor="x", valor=999.0, soma=False),
            _lanc(tipo="despesamento", codigo_motor="p", valor=5.0, camada=0, fonte="ProJuris (liberações)", visao="ProJuris"),
        ])
        L["ano"] = L.mes.str[:4].astype(int)
        L["descricao_camada"] = L.camada.map(bd_camadas())
        L["ligacao"] = ["ligado" if c <= 1 else "ligado por inferência" if c <= 3 else "não ligado" for c in L.camada]
        L.insert(0, "id", range(1, len(L) + 1))
        L.to_parquet(self.p / "lancamentos.parquet", index=False)
        pd.DataFrame({"numero_processo": [_proc(1)], "pasta": ["11"], "decisao_em": ["2026-03-01"]}).to_parquet(self.p / "liminares.parquet", index=False)
        pd.DataFrame({"numero_processo": [_proc(1)], "digitos": [_proc(1)]}).to_parquet(self.p / "processos.parquet", index=False)
        pd.DataFrame({"id": [1, 1], "pasta": ["11", "12"], "fracao": [0.5, 0.5]}).to_parquet(self.p / "lancamentos_pasta.parquet", index=False)
        self.resumo = {"conferencia_ok": True, "conferencia": {"movimentacao": True}, "linhas": {"lancamentos": len(L)}, "bases": {}}

    def tearDown(self):
        shutil.rmtree(self.p, ignore_errors=True)
        with connection.cursor() as cur:
            for v in bd.VISOES:
                cur.execute(f'DROP VIEW IF EXISTS "{v}"')
            for t in list(bd.TABELAS) + ["dados_rodada"]:
                cur.execute(f'DROP TABLE IF EXISTS "{t}"')

    def _um(self, sql):
        with connection.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()

    def test_carga_e_visoes(self):
        bd.carregar(self.p, self.resumo, rodada="r1")
        self.assertEqual(self._um("SELECT count(*) FROM dados_dinheiro")[0][0], 6)
        self.assertEqual(self._um("SELECT count(*) FROM dinheiro_completo")[0][0], 5)  # sem o DJO que repete o desbloqueio
        self.assertEqual(self._um("SELECT sum(valor) FROM dinheiro_ligado")[0][0], 135.0)  # camadas 0 e 1
        preso = self._um("SELECT ainda_preso FROM dinheiro_ainda_preso WHERE ano = 2026 AND natureza = 'Cível'")[0][0]
        self.assertAlmostEqual(preso, 100 - 30 + 20 - 10 - 5)
        self.assertEqual(self._um("SELECT rodada FROM dados_rodada")[0][0], "r1")
        self.assertEqual(self._um("SELECT count(*) FROM dados_liminar WHERE numero_processo = '" + _proc(1) + "'")[0][0], 1)

    def test_conferencia_que_nao_bate_mantem_a_rodada_anterior(self):
        bd.carregar(self.p, self.resumo, rodada="r1")
        ruim = dict(self.resumo, conferencia_ok=False, conferencia={"movimentacao": False})
        with self.assertRaises(bd.SemBanco):
            bd.carregar(self.p, ruim, rodada="r2")
        self.assertEqual(self._um("SELECT rodada FROM dados_rodada")[0][0], "r1")

    def test_falha_no_meio_da_carga_mantem_a_rodada_anterior(self):
        bd.carregar(self.p, self.resumo, rodada="r1")
        (self.p / "processos.parquet").write_bytes(b"estragado")
        with self.assertRaises(Exception):
            bd.carregar(self.p, self.resumo, rodada="r2")
        self.assertEqual(self._um("SELECT rodada FROM dados_rodada")[0][0], "r1")
        self.assertEqual(self._um("SELECT count(*) FROM dinheiro_completo")[0][0], 5)

    def test_montar_sem_os_arquivos_da_rodada(self):
        with self.assertRaises(bd.SemBanco):
            bd.montar(self.p, self.p / "dados.json", self.p, self.p)


def bd_camadas():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_montar", bd.MONTAR)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.CAMADAS


@unittest.skipUnless(REAL, "só na máquina: JUDHUB_TESTE_BANCO_REAL = pasta saida de uma montagem com as bases reais")
class BancoDinheiroRealTest(TestCase):
    def tearDown(self):
        with connection.cursor() as cur:
            for v in bd.VISOES:
                cur.execute(f'DROP VIEW IF EXISTS "{v}"')
            for t in list(bd.TABELAS) + ["dados_rodada"]:
                cur.execute(f'DROP TABLE IF EXISTS "{t}"')

    def test_carga_real_e_consultas_rapidas(self):
        resumo = json.loads((Path(REAL) / "resumo.json").read_text(encoding="utf-8"))
        t0 = time.monotonic()
        bd.carregar(REAL, resumo, rodada="teste")
        carga = time.monotonic() - t0
        consultas = [
            "SELECT tipo, sum(valor) FROM dinheiro_completo WHERE natureza = 'Cível' AND ano = 2026 GROUP BY tipo",
            "SELECT ligacao, sum(valor) FROM dinheiro_completo WHERE tipo = 'resgatado' AND natureza = 'Cível' AND ano = 2026 GROUP BY ligacao",
            "SELECT * FROM dinheiro_ainda_preso WHERE ano = 2026",
            "SELECT mes, sum(valor) FROM dinheiro_por_mes WHERE tipo = 'bloqueio' GROUP BY mes",
            "SELECT tipo, count(*), sum(valor) FROM dinheiro_ligado WHERE processo_ligado = (SELECT processo_ligado FROM dados_dinheiro WHERE processo_ligado <> '' LIMIT 1) GROUP BY tipo",
            "SELECT count(*) FROM dinheiro_por_processo",
        ]
        tempos = []
        with connection.cursor() as cur:
            for sql in consultas:
                t = time.monotonic()
                cur.execute(sql)
                cur.fetchall()
                tempos.append(round(time.monotonic() - t, 3))
            cur.execute("SELECT tipo, round(CAST(sum(valor) / 1e6 AS numeric), 1) FROM dinheiro_completo WHERE natureza = 'Cível' AND ano = 2026 GROUP BY tipo")
            civel = dict(cur.fetchall())
        print(f"\ncarga {carga:.1f} s; consultas {tempos}; Cível 2026 {civel}")
        self.assertLess(max(tempos), 1.0)
        for t, v in {"DJO de bloqueio": 874.2, "DJO sem bloqueio antes": 307.4, "desbloqueado": 177.2, "excesso": 357.7,
                     "resgatado": 162.1}.items():
            self.assertEqual(float(civel[t]), v, t)


class MontarTest(TestCase):
    """banco_dinheiro_montar.py de ponta a ponta com arquivos montados aqui (números inventados na hora)."""

    def setUp(self):
        raiz = Path(settings.PASTA_DADOS) / "tmp"
        raiz.mkdir(parents=True, exist_ok=True)
        self.r = Path(tempfile.mkdtemp(prefix="teste_montar_", dir=raiz))
        self.ia = self.r / "ia"
        self.ia.mkdir()
        (self.r / "prontas").mkdir()
        A, B = _proc(1), _proc(2)
        pd.DataFrame({"pasta": ["11", "12", "13"], "chave_processo": [A, B, A], "numero_atual_sem_mascara": [A, B, A],
                      "natureza": ["Cível", "Cível", "Cível"]}).to_parquet(self.r / "processos.parquet", index=False)
        # o processo A tem duas pastas (11 e 13); a garantia do documento D1 está só na 11
        pd.DataFrame({"numero_do_documento": ["D1"], "valor_da_garantia": [100.5], "pasta": ["11"], "chave_processo": [A],
                      "garantia": ["BLOQUEIO JUDICIAL"]}).to_parquet(self.r / "garantias.parquet", index=False)
        d = lambda s: pd.Timestamp(s)
        incompleto = "RESG PROC " + A[:7] + "-" + A[7:9] + "." + A[9:13]  # número cortado: só sequencial, dígito e ano
        pd.DataFrame({"detalhes": [incompleto], "conta_razao": ["1317191300"], "data_efetiva": [d("2026-05-04")], "valor_bloqueio": [7.0],
                      "valor": [0.0], "numero_do_documento": ["D5"], "numero_requisicao": ["R5"],
                      "tipo_requisicao": ["RESULTADOS - MOVIMENTACAO FINANCEIRA"]}).to_parquet(self.r / "mov.parquet", index=False)
        sem = "9" * 7 + "00" + "2026" + "8" + "06" + "0001"  # número sem processo no ProJuris
        MV = pd.DataFrame([
            {"cnj": A, "k": "B", "kk": "B", "nat": "Cível", "d": d("2026-03-02"), "v": 100.0, "doc": "D1", "kp": A, "kdoc": True},
            {"cnj": A, "k": "J", "kk": "x", "nat": "Cível", "d": d("2026-03-10"), "v": 90.0, "doc": "D2", "kp": A, "kdoc": True},
            {"cnj": A, "k": "D", "kk": "e", "nat": "Cível", "d": d("2026-04-01"), "v": 30.0, "doc": "D3", "kp": A, "kdoc": False},
            {"cnj": "", "k": "R", "kk": "rp", "nat": "Cível", "d": d("2026-05-04"), "v": 7.0, "doc": "D5", "kp": "", "kdoc": False},
            {"cnj": sem, "k": "J", "kk": "j", "nat": "Cível", "d": d("2026-06-01"), "v": 20.0, "doc": "D6", "kp": sem, "kdoc": False},
            {"cnj": B, "k": "D", "kk": "d", "nat": "Cível", "d": d("2026-06-02"), "v": 5.0, "doc": "D7", "kp": B, "kdoc": False},
        ])
        MV["dm"] = MV.d
        MV.loc[MV.kk == "e", "dm"] = d("2026-03-02")  # excesso conta no mês do bloqueio que desfaz
        MV["vsp"] = 0.0
        LQ = pd.DataFrame({"pasta": ["11"], "g": ["p"], "cond": [0], "mot": ["Alvara"], "dl": [d("2026-09-03")], "m": ["2026-09"],
                           "vr": [20.0], "nat": ["Regulatória (ANS)"], "doc": [""]})
        gb = pd.DataFrame({"pasta": ["11"], "dinc": [d("2026-03-02").date()], "v": [300.0], "vl": [100.0], "tipo": ["BLOQUEIO"], "cond": [0]})
        dump = {"_MV": MV, "_LQ0": LQ, "gb_df": gb, "_bxm": pd.Series({"2026-09": 50.0}),
                "_pg": pd.Series({("2026-09", "Outras"): 20.0}), "CORTE": "2022-01-01", "F": {"projuris/garantias": str(self.r / "garantias.parquet")},
                "_PRC": str(self.r / "processos.parquet"), "_MF": str(self.r / "mov.parquet"), "_B": "2026-12-15"}
        import pickle
        with open(self.ia / "dinheiro.pkl", "wb") as f:
            pickle.dump(dump, f)
        cols = ["cnj", "pasta", "lid", "tipo", "dec1", "dec_mes", "natureza", "uf", "tema", "motivo", "operacao", "multa", "pasta_status",
                "dint", "p_prazo", "pfim", "cump1", "j_integral", "j_parcial", "j_outro", "j_desf", "etapa", "falta", "p_status", "p_com",
                "p_grupo", "l_setor", "l_sit", "d_cump"]
        H = pd.DataFrame([{c: "" for c in cols}])
        H.update(pd.DataFrame([{"cnj": A, "pasta": "11", "dec1": "2026-03-01", "pfim": "2026-03-03", "p_prazo": "48", "cump1": ""}]))
        with open(self.ia / "h.pkl", "wb") as f:
            pickle.dump({"_H": H}, f)
        pd.DataFrame({"numero_processo": [A, B], "digitos": [A, B], "bloqueado_2026": ["9.5", ""], "primeiro_bloqueio": ["2026-03-02", ""],
                      "pastas_projuris": ["011", ""]}).to_csv(self.ia / "ia_proc_A.csv.gz", sep=";", index=False)
        m = lambda s: (pd.Period(s, "M") - pd.Period("2022-01", "M")).n
        self.tot = {"mov": {"r": [[m("2026-03"), "Cível", "B", 1, 100.0, 0.0], [m("2026-03"), "Cível", "e", 1, 30.0, 0.0],
                                  [m("2026-05"), "Cível", "rp", 1, 7.0, 0.0], [m("2026-06"), "Cível", "j", 1, 20.0, 0.0],
                                  [m("2026-06"), "Cível", "d", 1, 5.0, 0.0]],
                            "desp": [[m("2026-09"), "Outras", 20.0]], "bx": [[m("2026-09"), 50.0, 50.0]]},
                    "lib": {"r": [[m("2026-09"), "Regulatória (ANS)", "p", 0, 1, 20.0]]}, "blq": [[2026, "lim", 1, 300.0, 200.0]]}

    def tearDown(self):
        shutil.rmtree(self.r, ignore_errors=True)

    def _montar(self):
        (self.r / "dados.json").write_text(json.dumps({"TOT": self.tot}), encoding="utf-8")
        tmp = Path(tempfile.mkdtemp(dir=self.r))
        return bd.montar(self.ia, self.r / "dados.json", self.r / "prontas", tmp)

    def test_garantia_mais_nova_que_os_andamentos_confere(self):
        """Com a API, as garantias vão a 17/12 e os andamentos a 15/12: o total do painel vai até a data das garantias."""
        import pickle
        with open(self.ia / "dinheiro.pkl", "rb") as f:
            d = pickle.load(f)
        nova = d["gb_df"].copy()
        nova["dinc"], nova["v"], nova["vl"] = [pd.Timestamp("2026-12-17").date()], [50.0], [0.0]
        d["gb_df"], d["_BG"] = pd.concat([d["gb_df"], nova], ignore_index=True), "2026-12-17"
        with open(self.ia / "dinheiro.pkl", "wb") as f:
            pickle.dump(d, f)
        self.tot["blq"] = [[2026, "lim", 2, 350.0, 250.0]]
        _, resumo = self._montar()
        self.assertTrue(resumo["conferencia_ok"], resumo["conferencia"])
        import inspect

        from motor import determinista
        self.assertIn('"_BG"', inspect.getsource(determinista))  # a rodada grava a data para esta conferência

    def test_camadas_conferencia_e_tipos(self):
        pasta, resumo = self._montar()
        self.assertTrue(resumo["conferencia_ok"], resumo["conferencia"])
        T = pd.read_parquet(pasta / "lancamentos.parquet").set_index("id_fonte")
        self.assertEqual(int(T.loc["D1", "camada"]), 0)            # documento
        self.assertEqual(T.loc["D1", "pasta_ligada"], "11")       # só a pasta da garantia que casou
        self.assertEqual(T.loc["D7", "pasta_ligada"], "12")
        LP = pd.read_parquet(pasta / "lancamentos_pasta.parquet")
        self.assertEqual(LP.groupby("id").fracao.sum().round(6).unique().tolist(), [1.0])
        self.assertFalse(bool(T.loc["D2", "soma"]))                # DJO do mesmo dinheiro: não soma
        self.assertEqual(T.loc["D3", "mes"], "2026-03")            # excesso no mês do bloqueio
        self.assertEqual(int(T.loc["D5", "camada"]), 4)            # número incompleto
        self.assertEqual(T.loc["D5", "processo_ligado"], _proc(1))
        self.assertEqual(int(T.loc["D6", "camada"]), 5)            # número sem processo
        self.assertEqual(int(T.loc["D7", "camada"]), 1)            # número é processo
        desp = pd.read_parquet(pasta / "lancamentos.parquet").query("codigo_motor == 'p'")
        self.assertEqual(desp.natureza.tolist(), ["Outras"])       # natureza do despesamento como o painel
        L = pd.read_parquet(pasta / "liminares.parquet")
        self.assertEqual(str(L.data_fatal[0]), "2026-03-03")
        self.assertIsNone(L.primeiro_cumprimento_em[0])            # vazia vira nula, não ''
        A = pd.read_parquet(pasta / "processos.parquet")
        self.assertEqual(A.bloqueado_2026.tolist()[0], 9.5)       # valor é número (ordena e soma no SQL)
        self.assertTrue(pd.isna(A.bloqueado_2026.tolist()[1]))
        self.assertEqual(str(A.primeiro_bloqueio[0]), "2026-03-02")
        self.assertIsNone(A.primeiro_bloqueio[1])
        self.assertEqual(A.pastas_projuris[0], "011")              # pasta fica texto (zero à esquerda)

    def test_motor_sem_ligacao_pelo_documento(self):
        import pickle
        d = pickle.load(open(self.ia / "dinheiro.pkl", "rb"))
        d["_MV"] = d["_MV"].drop(columns=["kp", "kdoc"])
        pickle.dump(d, open(self.ia / "dinheiro.pkl", "wb"))
        pasta, resumo = self._montar()
        self.assertTrue(resumo["conferencia_ok"], resumo["conferencia"])
        self.assertNotIn(0, pd.read_parquet(pasta / "lancamentos.parquet").query("visao == 'banco'").camada.tolist())

    def test_conferencia_reprova_quando_nao_bate(self):
        self.tot["mov"]["r"][0][4] = 101.0
        _, resumo = self._montar()
        self.assertFalse(resumo["conferencia_ok"])


class TrocaPelaMetadeTest(BancoDinheiroTest):
    def test_falha_na_terceira_tabela_desfaz_tudo(self):
        from unittest import mock
        bd.carregar(self.p, self.resumo, rodada="r1")
        orig = bd._criar_e_encher
        def quebra(cur, nome, df, pg):
            if nome == "dados_processo":
                raise RuntimeError("falha simulada")
            return orig(cur, nome, df, pg)
        with mock.patch.object(bd, "_criar_e_encher", quebra):
            with self.assertRaises(RuntimeError):
                bd.carregar(self.p, self.resumo, rodada="r2")
        self.assertEqual(self._um("SELECT rodada FROM dados_rodada")[0][0], "r1")
        self.assertEqual(self._um("SELECT count(*) FROM dinheiro_completo")[0][0], 5)

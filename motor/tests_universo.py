"""Universo da judicialização -> pastas do ProJuris (motor/universo_montar.py, motor/universo.py) e a ligação no banco do
dinheiro (banco_dinheiro_montar.py). Números de processo montados aqui na hora (não são processos reais)."""
import gzip
import os
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

import pandas as pd
from django.conf import settings
from django.test import SimpleTestCase, override_settings

from . import universo
from . import universo_montar as um
from .tests_banco_dinheiro import MontarTest, _proc


def _n(i):  # 20 dígitos, montado na hora
    return f"{i:07d}" + "00" + "2025" + "8" + "17" + "0042"


def _escrever(pasta, universo_linhas, processo_linhas, desd=None, pbl=None):
    li, exd = pasta / "projuris" / "liminares", pasta / "projuris" / "extracao"
    li.mkdir(parents=True, exist_ok=True)
    exd.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(universo_linhas, columns=["chave_processo", "na_planilha", "na_pbl", "na_pulso", "origem"]).to_csv(
        li / "universo.csv", sep=";", index=False)
    pd.DataFrame(processo_linhas, columns=["id-processo", "pasta", "numero-sem-mascara", "recorte_2022"]).to_csv(
        li / "processo.csv", sep=";", index=False)
    if desd is not None:
        with gzip.open(exd / "desdobramento.parcial.jsonl.gz", "wt", encoding="utf-8") as f:
            for d in desd:
                f.write(json.dumps(d) + "\n")
    arq_pbl = None
    if pbl is not None:
        arq_pbl = pasta / "prontas" / "pbl" / "processos" / "2026-12-15.parquet"
        arq_pbl.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(pbl, columns=["chave_processo", "pastaprojuris"]).to_parquet(arq_pbl, index=False)
    return li, exd, arq_pbl


class UniversoMontarTest(SimpleTestCase):
    def setUp(self):
        raiz = Path(settings.PASTA_DADOS) / "tmp"
        raiz.mkdir(parents=True, exist_ok=True)
        self.r = Path(tempfile.mkdtemp(prefix="teste_universo_", dir=raiz))

    def tearDown(self):
        shutil.rmtree(self.r, ignore_errors=True)

    def test_casa_pelas_tres_regras_na_ordem(self):
        U = [[_n(1), "true", "false", "false", "planilha"],        # número atual
             [_n(2), "false", "true", "false", "pbl"],             # número de um desdobramento
             [_n(3), "false", "true", "false", "pbl"],             # pasta anotada na PBL
             [_n(4), "true", "false", "true", "planilha"],         # não achado
             ["1234567", "true", "false", "false", "planilha"],    # curto demais: não casa
             [_n(5), "true", "false", "false", "planilha"]]        # duas pastas com o mesmo número
        P = [["10", "50001", _n(1), "sim"], ["20", "50002", _n(9), "nao"], ["30", "50003", _n(8), ""],
             ["40", "50004", _n(5), "sim"], ["41", "50005", _n(5), ""], ["50", "50006", "1234567", ""]]
        D = [{"id-processo": "20", "numero": _n(2), "numero-original": "", "numeracao-cnj": ""},
             {"id-processo": "10", "numero": "", "numero-original": _n(1), "numeracao-cnj": ""}]
        B = [[_n(3), "50003.0"], [_n(4), "123"]]   # pasta com ".0" do Excel; pasta curta não vale
        li, exd, pbl = _escrever(self.r, U, P, D, B)
        saida = self.r / "saida" / "universo.parquet"
        res = um.montar(li / "universo.csv", li / "processo.csv", exd, pbl, saida)
        R = pd.read_parquet(saida).set_index("chave_processo")
        self.assertEqual(R.loc[_n(1), "como_casou"], "número atual")
        self.assertEqual(R.loc[_n(1), "pastas"], "50001")
        self.assertEqual(R.loc[_n(1), "recorte_2022"], "sim")
        self.assertEqual(R.loc[_n(2), "como_casou"], "número de um desdobramento")
        self.assertEqual(R.loc[_n(2), "pastas"], "50002")
        self.assertEqual(R.loc[_n(3), "como_casou"], "pasta da PBL")
        self.assertEqual(R.loc[_n(3), "pastas"], "50003")
        self.assertFalse(bool(R.loc[_n(4), "achado"]))
        self.assertTrue(R.loc[_n(4), "motivo"].startswith("não achado"))
        self.assertFalse(bool(R.loc["1234567", "achado"]))
        self.assertTrue(R.loc["1234567", "motivo"].startswith("número com menos"))
        self.assertEqual(R.loc[_n(5), "pastas"], "50004;50005")
        self.assertEqual(int(R.loc[_n(5), "qtd_pastas"]), 2)
        self.assertEqual(R.loc[_n(2), "processos"], _n(9))               # desdobramento: o processo é o principal
        self.assertTrue(bool(R.loc[_n(4), "na_pulso"]))
        self.assertEqual(res["achados"], 4)
        self.assertEqual(res["numeros_curtos"], 1)
        self.assertEqual(res["mais_de_uma_pasta"], 1)
        self.assertEqual(json.loads(Path(str(saida) + ".json").read_text(encoding="utf-8"))["universo"], 6)

    def test_sem_jsonl_usa_o_desdobramento_csv(self):
        li, exd, _ = _escrever(self.r, [[_n(2), "true", "", "", "planilha"]], [["20", "50002", _n(9), ""]])
        pd.DataFrame([{"id-processo": "20", "numero": _n(2)}]).to_csv(li / "desdobramento.csv", sep=";", index=False)
        um.montar(li / "universo.csv", li / "processo.csv", exd, "", self.r / "u.parquet")
        R = pd.read_parquet(self.r / "u.parquet")
        self.assertEqual(R.como_casou.tolist(), ["número de um desdobramento"])

    def test_preparar_so_refaz_quando_a_entrada_muda(self):
        import time
        with override_settings(PASTA_DADOS=str(self.r)):
            self.assertIsNone(universo.preparar(self.r / "prontas", self.r))   # sem a extração: sem universo
            _escrever(self.r, [[_n(1), "true", "", "", "planilha"]], [["10", "50001", _n(1), ""]])
            tmp = self.r / "tmp_rodada"
            tmp.mkdir()
            for f in (self.r / "projuris" / "liminares").iterdir():
                os.utime(f, (time.time() - 7200, time.time() - 7200))
            arq = universo.preparar(self.r / "prontas", tmp)
            self.assertEqual(pd.read_parquet(arq).pastas.tolist(), ["50001"])
            with mock.patch.object(universo.subprocess, "run") as run:
                self.assertEqual(universo.preparar(self.r / "prontas", tmp), arq)
                run.assert_not_called()
            _escrever(self.r, [[_n(1), "true", "", "", "planilha"], [_n(2), "", "true", "", "pbl"]],
                      [["10", "50001", _n(1), ""], ["20", "50002", _n(2), ""]])
            import time
            for f in (self.r / "projuris" / "liminares").iterdir():  # já gravado (fora da janela da extração em curso)
                os.utime(f, (time.time() - 3600, time.time() - 3600))
            self.assertEqual(len(pd.read_parquet(universo.preparar(self.r / "prontas", tmp))), 2)

    def test_falha_vai_para_o_registro_sem_publicar(self):
        with override_settings(PASTA_DADOS=str(self.r)):
            li, _, _ = _escrever(self.r, [[_n(1), "true", "", "", "planilha"]], [["10", "50001", _n(1), ""]])
            (li / "processo.csv").write_text("sem;as;colunas\n1;2;3\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                universo.preparar(self.r / "prontas", self.r)
            self.assertFalse((self.r / "universo" / "universo.parquet").exists())
            self.assertTrue(list((self.r / "motor" / "erros").glob("*_universo.txt")))


class MontarComUniversoTest(MontarTest):
    """O lançamento com número lido sem processo no ProJuris (D6, camada 5) ganha a pasta pelo universo; a conferência
    com o painel não muda."""

    def _montar(self):
        sem = "9" * 7 + "00" + "2026" + "8" + "06" + "0001"
        U = pd.DataFrame({"chave_processo": [sem, _proc(2), _proc(3)], "origem": ["planilha", "pbl", "pulso"],
                          "na_planilha": [True, False, False], "na_pbl": [False, True, False], "na_pulso": [False, False, True],
                          "achado": [True, True, False], "como_casou": ["número de um desdobramento", "número atual", ""],
                          "pastas": ["77;78", "12", ""], "qtd_pastas": [2, 1, 0], "processos": [_n(7), _proc(2), ""], "recorte_2022": ["sim", "sim", ""],
                          "motivo": ["", "", "não achado"]})
        arq = self.r / "universo.parquet"
        U.to_parquet(arq, index=False)
        with mock.patch.object(universo, "preparar", return_value=arq):
            return super()._montar()

    def test_d6_ganha_a_pasta_pelo_universo(self):
        pasta, resumo = self._montar()
        self.assertTrue(resumo["conferencia_ok"], resumo["conferencia"])
        T = pd.read_parquet(pasta / "lancamentos.parquet").set_index("id_fonte")
        self.assertEqual(T.loc["D6", "pasta_ligada"], "77;78")
        self.assertEqual(int(T.loc["D6", "camada"]), 5)                 # a camada não muda
        self.assertEqual(T.loc["D6", "ligacao"], "ligado pelo universo")
        self.assertTrue(bool(T.loc["D6", "pasta_pelo_universo"]))
        self.assertEqual(T.loc["D6", "processo_ligado"], _n(7))     # o principal da pasta, não o número lido
        self.assertIn("pasta pelo universo (número de um desdobramento)", T.loc["D6", "como_ligou"])
        self.assertFalse(bool(T.loc["D7", "pasta_pelo_universo"]))     # já tinha pasta: fica a do motor
        self.assertFalse(T.query("camada != 5").pasta_pelo_universo.any())  # só a camada 5 (o que o motor não ligou)
        LP = pd.read_parquet(pasta / "lancamentos_pasta.parquet")
        d6 = LP[LP.id == T.loc["D6", "id"]]
        self.assertEqual(sorted(d6.pasta), ["77", "78"])
        self.assertEqual(round(d6.fracao.sum(), 6), 1.0)
        g = resumo["universo"]["ganharam_pasta"]["lancamentos"]
        self.assertEqual((g["quantidade"], g["valor"]), (1, 20.0))
        A = pd.read_parquet(pasta / "processos.parquet").set_index("digitos")
        self.assertEqual(A.loc[_proc(2), "pasta_universo"], "12")
        self.assertTrue(pd.isna(A.loc[_proc(1), "pasta_universo"]))
        self.assertTrue((pasta / "universo.parquet").is_file())
        self.assertEqual(resumo["universo"]["nao_achados"], 1)


from django.db import connection  # noqa: E402

from . import banco_dinheiro as bd  # noqa: E402
from .tests_banco_dinheiro import BancoDinheiroTest  # noqa: E402


class CarregarUniversoTest(BancoDinheiroTest):
    def tearDown(self):
        with connection.cursor() as cur:
            cur.execute('DROP VIEW IF EXISTS "universo_nao_achados"')
            cur.execute('DROP TABLE IF EXISTS "dados_universo"')
        super().tearDown()

    def _tem(self, nome):
        return nome in connection.introspection.table_names(include_views=True)

    def test_tabela_e_visao_entram_com_o_arquivo_e_saem_sem_ele(self):
        pd.DataFrame({"chave_processo": [_n(1), _n(2)], "origem": ["planilha", "pbl"], "na_planilha": [True, False],
                      "na_pbl": [False, True], "na_pulso": [False, False], "achado": [True, False],
                      "como_casou": ["número atual", ""], "pastas": ["50001", ""], "qtd_pastas": [1, 0],
                      "recorte_2022": ["sim", ""], "motivo": ["", "não achado"]}).to_parquet(self.p / "universo.parquet", index=False)
        bd.carregar(self.p, self.resumo, rodada="r1")
        with connection.cursor() as cur:
            cur.execute('SELECT chave_processo, motivo FROM universo_nao_achados')
            self.assertEqual(cur.fetchall(), [(_n(2), "não achado")])
        (self.p / "universo.parquet").unlink()
        bd.carregar(self.p, self.resumo, rodada="r2")
        self.assertFalse(self._tem("dados_universo"))   # sem o arquivo, não fica a tabela de antes
        self.assertFalse(self._tem("universo_nao_achados"))


class AuditoriaUniversoTest(UniversoMontarTest):
    test_casa_pelas_tres_regras_na_ordem = test_sem_jsonl_usa_o_desdobramento_csv = None
    test_preparar_so_refaz_quando_a_entrada_muda = test_falha_vai_para_o_registro_sem_publicar = None

    def test_extracao_gravando_fica_a_ligacao_anterior_e_falha_usa_a_ultima(self):
        import os, time
        with override_settings(PASTA_DADOS=str(self.r)):
            li, _, _ = _escrever(self.r, [[_n(1), "true", "", "", "planilha"]], [["10", "50001", _n(1), ""]])
            velho = time.time() - 3600
            for f in li.iterdir():
                os.utime(f, (velho, velho))
            arq = universo.preparar(self.r / "prontas", self.r)
            os.utime(li / "universo.csv", None)  # mexido agora
            with mock.patch.object(universo.subprocess, "run") as run:
                self.assertEqual(universo.preparar(self.r / "prontas", self.r), arq)
                run.assert_not_called()
            self.assertEqual(universo.ultimo(), arq)

    def test_subprocesso_sem_segredos(self):
        with override_settings(PASTA_DADOS=str(self.r)):
            _escrever(self.r, [[_n(1), "true", "", "", "planilha"]], [["10", "50001", _n(1), ""]])
            with mock.patch.dict(os.environ, {"PROJURIS_SENHA": "x", "JUDHUB_CHAVE": "y"}), \
                    mock.patch.object(universo.subprocess, "run", side_effect=RuntimeError("parou")) as run:
                with self.assertRaises(RuntimeError):
                    universo.preparar(self.r / "prontas", self.r)
            amb = run.call_args.kwargs["env"]
            self.assertNotIn("PROJURIS_SENHA", amb)
            self.assertNotIn("JUDHUB_CHAVE", amb)
            self.assertIn("PATH", {k.upper() for k in amb})

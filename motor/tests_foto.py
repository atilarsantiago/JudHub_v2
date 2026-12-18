"""Foto caso a caso feita pelo FarolJud: rotina inteira com bases inventadas, conferências, planilha guardada e chave."""
import datetime as dt
import gzip
import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

import openpyxl
import pandas as pd
from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings

from motor import execucao as ex
from motor import foto
from motor import projuris_api_motor as pm
from motor.models import Conferencia, Fonte

HOJE = dt.date.today()
d = lambda n: pd.Timestamp(HOJE - dt.timedelta(days=n))  # noqa: E731
INT = "Judicialização - Cumprimento de obrigação de fazer/não fazer - Integral"


def _cnj(n):
    return f"{n:07d}" + "9920258060001"


def _grava(raiz, tabela, dia, linhas):
    p = Path(raiz) / tabela / f"{dia}.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(linhas).to_parquet(p, index=False)


def _defs():
    import sys
    sys.path.insert(0, str(ex.NUCLEO))
    try:
        import regras
        assert regras.classe_evento("Revogação de Liminar") == "ENC"
        return regras.DEFS, regras.CURSO, "Revogação de Liminar"
    finally:
        sys.path.remove(str(ex.NUCLEO))


def bases(raiz):
    """5 liminares: 1 nunca chegou à PBL; 2 está com a área; 3 a área devolveu; 4 cumprida; 5 revogada."""
    defs, curso, fim = _defs()
    ev = next(x for x in defs if x != curso)
    hoje, atras = HOJE.isoformat(), (HOJE - dt.timedelta(days=3)).isoformat()
    a = [{"numero_atual_sem_mascara": _cnj(n), "pasta": f"P{n}", "serial_import": "", "data": d(30), "data_de_cadastro": d(30),
          "evento": ev, "realizado": "Sim"} for n in (1, 2, 3, 4, 5)]
    a += [{**a[3], "data": d(5), "data_de_cadastro": d(0), "evento": INT}, {**a[4], "data": d(6), "evento": fim}]
    _grava(raiz, "projuris/andamentos", hoje, a)
    _grava(raiz, "projuris/requisicoes", hoje, [
        {"numero_atual_sem_mascara": _cnj(4), "pasta": "P4", "data_da_requisicao": d(4), "data_de_cadastro": d(4), "historico_atual": "",
         "status_2": "Aguardando execução", "tipo_requisicao": "JUDICIALIZAÇÃO - CUMPRIMENTO DE OBRIGAÇÃO DE FAZER/NÃO FAZER"}])
    _grava(raiz, "projuris/garantias", atras, [
        {"pasta": "P2", "garantia": "BLOQUEIO JUDICIAL", "tipo_de_bloqueio": "ASSISTENCIAL", "bloqueio_classificacao": "",
         "data_de_inclusao_inicio_da_vigencia": d(10), "data_liberacao": pd.NaT, "valor_da_garantia": 1500.5, "data_de_cadastro": d(10),
         "identificador_de_garantias": "", "numero_do_documento": "7"}])
    _grava(raiz, "projuris/processos", atras, [
        {"pasta": f"P{n}", "natureza": "CÍVEL", "uf_foro": "CE", "tipo_de_demanda_n3": "TEA", "motivo_n2": "M", "grupo_contabilidade": "31",
         "tem_aplicacao_de_multa": "Não", "valor_da_multa": 0.0, "status": "Ativo"} for n in (1, 2, 3, 4, 5)])
    base = {"classificacao": "Assistencial", "tiposolicitacao": "TEA", "tipomarcacao": "", "statusoperacional": "Em andamento",
            "atualmentecom": "X", "prazocumprimentohoras": 48.0, "motivoliminarencerrada": ""}
    _grava(raiz, "pbl/processos", atras, [{"id": str(n), "numeroprocessoprincipal": _cnj(n)} for n in (2, 3)])
    _grava(raiz, "pbl/liminares", atras, [{"id": str(n), "idprocesso": str(n), **base} for n in (2, 3)])
    _grava(raiz, "pbl/bloqueios", atras, [{"id": "9", "idprocesso": "2", **base}])
    passo = lambda i, lim, n, de, para: {"id": str(i), "idliminar": lim, "idbloqueio": "", "dataenvio": d(n), "perfilorigem": de,  # noqa: E731
                                         "perfildestino": para, "devolvido": "Não"}
    _grava(raiz, "pbl/transacoes", atras, [passo(1, "2", 29, "Judicialização", "TEA"), passo(2, "3", 29, "Judicialização", "TEA"),
                                           passo(3, "3", 20, "TEA", "Judicialização")])
    # dia só com relatório diário: não pode ser escolhido
    _grava(raiz, "pbl/liminares", hoje, [{"id": "2"}])
    (Path(raiz) / "pbl" / "diarios.json").write_text(json.dumps({hoje: {}}), encoding="ascii")


def planilha(arq):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ESTEIRA GERAL"
    ws.append(["título"])
    ws.append(["Data do input", "Data da conclusão", "Número do processo liminar", "Processo principal", "Número do bloqueio",
               "Setor (área responsável)", "Tipo de pendência"])
    ws.append([d(8).to_pydatetime(), None, _cnj(2), _cnj(2), None, "TEA", "texto com nome de alguém"])
    wb.save(arq)


class FotoRotinaTest(TestCase):
    def setUp(self):
        raiz = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "tmp")
        raiz.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_foto_", dir=raiz))
        self.addCleanup(shutil.rmtree, self.raiz, ignore_errors=True)
        self.dados = self.raiz / "dados"
        s = override_settings(PASTA_DADOS=self.dados)
        s.enable()
        self.addCleanup(s.disable)
        self.prontas, self.tmp = self.raiz / "prontas", self.dados / "tmp" / "rodada"
        for p in ("home", "duckdb"):
            (self.tmp / p).mkdir(parents=True)
        bases(self.prontas)
        self.fonte = Fonte.objects.create(nome="Plan", tipo="planilha", formato="planilha", caminho="x")
        copia = self.dados / "fontes" / str(self.fonte.pk) / "2026-01-01_000000" / "p.xlsx"
        copia.parent.mkdir(parents=True)
        planilha(copia)
        self.copia = copia
        self.fonte.assinatura = {"sha256": hashlib.sha256(copia.read_bytes()).hexdigest(), "data_base": (HOJE - dt.timedelta(days=1)).isoformat()}
        self.fonte.save()
        self.hist = self.raiz / "historico.csv.gz"

    def _casos(self):
        w = self.tmp / "foto"
        arq, sha, dia_pl = foto.planilha_em_uso()
        dia, datas = foto.casos_do_dia(self.prontas, w, self.tmp, arq, dia_pl, chave=foto._chave_da_leitura(sha))
        return dia, datas, pd.read_pickle(w / "casos.pkl").set_index("lid")

    def test_rotina_inteira(self):
        dia, datas, c = self._casos()
        self.assertEqual(dia, HOJE.isoformat())
        self.assertEqual(datas, {"ProJuris": HOJE.isoformat(), "PBL": d(20).strftime("%Y-%m-%d"), "Planilha": d(1).strftime("%Y-%m-%d")})
        self.assertEqual({k: v[:1] for k, v in c.etapa.items()}, {"P1": "1", "P2": "3", "P3": "4", "P4": "C", "P5": "C"})
        self.assertEqual(c.j_desf["P5"], "Outro desfecho")
        self.assertEqual(c.j_desf["P4"], "Cumprimento integral")
        self.assertEqual(c.falta["P4"], "B|Escritório peticionar (requisição aguardando execução)")
        self.assertEqual((c.uf["P1"], c.natureza["P1"], c.operacao["P1"]), ("CE", "Cível", "Hapvida"))
        self.assertEqual(c.j_bloq["P2"], 1500.5)
        self.assertEqual((c.l_sit["P2"], c.l_sit["P3"]), ("Com a área", "Não está"))
        # parado conta até a última passagem da PBL (20 dias atrás), não até hoje
        import numpy as np
        self.assertLessEqual(c.p_parado["P2"], np.busday_count(d(29).date(), d(20).date()))
        self.assertEqual(c.p_parado["P3"], 0)

        # 2ª rodada: a leitura da planilha vem da cópia guardada (sem reler o arquivo), e a foto é a mesma
        guardadas = list((self.dados / "foto").glob("planilha_*"))
        self.assertEqual(len(guardadas), 1)
        shutil.rmtree(self.tmp / "foto")
        with mock.patch.object(foto, "_rodar", wraps=foto._rodar) as r:
            _, _, c2 = self._casos()
        self.assertNotIn("--planilha", r.call_args_list[0].args[1])
        pd.testing.assert_frame_equal(c, c2)

    def _historico(self, casos, dia, n=1100):
        """Histórico com n cópias inventadas do mesmo caso."""
        h = pd.concat([casos.head(1)] * n, ignore_index=True).astype(str)
        h["lid"] = [f"Z{i}" for i in range(n)]
        h.insert(0, "foto", dia)
        with gzip.open(self.hist, "wt", encoding="utf-8", newline="") as g:
            h.to_csv(g, sep=";", index=False)

    def test_foto_que_nao_confere_mantem_a_anterior_e_avisa(self):
        _, _, c = self._casos()
        self._historico(c.reset_index()[list(pd.read_pickle(self.tmp / "foto" / "casos.pkl").columns)], "2026-01-01")
        antes = self.hist.read_bytes()
        shutil.rmtree(self.tmp / "foto")
        pm.ligar(True, "teste", "foto")
        h, info = foto.preparar_para_rodada(self.prontas, self.hist, self.tmp)
        self.assertEqual((h, info["usada"]), (self.hist, False))
        self.assertIn("sumiram", info["motivo"])
        self.assertEqual(Conferencia.objects.get(fonte_nome=foto.NOME).resultado, "erro")
        self.assertEqual(self.hist.read_bytes(), antes)
        # com as conferências aceitas, a foto nova entra ao lado da antiga e o original segue igual
        shutil.rmtree(self.tmp / "foto")
        with mock.patch.object(foto, "juntar", side_effect=lambda antes, casos, dia, ate: (casos.astype(str).assign(foto=dia)[list(antes.columns)], {"casos": len(casos)})):
            h, info = foto.preparar_para_rodada(self.prontas, self.hist, self.tmp)
        self.assertTrue(info["usada"])
        self.assertEqual((info["data"], info["casos"]), (HOJE.isoformat(), 5))
        self.assertNotEqual(h, self.hist)
        self.assertEqual(len(pd.read_csv(h, sep=";")), 5)
        self.assertEqual(self.hist.read_bytes(), antes)
        self.assertFalse(list((self.tmp / "foto").glob("*.pkl")))

        # no dia seguinte a foto falha: vale a última boa (a guardada), não a do histórico original
        shutil.rmtree(self.tmp / "foto")
        with mock.patch.object(foto, "casos_do_dia", side_effect=foto.NaoConfere("teste")):
            h, info = foto.preparar_para_rodada(self.prontas, self.hist, self.tmp)
        self.assertEqual((info["usada"], info["data"], info["motivo"]), (False, HOJE.isoformat(), "teste"))
        self.assertEqual(sorted(pd.read_csv(h, sep=";").foto.unique()), ["2026-01-01", HOJE.isoformat()])
        # ProJuris mais antigo que o da última foto boa: não vale
        (self.dados / "foto" / "foto.json").write_text(json.dumps({"bases": {"ProJuris": "2099-01-01"}}))
        shutil.rmtree(self.tmp / "foto")
        _, info = foto.preparar_para_rodada(self.prontas, self.hist, self.tmp)
        self.assertIn("mais antigo", info["motivo"])
        # desligar a chave tira a foto guardada da referência
        pm.ligar(False, "teste", "foto")
        self.assertIsNone(foto.ultima_boa(self.hist))
        self.assertTrue((self.dados / "foto" / "descartada.csv.gz").is_file())

    def test_desligada_ou_com_falha_vale_o_historico(self):
        with mock.patch.object(foto, "casos_do_dia") as c:
            self.assertEqual(foto.preparar_para_rodada(self.prontas, self.hist, self.tmp), (self.hist, {"usada": False, "motivo": "desligada"}))
            c.assert_not_called()
        pm.ligar(True, "teste", "foto")
        shutil.rmtree(self.prontas / "pbl" / "transacoes")
        h, info = foto.preparar_para_rodada(self.prontas, self.hist, self.tmp)
        self.assertEqual(h, self.hist)
        self.assertIn("e1c_consolidado.py falhou", info["motivo"])
        self.assertTrue(list((self.dados / "motor" / "erros").glob("*_foto.txt")))

    def test_copia_da_planilha_trocada_no_meio(self):
        self.copia.write_bytes(b"outra")
        with self.assertRaises(foto.NaoConfere):
            foto.planilha_em_uso()


class FotoJuntarTest(SimpleTestCase):
    COLS = ["lid", "idade", "p_id", "p_prazo", "p_parado", "j_desf", "j_dias", "l_sit", "l_setor", "l_pend", "etapa", "dev1809"]

    def _casos(self, n, **k):
        return pd.DataFrame({**{"lid": [f"L{i}" for i in range(n)], "idade": 3.0, "p_id": "L1", "p_prazo": float("nan"), "p_parado": 2.0,
                                "j_desf": "Outro desfecho", "j_dias": 1.0, "l_sit": "Com a área", "l_setor": "Cafex", "l_pend": "",
                                "etapa": "Com desfecho no ProJuris", "dev1809": 0}, **k})[self.COLS]

    def _hist(self, casos, dia="2026-01-01"):
        h = casos.copy()
        h.insert(0, "foto", dia)
        return h.astype(str)

    def test_junta_e_limpa_a_pendencia(self):
        novo = self._casos(1200, l_pend=["Falta guia"] * 600 + ["falta  GUIA"] * 100 + ["nome de alguém"] * 5 + [""] * 495,
                           l_setor=["Cafex"] * 900 + ["CAFEX"] * 300)
        t, r = foto.juntar(self._hist(self._casos(1200)), novo, "2026-01-02")
        self.assertEqual((len(t), r["anterior"], r["sairam"], r["entraram"]), (2400, "2026-01-01", 0, 0))
        b = t[t.foto == "2026-01-02"]
        self.assertEqual(b.l_pend.value_counts().to_dict(), {"Falta guia": 700, "": 495, foto.TEXTO_LIVRE: 5})
        self.assertEqual(set(t.l_setor), {"Cafex"})
        self.assertEqual((set(b.idade), set(b.p_prazo)), ({"3"}, {""}))

    def test_refazer_o_mesmo_dia_troca_a_foto(self):
        h = pd.concat([self._hist(self._casos(1200)), self._hist(self._casos(1300), "2026-01-02")])
        t, r = foto.juntar(h, self._casos(1250), "2026-01-02")
        self.assertEqual(t.foto.value_counts().to_dict(), {"2026-01-01": 1200, "2026-01-02": 1250})
        self.assertEqual(r["anterior"], "2026-01-01")

    def test_das_fotos_daqui_fica_so_a_do_dia_anterior(self):
        h = pd.concat([self._hist(self._casos(1200), f"2026-01-0{i}") for i in (1, 2, 3, 4)])
        t, _ = foto.juntar(h, self._casos(1200), "2026-01-05", "2026-01-02")
        self.assertEqual(sorted(t.foto.unique()), ["2026-01-01", "2026-01-02", "2026-01-04", "2026-01-05"])

    def test_conferencias(self):
        for texto, novo in (("caíram de 1200", self._casos(1100)), ("sumiram", self._casos(1200, lid=[f"L{i + 50}" for i in range(1200)])),
                            ("ligados à PBL", self._casos(1200, p_id=["L1"] * 1000 + [""] * 200)),
                            ("com desfecho", self._casos(1200, j_desf=["Outro desfecho"] * 1000 + ["Nenhum registro"] * 200)),
                            ("na planilha", self._casos(1200, l_sit=["Com a área"] * 1000 + ["Não está"] * 200)),
                            ("repetidas", self._casos(1200, lid=["L1"] * 2 + [f"L{i}" for i in range(2, 1200)])),
                            ("colunas", self._casos(1200).rename(columns={"idade": "outra"}))):
            with self.subTest(texto), self.assertRaisesRegex((foto.NaoConfere, KeyError), texto if texto != "colunas" else "."):
                foto.juntar(self._hist(self._casos(1200)), novo, "2026-01-02")
        with self.assertRaisesRegex(foto.NaoConfere, "mais nova"):
            foto.juntar(self._hist(self._casos(1200), "2026-02-01"), self._casos(1200), "2026-01-02")

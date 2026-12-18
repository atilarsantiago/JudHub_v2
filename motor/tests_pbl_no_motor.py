"""PBL na rodada: a cópia exata de pbl_diarios.py da consolidação roda numa cópia das bases (a área nunca muda)."""
import datetime as dt
import io
import json
import os
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

import pandas as pd
from django.conf import settings
from django.test import TestCase, override_settings

from motor import fontes, pbl_no_motor
from motor.models import Fonte
from motor.tests_pbl_diarios import CAB_BLQ, CAB_LIM, _blq, _digitos, _lim, _proc, _xlsm


def _zip(destino, lim=(), blq=(), quando=None):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        if lim:
            z.writestr("relatorio de novas liminares.xlsm", _xlsm(CAB_LIM, list(lim)))
        if blq:
            z.writestr("relatorio de novos bloqueios.xlsm", _xlsm(CAB_BLQ, list(blq)))
    destino.write_bytes(b.getvalue())
    if quando:
        t = quando.timestamp()
        os.utime(destino, (t, t))


class PblNoMotorTest(TestCase):
    def setUp(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_pblmotor_", dir=base))
        self.prontas = self.raiz / "prontas"
        self.caixa = self.raiz / "caixa"
        self.caixa.mkdir()
        for t in ("liminares", "bloqueios", "processos"):
            (self.prontas / "pbl" / t).mkdir(parents=True)
        k1 = _digitos(_proc(1))
        pd.DataFrame({"chave_processo": [k1], "id": ["10"], "numeroprocessoprincipal": [_proc(1)], "uf": ["CE"],
                      "criadoem": pd.to_datetime(["2026-01-01"]), "criadopor": ["x"]}
                     ).to_parquet(self.prontas / "pbl" / "processos" / "2026-12-15.parquet", index=False)
        pd.DataFrame({"id": ["100"], "idprocesso": ["10"], "statusoperacional": ["Finalizado"], "classificacao": ["Assistencial"],
                      "atualmentecom": ["Jurídico"], "criadoem": pd.to_datetime(["2026-12-01"]), "criadopor": ["x"],
                      "datarecebimentoliminar": pd.to_datetime(["2026-12-01"])}
                     ).to_parquet(self.prontas / "pbl" / "liminares" / "2026-12-15.parquet", index=False)
        pd.DataFrame({"id": ["50"], "idprocesso": ["10"], "statusoperacional": [None], "classificacao": ["Assistencial"],
                      "atualmentecom": ["Jurídico"], "criadoem": pd.to_datetime(["2026-12-03"]), "criadopor": ["x"],
                      "databloqueio": pd.to_datetime(["2026-12-03"]), "valorbloqueioassistencial": [10.0],
                      "valorbloqueionaoassistencial": [float("nan")]}
                     ).to_parquet(self.prontas / "pbl" / "bloqueios" / "2026-12-15.parquet", index=False)
        self.tmp = self.raiz / "tmp"
        self.tmp.mkdir()
        self.ov = override_settings(PASTA_DADOS=self.raiz / "dados")  # erros do script vão para cá, não para os dados reais
        self.ov.enable()

    def tearDown(self):
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)

    def test_xlsm_solto_conta_e_zip_que_nao_e_relatorio_nao(self):
        (self.caixa / "relatorio de novas liminares.xlsm").write_bytes(_xlsm(CAB_LIM, [_lim(101)]))
        os.utime(self.caixa / "relatorio de novas liminares.xlsm", (dt.datetime(2026, 12, 17, 9).timestamp(),) * 2)
        with zipfile.ZipFile(self.caixa / "outro.zip", "w") as z:
            z.writestr("leia.txt", "x")
        os.utime(self.caixa / "outro.zip", (dt.datetime(2026, 12, 19).timestamp(),) * 2)
        p, info = pbl_no_motor.preparar_para_rodada(self.prontas, self.tmp, caixa=self.caixa)
        self.assertTrue(info["usada"], info)
        self.assertEqual((info["data"], info["novas_liminares"]), ("2026-12-17", 1))
        bruto = (p / "pbl" / "diarios.json").read_bytes()
        self.assertTrue(all(b < 128 for b in bruto))  # só ASCII: o motor lê sem escolher codificação

    def test_sem_relatorio_bases_iguais(self):
        p, info = pbl_no_motor.preparar_para_rodada(self.prontas, self.tmp, caixa=self.caixa)
        self.assertEqual(p, self.prontas)
        self.assertFalse(info["usada"])

    def test_relatorio_do_dia_da_extracao_nao_soma(self):
        _zip(self.caixa / "r.zip", lim=[_lim(101)], quando=dt.datetime(2026, 12, 15, 9))
        p, info = pbl_no_motor.preparar_para_rodada(self.prontas, self.tmp, caixa=self.caixa)
        self.assertEqual(p, self.prontas)
        self.assertIn("extração completa", info["motivo"])

    def test_soma_acima_da_extracao_numa_copia(self):
        antes = {a.name: a.stat().st_mtime_ns for a in (self.prontas / "pbl").rglob("*")}
        _zip(self.caixa / "r1.zip", lim=[_lim(100), _lim(101), _lim(102, proc=_proc(7))], blq=[_blq(51, valor=7.5)],
             quando=dt.datetime(2026, 12, 17, 9))
        p, info = pbl_no_motor.preparar_para_rodada(self.prontas, self.tmp, caixa=self.caixa)
        self.assertEqual(p, self.tmp / "prontas_pbl", info)
        self.assertTrue(info["usada"])
        self.assertEqual((info["data"], info["novas_liminares"], info["novos_bloqueios"]), ("2026-12-17", 2, 1))
        self.assertEqual(info["processos_novos_na_pbl"], 2)  # o _proc(7) e o _proc(2) do bloqueio
        lim = pd.read_parquet(p / "pbl" / "liminares" / "2026-12-17.parquet")
        self.assertEqual(sorted(lim.id), ["100", "101", "102"])  # o 100 da extração não é duplicado nem trocado
        self.assertEqual(lim.set_index("id").loc["102", "idprocesso"], "D" + _digitos(_proc(7)))
        self.assertNotIn("Fulano Inventado", lim.to_csv())  # nada pessoal
        reg = json.loads((p / "pbl" / "diarios.json").read_text(encoding="utf-8"))
        self.assertEqual(list(reg), ["2026-12-17"])
        # a área (prontas) não mudou: nem arquivo novo nem arquivo regravado
        self.assertEqual({a.name: a.stat().st_mtime_ns for a in (self.prontas / "pbl").rglob("*")}, antes)

    def test_nunca_grava_por_cima_de_arquivo_da_area(self):
        # a área já tem um arquivo com a data do relatório (link na cópia): o script grava no lugar dele só na cópia
        for t in ("liminares", "bloqueios", "processos"):
            shutil.copyfile(self.prontas / "pbl" / t / "2026-12-15.parquet", self.prontas / "pbl" / t / "2026-12-17.parquet")
        (self.prontas / "pbl" / "diarios.json").write_text(json.dumps({"2026-12-17": {"base": "2026-12-15"}}), encoding="utf-8")
        md5 = (self.prontas / "pbl" / "liminares" / "2026-12-17.parquet").read_bytes()
        _zip(self.caixa / "r1.zip", lim=[_lim(101)], quando=dt.datetime(2026, 12, 17, 9))
        p, info = pbl_no_motor.preparar_para_rodada(self.prontas, self.tmp, caixa=self.caixa)
        self.assertTrue(info["usada"], info)
        self.assertEqual((self.prontas / "pbl" / "liminares" / "2026-12-17.parquet").read_bytes(), md5)
        self.assertEqual(len(pd.read_parquet(p / "pbl" / "liminares" / "2026-12-17.parquet")), 2)

    def test_falha_nao_impede_a_rodada(self):
        _zip(self.caixa / "r1.zip", lim=[_lim(101)], quando=dt.datetime(2026, 12, 17, 9))
        os.remove(self.prontas / "pbl" / "processos" / "2026-12-15.parquet")  # o script não acha a extração: falha
        p, info = pbl_no_motor.preparar_para_rodada(self.prontas, self.tmp, caixa=self.caixa)
        self.assertEqual(p, self.prontas)
        self.assertFalse(info["usada"])
        self.assertTrue(info["motivo"].startswith("RuntimeError"), info)
        self.assertTrue(list((self.raiz / "dados" / "motor" / "erros").glob("*_pbl_diarios.txt")))
        self.assertFalse((self.tmp / "prontas_pbl").exists())

    def test_planilha_estragada_nao_derruba_as_boas(self):
        _zip(self.caixa / "r1.zip", lim=[_lim(101)], quando=dt.datetime(2026, 12, 17, 9))
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("relatorio de novos bloqueios.xlsm", b"pela metade")
            z.writestr("~$relatorio de novas liminares.xlsm", b"trava")
        (self.caixa / "r2.zip").write_bytes(b.getvalue())
        (self.caixa / "relatorio de novas liminares (2).xlsm").write_bytes(b"pela metade")
        for a in ("r2.zip", "relatorio de novas liminares (2).xlsm"):
            os.utime(self.caixa / a, (dt.datetime(2026, 12, 17, 10).timestamp(),) * 2)
        p, info = pbl_no_motor.preparar_para_rodada(self.prontas, self.tmp, caixa=self.caixa)
        self.assertTrue(info["usada"], info)
        self.assertEqual((info["novas_liminares"], info["relatorios_fora"]), (1, 2))

    def test_arquivo_recente_fica_para_a_proxima_rodada(self):
        _zip(self.caixa / "r1.zip", lim=[_lim(101)])  # acabou de chegar (pode estar sendo gravado)
        rel, fora = pbl_no_motor.relatorios(self.caixa)
        self.assertEqual((rel, fora), ([], 1))
        agora = (self.caixa / "r1.zip").stat().st_mtime
        for d in (-0.01, 0, 1):  # o relógio do disco pode estar um instante à frente do programa
            self.assertEqual(pbl_no_motor.relatorios(self.caixa, agora=agora + d), ([], 1))

    def test_api_e_depois_pbl_mantem_o_registro_das_datas_montadas(self):
        # a cópia da API (links) leva o diarios.json como cópia: a etapa da PBL e o motor continuam vendo a data montada
        from motor.projuris_api_motor import _ligar_arvore
        for t in ("liminares", "bloqueios", "processos"):
            shutil.copyfile(self.prontas / "pbl" / t / "2026-12-15.parquet", self.prontas / "pbl" / t / "2026-12-17.parquet")
        (self.prontas / "pbl" / "diarios.json").write_text(json.dumps({"2026-12-17": {"base": "2026-12-15"}}), encoding="utf-8")
        api = self.tmp / "prontas_api"
        _ligar_arvore(self.prontas, api)
        self.assertEqual(json.loads((api / "pbl" / "diarios.json").read_text(encoding="utf-8")), {"2026-12-17": {"base": "2026-12-15"}})
        _zip(self.caixa / "r1.zip", lim=[_lim(101)], quando=dt.datetime(2026, 12, 17, 9))
        p, info = pbl_no_motor.preparar_para_rodada(api, self.tmp, caixa=self.caixa)
        self.assertTrue(info["usada"], info)
        self.assertEqual(info["base"], "2026-12-15")

    def test_zip_com_senha_ou_data_no_futuro_nao_derruba(self):
        _zip(self.caixa / "r1.zip", lim=[_lim(101)], quando=dt.datetime(2026, 12, 17, 9))
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("relatorio de novos bloqueios.xlsm", b"x")
        bruto = bytearray(b.getvalue())
        bruto[6] |= 1  # marca "com senha" no cabeçalho local
        cd = bruto.find(b"PK\x01\x02")
        bruto[cd + 8] |= 1  # e no diretório central
        (self.caixa / "r2.zip").write_bytes(bytes(bruto))
        os.utime(self.caixa / "r2.zip", (dt.datetime(2026, 12, 17, 10).timestamp(),) * 2)
        futuro = time.time() + 3600
        _zip(self.caixa / "r3.zip", blq=[_blq(51)])
        os.utime(self.caixa / "r3.zip", (futuro, futuro))
        rel, fora = pbl_no_motor.relatorios(self.caixa)
        self.assertEqual(([a.name for a, _ in rel], fora), (["r1.zip", "r3.zip"], 1))

    def test_registro_em_cp1252_vai_em_ascii_para_o_script(self):
        for t in ("liminares", "bloqueios", "processos"):
            shutil.copyfile(self.prontas / "pbl" / t / "2026-12-15.parquet", self.prontas / "pbl" / t / "2026-12-16.parquet")
        (self.prontas / "pbl" / "diarios.json").write_bytes(
            json.dumps({"2026-12-16": {"base": "2026-12-15", "zips": ["relatório.zip"]}}, ensure_ascii=False).encode("cp1252"))
        _zip(self.caixa / "r1.zip", lim=[_lim(101)], quando=dt.datetime(2026, 12, 17, 9))
        p, info = pbl_no_motor.preparar_para_rodada(self.prontas, self.tmp, caixa=self.caixa)
        self.assertTrue(info["usada"], info)
        self.assertEqual(sorted(json.loads((p / "pbl" / "diarios.json").read_text(encoding="ascii"))), ["2026-12-16", "2026-12-17"])

    def test_relatorio_anterior_a_extracao_nem_e_aberto(self):
        _zip(self.caixa / "r0.zip", lim=[_lim(101)], quando=dt.datetime(2026, 12, 10, 9))
        rel, fora = pbl_no_motor.relatorios(self.caixa, desde="2026-12-15")
        self.assertEqual((rel, fora), ([], 0))

    def test_registro_ilegivel_nao_soma(self):
        (self.prontas / "pbl" / "diarios.json").write_bytes(b'{"2026-12-')
        _zip(self.caixa / "r1.zip", lim=[_lim(101)], quando=dt.datetime(2026, 12, 17, 9))
        p, info = pbl_no_motor.preparar_para_rodada(self.prontas, self.tmp, caixa=self.caixa)
        self.assertEqual(p, self.prontas)
        self.assertFalse(info["usada"])


class FontePblNaoCopiaDatasMontadasTest(TestCase):
    def test_datas_do_diarios_json_ficam_de_fora(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        raiz = Path(tempfile.mkdtemp(prefix="teste_pblfonte_", dir=base))
        try:
            for t in ("liminares", "transacoes"):
                (raiz / t).mkdir()
                for d in ("2026-12-15", "2026-12-17"):
                    pd.DataFrame({"a": [1]}).to_parquet(raiz / t / f"{d}.parquet")
            (raiz / "diarios.json").write_text(json.dumps({"2026-12-17": {}}), encoding="utf-8")
            f = Fonte(nome="PBL", tipo=Fonte.Tipo.PBL, formato=Fonte.Formato.PRONTAS, caminho=str(raiz))
            _, itens = fontes.listar_prontas(f)
            self.assertEqual([i[0] for i in itens], ["liminares/2026-12-15.parquet", "transacoes/2026-12-15.parquet",
                                                     "transacoes/2026-12-17.parquet"])
            (raiz / "diarios.json").write_bytes(b'{"2026-12-')  # no meio da gravação: a fonte espera, não copia a data montada
            with self.assertRaises(fontes.FonteMudando):
                fontes.listar_prontas(f)
            os.utime(raiz / "diarios.json", (dt.datetime(2026, 12, 1).timestamp(),) * 2)  # estragado há tempo: erro visível
            with self.assertRaises(fontes.FonteIndisponivel):
                fontes.listar_prontas(f)
        finally:
            shutil.rmtree(raiz, ignore_errors=True)

"""Processos pela API do ProJuris: carga inicial da extração, releitura em segundo plano, conversão para o formato do
relatório, conferência e uso na rodada com volta ao relatório (sem rede; números montados na hora)."""
import datetime as dt
import gzip
import json
import os
import shutil
import tempfile
from pathlib import Path
from unittest import mock

import pandas as pd
from django.conf import settings
from django.test import TestCase, override_settings

from motor import projuris_api as api
from motor import projuris_api_motor as pm
from motor.models import Conferencia
from motor.tests_projuris_api import _so_por_id, SEN, USU, _Servidor
from motor.tests_projuris_api_motor import Base, _numero


def _api_proc(i, **k):
    r = {c: "" for c in api.CAMPOS["processo"]}
    r.update({"id-processo": str(i), "pasta": str(1000 + i), "numero-sem-mascara": _numero(i),
              "numero-processo-atual-num-ori": _numero(i), "status": "E" if i % 3 == 0 else "A",  # como na lista da extração
              "id-natureza-natureza": "Cível", "id-tipo-acao-tipo-acao": "Cível", "serial-import": f"S{i}", "data-cadastro": "2026-11-05 10:00:00.0",
              "id-status-liminar-custom-nome": "DEFERIDA", "id-causa-raiz-nome": "COBERTURA", "id-causa-raiz-tres-nome": "N/A",
              "id-unidade-organizacional-cent": "31", "valor-pedido-atual": "100.00", "valor-possivel-atual": "100.00",
              "valor-provavel-atual": "0.00", "valor-perda-remota-atual": "0.00", "tem-aplicacao-multa-custom": "F",
              "polo-acao-custom": "POLOP", "bloquear": "F", "id-setor-nome": "Jurídico", "id-empresa-custom-nome": ""})
    r.update(k)
    return r


class ProcessosTest(Base):
    def setUp(self):
        super().setUp()
        n = self.N
        api._gravar("processo", pd.DataFrame([_api_proc(i) for i in range(1, n + 1)]
                                             + [_api_proc(n + 1, **{"data-cadastro": "2026-12-17 09:00:00.0"})]).astype("string"))
        # relatório de processos (modelo e referência): o que a conversão tem de reproduzir
        ref = pd.DataFrame({
            "pasta": [str(1000 + i) for i in range(1, n + 1)], "chave_processo": [_numero(i) for i in range(1, n + 1)],
            "numero_atual_sem_mascara": [_numero(i) for i in range(1, n + 1)],
            "numero_atual_do_processo": [_numero(i) for i in range(1, n + 1)], "status": ["Encerrado" if i % 3 == 0 else "Em Andamento" for i in range(1, n + 1)],
            "natureza": ["Cível"] * n, "tipo_de_acao": ["Cível"] * n, "status_da_liminar": ["DEFERIDA"] * n,
            "causa_de_pedir_n1": ["COBERTURA"] * n, "motivo_n2": [None] * n, "tipo_de_demanda_n3": [None] * n,
            "grupo_contabilidade": ["31"] * n, "periodicidade_da_multa": [None] * n, "valor_da_multa": [float("nan")] * n,
            "valor_maximo_da_multa": [float("nan")] * n, "tem_aplicacao_de_multa": ["Não"] * n,
            "valor_risco_atualizado": [100.0] * n, "valor_provavel_atualizado": [0.0] * n,
            "valor_possivel_atualizado": [100.0] * n, "valor_perda_remota_atualizado": [0.0] * n,
            "tipo_classificacao_civel": [None] * n, "empresa": [None] * n, "setor": ["Jurídico"] * n,
            "data_de_cadastro": pd.to_datetime(["2026-11-05"] * n), "data_encerramento_no_projuris": pd.NaT,
            "codigo_do_associado": [None] * n, "uf_foro": ["PE"] * n, "fase_atual": ["Conhecimento"] * n,
            "polo_da_acao": ["Passivo"] * n, "bloqueado": ["Não"] * n, "coluna_so_do_relatorio": ["x"] * n})
        ref["data_encerramento_no_projuris"] = pd.Series([pd.NaT] * n, dtype="datetime64[ns]")
        for c in ("motivo_n2", "tipo_de_demanda_n3", "periodicidade_da_multa", "tipo_classificacao_civel", "empresa",
                  "codigo_do_associado"):
            ref[c] = ref[c].astype("string")
        ref.to_parquet(self.prontas / "projuris" / "processos" / "2026-12-15.parquet", index=False)

    def _ok(self, releitura_processo=True):
        Conferencia.objects.create(fonte_nome=api.NOME_FONTE, resultado="sem_mudanca",
                                   detalhe={"servicos": {"processo": {"completo": True}}})
        sv = {"garantia": {"completo": True}, "liberacao-garantia": {"completo": True}}
        if releitura_processo:
            sv["processo"] = {"completo": True}
        Conferencia.objects.create(fonte_nome=api.NOME_RELEITURA, resultado="atualizada", detalhe={"servicos": sv})

    def test_conversao_no_formato_do_relatorio(self):
        conv, ref = pm.converter_processos(self.prontas)
        self.assertEqual(ref, "2026-12-15.parquet")
        r = pd.read_parquet(self.prontas / "projuris" / "processos" / "2026-12-15.parquet")
        self.assertEqual(list(conv.columns), list(r.columns))
        self.assertEqual(dict(conv.dtypes), dict(r.dtypes))
        um = conv.set_index("pasta").loc["1001"]
        self.assertEqual(um["status"], "Em Andamento")
        self.assertEqual(um["tem_aplicacao_de_multa"], "Não")
        self.assertEqual(um["polo_da_acao"], "Passivo")
        self.assertTrue(pd.isna(um["tipo_de_demanda_n3"]))  # "N/A" da API: vazio, como no relatório
        self.assertTrue(pd.isna(um["empresa"]))  # texto vazio vira nulo
        self.assertEqual(um["uf_foro"], "PE")  # o que a API não traz vem do relatório pela pasta
        self.assertEqual(um["coluna_so_do_relatorio"], "x")
        novo = conv.set_index("pasta").loc[str(1000 + self.N + 1)]
        self.assertTrue(pd.isna(novo["uf_foro"]))  # processo novo de foro sem histórico: sem UF (o painel mostra "?")
        self.assertEqual(novo["chave_processo"], _numero(self.N + 1))

    def test_processos_novos_recebem_cada_um_a_sua_uf(self):
        n = lambda i, fim: str(i).zfill(13) + fim  # noqa: E731
        arq = self.prontas / "projuris" / "processos" / "2026-12-15.parquet"
        r = pd.read_parquet(arq)
        r["uf_foro"] = ["PE" if i % 2 else "CE" for i in range(self.N)]
        r["chave_processo"] = [n(i, "8170001" if i % 2 else "8060001") for i in range(self.N)]
        r.to_parquet(arq, index=False)
        fins = {"9001": "8060001", "9002": "8170001", "9003": "8170001", "9004": "8060001"}
        p = [_api_proc(int(k), pasta=k, **{"numero-processo-atual-num-ori": n(int(k), f), "data-cadastro": "2026-12-17 09:00:00.0"})
             for k, f in fins.items()]
        api._gravar("processo", pd.concat([api.carregar("processo"), pd.DataFrame(p).astype("string")], ignore_index=True))
        conv = pm.converter_processos(self.prontas)[0].set_index("pasta")
        self.assertEqual(conv.loc[list(fins), "uf_foro"].tolist(), ["CE", "PE", "PE", "CE"])
        self.assertEqual(conv["uf_foro"].iloc[:self.N].tolist(), r["uf_foro"].tolist())  # os do relatório não mudam

    def test_processo_novo_sem_numero_unico_recebe_a_uf_do_desdobramento_atual(self):
        from motor import projuris_api_desdobramentos as dd
        p = [_api_proc(int(k), pasta=k, **{"numero-processo-atual-num-ori": "123/26", "data-cadastro": "2026-12-17 09:00:00.0"})
             for k in ("9001", "9002", "9003")]
        api._gravar("processo", pd.concat([api.carregar("processo"), pd.DataFrame(p).astype("string")], ignore_index=True))
        uf = lambda: pm.converter_processos(self.prontas)[0].set_index("pasta")["uf_foro"]  # noqa: E731
        self.assertTrue(uf()[["9001", "9002", "9003"]].isna().all())  # sem a base: vazia, como antes
        d = [("1", "9001", "F", "SP"), ("2", "9001 ", "T", "BA"), ("3", "9002", "F", "MG"), ("4", "1001", "T", "RJ")]
        dd.carga_inicial([{"id-processo-desdobramento": i, "pasta": x, "atual": t_, "id-uf-uf": u,
                           "ultima-modificacao": "2026-12-17 10:00:00.0"} for i, x, t_, u in d],
                         "2026-12-18 00:00:00", "2026-12-11 00:00:00")
        s = uf()
        self.assertEqual(s["9001"], "BA")  # o atual, não o antigo
        self.assertTrue(s[["9002", "9003"]].isna().all())  # sem desdobramento atual: vazia
        self.assertEqual(s["1001"], "PE")  # a do relatório não muda
        api.arq_base(dd.S).write_bytes(b"estragada")
        self.assertTrue(pd.isna(uf()["9001"]))  # base ilegível não derruba a conversão

    def test_uf_pelo_numero(self):
        arq = self.prontas / "projuris" / "processos" / "2026-12-15.parquet"
        n = lambda i, fim: str(i).zfill(13) + fim  # noqa: E731
        r = pd.DataFrame({"chave_processo": [n(i, "8170001") for i in range(30)] + [n(i, "5070001") for i in range(10)]
                          + [n(i, "5070002") for i in range(10)], "uf_foro": ["PE"] * 30 + ["CE"] * 10 + ["PI"] * 10})
        r.to_parquet(arq, index=False)
        sai = pm.uf_pelo_numero(arq, [n(99, "8170001"), n(99, "8179999"), n(99, "5070002"), n(99, "5079999"), n(99, "8260001"),
                                      "123", None])
        # foro conhecido; foro novo de tribunal de uma UF só; foro de tribunal com duas UFs; foro novo dele; sem histórico; NIP
        self.assertEqual([None if pd.isna(x) else x for x in sai], ["PE", "PE", "PI", None, None, None, None])
        r.loc[30:, "uf_foro"] = "CE"  # tribunal do trabalho de 2 estados com histórico só de um: foro novo fica vazio
        r.to_parquet(arq, index=False)
        self.assertTrue(pm.uf_pelo_numero(arq, [n(99, "5079999")]).isna().all())
        r["uf_foro"] = ["PE", "CE"] * 25  # relatório sem padrão: não usa o mapa
        r.to_parquet(arq, index=False)
        self.assertTrue(pm.uf_pelo_numero(arq, [n(99, "8170001")]).isna().all())

    def test_linhas_na_ordem_do_relatorio_e_novos_no_fim(self):
        arq = self.prontas / "projuris" / "processos" / "2026-12-15.parquet"
        r = pd.read_parquet(arq)
        r.iloc[::-1].reset_index(drop=True).to_parquet(arq, index=False)  # relatório em outra ordem que a dos IDs
        conv, _ = pm.converter_processos(self.prontas)
        esperado = [str(1000 + i) for i in range(self.N, 0, -1)] + [str(1000 + self.N + 1)]
        self.assertEqual(conv["pasta"].tolist(), esperado)

    def test_acento_trocado_da_extracao_e_consertado(self):
        p = api.carregar("processo")
        p.loc[0, "id-tipo-acao-tipo-acao"] = "IndenizatÃ³ria"
        api._gravar("processo", p)
        conv, _ = pm.converter_processos(self.prontas)
        self.assertEqual(conv.loc[conv.pasta == "1001", "tipo_de_acao"].iloc[0], "Indenizatória")

    def test_conferencia_passa_e_reprova(self):
        conv, _ = pm.converter_processos(self.prontas)
        problemas, rel = pm.conferir_processos(self.prontas, conv)
        self.assertEqual(problemas, [], rel)
        self.assertEqual(rel["casados"], self.N)
        conv["natureza"] = "Trabalhista"
        problemas, _ = pm.conferir_processos(self.prontas, conv)
        self.assertTrue(any("natureza" in x for x in problemas))

    def test_na_rodada_troca_so_os_processos_quando_o_financeiro_nao_entra(self):
        self._ok()
        pm.ligar(True, "t"); pm.ligar(True, "t", "processos")
        hoje = dt.date.today()
        # garantias sem releitura completa: o financeiro fica com as prontas; os processos entram à parte
        Conferencia.objects.filter(fonte_nome=api.NOME_RELEITURA).update(detalhe={"servicos": {"processo": {"completo": True}}})
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "rodada", hoje=hoje)
        self.assertFalse(info["usada"])
        self.assertTrue(info["processos"]["usada"], info["processos"])
        self.assertEqual(p, self.raiz / "rodada" / "prontas_api")
        self.assertTrue((p / "projuris" / "processos" / f"{hoje.isoformat()}.parquet").is_file())
        self.assertTrue((p / "projuris" / "garantias" / "2026-12-15.parquet").is_file())  # o resto, por link
        self.assertFalse((self.prontas / "projuris" / "processos" / f"{hoje.isoformat()}.parquet").exists())  # área intacta
        self.assertEqual(Conferencia.objects.get(fonte_nome=pm.NOME_PROCESSOS_NO_MOTOR).resultado, "atualizada")

    def test_na_rodada_com_os_dois(self):
        self._ok()
        pm.ligar(True, "t"); pm.ligar(True, "t", "processos")
        hoje = dt.date.today()
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "rodada", hoje=hoje)
        self.assertTrue(info["usada"], info)
        self.assertIn("processos", info["datas"])  # garantias com os processos da base da API
        self.assertTrue(info["processos"]["usada"], info["processos"])
        for t in ("garantias", "liberacoes", "processos"):
            self.assertTrue((p / "projuris" / t / f"{hoje.isoformat()}.parquet").is_file())

    def test_sem_releitura_de_processos_ou_conferencia_ruim_fica_o_relatorio(self):
        self._ok(releitura_processo=False)
        pm.ligar(True, "t"); pm.ligar(True, "t", "processos")
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "r1", hoje=dt.date.today())
        self.assertTrue(info["usada"])  # o financeiro entra
        self.assertIn("lista de processos", info["datas"])  # com a lista de reserva, e a data dela
        self.assertFalse(info["processos"]["usada"])
        self.assertIn("releitura completa de 'processo'", info["processos"]["motivo"])
        self.assertEqual(sorted(a.name for a in (p / "projuris" / "processos").glob("*.parquet")), ["2026-12-15.parquet"])
        self._ok()
        b = api.carregar("processo")
        b["id-natureza-natureza"] = "Trabalhista"
        api._gravar("processo", b)
        Conferencia.objects.filter(fonte_nome=api.NOME_RELEITURA).update(detalhe={"servicos": {"processo": {"completo": True}}})
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "r2", hoje=dt.date.today())
        self.assertEqual(p, self.prontas)  # nada da API entrou: as prontas como estão
        self.assertFalse((self.raiz / "r2" / "prontas_api").exists())
        self.assertIn("natureza", info["processos"]["motivo"])

    def test_desligado_ou_sem_carga_nao_tenta(self):
        self._ok()
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "r1")
        self.assertNotIn("processos", info)
        api.arq_base("processo").unlink()
        pm.ligar(True, "t"); pm.ligar(True, "t", "processos")
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "r2", hoje=dt.date.today())
        self.assertFalse(info["processos"]["usada"])
        self.assertFalse(Conferencia.objects.filter(fonte_nome=pm.NOME_PROCESSOS_NO_MOTOR).exists())


class CargaEReleituraTest(TestCase):
    def setUp(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_pjproc_", dir=base))
        self.ov = override_settings(PASTA_DADOS=self.raiz)
        self.ov.enable()
        self.livre = mock.patch.object(api, "extracao_rodando", return_value=None)
        self.livre.start()
        self.so_por_id = _so_por_id()

    def tearDown(self):
        for p in self.so_por_id:
            p.stop()
        self.livre.stop()
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)

    def _extracao(self, n_rec=3, total=None):
        ext = api.pasta_extracao()
        ext.mkdir(parents=True, exist_ok=True)
        with gzip.open(ext / "processo.parcial.jsonl.gz", "wt", encoding="utf-8") as f:
            for i in (1, 2):
                f.write(json.dumps({**_api_proc(i), "campo-nao-usado": "x"}) + "\n")
        (ext / "estado_processo-recentes.json").write_text(json.dumps(
            {"fim": True, "v1": "2", "total": n_rec if total is None else total}))
        (ext / "estado_processo.json").write_text(json.dumps({"fim": False, "total": 2 + n_rec}))
        rec = pd.DataFrame([_api_proc(10 + i, **{"id-tipo-acao-tipo-acao": "IndenizatÃ³ria"}) for i in range(n_rec)])
        rec["outro-campo"] = "y"
        rec.to_csv(ext / "processo-recentes.csv", sep=";", index=False, encoding="utf-8-sig")

    def test_carga_inicial_junta_os_dois_trechos_so_com_os_campos_usados(self):
        self._extracao()
        r = api.importar_extracao("processo")
        self.assertTrue(r["importado"], r)
        b = api.carregar("processo")
        self.assertEqual(b["id-processo"].tolist(), ["1", "2", "10", "11", "12"])
        self.assertEqual(list(b.columns), list(api.CAMPOS["processo"]))
        self.assertEqual(b.loc[b["id-processo"] == "10", "id-tipo-acao-tipo-acao"].iloc[0], "Indenizatória")
        self.assertEqual(api._cursores()["processo"]["pos"], 4)

    def test_carga_inicial_recusa_extracao_incompleta(self):
        self._extracao(total=400)
        self.assertFalse(api.importar_extracao("processo")["importado"])
        (api.pasta_extracao() / "estado_processo-recentes.json").write_text(json.dumps({"fim": False}))
        self.assertFalse(api.importar_extracao("processo")["importado"])
        self.assertFalse(api.arq_base("processo").is_file())

    def test_sem_carga_de_processos_os_outros_seguem(self):
        for s in api.SERVICOS:
            if s not in api.OPCIONAIS:
                api._gravar(s, pd.DataFrame({api.chave(s): ["1"]}).astype("string"))
        self.assertTrue(api.tem_carga_inicial())
        self.assertNotIn("processo", api._com_base())

    def test_releitura_processo_em_segundo_plano_e_so_com_os_campos(self):
        api._gravar("garantia", pd.DataFrame({"id-processo-garantia": [str(i) for i in range(1, 30)]}).astype("string"))
        api._gravar("processo", pd.DataFrame([_api_proc(i) for i in range(1, 300)]).astype("string"))
        api._gravar_releitura("processo", "2026-01-01T00:00:00")  # a mais atrasada, mas fica por último
        srv = _Servidor(list(range(1, 300)))
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "processo")}), \
                mock.patch.object(api._Lidos, "BLOCO", 40):
            r = api.releitura(cliente=cli)
        self.assertEqual(list(r), ["garantia", "processo"])
        self.assertTrue(r["processo"]["completo"], r)
        b = api.carregar("processo")
        self.assertEqual(len(b), 299)
        self.assertEqual(list(b.columns), list(api.CAMPOS["processo"]))  # o campo "valor" do servidor falso não entra

    def test_processo_usa_so_o_tempo_que_sobra(self):
        api._gravar("garantia", pd.DataFrame({"id-processo-garantia": [str(i) for i in range(1, 200)]}).astype("string"))
        api._gravar("processo", pd.DataFrame([_api_proc(i) for i in range(1, 2000)]).astype("string"))
        relogio = iter(range(0, 10 ** 6, 10))
        srv = _Servidor(list(range(1, 200)))
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "processo")}), \
                mock.patch.object(api.time, "monotonic", side_effect=lambda: next(relogio)):
            r = api.releitura(cliente=cli, prazo_s=500)
        # a base de processo, 10 vezes maior, não divide o tempo (pela divisão por tamanho a garantia teria só 1/11
        # do prazo e não chegaria ao fim): a garantia tem o prazo inteiro e termina; processo fica com o que sobra
        self.assertEqual(list(r), ["garantia", "processo"])
        self.assertTrue(r["garantia"]["completo"], r)


class SeparacaoTest(CargaEReleituraTest):
    def test_trechos_que_nao_emendam_nao_importam(self):
        self._extracao()
        e = api.pasta_extracao() / "estado_processo-recentes.json"
        e.write_text(json.dumps({"fim": True, "v1": "5", "total": 3}))  # o parcial (até 2) não chega ao corte
        csv = api.pasta_extracao() / "processo-recentes.csv"
        os.utime(csv, (e.stat().st_mtime + 5, e.stat().st_mtime + 5))  # o CSV gravado depois do estado
        r = api.importar_extracao("processo")
        self.assertFalse(r["importado"])
        self.assertIn("não emendam", r["motivo"])
        self.assertFalse(api.arq_base("processo").is_file())

    def test_erro_so_em_processo_nao_segura_o_resultado_geral(self):
        api._gravar("garantia", pd.DataFrame({"id-processo-garantia": ["1"]}).astype("string"))
        api._gravar("processo", pd.DataFrame([_api_proc(1)]).astype("string"))

        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=_Servidor(list(range(1, 4))),
                          dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "processo")}), \
                mock.patch.object(api, "incremental", return_value={
                    "garantia": {"recebidos": 2, "depois": 3, "completo": True, "diferenca_total": None},
                    "processo": {"recebidos": 0, "depois": 1, "completo": False, "diferenca_total": None,
                                 "erro": "processo: registro sem ID; parei"}}):
            c = api.atualizar_antes_do_motor(cliente=cli)
        self.assertEqual(c.resultado, "atualizada")  # o financeiro valeu
        self.assertIn("erro", c.detalhe["servicos"]["processo"])

    def test_chave_dos_processos_separada_da_do_financeiro(self):
        pm.ligar(True, "t")
        self.assertTrue(pm.ligado())
        self.assertFalse(pm.ligado("processos"))
        pm.ligar(True, "u", "processos")
        pm.ligar(False, "t")
        self.assertFalse(pm.ligado())
        self.assertTrue(pm.ligado("processos"))  # desligar um não mexe no outro

    def test_falha_de_rede_so_nos_processos_nao_derruba_a_busca(self):
        api._gravar("garantia", pd.DataFrame({"id-processo-garantia": ["1"]}).astype("string"))
        api._gravar("processo", pd.DataFrame([_api_proc(1)]).astype("string"))

        class CaiNoProcesso(_Servidor):
            def __call__(self, req, timeout=None, context=None):
                if "ProcessoWS" in req.full_url and b"LazyLista" in req.data:
                    raise api.FalhaApi("HTTP 503")
                return super().__call__(req, timeout, context)
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=CaiNoProcesso(list(range(1, 4))),
                          dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "processo")}):
            c = api.atualizar_antes_do_motor(cliente=cli)
        self.assertEqual(c.resultado, "atualizada", c.detalhe)
        self.assertIn("FalhaApi", c.detalhe["servicos"]["processo"]["erro"])
        self.assertEqual(len(api.carregar("garantia")), 3)

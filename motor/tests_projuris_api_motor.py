"""Base da API do ProJuris no formato das prontas: conversão, conferência, uso no motor com volta às prontas (sem rede)."""
import datetime as dt
import gzip
import json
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


def _numero(i):
    return str(10 ** 19 + i)  # 20 dígitos, montado na hora (nenhum número de processo de verdade no código)


class Base(TestCase):
    N = 60

    def setUp(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_pjmot_", dir=base))
        self.ov = override_settings(PASTA_DADOS=self.raiz)
        self.ov.enable()
        self.prontas = self.raiz / "prontas"
        self._montar()

    def tearDown(self):
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)

    def _montar(self, n=None):
        n = n or self.N
        ext = api.pasta_extracao()
        ext.mkdir(parents=True, exist_ok=True)
        with gzip.open(ext / "processo.parcial.jsonl.gz", "wt", encoding="utf-8") as f:
            for i in range(1, n + 1):
                f.write(json.dumps({"id-processo": str(i), "pasta": str(1000 + i),
                                    "numero-sem-mascara": _numero(i) + ("  TJ" if i == 2 else ""),
                                    "status": "E" if i % 3 == 0 else "A", "id-tipo-acao-tipo-acao": "Cível",
                                    "id-natureza-natureza": "Cível", "serial-import": f"S{i}",
                                    "pasta-anterior-custom": ""}) + "\n")
        dia = lambda i: f"2026-11-{1 + i % 28:02d} 10:00:00.0"  # noqa: E731
        api._gravar("garantia", pd.DataFrame({
            "id-processo-garantia": [str(i) for i in range(1, n + 1)], "id-processo": [str(i) for i in range(1, n + 1)],
            "valor": [f"{i * 100}.50" for i in range(1, n + 1)], "valor-liberado": ["0" if i % 2 else "10.00" for i in range(1, n + 1)],
            "valor-resgatado": ["0.00"] * n, "data-cadastro": [dia(i) for i in range(1, n + 1)],
            "data-inclusao": [dia(i) for i in range(1, n + 1)], "garan-data-lan": [""] * n, "garantia-data-doc": [""] * n,
            "data-liberacao": [""] * n, "id-garantia-garantia": ["DEPOSITO JUDICIAL"] * n,
            "id-tipo-bloqueio-custom-nome": ["ASSISTENCIAL"] * n, "id-bloqueio-custom-nome": ["LIMINAR - TRATAMENTO\u00c2"] * n,
            "garant-contarazao": ["123"] * n, "numerosap": [f"D{i}" for i in range(1, n + 1)],
            "detalhes": ["ApÃ³lice x" if i == 1 else "-" for i in range(1, n + 1)],
            "liberada": ["T" if i % 2 == 0 else "F" for i in range(1, n + 1)],
            "id-usuario-cadastro-nome": ["FULANO"] * n, "ultima-modificacao": [dia(i) for i in range(1, n + 1)]}).astype("string"))
        api._gravar("liberacao-garantia", pd.DataFrame({
            "id-processo-garantia-liberacao": [str(i) for i in range(2, n + 1, 2)],
            "id-processo-garantia": [str(i) for i in range(2, n + 1, 2)],
            "data-cadastro": ["2026-11-20 09:00:00.0"] * (n // 2), "data-liberacao": ["2026-11-21 00:00:00.0"] * (n // 2),
            "valor-resgatado": ["10.00"] * (n // 2), "id-motivo-liberacao-motivo-lib": ["DEVOLVIDO"] * (n // 2),
            "id-usuario-cadastro-nome": ["FULANO"] * (n // 2), "ultima-modificacao": ["2026-11-20 09:00:00.0"] * (n // 2),
            "numero-alvara": [str(900 + i) for i in range(n // 2)], "resgatador": ["A"] * (n // 2)}).astype("string"))
        # prontas como a consolidação grava (tipos e grafias)
        g = pd.DataFrame({
            "chave_processo": [_numero(i) for i in range(1, n + 1)], "numero_atual_sem_mascara": [_numero(i) for i in range(1, n + 1)],
            "pasta": [str(1000 + i) for i in range(1, n + 1)], "pasta_anterior": [None] * n,
            "serial_import": [f"S{i}" for i in range(1, n + 1)],
            "status": ["Encerrado" if i % 3 == 0 else "Em Andamento" for i in range(1, n + 1)],
            "tipo_de_acao": ["Cível"] * n, "uf_foro": ["PE"] * n, "bloqueio_classificacao": ["LIMINAR - TRATAMENTO\u00a0"] * n,
            "conta_razao": ["123"] * n,
            "data_de_cadastro": pd.to_datetime([f"2026-11-{1 + i % 28:02d}" for i in range(1, n + 1)]),
            "data_de_inclusao_inicio_da_vigencia": pd.to_datetime([dia(i) for i in range(1, n + 1)]),
            "data_de_lancamento": pd.NaT, "data_do_documento": pd.NaT, "data_liberacao": pd.NaT,
            "garantia": ["DEPÓSITO JUDICIAL"] * n, "identificador_de_garantias": [None] * n,
            "liberada": ["Sim" if i % 2 == 0 else "Não" for i in range(1, n + 1)], "nota": ["Apólice x"] + [None] * (n - 1),
            "numero_do_documento": [f"D{i}" for i in range(1, n + 1)], "tipo_de_bloqueio": ["ASSISTENCIAL"] * n,
            "valor_da_garantia": [i * 100 + 0.5 for i in range(1, n + 1)],
            "valor_liberado": [0.0 if i % 2 else 10.0 for i in range(1, n + 1)], "valor_resgatado": [0.0] * n,
            "especie": [None] * n})
        for c in ("data_de_lancamento", "data_do_documento", "data_liberacao"):
            g[c] = pd.Series([pd.NaT] * n, dtype="datetime64[ns]")
        lib_ids = list(range(2, n + 1, 2))
        lb = pd.DataFrame({
            "chave_processo": [_numero(i) for i in lib_ids], "natureza": ["Cível"] * len(lib_ids),
            "numero_atual_sem_mascara": [_numero(i) for i in lib_ids], "pasta": [str(1000 + i) for i in lib_ids],
            "status": ["Encerrado" if i % 3 == 0 else "Em Andamento" for i in lib_ids],
            "bloqueio_classificacao": ["LIMINAR - TRATAMENTO\u00a0"] * len(lib_ids),
            "data_de_inclusao_inicio_da_vigencia": pd.to_datetime([dia(i) for i in lib_ids]),
            "garantia": ["DEPÓSITO JUDICIAL"] * len(lib_ids), "liberada": ["Sim"] * len(lib_ids),
            "numero_do_documento": [f"D{i}" for i in lib_ids], "tipo_de_bloqueio": ["ASSISTENCIAL"] * len(lib_ids),
            "valor_da_garantia": [i * 100 + 0.5 for i in lib_ids], "valor_liberado": [10.0] * len(lib_ids),
            "data_de_cadastro": pd.to_datetime(["2026-11-20 09:00:00"] * len(lib_ids)),
            "data_liberacao": pd.to_datetime(["2026-11-21"] * len(lib_ids)),
            "motivo_da_liberacao": ["DEVOLVIDO"] * len(lib_ids), "valor_resgatado": [10.0] * len(lib_ids)})
        pr = pd.DataFrame({"pasta": [str(1000 + i) for i in range(1, n + 1)], "uf_foro": ["PE"] * n})
        for t, df in (("garantias", g), ("liberacoes", lb), ("processos", pr)):
            p = self.prontas / "projuris" / t
            p.mkdir(parents=True, exist_ok=True)
            df.to_parquet(p / "2026-12-15.parquet", index=False)
        (self.prontas / "pbl" / "processos").mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"x": [1]}).to_parquet(self.prontas / "pbl" / "processos" / "2026-12-15.parquet")


class ConversaoTest(Base):
    def test_formato_e_valores_das_prontas(self):
        conv, refs = pm.converter(self.prontas)
        g = conv["garantias"]
        ref = pd.read_parquet(self.prontas / "projuris" / "garantias" / "2026-12-15.parquet")
        self.assertEqual(list(g.columns), list(ref.columns))  # mesmas colunas, mesma ordem
        self.assertEqual(dict(g.dtypes.astype(str)), dict(ref.dtypes.astype(str)))
        self.assertEqual(len(g), self.N)
        self.assertEqual(g.loc[1, "chave_processo"], _numero(2))  # só os 20 dígitos
        self.assertEqual(set(g.status), {"Em Andamento", "Encerrado"})
        self.assertEqual(g.loc[0, "garantia"], "DEPÓSITO JUDICIAL")  # grafia das prontas
        self.assertEqual(g.loc[0, "nota"], "Apólice x")  # acento trocado na importação, consertado
        self.assertTrue(pd.isna(g.loc[1, "nota"]))  # "-" vira vazio
        self.assertEqual(g.loc[1, "liberada"], "Sim")
        self.assertEqual(g.loc[0, "bloqueio_classificacao"], "LIMINAR - TRATAMENTO\u00a0")  # espaço do fim recomposto
        self.assertEqual(g.loc[0, "uf_foro"], "PE")
        self.assertTrue(g["especie"].isna().all())  # coluna que a API não traz fica vazia
        self.assertEqual(str(g.loc[0, "data_de_cadastro"]), "2026-11-02 00:00:00")  # sem hora, como nas prontas
        lb = conv["liberacoes"]
        self.assertEqual(len(lb), self.N // 2)
        self.assertEqual(lb.loc[0, "valor_da_garantia"], 200.5)  # da garantia liberada
        self.assertEqual(lb.loc[0, "natureza"], "Cível")

    def test_conferencia_passa_e_reprova(self):
        conv, _ = pm.converter(self.prontas)
        problemas, rel = pm.conferir_conversao(self.prontas, conv)
        self.assertEqual(problemas, [])
        self.assertEqual(rel["garantias"]["colunas"]["valor_da_garantia"], 1.0)
        ruim = {t: df.copy() for t, df in conv.items()}
        ruim["garantias"]["valor_da_garantia"] = ruim["garantias"]["valor_da_garantia"] * 2
        problemas, _ = pm.conferir_conversao(self.prontas, ruim)
        self.assertTrue(any("soma" in p for p in problemas))
        curta = {t: df.iloc[: len(df) // 3] for t, df in conv.items()}
        problemas, _ = pm.conferir_conversao(self.prontas, curta)
        self.assertTrue(any("registros" in p for p in problemas))


class NoMotorTest(Base):
    def _ok(self, releitura=True):
        Conferencia.objects.create(fonte_nome=api.NOME_FONTE, resultado="sem_mudanca", detalhe={})
        if releitura:
            Conferencia.objects.create(fonte_nome=api.NOME_RELEITURA, resultado="atualizada", detalhe={"servicos": {
                "garantia": {"completo": True}, "liberacao-garantia": {"completo": True}}})

    def test_desligado_usa_as_prontas(self):
        self._ok()
        tmp = self.raiz / "rodada"
        p, info = pm.preparar_para_rodada(self.prontas, tmp)
        self.assertEqual(p, self.prontas)
        self.assertFalse(info["usada"])
        self.assertFalse(Conferencia.objects.filter(fonte_nome=pm.NOME_NO_MOTOR).exists())

    def test_ligado_troca_so_garantias_e_liberacoes(self):
        self._ok()
        pm.ligar(True, "t")
        tmp = self.raiz / "rodada"
        antes = (self.prontas / "projuris" / "garantias" / "2026-12-15.parquet").read_bytes()
        hoje = dt.date.today()
        p, info = pm.preparar_para_rodada(self.prontas, tmp, hoje=hoje)
        self.assertTrue(info["usada"], info)
        self.assertEqual(p, tmp / "prontas_api")
        self.assertEqual(info["data"], hoje.isoformat())  # data da última atualização da API
        self.assertTrue((p / "projuris" / "garantias" / f"{hoje.isoformat()}.parquet").is_file())
        self.assertEqual((self.prontas / "projuris" / "garantias" / "2026-12-15.parquet").read_bytes(), antes)
        self.assertTrue((p / "projuris" / "garantias" / "2026-12-15.parquet").is_file())  # a anterior fica
        self.assertTrue((p / "pbl" / "processos" / "2026-12-15.parquet").is_file())  # o resto, por link
        self.assertTrue((self.prontas / "projuris" / "garantias" / "2026-12-15.parquet").is_file())  # a área intacta
        self.assertFalse((self.prontas / "projuris" / "garantias" / f"{hoje.isoformat()}.parquet").exists())
        self.assertEqual(Conferencia.objects.get(fonte_nome=pm.NOME_NO_MOTOR).resultado, "atualizada")

    def test_conferencia_que_falha_volta_as_prontas_e_avisa(self):
        self._ok()
        pm.ligar(True, "t")
        g = api.carregar("garantia")
        g["valor"] = "1.00"  # a API trouxe valores que não batem com as prontas
        api._gravar("garantia", g)
        tmp = self.raiz / "rodada"
        p, info = pm.preparar_para_rodada(self.prontas, tmp)
        self.assertEqual(p, self.prontas)
        self.assertFalse(info["usada"])
        self.assertIn("soma de valor_da_garantia", info["motivo"])
        self.assertFalse((tmp / "prontas_api").exists())
        self.assertEqual(Conferencia.objects.get(fonte_nome=pm.NOME_NO_MOTOR).resultado, "erro")

    def test_prontas_mais_novas_que_a_api_ganham(self):
        self._ok()
        Conferencia.objects.update(quando=dt.datetime(2026, 12, 10, 12, tzinfo=dt.timezone.utc))
        pm.ligar(True, "t")
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "rodada", hoje=dt.date(2026, 12, 11))
        self.assertEqual(p, self.prontas)
        self.assertIn("mais novas", info["motivo"])

    def test_sem_lista_de_processos_volta_as_prontas(self):
        self._ok()
        pm.ligar(True, "t")
        (api.pasta_extracao() / "processo.parcial.jsonl.gz").unlink()
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "rodada")
        self.assertEqual(p, self.prontas)
        self.assertIn("lista de processos", info["motivo"])

    def test_processos_da_base_da_api_dispensam_a_lista_da_extracao(self):
        self._ok()
        antiga = pm.mapa_processos()
        self.assertEqual(pm.origem_dos_processos()[0], "extracao")
        nova = antiga.copy()
        nova.loc[nova["id-processo"] == "1", "pasta"] = "9999"  # mudou no ProJuris depois da extração
        api._gravar("processo", nova)
        # base da API carregada mas sem data (nenhuma passada que chegou ao fim): vale a lista antiga, com a data dela
        with mock.patch.object(pm, "em_dia", side_effect=pm.SemDados("sem releitura")):
            self.assertEqual(pm.origem_dos_processos()[0], "extracao")
        (api.pasta_extracao() / "processo.parcial.jsonl.gz").unlink()
        self.assertEqual(len(pm.mapa_processos("api")), len(antiga))
        self.assertEqual(pm.mapa_processos("api").set_index("id-processo").pasta["1"], "9999")
        with mock.patch.object(pm, "em_dia", side_effect=lambda s, **k: "2026-12-16" if s == "processo" else "2026-12-18"):
            data, partes = pm.data_da_base()
        self.assertEqual((data, partes["processos"]), ("2026-12-16", "2026-12-16"))  # vale a parte mais velha
        self.assertNotIn("lista de processos", partes)
        # base sem as colunas do mapa: não serve, e sem a lista antiga a rodada volta às prontas
        api._gravar("processo", nova[["id-processo", "pasta"]])
        with self.assertRaises(pm.SemDados):
            pm.mapa_processos()
        api.arq_base("processo").write_bytes(b"estragado")
        with self.assertRaisesMessage(pm.SemDados, "não abriu"):
            pm.mapa_processos()

    def test_tela_e_chave_so_para_quem_administra_fontes(self):
        from django.contrib.auth.models import Group, User
        from django.urls import reverse
        u = User.objects.create_user("t_ana")
        u.groups.add(Group.objects.get(name="Analista da Judicialização"))
        self.client.force_login(u)
        r = self.client.post(reverse("motor:projuris_api_no_motor"), {"ligar": "1"})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(pm.ligado())
        for sv in api.SERVICOS:  # a seção do ProJuris aparece com a carga inicial feita
            if not api.arq_base(sv).is_file():
                api._gravar(sv, pd.DataFrame({api.chave(sv): ["1"]}).astype("string"))
        adm = User.objects.create_superuser("t_adm", password=None)
        self.client.force_login(adm)
        self.client.post(reverse("motor:projuris_api_no_motor"), {"ligar": "1"})
        self.assertTrue(pm.ligado())
        Conferencia.objects.create(fonte_nome=pm.NOME_NO_MOTOR, resultado="erro", detalhe={"motivo": "teste de aviso"})
        t = self.client.get(reverse("motor:atualizar")).content.decode()
        self.assertIn("usou as bases prontas, porque a conferência com elas não passou: teste de aviso", t)
        self.assertIn("Voltar às bases prontas", t)
        self.client.post(reverse("motor:projuris_api_no_motor"), {"ligar": "0"})
        self.assertFalse(pm.ligado())

    def test_coluna_do_motor_vazia_ou_processos_fora_da_lista_reprovam(self):
        self._ok()
        pm.ligar(True, "t")
        g = api.carregar("garantia")
        g["liberada"] = "true"  # formato que o de/para não conhece: a coluna sairia toda vazia
        api._gravar("garantia", g)
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "r1")
        self.assertEqual(p, self.prontas)
        self.assertIn("liberada: veio vazia", info["motivo"])

    def test_processos_fora_da_lista_reprovam(self):
        self._ok()
        pm.ligar(True, "t")
        g = api.carregar("garantia")
        g.loc[g.index[:5], "id-processo"] = "999999"  # processo que a lista da extração não tem
        api._gravar("garantia", g)
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "r2")
        self.assertEqual(p, self.prontas)
        self.assertIn("garantias.pasta", info["motivo"])

    def test_varias_garantias_por_processo_e_liberacoes_por_garantia(self):
        g = api.carregar("garantia")
        g["id-processo"] = "1"  # todas no mesmo processo
        api._gravar("garantia", g)
        lib = api.carregar("liberacao-garantia")
        dup = lib.copy()
        dup["id-processo-garantia-liberacao"] = (dup["id-processo-garantia-liberacao"].astype(int) + 10000).astype(str)
        api._gravar("liberacao-garantia", pd.concat([lib, dup]).astype("string"))  # duas liberações por garantia
        conv, _ = pm.converter(self.prontas)
        self.assertEqual(len(conv["garantias"]), self.N)
        self.assertEqual(len(conv["liberacoes"]), self.N)
        self.assertEqual(set(conv["garantias"]["pasta"]), {"1001"})

    def test_api_parada_ha_dias_nao_entra(self):
        self._ok()
        Conferencia.objects.update(quando=dt.datetime(2026, 12, 16, 12, tzinfo=dt.timezone.utc))
        pm.ligar(True, "t")
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "r3", hoje=dt.date(2026, 12, 25))
        self.assertEqual(p, self.prontas)
        self.assertIn("só até 2026-12-16", info["motivo"])

    def test_sem_releitura_completa_nao_entra(self):
        self._ok(releitura=False)
        Conferencia.objects.create(fonte_nome=api.NOME_RELEITURA, resultado="incompleto", detalhe={"servicos": {
            "garantia": {"completo": False, "continua_amanha": True}}})
        pm.ligar(True, "t")
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "r4")
        self.assertEqual(p, self.prontas)
        self.assertIn("releitura completa de 'garantia'", info["motivo"])

    def test_data_da_base_e_a_menor_das_partes(self):
        self._ok()
        c = Conferencia.objects.get(fonte_nome=api.NOME_RELEITURA)
        c.detalhe["servicos"]["liberacao-garantia"] = {"completo": False, "fim_da_tabela": True, "retomada": True,
                                                       "paginas": 3}
        c.save()
        Conferencia.objects.filter(fonte_nome=api.NOME_RELEITURA).update(
            quando=dt.datetime(2026, 12, 16, 12, tzinfo=dt.timezone.utc))
        for dia, v in ((15, {"paginas": 0}),  # madrugada sem leitura (extração rodando)
                       (14, {"completo": False, "continua_amanha": True, "retomada": True, "paginas": 5}),
                       (13, {"completo": False, "continua_amanha": True, "retomada": False, "paginas": 5})):
            x = Conferencia.objects.create(fonte_nome=api.NOME_RELEITURA, resultado="incompleto",
                                           detalhe={"servicos": {"liberacao-garantia": v}})
            Conferencia.objects.filter(pk=x.pk).update(quando=dt.datetime(2026, 12, dia, 12, tzinfo=dt.timezone.utc))
        # liberação lida em várias madrugadas: as mudanças valem desde a que começou do zero...
        self.assertEqual(pm.releitura_feita("liberacao-garantia"), "2026-12-13")
        # ...mas o que foi apagado lá só sai numa leitura do início ao fim numa vez só: sem ela, o motor não usa a API
        self.assertIsNone(pm.inteira_completa("liberacao-garantia"))
        self.assertEqual(pm.inteira_completa("garantia"), "2026-12-16")
        with mock.patch.object(pm, "inteira_completa", return_value=dt.date.today().isoformat()):
            data, partes = pm.data_da_base()
        self.assertEqual(data, "2026-12-13")
        self.assertEqual(partes["releitura garantia"], "2026-12-16")
        with self.assertRaisesRegex(pm.SemDados, "numa vez só"):
            pm.data_da_base()
        self.assertEqual(partes["releitura garantia"], "2026-12-16")

    def test_registros_diferentes_que_ficariam_iguais_reprovam(self):
        self._ok()
        pm.ligar(True, "t")
        lib = api.carregar("liberacao-garantia")
        lib["valor-resgatado"] = "10.00"  # duas liberações diferentes viram linhas iguais na conversão
        lib["data-cadastro"] = "2026-12-01 10:00:00.0"
        lib["data-liberacao"] = "2026-12-01 00:00:00.0"
        lib["id-processo-garantia"] = lib["id-processo-garantia"].iloc[0]
        lib["numero-alvara"] = ""
        lib["ultima-modificacao"] = "2026-12-01 10:00:00.0"
        api._gravar("liberacao-garantia", lib)
        p, info = pm.preparar_para_rodada(self.prontas, self.raiz / "r5")
        self.assertEqual(p, self.prontas)
        self.assertIn("ficam iguais", info["motivo"])

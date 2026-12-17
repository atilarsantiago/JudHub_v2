"""ProJuris pela API: cliente SOAP com servidor falso, carga inicial, upsert sem duplicidade e trava (sem rede)."""
import io
import json
import shutil
import tempfile
import urllib.error
from pathlib import Path
from unittest import mock

import pandas as pd
from django.conf import settings
from django.test import SimpleTestCase, override_settings

from motor import projuris_api as api

USU, SEN = "usuario_inventado", "senha_inventada_123"


def _resp(corpo):
    x = (f'<soapenv:Envelope xmlns:soapenv="{api.ENV}" xmlns:ns="{api.NS}"><soapenv:Body>{corpo}'
         f'</soapenv:Body></soapenv:Envelope>')
    return x.encode("iso-8859-1")


class _Servidor:
    """ProJuris falso como o de verdade (teste ao vivo de 17/12/2026): IGNORA o filtro por ID, respeita a ordem
    (ASC/DESC) e informa o total da tabela inteira dentro de cada registro."""

    def __init__(self, ids, falhas=()):
        self.ids, self.pedidos, self.falhas = sorted(ids), [], list(falhas)

    def __call__(self, req, timeout=None, context=None):
        corpo = req.data.decode("utf-8")
        self.pedidos.append(corpo)
        if self.falhas:
            raise self.falhas.pop(0)
        if "IniciarSessao" in corpo:
            return io.BytesIO(_resp("<ns:IniciarSessaoResponse><session>sess-1</session></ns:IniciarSessaoResponse>"))
        if "EncerrarSessao" in corpo:
            return io.BytesIO(_resp('<soapenv:Fault><faultstring>PJ002 sessão inválida</faultstring></soapenv:Fault>'))
        import re
        start = int(re.search(r"<start>(\d+)</start>", corpo).group(1))
        desc = "<dir>DESC</dir>" in corpo
        self.antes_da_pagina(start)
        todos = self.ordena(sorted(self.ids, reverse=desc))
        sel = todos[start:start + api.POR_PAGINA]
        if not sel:
            return io.BytesIO(_resp("<soapenv:Fault><faultstring>Consulta não retornou registros.</faultstring>"
                                    "</soapenv:Fault>"))
        el = re.search(r"<impl:LazyListaRequest><([a-z-]+)>", corpo).group(1)
        k = re.search(r"<sort>(\w+)</sort>", corpo).group(1).lower().replace("_", "-")
        regs = "".join(f"<{el}-response><{k}>{i}</{k}><valor>{i * 10}</valor>"
                       f"<total>{self.total()}</total></{el}-response>" for i in sel)
        return io.BytesIO(_resp(f"<ns:LazyListaResponse>{regs}</ns:LazyListaResponse>"))

    def ordena(self, ids):
        return ids

    def total(self):
        return len(self.ids)

    def antes_da_pagina(self, start):
        pass


class ProjurisApiTest(SimpleTestCase):
    def setUp(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_pjapi_", dir=base))
        self.ov = override_settings(PASTA_DADOS=self.raiz)
        self.ov.enable()
        self.ext = self.raiz / "projuris" / "extracao"
        self.ext.mkdir(parents=True)
        self.livre = mock.patch.object(api, "extracao_rodando", return_value=None)
        self.livre.start()

    def tearDown(self):
        self.livre.stop()
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)

    def _csv(self, servico, ids, fim=True, total=None):
        est = {"fim": fim, **({"total": total} if total is not None else {})}
        (self.ext / f"estado_{servico}.json").write_text(json.dumps(est), encoding="utf-8")
        linhas = ["id-processo-garantia;valor;obs"] + [f"{i};{i * 10};x" for i in ids]
        csv = self.ext / f"{servico}.csv"
        csv.write_text("\n".join(linhas), encoding="utf-8-sig")
        import os
        import time
        t = time.time() + 1
        os.utime(csv, (t, t))  # o CSV final é gravado depois do estado

    def _cli(self, srv):
        return api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)

    def test_importa_so_extracao_concluida_e_sem_repetidos(self):
        self._csv("garantia", [3, 1, 2, 2], fim=False)
        self.assertFalse(api.importar_extracao("garantia")["importado"])
        self._csv("garantia", [3, 1, 2, 2])
        r = api.importar_extracao("garantia")
        self.assertEqual((r["linhas_csv"], r["registros"], r["repetidos_no_csv"], r["maior_id"]), (4, 3, 1, 3))
        self.assertEqual(list(api.carregar("garantia")["id-processo-garantia"]), ["1", "2", "3"])

    def test_incremental_pagina_upsert_e_nao_duplica(self):
        self._csv("garantia", range(1, 11))
        api.importar_extracao("garantia")
        srv = _Servidor(list(range(1, 131)))  # 120 novos: 3 páginas (50, 50, 20)
        r = api.incremental(["garantia"], cliente=self._cli(srv))["garantia"]
        self.assertEqual((r["antes"], r["recebidos"], r["depois"], r["maior_id"], r["paginas"]), (10, 120, 130, 130, 3))
        df = api.carregar("garantia")
        self.assertFalse(df["id-processo-garantia"].duplicated().any())
        self.assertIn("EncerrarSessao", srv.pedidos[-1])  # fecha a sessão (o PJ002 ao fechar não é erro)
        self.assertFalse(api.arq_sessao().exists())
        # de novo: nada novo, nada repetido
        r = api.incremental(["garantia"], cliente=self._cli(_Servidor(list(range(1, 131)))))["garantia"]
        self.assertEqual((r["recebidos"], r["depois"]), (0, 130))

    def test_senha_nunca_aparece_em_erro(self):
        self._csv("garantia", [1])
        api.importar_extracao("garantia")

        def falha(req, timeout=None, context=None):
            return io.BytesIO(_resp(f"<soapenv:Fault><faultstring>PJ001 login {USU} {SEN} recusado em "
                                    f"https://interno.invalido/x</faultstring></soapenv:Fault>"))
        with self.assertRaises(api.FalhaApi) as e:
            api.incremental(["garantia"], cliente=self._cli(falha))
        self.assertIn("PJ001", str(e.exception))
        for s in (USU, SEN, "interno.invalido"):
            self.assertNotIn(s, str(e.exception))
        self.assertFalse(api.arq_sessao().exists())

    def test_novas_tentativas_em_falha_de_rede(self):
        self._csv("garantia", [1])
        api.importar_extracao("garantia")
        erro502 = urllib.error.HTTPError("u", 502, "x", {}, io.BytesIO(b""))
        srv = _Servidor([1, 2], falhas=[TimeoutError(), erro502])
        r = api.incremental(["garantia"], cliente=self._cli(srv))["garantia"]
        self.assertEqual(r["depois"], 2)

    def test_nao_chama_api_com_extracao_rodando_nem_sem_carga_inicial(self):
        srv = _Servidor([1])
        with self.assertRaises(api.ApiIndisponivel):
            api.incremental(["garantia"], cliente=self._cli(srv))  # sem carga inicial
        self._csv("garantia", [1])
        api.importar_extracao("garantia")
        with mock.patch.object(api, "extracao_rodando", return_value="extração em andamento (processo 1)"):
            with self.assertRaises(api.ApiIndisponivel):
                api.incremental(["garantia"], cliente=self._cli(srv))
        self.assertEqual(srv.pedidos, [])  # nenhuma chamada ao ProJuris

    def test_detecta_extracao_pelo_processo_e_pela_trava(self):
        self.livre.stop()
        try:
            class P:
                pid = 42
                info = {"cmdline": ["python.exe", "-I", "-u", r"C:\x\extrair_projuris.py"]}
            with mock.patch("psutil.process_iter", return_value=[P()]):
                self.assertIn("42", api.extracao_rodando())
            with mock.patch("psutil.process_iter", return_value=[]):
                self.assertIsNone(api.extracao_rodando())
                t = self.raiz / "projuris" / "extraindo.json"
                import os
                t.write_text(json.dumps({"pid": os.getpid(), "inicio": "x", "etapa": "processo"}), encoding="utf-8")
                self.assertIn("processo", api.extracao_rodando())
                t.write_text(json.dumps({"pid": 999999, "inicio": "x", "etapa": "processo"}), encoding="utf-8")
                self.assertIsNone(api.extracao_rodando())  # órfã: o processo já morreu
                t.write_text("{", encoding="utf-8")
                self.assertIsNotNone(api.extracao_rodando())
        finally:
            self.livre.start()

    def test_conferir_com_prontas(self):
        self._csv("garantia", [1, 2, 3])
        api.importar_extracao("garantia")
        pr = self.raiz / "prontas" / "projuris" / "garantias"
        pr.mkdir(parents=True)
        pd.DataFrame({"x": [1, 2]}).to_parquet(pr / "2026-12-15.parquet")
        r = api.conferir_com_prontas(self.raiz / "prontas")
        self.assertEqual(r["garantia"], {"api": 3, "prontas": 2, "prontas_data": "2026-12-15", "diferenca": 1})
        self.assertIsNone(r["quitacao"]["api"])

    def test_importacao_recusa_csv_incompleto_ou_extracao_rodando(self):
        self._csv("garantia", [1, 2, 3], total=4)
        self.assertIn("informou 4", api.importar_extracao("garantia")["motivo"])
        self._csv("garantia", [1, 2, 3], total=3)
        import os
        est = self.ext / "estado_garantia.json"
        t = (self.ext / "garantia.csv").stat().st_mtime + 5
        os.utime(est, (t, t))
        self.assertIn("ainda não foi gravado", api.importar_extracao("garantia")["motivo"])
        self._csv("garantia", [1, 2, 3], total=3)
        with mock.patch.object(api, "extracao_rodando", return_value="extração (processo 9)"):
            self.assertIn("rodando", api.importar_extracao("garantia")["motivo"])
        self.assertTrue(api.importar_extracao("garantia")["importado"])

    def test_mudanca_na_tabela_durante_a_busca_nao_deixa_buraco(self):
        self._csv("garantia", range(1, 11))
        api.importar_extracao("garantia")

        class Muda(_Servidor):
            def __init__(self, ids, acao, quando=49):
                super().__init__(ids)
                self.acao, self.quando = acao, quando

            def antes_da_pagina(self, start):
                if start == self.quando:
                    self.acao(self.ids)
        # exclusão abaixo da posição (empurra a tabela para cima): para na emenda, grava só o trecho contínuo
        srv = Muda(list(range(1, 131)), lambda ids: ids.remove(30))
        r = api.incremental(["garantia"], cliente=self._cli(srv))["garantia"]
        self.assertEqual((r["recebidos"], r["maior_id"], r["completo"]), (40, 50, False))
        # inclusão abaixo (ID antigo gravado tarde): idem, e na vez seguinte o antigo entra
        api.arq_base("garantia").unlink()
        self._csv("garantia", range(1, 11))
        api.importar_extracao("garantia")
        srv = Muda([i for i in range(1, 131) if i != 5], lambda ids: ids.append(5))
        r = api.incremental(["garantia"], cliente=self._cli(srv))["garantia"]
        self.assertFalse(r["completo"])
        r = api.incremental(["garantia"], cliente=self._cli(_Servidor(list(range(1, 131)))))["garantia"]
        self.assertEqual((r["depois"], r["completo"], r["diferenca_total"]), (130, True, 0))
        # inclusão no topo durante a busca: entra já nesta vez, sem repetir
        srv = Muda(list(range(1, 131)), lambda ids: ids.extend([500, 501]), quando=119)  # chegam durante a busca
        r = api.incremental(["garantia"], cliente=self._cli(srv))["garantia"]
        self.assertEqual((r["recebidos"], r["depois"], r["completo"]), (2, 132, True))
        self.assertFalse(api.carregar("garantia")["id-processo-garantia"].duplicated().any())
        # um registro apagado no ProJuris: a base fica com 1 a mais, e isso aparece
        r = api.incremental(["garantia"], cliente=self._cli(_Servidor([i for i in range(1, 131) if i != 7] + [500, 501])))
        self.assertEqual(r["garantia"]["diferenca_total"], 1)

    def test_pagina_vazia_no_meio_nao_vira_fim(self):
        self._csv("garantia", [1])
        api.importar_extracao("garantia")

        class Some(_Servidor):
            def __call__(self, req, timeout=None, context=None):
                if "<start>49</start>" in req.data.decode("utf-8"):
                    return io.BytesIO(_resp("<soapenv:Fault><faultstring>Consulta não retornou registros.</faultstring>"
                                            "</soapenv:Fault>"))
                return super().__call__(req, timeout, context)
        r = api.incremental(["garantia"], cliente=self._cli(Some(list(range(1, 200)))))["garantia"]
        self.assertEqual((r["maior_id"], r["completo"], r["diferenca_total"]), (50, False, None))

    def test_acha_a_posicao_quando_muitos_foram_apagados_e_tabela_vazia(self):
        self._csv("garantia", range(1, 201))
        api.importar_extracao("garantia")
        r = api.incremental(["garantia"], cliente=self._cli(_Servidor(list(range(150, 261)))))["garantia"]
        self.assertEqual((r["recebidos"], r["maior_id"], r["completo"], r["diferenca_total"]), (60, 260, True, 149))
        # tabela vazia com a base cheia: erro de verdade, não "nada novo"
        r = api.incremental(["garantia"], cliente=self._cli(_Servidor([])))["garantia"]
        self.assertIn("tabela vazia", r["erro"])

    def test_posicao_guardada_e_total_nao_vaza(self):
        self._csv("garantia", range(1, 101))
        api.importar_extracao("garantia")
        srv = _Servidor(list(range(1, 111)))
        api.incremental(["garantia"], cliente=self._cli(srv))
        self.assertEqual(api._cursores()["garantia"]["pos"], 109)  # posição do ID 110
        srv = _Servidor(list(range(1, 121)))
        r = api.incremental(["garantia"], cliente=self._cli(srv))["garantia"]
        self.assertEqual((r["recebidos"], r["paginas"]), (10, 1))  # começa perto da posição: uma página só
        self.assertIn("<start>99</start>", srv.pedidos[1])
        # página vazia: o total de uma página anterior (de outro serviço) não vaza
        cli = self._cli(_Servidor([]))
        cli.entrar()
        cli.ultimo_total = 999
        self.assertEqual(cli.pagina("quitacao"), [])
        self.assertIsNone(cli.ultimo_total)

    def test_trava_unica_e_trava_velha_descartada(self):
        self._csv("garantia", [1])
        api.importar_extracao("garantia")
        import os
        # trava de outro processo vivo: recusa sem chamar o ProJuris
        with mock.patch.object(api, "_trava_viva", return_value=True):
            api.arq_sessao().write_text(json.dumps({"pid": os.getpid() + 1, "criado": 1}), encoding="utf-8")
            srv = _Servidor([1, 2])
            with self.assertRaises(api.ApiIndisponivel):
                api.incremental(["garantia"], cliente=self._cli(srv))
            self.assertEqual(srv.pedidos, [])
        self.assertTrue(api.arq_sessao().exists())  # não apagou a trava do outro
        # trava de processo que já morreu: descartada
        api.arq_sessao().write_text(json.dumps({"pid": 999999, "criado": 1}), encoding="utf-8")
        r = api.incremental(["garantia"], cliente=self._cli(_Servidor([1, 2])))
        self.assertEqual(r["garantia"]["depois"], 2)
        self.assertFalse(api.arq_sessao().exists())

    def test_sem_configuracao_nao_deixa_trava(self):
        self._csv("garantia", [1])
        api.importar_extracao("garantia")
        with mock.patch.dict("os.environ", {"PROJURIS_ENDERECO": "", "PROJURIS_USUARIO": "", "PROJURIS_SENHA": ""}):
            with self.assertRaises(api.ApiIndisponivel):
                api.incremental(["garantia"])
        self.assertFalse(api.arq_sessao().exists())
        with self.assertRaises(api.ApiIndisponivel):
            api.Cliente("http://sem-tls.invalido", USU, SEN)

    def test_limite_de_paginas_grava_o_trecho_e_continua_depois(self):
        self._csv("garantia", [1])
        api.importar_extracao("garantia")
        r = api.incremental(["garantia"], cliente=self._cli(_Servidor(list(range(1, 200)))), max_paginas=2)["garantia"]
        self.assertEqual((r["recebidos"], r["completo"], r["maior_id"]), (98, False, 99))
        r = api.incremental(["garantia"], cliente=self._cli(_Servidor(list(range(1, 200)))))["garantia"]
        self.assertEqual((r["depois"], r["completo"], r["diferenca_total"]), (199, True, 0))

    def test_para_se_vier_fora_de_ordem(self):
        self._csv("garantia", [1])
        api.importar_extracao("garantia")

        class Desc(_Servidor):
            def ordena(self, ids):
                return sorted(ids, reverse=True)
        r = api.incremental(["garantia"], cliente=self._cli(Desc(list(range(1, 80)))))["garantia"]
        self.assertIn("ordem crescente", r["erro"])
        self.assertEqual(len(api.carregar("garantia")), 1)  # nada gravado

    def test_fora_do_ar_confere_a_extracao_antes_de_tentar_de_novo_e_login_nao_espera(self):
        self._csv("garantia", [1])
        api.importar_extracao("garantia")
        e503 = lambda: urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b""))  # noqa: E731
        # login com 503: desiste na hora, sem esperar 40 minutos
        srv = _Servidor([1, 2], falhas=[e503()])
        dormiu = []
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=dormiu.append)
        with self.assertRaises(api.FalhaApi):
            api.incremental(["garantia"], cliente=cli)
        self.assertEqual(dormiu, [])
        # 503 numa página: na volta da espera, a extração da outra frente começou -> não entra por cima
        srv = _Servidor([1, 2])
        cli = self._cli(srv)
        real = srv.__call__
        estado = {"n": 0}

        def abrir(req, timeout=None, context=None):
            if "LazyLista" in req.data.decode("utf-8") and estado["n"] == 0:
                estado["n"] += 1
                raise e503()
            return real(req, timeout, context)
        cli._abrir = abrir
        ocupado = iter([None, None, None, "extração começou"])
        with mock.patch.object(api, "extracao_rodando", side_effect=lambda: next(ocupado)):
            with self.assertRaises(api.ApiIndisponivel):
                api.incremental(["garantia"], cliente=cli)
        self.assertFalse(api.arq_sessao().exists())

    def test_trava_sai_mesmo_se_encerrar_a_sessao_falhar(self):
        self._csv("garantia", [1])
        api.importar_extracao("garantia")
        srv = _Servidor([1, 2])
        real = srv.__call__

        def abrir(req, timeout=None, context=None):
            if "EncerrarSessao" in req.data.decode("utf-8"):
                raise urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b""))
            return real(req, timeout, context)
        dormiu = []
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=abrir, dormir=dormiu.append)
        api.incremental(["garantia"], cliente=cli)
        self.assertEqual(dormiu, [])  # não espera 20 min para encerrar
        self.assertFalse(api.arq_sessao().exists())


from django.test import TestCase  # noqa: E402

from motor.models import Conferencia  # noqa: E402


class ProjurisNoAtualizarTest(TestCase):
    def setUp(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_pjatu_", dir=base))
        self.ov = override_settings(PASTA_DADOS=self.raiz)
        self.ov.enable()
        self.livre = mock.patch.object(api, "extracao_rodando", return_value=None)
        self.livre.start()

    def tearDown(self):
        self.livre.stop()
        self.ov.disable()
        shutil.rmtree(self.raiz, ignore_errors=True)

    def _bases(self):
        for s in api.SERVICOS:
            k = api.chave(s)
            api._gravar(s, pd.DataFrame({k: ["1"]}).astype("string"))

    def test_sem_carga_inicial_nao_faz_nada(self):
        self.assertIsNone(api.atualizar_antes_do_motor())
        self.assertFalse(api.incremental_devido())

    def test_testes_nunca_chamam_o_projuris_de_verdade(self):
        with self.assertRaises(api.ApiIndisponivel):
            api.Cliente("https://projuris.invalido/ws", USU, SEN)

    def test_ocupado_ou_fora_do_ar_vira_aviso_e_nao_impede(self):
        self._bases()
        with mock.patch.object(api, "extracao_rodando", return_value="extração (processo 7)"):
            c = api.atualizar_antes_do_motor()
        self.assertEqual(c.resultado, "ocupado")
        self.assertFalse(api.incremental_devido())  # acabou de tentar
        with mock.patch.object(api, "Cliente", side_effect=api.FalhaApi("HTTP 404")):
            c = api.atualizar_antes_do_motor()
        self.assertEqual(c.resultado, "erro")
        self.assertNotIn(SEN, json.dumps(c.detalhe))
        self.assertFalse(api.arq_sessao().exists())

    def test_busca_e_registra(self):
        self._bases()

        class S(_Servidor):
            pass
        srv = S(list(range(1, 4)))
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}):
            c = api.atualizar_antes_do_motor(cliente=cli)
        self.assertEqual((c.resultado, c.detalhe["recebidos"]), ("atualizada", 2))
        s = api.situacao()
        self.assertEqual(s["ultima"].pk, c.pk)
        self.assertFalse(s["usa_no_motor"])

    def test_agendador_busca_antes_da_rodada_e_segue_se_ocupado(self):
        from motor.management.commands import agendador as cmd
        self._bases()
        ordem = []
        c = cmd.Command()
        with mock.patch.object(api, "extracao_rodando", return_value="ocupado"), \
                mock.patch.object(c, "_rodada_devida", return_value=True), \
                mock.patch.object(c, "_rodar_motor", side_effect=lambda: ordem.append("motor")), \
                mock.patch.object(cmd.atualizacao, "ler_pedido", return_value=None), \
                mock.patch.object(cmd.atualizacao, "ler_trava", return_value=None), \
                mock.patch.object(cmd.fontes, "publicacao_pendente", return_value=None), \
                mock.patch.object(c, "_sinal", create=True), mock.patch.object(c, "_trava_presa", None, create=True):
            c.stdout = io.StringIO()
            c.passada(0)
        self.assertEqual(ordem, ["motor"])
        self.assertEqual(Conferencia.objects.get(fonte_nome=api.NOME_FONTE).resultado, "ocupado")

    def test_no_agendador_nao_espera_fora_do_ar_e_respeita_o_prazo(self):
        self._bases()
        dormiu = []

        def fora(req, timeout=None, context=None):
            if "LazyLista" in req.data.decode("utf-8"):
                raise urllib.error.HTTPError("u", 503, "x", {}, io.BytesIO(b""))
            return _Servidor([1])(req, timeout, context)
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=fora, dormir=dormiu.append)
        c = api.atualizar_antes_do_motor(cliente=cli)
        self.assertEqual(c.resultado, "erro")
        self.assertEqual(dormiu, [])  # nada de 20 minutos de espera antes da rodada
        self.assertFalse(api.arq_sessao().exists())
        # prazo: grava o trecho contínuo que leu, marca incompleto e a próxima vez continua dali
        srv = _Servidor(list(range(1, 300)))
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        relogio = iter(range(0, 10000, 50))
        antes = len(api.carregar("garantia"))
        with mock.patch.object(api.time, "monotonic", side_effect=lambda: next(relogio)), \
                mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}):
            r = api.incremental(cliente=cli, prazo_s=120)["garantia"]
        self.assertFalse(r["completo"])
        df = api.carregar("garantia")
        self.assertEqual(len(df), antes + r["recebidos"])
        self.assertEqual(df["id-processo-garantia"].astype(int).max(), len(df))  # contínuo: 1..N, sem buraco

    def test_sem_configuracao_aparece_como_tal(self):
        self._bases()
        with mock.patch.dict("os.environ", {"PROJURIS_ENDERECO": "", "PROJURIS_USUARIO": "", "PROJURIS_SENHA": ""}), \
                mock.patch("sys.argv", ["manage.py", "agendador"]):
            c = api.atualizar_antes_do_motor()
        self.assertEqual(c.resultado, "sem_config")
        self.assertFalse(api.arq_sessao().exists())

    def test_erro_recente_pula_a_busca_e_excecao_nao_impede_a_rodada(self):
        from motor.management.commands import agendador as cmd
        self._bases()
        Conferencia.objects.create(fonte_nome=api.NOME_FONTE, resultado="erro", detalhe={"erro": "x"})
        self.assertTrue(api.buscou_ha_pouco())
        ordem = []
        c = cmd.Command()
        c.stdout = io.StringIO()
        base = dict(ler_pedido=None, ler_trava=None)
        with mock.patch.object(c, "_rodada_devida", return_value=True), \
                mock.patch.object(c, "_rodar_motor", side_effect=lambda: ordem.append("motor")), \
                mock.patch.object(cmd.atualizacao, "ler_pedido", return_value=base["ler_pedido"]), \
                mock.patch.object(cmd.atualizacao, "ler_trava", return_value=None), \
                mock.patch.object(cmd.fontes, "publicacao_pendente", return_value=None), \
                mock.patch.object(c, "_trava_presa", None, create=True), \
                mock.patch.object(api, "atualizar_antes_do_motor") as busca:
            c.passada(0)
            busca.assert_not_called()  # erro há pouco: o motor não espera um ProJuris travado
            Conferencia.objects.all().delete()
            busca.side_effect = OSError("banco travado")
            c.passada(0)
        self.assertEqual(ordem, ["motor", "motor"])

    def test_prazo_esgotado_marca_incompleto(self):
        self._bases()
        srv = _Servidor(list(range(1, 300)))
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        relogio = iter(range(0, 10000, 50))
        with mock.patch.object(api.time, "monotonic", side_effect=lambda: next(relogio)), \
                mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}):
            c = api.atualizar_antes_do_motor(cliente=cli)
        self.assertEqual(c.resultado, "incompleto")

    def test_busca_recente_qualquer_resultado_pula_a_pre_rodada(self):
        from django.utils import timezone
        import datetime as dt
        c = Conferencia.objects.create(fonte_nome=api.NOME_FONTE, resultado="incompleto", detalhe={"recebidos": 3})
        self.assertTrue(api.buscou_ha_pouco())
        Conferencia.objects.filter(pk=c.pk).update(quando=timezone.now() - dt.timedelta(minutes=11))
        self.assertFalse(api.buscou_ha_pouco())
        Conferencia.objects.filter(pk=c.pk).update(resultado="erro")
        self.assertTrue(api.buscou_ha_pouco())

    def test_tela_mostra_a_diferenca_com_o_total(self):
        from django.contrib.auth.models import Group, User
        from django.urls import reverse
        self._bases()
        Conferencia.objects.create(fonte_nome=api.NOME_FONTE, resultado="sem_mudanca",
                                   detalhe={"recebidos": 0, "diferenca_total": {"garantia": 1, "quitacao": -2}})
        u = User.objects.create_user("t_analista")
        u.groups.add(Group.objects.get(name="Analista da Judicialização"))
        self.client.force_login(u)
        t = self.client.get(reverse("motor:atualizar")).content.decode()
        self.assertIn("a base não bate com o total do ProJuris", t)
        self.assertIn("garantia: 1 a mais aqui (apagado lá)", t)
        self.assertIn("quitacao: faltam 2", t)

    def test_servico_com_dados_estranhos_nao_bloqueia_os_outros_e_recuo_guarda_a_posicao(self):
        self._bases()

        class SoGarantiaEstranha(_Servidor):
            def __call__(self, req, timeout=None, context=None):
                corpo = req.data.decode("utf-8")
                if "LazyLista" in corpo and "GarantiaWS" in req.full_url and "Liberacao" not in req.full_url:
                    return io.BytesIO(_resp("<ns:LazyListaResponse><garantia-response><valor>1</valor>"
                                            "</garantia-response></ns:LazyListaResponse>"))
                return super().__call__(req, timeout, context)
        srv = SoGarantiaEstranha([1])
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "quitacao")}):
            c = api.atualizar_antes_do_motor(cliente=cli, prazo_s=None)
            self.assertEqual(c.resultado, "erro")
            self.assertIn("sem ID", c.detalhe["erro"])
            self.assertIn("quitacao", c.detalhe["servicos"])  # a quitação foi buscada mesmo assim
            self.assertNotIn("quitacao", c.detalhe["erro"])
            self.assertTrue(c.detalhe["servicos"]["quitacao"]["completo"])
        # sem tempo para todos: o pulado não vira erro falso
        relogio = iter(range(0, 100000, 100))
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=_Servidor([1]), dormir=lambda s: None)
        with mock.patch.object(api.time, "monotonic", side_effect=lambda: next(relogio)), \
                mock.patch.object(api, "SERVICOS", {k: api.SERVICOS[k] for k in ("garantia", "quitacao")}):
            c = api.atualizar_antes_do_motor(cliente=cli, prazo_s=150)
        self.assertEqual(c.resultado, "incompleto")

    def test_recuo_interrompido_guarda_a_posicao(self):
        self._bases()
        api.arq_base("garantia").unlink()
        csv = Path(settings.PASTA_DADOS) / "projuris" / "extracao"
        csv.mkdir(parents=True, exist_ok=True)
        (csv / "estado_garantia.json").write_text(json.dumps({"fim": True}), encoding="utf-8")
        (csv / "garantia.csv").write_text("id-processo-garantia;valor\n" + "\n".join(f"{i};1" for i in range(1, 201)),
                                          encoding="utf-8-sig")
        import os
        import time as t
        os.utime(csv / "garantia.csv", (t.time() + 1, t.time() + 1))
        api.importar_extracao("garantia")
        self.assertEqual(api._cursores()["garantia"]["pos"], 199)
        srv = _Servidor(list(range(150, 261)))  # 149 apagados lá: a posição guardada passou do lugar
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}):
            api.incremental(cliente=cli, max_paginas=1)
        self.assertLess(api._cursores()["garantia"]["pos"], 199)  # o recuo ficou guardado
        cli = api.Cliente("https://projuris.invalido/ws", USU, SEN, abrir=srv, dormir=lambda s: None)
        with mock.patch.object(api, "SERVICOS", {"garantia": api.SERVICOS["garantia"]}):
            r = api.incremental(cliente=cli)["garantia"]
        self.assertEqual((r["maior_id"], r["completo"]), (260, True))

"""Acompanhamento da Judicialização: regra por processo (igual à do painel), mudanças, filtro de período e permissões."""
import datetime as dt
import json
import shutil
import tempfile
from pathlib import Path
from unittest import mock

import pandas as pd
from django.conf import settings
from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from auditoria.models import RegistroAuditoria
from contas.perfis import ADMINISTRADOR, ANALISTA, GESTAO
from motor import acompanhamento as acomp
from motor import acompanhamento_views as av

# números de processo fictícios (20 dígitos), só para o teste
P = {i: f"{i:07d}0020268990001" for i in range(1, 9)}


def _d(s):
    return pd.Timestamp(s) if s else pd.NaT


def _esteira(linhas):
    cols = ["numero_do_processo_liminar", "processo_principal", "setor_area_responsavel", "data_do_input",
            "tipo_de_pendencia", "data_da_liminar", "responsavel_disitribuicao",
            "data_da_disitrbuicao_dados_preenche_inicio_monitoramento", "responsavel_monitoramento", "esteira_a_tratar",
            "data_da_conclusao_envio_para_jc", "jc_movimentado_pbl", "jc_cadastrado_no_projuris",
            "jc_data_de_cadastro_projuris", "jc_analista_de_qualidade_responsavel"]
    df = pd.DataFrame([dict(zip(cols, x)) for x in linhas], columns=cols)
    for c in ("data_do_input", "data_da_liminar", "data_da_disitrbuicao_dados_preenche_inicio_monitoramento",
              "data_da_conclusao_envio_para_jc", "jc_data_de_cadastro_projuris"):
        df[c] = pd.to_datetime(df[c])
    return df


def _gravar(prontas, sistema, tabela, df, data="2026-12-16"):
    p = Path(prontas) / sistema / tabela / f"{data}.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(p, index=False)


def montar_prontas(raiz, variante=0):
    """Bases fictícias: duas esteiras, Kanban, Acervo, ProJuris e PBL."""
    pr = Path(raiz) / "prontas"
    geral = [
        # processo 1: duas linhas; a mais recente (input) diz Credenciamento; nenhuma concluída
        (P[1], None, "Jurídico", "2026-01-10", "Solicitado peticionamento", "2025-05-01", "Ana", "2026-01-11", "Bia",
         "X", None, None, None, None, None),
        (P[1], None, "CREDENCIAMENTO", "2026-02-10", "Solicitado peticionamento", "2025-05-01", None, None, "Caio",
         "X", None, None, None, None, None),
        # processo 2: uma linha concluída -> concluído (mesmo com a outra em aberto), cadastrado no ProJuris
        (None, P[2], "Jurídico/Concluído", "2026-03-01", None, "2023-02-01", "Ana", "2026-03-02", "Bia", "Y",
         "2026-03-05", "Sim", "Sim", "2026-03-06", "Davi"),
        (None, P[2], "Auditoria", "2026-01-01", None, "2023-02-01", None, None, None, "Y", None, None, None, None, None),
        # processo 3: sem data da liminar, sem distribuição
        (P[3], None, "diagnostico", "2026-04-01", None, None, None, None, None, None, None, None, None, None, None),
        # processo 4: liminar de 2019 (fora de "Desde 2022")
        (P[4], None, "Farmácia", "2026-04-02", None, "2019-07-01", None, None, None, None, None, None, None, None, None),
        # linha sem número de processo válido: não entra
        ("123", None, "Jurídico", "2026-04-02", None, "2026-01-01", None, None, None, None, None, None, None, None, None),
    ]
    if variante == 1:  # rodada seguinte: 1 concluiu, 3 foi distribuído e mudou de responsável, 4 saiu, 5 entrou
        geral = [g for g in geral if g[0] != P[4]]
        geral[1] = (P[1], None, "Jurídico/Concluído", "2026-02-10", None, "2025-05-01", None, None, "Caio", "X",
                    "2026-12-16", None, "Sim", None, "Davi")
        geral[4] = (P[3], None, "diagnostico", "2026-04-01", None, None, "Ana", "2026-12-16", "Eva", None, None, None,
                    None, None, None)
        geral.append((P[5], None, "TEA/MEDPREV", "2026-12-16", None, "2026-12-01", None, None, None, None, None, None,
                      None, None, None))
    _gravar(pr, "planilha_judicializacao", "esteira_geral", _esteira(geral))
    _gravar(pr, "planilha_judicializacao", "esteira_tea", _esteira([
        (P[1], None, "MedPrev/TEA", "2026-01-05", None, "2025-05-01", None, None, None, None, None, None, None, None,
         None)]))
    _gravar(pr, "planilha_judicializacao", "kanban", pd.DataFrame({
        "chave_processo": [P[1], P[6], P[6]], "setor_final": ["X", "Jurídico", "Diagnóstico"],
        "etapa_esteira": ["5 - MONITORAMENTO", "2 - PRÉ ANALISE", "3 - DIAGNÓSTICO"]}))
    _gravar(pr, "planilha_judicializacao", "acervo", pd.DataFrame({"chave_processo": [P[6], P[7]]}))
    _gravar(pr, "projuris", "processos", pd.DataFrame({"chave_processo": [P[1], P[3], P[7]],
                                                       "natureza": ["Cível", "Trabalhista", "Cível"]}))
    # PBL: P1 tem liminar, P2 tem bloqueio, P6 está na PBL sem liminar nem bloqueio (não conta, como no painel) e o número
    # de P3 é o de uma liminar guardada dentro do processo de P1 (conta)
    _gravar(pr, "pbl", "processos", pd.DataFrame({"id": [10, 20, 60], "chave_processo": [P[1], P[2], P[6]]}))
    _gravar(pr, "pbl", "liminares", pd.DataFrame({"id": ["1", "2"], "idprocesso": [10, 10],
                                                   "numeroliminar": [P[1], P[3]], "statusoperacional": ["Ativo", "Ativo"]}))
    _gravar(pr, "pbl", "bloqueios", pd.DataFrame({"id": ["7"], "idprocesso": [20], "numerobloqueio": [None],
                                                   "statusoperacional": ["Finalizado"]}))
    return pr


class _Tmp:
    def __enter__(self):
        base = Path(settings.PASTA_DADOS) / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self.raiz = Path(tempfile.mkdtemp(prefix="teste_acomp_", dir=base))
        return self.raiz

    def __exit__(self, *a):
        shutil.rmtree(self.raiz, ignore_errors=True)


class RegraTest(TestCase):
    def test_um_registro_por_processo_com_a_regra_do_painel(self):
        with _Tmp() as t:
            r, info = acomp.retrato(montar_prontas(t))
            r = r.set_index("k")
            self.assertEqual(sorted(r.index), sorted([P[1], P[2], P[3], P[4], P[6], P[7]]))
            self.assertEqual(info["sem_chave"], 1)
            # setor da linha mais recente pela data do input (a da esteira TEA é mais antiga)
            self.assertEqual(r.at[P[1], "s"], "CREDENCIAMENTO")
            self.assertFalse(r.at[P[1], "conc"])
            self.assertEqual(r.at[P[1], "rmon"], "Caio")
            self.assertTrue(r.at[P[1], "dist"])
            self.assertEqual(r.at[P[1], "etapa"], "5 - MONITORAMENTO")
            # alguma linha concluída: concluído
            self.assertTrue(r.at[P[2], "conc"])
            self.assertEqual(r.at[P[2], "s"], "CONCLUÍDO")
            self.assertTrue(r.at[P[2], "cad_pj"] and r.at[P[2], "mov_pbl"] and r.at[P[2], "tem_conc"])
            # nomes de setor normalizados pela tabela do próprio motor
            self.assertEqual(r.at[P[3], "s"], acomp.normalizar_setor("diagnostico"))
            self.assertEqual(r.at[P[3], "s"], "DIAGNÓSTICO")
            self.assertFalse(r.at[P[3], "dist"])
            # só no Kanban (setor final da última linha) e só no Acervo (sem setor)
            self.assertEqual((r.at[P[6], "aba"], r.at[P[6], "s"]), ("KANBAN", "DIAGNÓSTICO"))
            self.assertEqual((r.at[P[7], "aba"], r.at[P[7], "s"]), ("ACERVO", "SEM INFORMAÇÃO"))
            # ProJuris (cível como no painel: fora do ProJuris conta como cível) e PBL
            self.assertEqual((r.at[P[3], "pj"], r.at[P[3], "civ"]), (True, False))
            self.assertEqual((r.at[P[2], "pj"], r.at[P[2], "civ"]), (False, True))
            self.assertEqual((r.at[P[1], "pbl"], r.at[P[2], "pbl"], r.at[P[3], "pbl"]), (True, True, True))
            self.assertEqual((r.at[P[6], "pbl"], r.at[P[7], "pbl"]), (False, False))

    def test_tabela_de_setores_e_a_do_motor(self):
        setn, ordem = acomp.constantes_do_motor()
        self.assertIn("JURIDICO/CONCLUIDO", setn)
        self.assertEqual(acomp.normalizar_setor("  jurídico/concluído "), "CONCLUÍDO")
        self.assertEqual(ordem[0], "esteira_distribuicao")

    def test_sim_nao_por_palavra(self):
        for v, esperado in (("Sim", True), ("S", True), ("sim, em 10/12", True), ("SEM CADASTRO", False), ("Não", False),
                            ("N", False), ("Pendente", False), ("", None), (None, None), ("Solicitado", None)):
            self.assertEqual(acomp._sim_nao(v), esperado, v)

    def test_conferencia_com_o_painel(self):
        with _Tmp() as t:
            r, _ = acomp.retrato(montar_prontas(t))
            def agg(g):
                a = g[~g.conc]
                return {"n": len(g), "ab": len(a), "pj": int(a.pj.sum()), "pbl": int(a.pbl.sum())}
            SET = {"all": {s: agg(g) for s, g in r.groupby("s")}, "civ": {s: agg(g) for s, g in r[r.civ].groupby("s")},
                   "proc": len(r)}
            dj = t / "dados.json"
            dj.write_text(json.dumps({"SET": SET}), encoding="utf-8")
            self.assertTrue(acomp.conferir_com_o_painel(r, dj)["ok"])
            SET["all"]["CREDENCIAMENTO"]["ab"] += 1
            dj.write_text(json.dumps({"SET": SET}), encoding="utf-8")
            c = acomp.conferir_com_o_painel(r, dj)
            self.assertFalse(c["ok"])
            self.assertEqual(c["diferencas"][0]["setor"], "CREDENCIAMENTO")
            SET["all"]["CREDENCIAMENTO"]["ab"] -= 1
            SET["all"]["CREDENCIAMENTO"]["pbl"] += 1  # PBL contada diferente do painel também aparece
            dj.write_text(json.dumps({"SET": SET}), encoding="utf-8")
            self.assertFalse(acomp.conferir_com_o_painel(r, dj)["ok"])

    def test_mudancas_entre_rodadas(self):
        with _Tmp() as t:
            antes, _ = acomp.retrato(montar_prontas(t / "a"))
            depois, _ = acomp.retrato(montar_prontas(t / "b", variante=1))
            m = acomp.mudancas(depois, antes)
            por = {tp: sorted(m.k[m.tipo == tp]) for tp in acomp.TIPOS_MUDANCA}
            self.assertEqual(por["entrou"], [P[5]])
            self.assertEqual(por["saiu"], [P[4]])
            self.assertEqual(por["concluiu"], [P[1]])
            self.assertEqual(por["distribuido"], [P[3]])
            self.assertEqual(por["responsavel"], [P[3]])
            self.assertEqual(por["cadastro_projuris"], [P[1]])
            self.assertEqual(por["reabriu"], [])
            self.assertEqual(acomp.mudancas(depois, None).empty, True)


class PeriodoTest(TestCase):
    def test_desde_2022_inclui_sem_data_e_tira_anteriores(self):
        df = pd.DataFrame({"k": list("abcd"), "dlim": [dt.date(2019, 1, 1), None, dt.date(2022, 3, 1), dt.date(2026, 1, 1)]})
        f, n = av.filtrar(df, "desde2022")
        self.assertEqual(list(f.k), ["b", "c", "d"])
        self.assertEqual(n, {"sem_data_incluidos": 1, "antes_de_2022_fora": 1, "futuro_incluidos": 0})
        f, n = av.filtrar(df, "2026")
        self.assertEqual(list(f.k), ["d"])
        self.assertEqual(n, {"sem_data_fora": 1})


def _usuario(login, perfil):
    u = User.objects.create_user(login)
    u.groups.add(Group.objects.get(name=perfil))
    return u


class TelaTest(TestCase):
    def setUp(self):
        self.tmp = _Tmp()
        t = self.tmp.__enter__()
        self.pasta = t / "motor" / "2026-12-16_120000_1"
        self.pasta.mkdir(parents=True)
        ant = t / "motor" / "2026-12-16_110000_1"
        ant.mkdir(parents=True)
        dj = t / "dados.json"
        dj.write_text("{}", encoding="utf-8")
        acomp.construir(montar_prontas(t / "a"), dj, ant)
        acomp.construir(montar_prontas(t / "b", variante=1), dj, self.pasta, anterior=ant)
        av._ler.cache_clear()
        self.p = mock.patch("motor.painel.rodada_pedida", return_value=self.pasta)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.__exit__()

    def test_gestao_ve_totais_sem_nomes_nem_processos(self):
        self.client.force_login(_usuario("g", GESTAO))
        r = self.client.get(reverse("motor:acompanhamento"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Em aberto por setor")
        for proibido in ("Caio", "Eva", "Davi", P[1], P[3]):
            self.assertNotContains(r, proibido)
        self.assertContains(r, "nomes ocultos para o seu perfil")

    def test_analista_ve_nomes_e_processos(self):
        self.client.force_login(_usuario("a", ANALISTA))
        r = self.client.get(reverse("motor:acompanhamento"))
        for visivel in ("Caio", "Eva", P[1]):
            self.assertContains(r, visivel)

    def test_filtro_de_periodo_fica_na_sessao(self):
        self.client.force_login(_usuario("a", ANALISTA))
        r = self.client.get(reverse("motor:acompanhamento"), {"periodo": "2023"})
        self.assertContains(r, "Acompanhamento da Judicialização · 2023")
        self.assertNotContains(r, "Caio")  # o processo 1 é de 2025
        r = self.client.get(reverse("motor:acompanhamento"))
        self.assertContains(r, "Acompanhamento da Judicialização · 2023")
        r = self.client.get(reverse("motor:acompanhamento"), {"periodo": "1999"})  # inválido: fica o da sessão
        self.assertContains(r, "· 2023")

    def test_baixar_html_respeita_o_perfil_e_fica_registrado(self):
        self.client.force_login(_usuario("g", GESTAO))
        r = self.client.get(reverse("motor:acompanhamento_baixar"))
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r["Content-Disposition"])
        html = r.content.decode()
        self.assertIn("<style>", html)
        self.assertNotIn("<script", html)
        for proibido in ("Caio", P[1], "csrfmiddlewaretoken"):
            self.assertNotIn(proibido, html)
        ev = RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.EXPORTACAO).latest("id")
        self.assertEqual((ev.detalhe["com_nomes"], ev.detalhe["com_processos"]), (False, False))
        self.client.force_login(_usuario("a", ANALISTA))
        html = self.client.get(reverse("motor:acompanhamento_baixar")).content.decode()
        self.assertIn("Caio", html)
        self.assertIn(P[1], html)

    def test_sem_permissao(self):
        u = User.objects.create_user("x")
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse("motor:acompanhamento")).status_code, 403)
        self.assertEqual(self.client.get(reverse("motor:acompanhamento_baixar")).status_code, 403)

    def test_acompanhamento_pela_metade_nao_quebra_a_tela(self):
        (self.pasta / acomp.ARQ_RESUMO).unlink()  # a montagem parou depois dos parquets
        av._ler.cache_clear()
        self.client.force_login(_usuario("g", GESTAO))
        r = self.client.get(reverse("motor:acompanhamento"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "ainda não tem o acompanhamento")
        self.assertEqual(self.client.get(reverse("inicio")).status_code, 200)

    def test_inicio_mostra_os_numeros(self):
        self.client.force_login(_usuario("g", GESTAO))
        r = self.client.get(reverse("inicio"))
        self.assertContains(r, "Em aberto sem distribuição")
        self.assertContains(r, reverse("motor:acompanhamento"))


class TextoRaroTest(TestCase):
    def test_texto_raro_vira_outro_para_quem_nao_ve_processos(self):
        f = pd.DataFrame({"k": [str(i) for i in range(12)],
                          "s": ["FARMÁCIA"] + ["SETOR DIGITADO DRA X"] * 2 + ["CREDENCIAMENTO"] * 9,
                          "etapa": ["Etapa rara"] + ["2 - PRÉ ANALISE"] * 11,
                          "pend": ["falar com Fulano"] * 3 + ["Autorização e Garantia"] * 9})
        g = av._sem_texto_raro(f)
        self.assertEqual(g.s.tolist()[:3], ["FARMÁCIA", "OUTRO SETOR", "OUTRO SETOR"])  # setor do motor fica
        self.assertEqual(g.etapa[0], "Outra etapa")
        self.assertEqual(set(g.pend), {"Outro (texto livre)", "Autorização e Garantia"})

    def test_mesmo_texto_em_varias_linhas_de_um_processo_so_conta_uma_vez(self):
        f = pd.DataFrame({"k": ["1"] * 6 + [str(i) for i in range(2, 8)], "s": ["CREDENCIAMENTO"] * 12,
                          "etapa": [None] * 12, "pend": ["nome de alguém"] * 6 + ["Outro"] * 6})
        self.assertNotIn("nome de alguém", set(av._sem_texto_raro(f).pend))


class PermissaoTest(TestCase):
    def test_ver_equipe_so_para_administrador_e_analista(self):
        for perfil, tem in ((ADMINISTRADOR, True), (ANALISTA, True), (GESTAO, False)):
            g = Group.objects.get(name=perfil)
            self.assertEqual(g.permissions.filter(codename="ver_equipe").exists(), tem, perfil)

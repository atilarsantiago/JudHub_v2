"""Filtros Tema e Petição pelo escritório e o Jurídico separado pelo perfil da PBL (motor/painel_farol.py).

O teste de ouro dos números (sem filtro, todo quadro igual ao do modelo; Tema "Home care" igual ao Tipo de demanda HOME CARE;
TEA = soma dos dois tipos; as quatro situações de petição somam o total; os três perfis do Jurídico somam o Jurídico) foi
feito no navegador com o painel da rodada; aqui fica o que se confere sem as bases."""
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from . import painel, painel_farol as pf


class PainelFarolTest(SimpleTestCase):
    def setUp(self):
        self.modelo = painel.MODELO.read_text(encoding="utf-8")

    def test_cada_trecho_aparece_uma_vez_no_modelo(self):
        for velho, _ in pf.TROCAS + pf.SO_INTERNA:
            self.assertEqual(self.modelo.count(velho), 1, velho[:60])
        for velho, _ in pf.GERAIS:
            self.assertIn(velho, self.modelo)

    def test_interna_tem_os_dois_filtros_e_a_area_separada(self):
        html = painel.montar_html(b'{"x": 1}', externo=False)
        for t in ('id="f_tema"', 'id="f_pet"', "TEMA_OK(r[6])", "TEMA_OK(l[6])", "PET(c) !== F.pet", "avisoTP();",
                  "tema:'', pet:''}", "'Jurídico - Gestão'", "'Jurídico - Cadastro'", "'Jurídico (outros)'",
                  "getElementById('ia_proc_A')"):
            self.assertIn(t, html)
        self.assertNotIn("dv('area', c[8])", html)
        self.assertNotIn("dv('area', x[8])", html)
        self.assertIn("const AREA = c => { const a = DIC.area[c[8]];", html)  # não chama a si mesma

    def test_externa_esconde_a_peticao_e_nao_cita_a_tabela_por_processo(self):
        html = painel.montar_html(b'{"x": 1}', externo=True)
        self.assertIn("const IA_TEM = () => false;", html)
        self.assertNotIn("ia_proc_", html)
        self.assertIn('id="f_tema"', html)

    def test_tema_segue_os_mesmos_tipos_de_demanda(self):
        self.assertIn("['TEA', ['TERAPIA TEA / NEURODESENVOLVIMENTO', 'TERAPIA MULTIDISCIPLINAR (OUTROS)']]", pf.AJUDA)
        self.assertIn("['Home care', ['HOME CARE / INTERNAÇÃO DOMICILIAR']]", pf.AJUDA)

    def test_peticao_com_a_regra_das_colunas_do_escritorio(self):
        js = pf.PET_INTERNO
        self.assertIn("v === 'Aguardando execução' ? PETS[0]", js)
        self.assertIn("(v === 'Finalizada' || v === 'Executada') ? PETS[1]", js)
        self.assertIn("v ? PETS[2] : PETS[3]", js)
        self.assertIn("escritorio_ultima_situacao", js)

    def test_modelo_sem_o_trecho_nao_monta(self):
        quebrado = self.modelo.replace("LOC = false; avisoSF(); }", "LOC = false; }")
        with self.assertRaises(pf.TrechoAusente):
            pf.aplicar(quebrado)
        with mock.patch.object(pf, "aplicar", side_effect=pf.TrechoAusente("x")):
            with self.assertRaises(painel.PainelInvalido):
                painel.montar_html(b'{"x": 1}', externo=False)


class PainelFarolSintaxeTest(SimpleTestCase):
    """O JS do painel montado passa no node --check (nas duas versões). Pula se o node não está na máquina."""

    def test_js_sem_erro_de_sintaxe(self):
        import re as _re
        import shutil as _sh
        import subprocess as _sp
        import tempfile as _tf
        node = _sh.which("node")
        if not node:
            self.skipTest("node não está nesta máquina")
        for externo in (False, True):
            html = painel.montar_html(b'{"x": 1}', externo=externo)
            blocos = [b for a, b in _re.findall(r"<script([^>]*)>(.*?)</script>", html, _re.S)
                      if "src=" not in a and ("type=" not in a or "javascript" in a)]
            self.assertTrue(blocos)
            for i, js in enumerate(blocos):
                with _tf.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
                    f.write(js)
                try:
                    r = _sp.run([node, "--check", f.name], capture_output=True, text=True, encoding="utf-8", errors="replace")
                finally:
                    Path(f.name).unlink()
                self.assertEqual(r.returncode, 0, ("externo" if externo else "interno") + f" bloco {i}: " + r.stderr[-800:])


class PeticaoPelaPastaTest(SimpleTestCase):
    """A situação da petição pela pasta é a mais pendente, em qualquer ordem das linhas (roda o JS no node)."""

    def test_mais_pendente_em_qualquer_ordem(self):
        import json
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node não está nesta máquina")
        a = pf.AJUDA
        js = a[a.index("const PETS"):a.index("// sem perfil preenchido")].replace("__PET__", pf.PET_INTERNO)
        so = "Só na requisição ao escritório"
        linhas = [["222", "", "PBL", "20"], ["999", "Aguardando execução", so, "20"], ["9991", "Finalizada", so, "020"],
                  ["5", "Finalizada", "PBL", "30"]]
        js += """
const run = async L => { PETM = null; globalThis.iaLoad = async () => ({hA: ['numero_processo', 'escritorio_ultima_situacao', 'bases', 'pastas_projuris'],
  A: ['cab', ...L.map(x => x.join(';'))]}); await petLoad();
  return [PET(['20-1', '222']), PET_L(['F20-x']), PET(['30-1', '5']), PET(['40-1', '7'])]; };
(async () => { const L = %s; console.log(JSON.stringify([await run(L), await run([...L].reverse())])); })();
""" % json.dumps(linhas)
        r = subprocess.run([node, "-"], input=js, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        ida, volta = json.loads(r.stdout)
        self.assertEqual(ida, volta)
        self.assertEqual(ida, ["Aguardando execução", "Aguardando execução", "Concluída (finalizada ou executada)", "Sem pedido ao escritório"])


class DatasDasBasesTest(SimpleTestCase):
    def test_cada_base_com_a_sua_data(self):
        for externo in (False, True):
            html = painel.montar_html(b'{"x": 1}', externo=externo)
            self.assertIn("dbr(D.meta.bases['projuris/garantias'])", html)
            self.assertNotIn("base de ' + dbr(D.meta.tot.lim.base)", html)
            self.assertNotIn("'Bases: ProJuris ' + dbr(", html)
            self.assertNotIn("situação em ' + FOTOS.map(dbr)", html)

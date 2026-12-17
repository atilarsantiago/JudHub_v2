"""Testes da regra de segredos: o que pode e o que nunca pode ir para o GitHub (não usam dados)."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

sys.path.insert(0, str(settings.BASE_DIR / "scripts"))
import verificar_envio as v  # noqa: E402

# Os ganchos procuram o Python (py -3, depois o PATH): põe o Python dos testes no PATH para que sempre haja um
AMBIENTE = dict(os.environ, PYTHONIOENCODING="utf-8",
                PATH=os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", ""))

# Textos montados por partes para que este arquivo não tenha nenhuma linha com cara de segredo
ATRIB = "sen" + "ha = "
ASPA = '"'
VALOR = "abc" + "12345xyz"


class RegraDeArquivosTest(SimpleTestCase):
    def test_configuracao_e_dados_barrados(self):
        for nome in [".env", "x/.env", ".env.local", "producao.env", "chave.pem", "base.csv", "base.parquet",
                     "relatorio.html", "planilha.xlsx", "dados.json", "notas.txt", "banco.sqlite3",
                     "dados/rotina.py", ".venv/Lib/site.py", "logs/a.md", "Dockerfile", "config.yaml"]:
            with self.subTest(nome=nome):
                self.assertTrue(v.checar_arquivo(nome, b"x = 1\n"), nome)

    def test_codigo_liberado(self):
        for nome in ["contas/views.py", "docs/INSTALAR.md", "scripts/instalar.ps1", "templates/base.html",
                     "contas/templates/contas/a.html", "requirements.txt", ".env.exemplo", ".githooks/pre-push",
                     ".github/workflows/verificacao.yml"]:
            with self.subTest(nome=nome):
                self.assertEqual(v.checar_arquivo(nome, b"x = 1\n"), [], nome)

    def test_segredo_barrado_sem_liberacao_por_comentario(self):
        linha = (ATRIB + ASPA + VALOR + ASPA).encode()
        self.assertTrue(v.checar_arquivo("a.py", linha))
        self.assertTrue(v.checar_arquivo("a.py", linha + b"  # verificar_envio" + b": ok"))
        self.assertTrue(v.checar_arquivo("a.ps1", (ATRIB + VALOR).encode()))
        self.assertTrue(v.checar_arquivo("a.ps1", ("\ufeffJUDHUB_BANCO_" + "SENHA=" + VALOR).encode("utf-8")))
        self.assertTrue(v.checar_arquivo("a.py", ('c = "host=x user=y pass' + 'word=' + VALOR + '"').encode()))
        self.assertTrue(v.checar_arquivo("a.py", ('e = env("JUDHUB_BANCO_' + 'SENHA", "' + VALOR + '")').encode()))
        for linha in ['os.environ["JUDHUB_BANCO_' + 'SENHA"] = "' + VALOR + '"', "sen" + "ha = '''" + VALOR + "'''",
                      "JUDHUB_BANCO_" + "SENHA=" + VALOR, "PG" + "PASSWORD=" + VALOR]:
            for nome in ["a.py", "a.md"]:
                with self.subTest(linha=linha, nome=nome):
                    self.assertTrue(v.checar_arquivo(nome, linha.encode()))
        for linha in ['SECRET_' + 'KEY = "' + "k9Zx/Pq2+abcQ8w" + 'LmN3vR7tY1uI0oP5aS6dF4gH2jK="', 'sen' + 'ha = "' + 'Abc/1234"',
                      "JUDHUB_BANCO_" + "SENHA=Abc/1234x"]:
            with self.subTest(linha=linha):
                self.assertTrue(v.checar_arquivo("a.py" if "=" not in linha.split()[0] else "a.md", linha.encode()))
        self.assertTrue(v.checar_arquivo("a.md", ("Veja C:" + "\\Users\\fulano\\Downloads").encode()))
        self.assertTrue(v.checar_arquivo("a.ps1", ("JUDHUB_BANCO_" + "SENHA=" + VALOR).encode()))
        self.assertTrue(v.checar_arquivo("a.py", ("x = '" + "ghp_" + "a" * 30 + "'").encode()))
        self.assertTrue(v.checar_arquivo("a.py", ("u = 'postgres://ju:" + VALOR + "@host/db'").encode()))

    def test_alarmes_falsos_comuns_passam(self):
        for nome, linha in [("a.py", 'labels = {"password1": "Nova ' + 'senha"}'), ("a.py", "u = criar(l, pass" + "word=senha)"),
                            ("a.py", 'token_url = "https://exemplo.org/x"'), ("a.md", "Senha" + ": mínimo 8 caracteres"),
                            ("a.ps1", "$senha = Read-Host " + '"Senha"'),
                            ("a.py", "User.objects.create_user(username=login, pass" + "word=senha)"),
                            ("a.py", "psycopg.connect(host=H, user=U, pass" + "word=SENHA)"),
                            ("a.py", 'SENHA_TROCADA = "senha_' + 'trocada", "Senha trocada"'),
                            ("a.py", 'senha_template = "contas/' + 'senha.html"'), ("a.py", 'TOKEN_TIPO = "Bear' + 'er"'),
                            ("a.py", 'u = f"postgresql://{usuario}:' + '{senha}@{host}/{banco}"'),
                            ("contas/credenciais.py", "x = 1"),
                            ("a.py", 'env = dict(os.environ, PG' + 'PASSWORD=banco["PASSWORD"])'),
                            ("a.py", "@override_settings(PASSWORD_" + "HASHERS=HASHERS_RAPIDOS)"),
                            ("a.md", "JUDHUB_CHAVE_" + "SECRETA=<gerada pelo instalador>"),
                            ("a.ps1", "$senhaSegura = ConvertTo-SecureString $t -AsPlainText"),
                            ("static/a.js", "  csrfmiddleware" + "token: csrftoken,"),
                            ("static/a.js", '  csrf' + 'Token: getCookie("csrftoken"),'),
                            ("static/a.js", "this.tok" + "en = token;"), ("static/a.js", "senhaVisivel = " + "!senhaVisivel;"),
                            ("static/a.js", 'password' + 'Input = document.getElementById("id_password");'),
                            ("a.py", 'u = "postgresql://judhub:%s' + '@localhost/x" % senha')]:
            with self.subTest(linha=linha):
                self.assertEqual(v.checar_arquivo(nome, linha.encode("utf-8")), [])

    def test_valor_real_da_maquina_barrado(self):
        from unittest import mock
        with mock.patch.object(v, "VALORES_DA_MAQUINA", [("nome real deste computador", "MAQUINA-" + "TESTE9")]):
            r = v.checar_arquivo("a.md", ("linha 1\nroda na maquina-" + "teste9").encode())
            self.assertEqual(r, ["a.md:2: contém o nome real deste computador (o valor não é mostrado aqui)"])
            self.assertEqual(v.checar_arquivo("a.md", ("maquina-" + "teste99").encode()), [])

    def test_bloqueios_do_claude_no_lugar(self):
        import json
        regras = json.loads((settings.BASE_DIR / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]
        for item in ["Bash(*--no-verify*)", "Bash(*core.hooksPath*)", "Bash(git add -f*)", "Read(//**/.env)"]:
            self.assertIn(item, regras["deny"])
        self.assertIn("Edit(./scripts/verificar_envio.py)", regras["ask"])

    def test_le_os_valores_reais_do_arquivo_de_configuracao(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp, ".env")
            cfg.write_bytes(("\ufeffJUDHUB_BANCO_" + "SENHA=\"" + VALOR + "\"\nJUDHUB_DEBUG=0\n").encode("utf-8"))
            with mock.patch.dict(os.environ, {"JUDHUB_ARQUIVO_CONFIG": str(cfg), "COMPUTERNAME": ""}):
                valores = v._valores_da_maquina()
        self.assertEqual([x for _, x in valores], [VALOR])

    def test_arquivos_de_credencial_e_bloqueios_do_claude(self):
        for nome in ["id_rsa", ".ssh/id_ed25519.md", ".netrc", ".pgpass", "credentials.md", "x.kdbx"]:
            self.assertTrue(v.checar_arquivo(nome, b"x"), nome)
        self.assertEqual(v.checar_arquivo(".claude/settings.json", b"{}"), [])
        self.assertTrue(v.checar_arquivo("outro/settings.json", b"{}"))

    def test_gitignore_ignora_o_que_nao_esta_na_lista(self):
        def ignorado(nome):
            return subprocess.run(["git", "check-ignore", "--no-index", "-q", nome],
                                  cwd=settings.BASE_DIR).returncode == 0
        if not (settings.BASE_DIR / ".git").exists():
            self.skipTest("sem git")
        for nome in [".env", ".env.local", "base.csv", "dados/a.py", "relatorio.html", "x.json", ".venv/a.py"]:
            self.assertTrue(ignorado(nome), nome)
        for nome in ["contas/x.py", "templates/x.html", ".env.exemplo"]:
            self.assertFalse(ignorado(nome), nome)


class GanchoDeEnvioTest(SimpleTestCase):
    """O verificar_envio confere cada commit a ser enviado, inclusive um segredo que foi apagado num commit seguinte."""

    def _git(self, pasta, *args, ganchos=None, check=True):
        cfg = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", f"core.hooksPath={ganchos or os.devnull}"]
        return subprocess.run(["git", *cfg, *args], cwd=pasta, capture_output=True, text=True, check=check,
                              encoding="utf-8", env=AMBIENTE)

    def test_push_de_verdade_com_os_ganchos(self):
        """Usa os ganchos de .githooks num push real para um remoto de teste: segredo barra, código limpo passa."""
        ganchos = str(settings.BASE_DIR / ".githooks")
        with tempfile.TemporaryDirectory() as tmp:
            remoto, pasta = Path(tmp, "remoto.git"), Path(tmp, "copia")
            subprocess.run(["git", "init", "-q", "--bare", str(remoto)], check=True)
            subprocess.run(["git", "init", "-q", str(pasta)], check=True)
            (pasta / "scripts").mkdir()
            shutil.copy(settings.BASE_DIR / "scripts" / "verificar_envio.py", pasta / "scripts")
            (pasta / "relatório final.py").write_text("x = 1\n", encoding="utf-8")
            self._git(pasta, "add", "-A", ganchos=ganchos)
            self._git(pasta, "commit", "-qm", "limpo", ganchos=ganchos)
            self._git(pasta, "remote", "add", "origin", str(remoto))
            r = self._git(pasta, "push", "-q", "origin", "HEAD:refs/heads/limpo", ganchos=ganchos, check=False)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            (pasta / "b.py").write_text(ATRIB + ASPA + VALOR + ASPA + "\n", encoding="utf-8")
            self._git(pasta, "add", "b.py")  # sem ganchos aqui: simula um commit que escapou do pre-commit
            self._git(pasta, "commit", "-qm", "segredo")
            r = self._git(pasta, "push", "-q", "origin", "HEAD:refs/heads/limpo", ganchos=ganchos, check=False)
            self.assertNotEqual(r.returncode, 0, "o pre-push deixou passar um segredo")
            self.assertIn("b.py:1", r.stdout + r.stderr)

    def test_mensagem_do_commit_e_nome_do_arquivo(self):
        """Número de processo na mensagem do commit: o gancho commit-msg barra; e o pre-push barra commit antigo assim."""
        cnj = "0001234-56.2023" + ".8.26.0100"
        ganchos = str(settings.BASE_DIR / ".githooks")
        with tempfile.TemporaryDirectory() as tmp:
            remoto, pasta = Path(tmp, "remoto.git"), Path(tmp, "copia")
            subprocess.run(["git", "init", "-q", "--bare", str(remoto)], check=True)
            subprocess.run(["git", "init", "-q", str(pasta)], check=True)
            (pasta / "scripts").mkdir()
            shutil.copy(settings.BASE_DIR / "scripts" / "verificar_envio.py", pasta / "scripts")
            self._git(pasta, "add", "-A")
            r = self._git(pasta, "commit", "-qm", "corrige o caso " + cnj, ganchos=ganchos, check=False)
            self.assertNotEqual(r.returncode, 0, "o commit-msg deixou passar um número de processo")
            self.assertIn("mensagem:1: número de processo", r.stdout + r.stderr)
            self._git(pasta, "commit", "-qm", "corrige o caso " + cnj)  # sem ganchos: escapou do commit-msg
            self._git(pasta, "remote", "add", "origin", str(remoto))
            r = self._git(pasta, "push", "-q", "origin", "HEAD:refs/heads/x", ganchos=ganchos, check=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("(mensagem)", r.stdout + r.stderr)
        self.assertTrue(v.checar_arquivo("docs/caso " + cnj + ".md", b"x"))
        self.assertTrue(v.checar_arquivo("docs/caso_" + cnj + ".md", b"x"))
        self.assertTrue(v.checar_texto("t", "ficha_" + "0001234562023" + "8260100"))
        self.assertTrue(v.checar_texto("t", "CPF_" + "123.456" + ".789-09"))

    def test_modo_mensagem_confere_todas_as_linhas(self):
        cnj = "0001234-56.2023" + ".8.26.0100"
        with tempfile.TemporaryDirectory() as tmp:
            arq = Path(tmp, "msg.txt")
            arq.write_text("corrige o cálculo\n## caso " + cnj, encoding="utf-8")
            self.assertEqual(v.main(["--mensagem", str(arq)]), 1)
            arq.write_text("ok\n# ------------------------ >8 ------------------------\n-caso " + cnj, encoding="utf-8")
            self.assertEqual(v.main(["--mensagem", str(arq)]), 0)
            arq.write_text("corrige o cálculo do prazo\n", encoding="utf-8")
            self.assertEqual(v.main(["--mensagem", str(arq)]), 0)

    def test_ramo_que_contem_commit_antigo_ja_no_github(self):
        """Commit que já está no GitHub (ex.: no main) não é reconferido: só o que é novo para o remoto."""
        ganchos = str(settings.BASE_DIR / ".githooks")
        with tempfile.TemporaryDirectory() as tmp:
            remoto, pasta = Path(tmp, "remoto.git"), Path(tmp, "copia")
            subprocess.run(["git", "init", "-q", "--bare", str(remoto)], check=True)
            subprocess.run(["git", "init", "-q", str(pasta)], check=True)
            (pasta / "scripts").mkdir()
            shutil.copy(settings.BASE_DIR / "scripts" / "verificar_envio.py", pasta / "scripts")
            (pasta / "velho.py").write_text(ATRIB + ASPA + VALOR + ASPA + "\n", encoding="utf-8")
            self._git(pasta, "add", "-A"); self._git(pasta, "commit", "-qm", "antigo")
            self._git(pasta, "remote", "add", "origin", str(remoto))
            self._git(pasta, "push", "-q", "origin", "HEAD:refs/heads/main")  # sem ganchos: regra antiga
            self._git(pasta, "fetch", "-q", "origin")
            self._git(pasta, "push", "-q", "origin", "HEAD:refs/heads/ramo")
            (pasta / "velho.py").write_text("x = 1\n", encoding="utf-8")
            self._git(pasta, "commit", "-qam", "novo")
            r = self._git(pasta, "push", "-q", "origin", "HEAD:refs/heads/ramo", ganchos=ganchos, check=False)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = self._git(pasta, "push", "-q", "origin", "HEAD:refs/heads/outro", ganchos=ganchos, check=False)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_nome_com_acento_e_espaco(self):
        with tempfile.TemporaryDirectory() as pasta:
            self._git(pasta, "init", "-q")
            Path(pasta, "relatório final.py").write_text(ATRIB + ASPA + VALOR + ASPA + "\n", encoding="utf-8")
            self._git(pasta, "add", "-A")
            r = subprocess.run([sys.executable, str(settings.BASE_DIR / "scripts" / "verificar_envio.py")],
                               cwd=pasta, capture_output=True, text=True, encoding="utf-8",
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("relatório final.py:1", r.stdout)

    def test_segredo_apagado_depois_continua_barrado(self):
        with tempfile.TemporaryDirectory() as pasta:
            self._git(pasta, "init", "-q")
            Path(pasta, "a.py").write_text(ATRIB + ASPA + VALOR + ASPA + "\n", encoding="utf-8")
            self._git(pasta, "add", "a.py"); self._git(pasta, "commit", "-qm", "1")
            Path(pasta, "a.py").write_text("x = 1\n", encoding="utf-8")
            self._git(pasta, "add", "a.py"); self._git(pasta, "commit", "-qm", "2")
            sha = self._git(pasta, "rev-parse", "HEAD").stdout.strip()
            r = subprocess.run([sys.executable, str(settings.BASE_DIR / "scripts" / "verificar_envio.py"), "--envio"],
                               cwd=pasta, input=f"refs/heads/x {sha} refs/heads/x {'0' * 40}\n",
                               capture_output=True, text=True, encoding="utf-8",
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("a.py:1", r.stdout)


class ConfiguracaoForaDoCodigoTest(SimpleTestCase):
    def test_env_em_subpasta_do_codigo_impede_de_subir(self):
        with tempfile.TemporaryDirectory() as tmp:
            copia = Path(tmp, "app")
            shutil.copytree(settings.BASE_DIR, copia, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__"))
            (copia / "contas" / ".env").write_text("X=1\n", encoding="utf-8")
            r = subprocess.run([sys.executable, "-c", "import judhub.settings"], cwd=copia, capture_output=True, text=True,
                               encoding="utf-8", env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("Arquivo de configuração dentro da pasta do código", r.stderr)

    def test_check_falha_numa_copia_sem_ganchos(self):
        """Prova de ponta a ponta: numa cópia com git e sem ganchos ligados, o manage.py check falha (judhub.E001)."""
        with tempfile.TemporaryDirectory() as tmp:
            copia = Path(tmp, "app")
            shutil.copytree(settings.BASE_DIR, copia, ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__"))
            subprocess.run(["git", "init", "-q", str(copia)], check=True)
            amb = dict(AMBIENTE, GITHUB_ACTIONS="", JUDHUB_ARQUIVO_CONFIG=str(Path(tmp, "nao_existe.env")))
            r = subprocess.run([sys.executable, "manage.py", "check"], cwd=copia, capture_output=True, text=True,
                               encoding="utf-8", env=amb)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("judhub.E001", r.stdout + r.stderr)

    def test_aplicacao_nao_sobe_sem_ganchos(self):
        from unittest import mock

        from judhub import verificacoes
        if not (settings.BASE_DIR / ".git").exists():
            self.skipTest("sem git")
        from django.core.checks.registry import registry
        self.assertIn(verificacoes.ganchos_do_git_ligados, registry.get_checks())
        falso = mock.Mock(stdout="")
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": ""}), mock.patch.object(verificacoes.subprocess, "run",
                                                                                    return_value=falso):
            erros = verificacoes.ganchos_do_git_ligados()
        self.assertEqual([e.id for e in erros], ["judhub.E001"])

    def test_config_dentro_da_pasta_do_codigo_impede_de_subir(self):
        amb = dict(AMBIENTE, JUDHUB_ARQUIVO_CONFIG=str(settings.BASE_DIR / "contas" / "x.env"))
        r = subprocess.run([sys.executable, "-c", "import judhub.settings"], cwd=settings.BASE_DIR, env=amb,
                           capture_output=True, text=True, encoding="utf-8")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("não pode apontar para dentro da pasta do código", r.stderr)


class VoltaAutomaticaTest(SimpleTestCase):
    """Scripts da volta automática (tarefa agendada do Windows): a parte que só roda no Windows foi testada na máquina; aqui,
    as travas que não podem sumir."""

    PASTA = Path(settings.BASE_DIR) / "scripts"

    def test_garantir_no_ar_nao_duplica_nem_abre_sem_necessidade(self):
        s = (self.PASTA / "garantir_no_ar.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("System.Threading.Mutex", s)                 # uma execução por vez
        self.assertIn("runserver", s)                              # servidor já aberto (começando): não abre outro
        self.assertIn("agendador.json", s)                         # agendador vivo: não abre outro
        self.assertIn("AllowAutoRedirect = $false", s)             # redirecionamento para o login conta como "no ar"
        self.assertIn("iniciar.ps1", s)
        self.assertIn("JudHub_iniciar", s)                         # iniciar.ps1 em andamento: não abre outro
        self.assertIn("TotalMinutes -lt 60", s)                    # falha repetida: no máximo uma janela por hora
        self.assertIn("Get-Process -Id ([int]$m.pid)", s)            # ...e só enquanto a janela daquela abertura existe
        ini = (self.PASTA / "iniciar.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("JudHub_iniciar", ini)
        # a trava do iniciar sai em qualquer saída: o try abre antes de ligar o banco e o finally solta a trava
        corpo = ini.replace("\r\n", "\n")
        self.assertLess(corpo.index("\ntry {\n"), corpo.index("pg_ctl.exe"))
        self.assertIn("finally { try { $travaIni.ReleaseMutex()", ini)

    def test_tarefa_so_do_usuario_sem_administrador(self):
        s = (self.PASTA / "volta_automatica.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("-RunLevel Limited", s)
        self.assertIn("-LogonType Interactive", s)
        self.assertIn("Unregister-ScheduledTask", s)               # dá para desligar
        self.assertNotIn("Highest", s)
        self.assertIn("volta_automatica.ps1", (self.PASTA / "instalar.ps1").read_text(encoding="utf-8-sig"))
        self.assertIn("volta_automatica.ps1", (self.PASTA / "instalar_postgres.ps1").read_text(encoding="utf-8-sig"))


class NomeFarolJudTest(SimpleTestCase):
    """O nome que o usuário vê é FarolJud (era JudHub); nomes técnicos (C:\\JudHub, JudHub_*, judhub) ficam."""

    def test_telas_e_scripts_sem_o_nome_antigo(self):
        import re
        antigo = re.compile(r"(?<![\\/\w])JudHub(?![_\w])")
        base = Path(settings.BASE_DIR)
        arquivos = [*base.glob("templates/**/*.html"), *base.glob("motor/templates/**/*.html"), *base.glob("scripts/*.ps1")]
        self.assertTrue(arquivos)
        for a in arquivos:
            texto = a.read_text(encoding="utf-8-sig")
            if a.name == "volta_automatica.ps1":  # remove a tarefa com o nome antigo
                texto = texto.replace('"JudHub - manter no ar"', "")
            self.assertIsNone(antigo.search(texto), a.name)

    def test_tarefa_com_nome_novo_e_antiga_removida(self):
        s = (Path(settings.BASE_DIR) / "scripts" / "volta_automatica.ps1").read_text(encoding="utf-8-sig")
        self.assertIn('$nome = "FarolJud - manter no ar"', s)
        self.assertIn('$antiga = "JudHub - manter no ar"', s)

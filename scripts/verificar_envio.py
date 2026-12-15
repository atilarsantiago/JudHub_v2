"""Verificação de envio: barra dados, segredos e arquivos fora da lista antes de irem para o GitHub.

REGRA OBJETIVA (sem exceção por comentário, sem lista de liberação dentro do código):
  1. Só entram os tipos de arquivo de código da lista PERMITIDOS. Qualquer outro tipo é barrado.
  2. Nenhum arquivo de configuração (.env e parecidos), pasta de dados, saídas ou registros, nem com tipo permitido.
  3. Nenhuma linha com cara de senha, chave, token, endereço com senha, número de processo ou CPF.
  Um alarme falso se resolve mudando o código (ex.: gerar a senha de teste na hora), nunca liberando a linha.
  Mudar esta regra só por PR com auditoria: o próprio arquivo passa pela verificação como qualquer outro.

Uso:
  python scripts/verificar_envio.py              -> arquivos preparados para o commit (gancho pre-commit)
  python scripts/verificar_envio.py --todos      -> todos os arquivos que o git acompanha (como estão no índice)
  python scripts/verificar_envio.py --mensagem ARQ -> mensagem do commit (gancho commit-msg) ou texto do PR
  python scripts/verificar_envio.py --envio      -> cada commit que o git push vai enviar (gancho pre-push; lê o stdin do git)
  python scripts/verificar_envio.py --desde REF  -> cada commit novo em relação a REF (verificação no GitHub: --desde origin/main)
"""
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

TAMANHO_MAXIMO = 1_000_000  # 1 MB: código não passa disso; arquivo maior quase sempre é dado
ZERO = "0" * 40

# Mesma lista do .gitignore. Tipo novo só por PR.
PERMITIDOS_POR_NOME = {".gitignore", ".gitattributes", ".env.exemplo", "requirements.txt"}
PERMITIDOS_POR_CAMINHO = {".claude/settings.json"}  # bloqueios de comandos para o Claude (sem segredo)
PERMITIDOS_POR_TIPO = {".py", ".md", ".ps1"}


def permitido(nome: str) -> bool:
    p = PurePosixPath(nome)
    partes = p.parts
    if p.name in PERMITIDOS_POR_NOME or nome in PERMITIDOS_POR_CAMINHO:
        return True
    if partes[0] == ".githooks" and len(partes) == 2:
        return True
    if partes[0] == ".github" and p.suffix in {".yml", ".md"}:
        return True
    if p.suffix == ".html":
        return "templates" in partes[:-1]
    if p.suffix in {".css", ".js"}:
        return "static" in partes[:-1]
    return p.suffix in PERMITIDOS_POR_TIPO


PASTA_PROIBIDA = re.compile(r"(?i)(^|/)(\.venv|venv|dados|saidas|exportados|segredos|logs|staticfiles)(/|$)")
CONFIG_PROIBIDA = re.compile(r"(?i)(^|/)\.env(?!\.exemplo$)[^/]*$|(^|/)[^/]*\.(env|pem|key|pfx|p12|kdbx|ppk)$"
                             r"|(^|/)(id_rsa|id_ed25519|id_ecdsa)[^/]*$|(^|/)(\.netrc|\.pgpass|\.git-credentials|credentials|credenciais)(\.[a-z]+)?$(?<!\.py)")

PADROES = [
    ("chave privada", re.compile(r"-----BEGIN [A-Z ]*PRIVATE" r" KEY-----")),
    ("token do GitHub", re.compile(r"\b(ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}")),
    ("chave de nuvem", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("chave de API", re.compile(r"\b(sk-[A-Za-z0-9_-]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{30,})")),
    ("senha ou chave escrita no código",  # nome com senha/password/secret/token... (também dentro de PGPASSWORD) = "valor"
     re.compile(r"(?i)(senha|password|passwd|pwd|secret|segredo|token|api_?key|chave_secreta)\w*['\"]?\]?"
                r"(\s*:\s*[\w\[\], .|]+?)?\s*[:=]\s*[rbfu]?['\"]{1,3}(?!\$\{|\$\(|%\(|%s|\{|https?://)(?P<valor>[^'\"\s]{6,})['\"]")),
    ("senha como valor padrão",  # env("JUDHUB_BANCO_SENHA", "valor"), setdefault("..._TOKEN", "valor")
     re.compile(r"(?i)\b(env|get|getenv|setdefault|environ\.get)\(\s*['\"][A-Z0-9_]*(SENHA|PASSWORD|PASSWD|SECRET|SEGREDO|TOKEN|API_?KEY|CHAVE_SECRETA)[A-Z0-9_]*['\"]\s*,\s*[rbfu]?['\"](?!\$\{|\$\(|%\(|%s)(?P<valor>[^'\"\s]{6,})['\"]")),
    ("variável de segredo preenchida",  # JUDHUB_BANCO_SENHA=valor, PGPASSWORD=valor no começo da linha (como no .env)
     re.compile(r"(?m)^\s*(export\s+|set\s+|\$env:)?[A-Z0-9_]*(SENHA|PASSWORD|PASSWD|SECRET|SEGREDO|TOKEN|CHAVE)[A-Z0-9_]*=['\"]?(?P<valor>[^\s'\"$(%{),\[.<]{4,})")),
    ("senha dentro de texto de conexão",  # "host=x user=y password=z" ou "...;Pwd=z;"
     re.compile(r"(?i)(;\s*|\b(user|uid|dbname|host|server|database|username)=[^\s;,()]*[\s;]+)(password|pwd)=(?![$%{])[^\s;'\"&,()]{4,}")),
    ("token de acesso", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{16,}")),
    ("senha em comando de banco", re.compile(r"(?i)\b(password|identified\s+by)\s+['\"](?![$%{])[^'\"\n]{4,}['\"]")),

    ("número de processo (CNJ)", re.compile(r"(?<!\d)\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}(?!\d)")),
    ("número de processo sem pontuação", re.compile(r"(?<![0-9A-Za-z])\d{20}(?![0-9A-Za-z])")),
    ("CPF", re.compile(r"(?<!\d)\d{3}\.\d{3}\.\d{3}-\d{2}(?!\d)")),
    ("endereço de conexão com senha", re.compile(r"\w+://[^/\s:@{%]+:(?!%s@|%\()[^@\s/{]+@")),
    ("pasta de usuário do Windows (caminho local)", re.compile(r"(?i)\b[A-Z]:[\\/]+(Users|Usuários)[\\/]+(?!Public\b)[^\\/\s'\"%$<]+")),
    ("pasta de usuário do Windows (caminho local)", re.compile(r"(?i)(^|[\s'\"(=])/[a-z]/(Users|Usuários)/(?!Public\b)[^/\s'\"%$<]+")),
    ("senha gravada em variável do Windows", re.compile(r"(?i)\bsetx\s+\w*(SENHA|PASSWORD|SECRET|SEGREDO|TOKEN|CHAVE)\w*\s+['\"]?[^\s'\"$%]{4,}"
                                                         r"|SetEnvironmentVariable\(\s*['\"]\w*(SENHA|PASSWORD|SECRET|SEGREDO|TOKEN|CHAVE)\w*['\"]\s*,\s*['\"][^'\"$%]{4,}"
                                                         r"|ConvertTo-SecureString\s+(-String\s+)?['\"][^'\"$%]{4,}")),
]


def _parece_segredo(valor: str) -> bool:
    """Descarta o que é claramente nome de código, não senha: identificador só de letras minúsculas e _ (ex.: o valor
    de uma opção "senha_errada"), palavra só de letras (ex.: "Bearer"), nome de variável ou chamada sem dígitos
    (ex.: "csrftoken,", "getCookie(...)") e caminho ou nome de arquivo."""
    if re.search(r"[+=]", valor):  # base64 e parecidos: sempre suspeito
        return True
    if (valor.startswith(("/", "./", "../")) or re.fullmatch(r"[\w.-]+(/[\w.-]*)+", valor) and not re.search(r"\d.*\d.*\d", valor)
            or valor.lower().endswith((".html", ".py", ".css", ".js", ".md"))):
        return False
    if valor.endswith(";") or valor.startswith("!") or re.search(r"[\[(]|\w\.\w", valor) and not re.search(r"\d", valor):
        return False  # código (JavaScript, PowerShell): "token;", "!senhaVisivel", "tokens[i]", "document.getElementById(...)"
    if re.fullmatch(r"[a-z_]+|[^\W\d_]+[.!?,]?|[a-z_]+:[a-z_]+|[A-Za-z]+(-[A-Za-z]+)+|[A-Za-z_][\w.]*(\(.*\))?,?", valor) and not re.search(r"\d", valor):
        return False
    return True


def _valores_da_maquina() -> list[tuple[str, str]]:
    """Valores REAIS desta máquina que nunca podem aparecer no código: os segredos do arquivo de configuração
    (fora da pasta do código) e o nome do computador. Na verificação do GitHub não há arquivo de configuração."""
    valores = []
    try:  # pasta principal do código, também a partir de uma worktree (o .git comum fica nela)
        comum = Path(_git("rev-parse", "--path-format=absolute", "--git-common-dir").decode().strip())
        raiz = comum.parent if comum.name == ".git" else Path(_git("rev-parse", "--show-toplevel").decode().strip())
    except Exception:
        raiz = Path(__file__).resolve().parents[1]
    config = Path(os.environ.get("JUDHUB_ARQUIVO_CONFIG", raiz.parent / "dados" / ".env"))
    if os.name == "nt" and not config.exists():
        print(f"Aviso: arquivo de configuração não encontrado em {config}: os valores reais dos segredos não foram conferidos.")
    try:
        try:
            conteudo = config.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            conteudo = config.read_text(encoding="cp1252", errors="replace")
        for linha in conteudo.splitlines():
            chave, _, valor = linha.partition("=")
            valor = valor.strip().strip('"').strip("'")
            if re.search(r"(?i)CHAVE|SENHA|TOKEN|SEGREDO|SECRET|PASSWORD|API_?KEY", chave) and len(valor) >= 6:
                valores.append((f"valor real de {chave.strip()} do arquivo de configuração", valor))
    except OSError:
        pass
    nome_pc = os.environ.get("COMPUTERNAME", "")
    if len(nome_pc) >= 6:
        valores.append(("nome real deste computador", nome_pc))
    return valores


VALORES_DA_MAQUINA: list[tuple[str, str]] | None = None
# Em configuração e scripts (não em .py nem .md): variável de segredo preenchida e segredo sem aspas
# Fora de .py (documentos, configuração, scripts): NOME=valor também no meio da linha (ex.: "rode PGPASSWORD=x psql")
FORA_DO_PY = [
    ("variável de segredo preenchida",
     re.compile(r"(?<![\w$])(export\s+|set\s+|\$env:)?[A-Z0-9_]*(SENHA|PASSWORD|PASSWD|SECRET|SEGREDO|TOKEN|CHAVE)[A-Z0-9_]*=['\"]?(?P<valor>[^\s'\"$(%{),\[.<`]{4,})")),
]
SO_CONFIG = [
    ("variável de segredo preenchida",
     re.compile(r"(?im)^\s*(export\s+|set\s+|\$env:)?JUDHUB_\w*(CHAVE|SENHA|TOKEN|SEGREDO)\w*\s*=\s*['\"]?[^\s'\"$(]")),
    ("senha ou chave sem aspas (configuração)",
     re.compile(r"(?i)^\s*[\w.$:-]*(password|passwd|senha|secret|segredo|token|api_?key)[\w.-]*\s*[:=]\s*(?![A-Z][a-z]+-[A-Z]\w*)(?!\w+\()(?P<valor>[^\s'\"$#{(<\[][^\s]{5,})")),
]


class FalhaGit(Exception):
    pass


def _git(*args) -> bytes:
    r = subprocess.run(["git", "-c", "core.quotePath=false", *args], capture_output=True)
    if r.returncode != 0:
        raise FalhaGit(f"git {' '.join(args[:3])}: {r.stderr.decode('utf-8', 'replace').strip()}")
    return r.stdout


def _linhas(*args):
    return [l for l in _git(*args).decode("utf-8", "replace").splitlines() if l.strip()]


def _nomes(*args):
    """Nomes de arquivo separados por NUL (-z): funciona com acento, espaço e aspas no nome."""
    return [n for n in _git(*args, "-z").decode("utf-8", "surrogateescape").split("\0") if n]


def _conteudo(objeto: str) -> bytes:
    return _git("cat-file", "blob", objeto)


def checar_arquivo(nome: str, dados: bytes | None, onde: str = "") -> list[str]:
    nome = nome.replace("\\", "/")
    rotulo = f"{onde}{nome}"
    if CONFIG_PROIBIDA.search(nome):
        return [f"{rotulo}: arquivo de configuração ou chave (nunca vai para o GitHub)"]
    if PASTA_PROIBIDA.search(nome):
        return [f"{rotulo}: pasta proibida (ambiente, dados, saídas, registros)"]
    if not permitido(nome):
        return [f"{rotulo}: tipo de arquivo fora da lista do que pode ir ao GitHub"]
    no_nome = [a.replace(":1:", ":", 1) for a in checar_texto(f"{rotulo} (no nome do arquivo)", nome)]
    if no_nome:
        return no_nome
    if dados is None:
        return []
    if len(dados) > TAMANHO_MAXIMO:
        return [f"{rotulo}: maior que 1 MB"]
    try:
        texto = dados.decode("utf-8-sig")
    except UnicodeDecodeError:
        return [f"{rotulo}: arquivo binário"]
    eh_config = nome.endswith((".ps1", ".yml", ".yaml")) or PurePosixPath(nome).name in {".env.exemplo", "requirements.txt"} \
        or nome.startswith(".githooks/")
    return checar_texto(rotulo, texto, so_config=eh_config, fora_do_py=not nome.endswith(".py"))


def checar_texto(rotulo: str, texto: str, so_config: bool = False, fora_do_py: bool = True) -> list[str]:
    """Confere um texto qualquer (conteúdo de arquivo, mensagem de commit, nome de arquivo ou de ramo, texto do PR)."""
    global VALORES_DA_MAQUINA
    if VALORES_DA_MAQUINA is None:
        VALORES_DA_MAQUINA = _valores_da_maquina()
    problemas = []
    maquina = [(tipo, re.compile(r"(?<![A-Za-z0-9_])" + re.escape(valor) + r"(?![A-Za-z0-9_])", re.I))
               for tipo, valor in VALORES_DA_MAQUINA]
    for n, linha in enumerate(texto.splitlines(), 1):
        for tipo, padrao in maquina:
            if padrao.search(linha):
                problemas.append(f"{rotulo}:{n}: contém o {tipo} (o valor não é mostrado aqui)")
        for r, padrao in PADROES:
            achado = padrao.search(linha)
            if achado and ("valor" not in padrao.groupindex or _parece_segredo(achado.group("valor"))):
                problemas.append(f"{rotulo}:{n}: {r}")
        extras = (FORA_DO_PY if fora_do_py else []) + (SO_CONFIG if so_config else [])
        for r, padrao in extras:
            achado = padrao.search(linha)
            if achado and ("valor" not in padrao.groupindex or _parece_segredo(achado.group("valor"))):
                problemas.append(f"{rotulo}:{n}: {r}")
    return problemas


def checar_commit(sha: str) -> list[str]:
    """Confere a mensagem do commit e todo arquivo adicionado ou alterado nele (o que fica gravado no histórico)."""
    problemas = checar_texto(f"commit {sha[:7]} (mensagem)", _git("log", "-1", "--format=%B", sha).decode("utf-8", "replace"))
    problemas += checar_texto(f"commit {sha[:7]} (autor)", _git("log", "-1", "--format=%an %ae%n%cn %ce", sha).decode("utf-8", "replace"))
    pais = _linhas("rev-list", "--parents", "-n", "1", sha)[0].split()[1:]
    if pais:
        mudados = _nomes("diff-tree", "--no-commit-id", "--name-only", "-r", "--diff-filter=ACMRT", pais[0], sha)
    else:
        mudados = _nomes("ls-tree", "-r", "--name-only", sha)
    for nome in mudados:
        problemas += checar_arquivo(nome, _conteudo(f"{sha}:{nome}"), f"commit {sha[:7]} ")
    return problemas


def preparados():
    problemas = []
    for nome in _nomes("diff", "--cached", "--name-only", "--diff-filter=ACMRT"):
        problemas += checar_arquivo(nome, _conteudo(f":{nome}"))
    return problemas


def todos():
    problemas = []
    for nome in _nomes("ls-files"):
        problemas += checar_arquivo(nome, _conteudo(f":{nome}"))
    return problemas


def envio(entrada: str, remoto_nome: str = ""):
    """Gancho pre-push: cada linha do stdin é  <ref local> <sha local> <ref remota> <sha remoto>.
    Ramo novo: confere tudo o que ainda não está NESTE remoto (não conta o que está em outro remoto)."""
    problemas = []
    for linha in entrada.splitlines():
        partes = linha.split()
        if len(partes) != 4 or partes[1] == ZERO:  # apagar ramo remoto não envia conteúdo
            continue
        local, remoto = partes[1], partes[3]
        problemas += [a.replace(":1:", ":", 1) for a in checar_texto("nome do ramo", partes[2])]
        if remoto != ZERO and subprocess.run(["git", "cat-file", "-e", f"{remoto}^{{commit}}"],
                                             capture_output=True).returncode != 0:
            raise FalhaGit("o ramo no GitHub mudou e esta cópia não conhece a versão de lá: rode  git fetch  e tente de novo")
        # o que já está em qualquer ramo deste remoto (ex.: o main) já foi conferido e não é reenviado
        ja_la = f"--remotes={remoto_nome}/*" if remoto_nome and "/" not in remoto_nome and ":" not in remoto_nome else "--remotes"
        faixa = [local, "--not", ja_la] + ([remoto] if remoto != ZERO else [])
        for sha in _linhas("rev-list", *faixa):
            problemas += checar_commit(sha)
    return problemas


def desde(ref: str, excluir_main: bool = True):
    problemas = []
    # o que já está no main do GitHub já foi conferido quando entrou (e não é reenviado)
    base = [r for r in (("origin/main",) if excluir_main else ())
            if subprocess.run(["git", "rev-parse", "-q", "--verify", r], capture_output=True).returncode == 0]
    shas = _linhas("rev-list", "HEAD", "--not", ref, *base)
    print(f"Conferindo {len(shas)} commit(s) novo(s) em relação a {ref}.")
    for sha in shas:
        problemas += checar_commit(sha)
    return sorted(set(problemas))


def main(argv):
    try:
        return _main(argv)
    except FalhaGit as e:
        print(f"VERIFICAÇÃO DE ENVIO: BARRADO. Nada foi enviado. Não deu para conferir: {e}")
        return 1


def _main(argv):
    if "--desde" in argv:
        i = argv.index("--desde")
        if i + 1 >= len(argv):
            print("Uso: --desde REF")
            return 2
        achados = desde(argv[i + 1], excluir_main="--sem-excluir-main" not in argv)
    elif "--mensagem" in argv:
        i = argv.index("--mensagem")
        if i + 1 >= len(argv):
            print("Uso: --mensagem ARQUIVO")
            return 2
        texto = Path(argv[i + 1]).read_text(encoding="utf-8", errors="replace")
        # confere TODAS as linhas (com -m o git guarda as que começam com #); só corta na linha de tesoura do git,
        # depois da qual vem o diff do "git commit -v", que não faz parte da mensagem
        texto = re.split(r"(?m)^# -+ >8 -+$", texto, maxsplit=1)[0]
        achados = checar_texto("mensagem", texto)
    elif "--envio" in argv:
        i = argv.index("--envio")
        achados = envio(sys.stdin.read(), argv[i + 1] if i + 1 < len(argv) else "")
    elif "--todos" in argv:
        achados = todos()
    else:
        achados = preparados()
    if achados:
        print("VERIFICAÇÃO DE ENVIO: BARRADO. Nada foi enviado. Corrija:")
        for a in achados:
            print("  -", a)
        print("Não há liberação por comentário. Se for alarme falso, mude o código; se for segredo, troque-o.")
        if any(a.startswith("commit ") for a in achados):
            print("O problema está num commit que ainda não foi enviado: um commit novo de correção não basta, porque o")
            print("anterior iria junto. Refaça os commits (git reset --soft origin/main, corrija e faça um commit só).")
        return 1
    print("Verificação de envio: nada sensível encontrado.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

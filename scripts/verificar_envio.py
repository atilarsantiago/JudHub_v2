"""Verificação de envio: barra dados, segredos e arquivos proibidos antes de irem para o GitHub.

Uso:
  python scripts/verificar_envio.py            -> confere os arquivos preparados para o commit (gancho da máquina)
  python scripts/verificar_envio.py --todos    -> confere todos os arquivos do repositório (verificação no GitHub)
Uma linha pode ser liberada de propósito com o comentário  verificar_envio: ok  (precisa de justificativa no PR).
"""
import re
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
TAMANHO_MAXIMO = 1_000_000  # 1 MB: código não passa disso; arquivo maior quase sempre é dado

EXTENSOES_PROIBIDAS = {
    ".csv", ".gz", ".xlsx", ".xlsm", ".xls", ".parquet", ".pkl", ".pickle", ".zip", ".7z", ".db", ".sqlite3",
    ".duckdb", ".dump", ".bak", ".pdf", ".pptx", ".pem", ".key", ".pfx", ".p12", ".log", ".json", ".jsonl", ".tsv",
    ".txt", ".sql", ".xml", ".sqlite", ".sqlite-journal", ".sqlite-wal", ".db-journal", ".db-wal", ".mdb", ".accdb",
    ".env", ".docx", ".doc", ".ods", ".msg", ".eml",
    ".sqlite3-journal", ".sqlite3-wal", ".sqlite3-shm", ".sqlite-shm", ".db-shm",
}
LIBERADOS_POR_NOME = {"requirements.txt"}
NOMES_PROIBIDOS = re.compile(r"(^|/)\.env($|\.(?!exemplo$))|(^|/)[^/]*(dados|bases|saidas|exportad|segredo|logs)[^/]*/", re.I)

PADROES = [
    ("chave privada", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("token do GitHub", re.compile(r"\b(ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}")),
    ("chave de nuvem", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("senha ou chave escrita no código",
     re.compile(r"(?i)\b(senha|password|passwd|pwd|secret|segredo|token|api_?key|chave_secreta)\w*\s*[:=]\s*['\"][^'\"\s]{6,}['\"]")),
    ("variável de segredo preenchida", re.compile(r"(?im)^\s*JUDHUB_(CHAVE_SECRETA|BANCO_SENHA)\s*=\s*\S+")),
    ("número de processo (CNJ)", re.compile(r"\b\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}\b")),
    ("número de processo sem pontuação", re.compile(r"\b\d{20}\b")),
    ("CPF", re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")),
    ("endereço de conexão com senha", re.compile(r"\w+://[^/\s:@]+:[^@\s/]+@")),
    ("caminho de pasta de dados com arquivo", re.compile(r"(?i)00_DADOS_JUDICIALIZACAO[\\/][^\s'\"]+\.(csv|xlsx|parquet)")),
]
SEM_ASPAS = re.compile(r"(?i)^\s*[\w.-]*(password|passwd|senha|secret|segredo|token|api_?key)[\w.-]*\s*[:=]\s*[^\s'\"$#{][^\s]{5,}")
LIBERADO = "verificar_envio: ok"


def _git(*args):
    return subprocess.run(["git", *args], cwd=RAIZ, capture_output=True, text=True, check=True).stdout


def arquivos(todos):
    saida = _git("ls-files") if todos else _git("diff", "--cached", "--name-only", "--diff-filter=ACMR")
    return [l for l in saida.splitlines() if l.strip()]


def conteudo(caminho, todos):
    if todos:
        return (RAIZ / caminho).read_bytes()
    return subprocess.run(["git", "show", f":{caminho}"], cwd=RAIZ, capture_output=True, check=True).stdout


def verificar(todos=False):
    problemas = []
    for caminho in arquivos(todos):
        nome = caminho.replace("\\", "/")
        if Path(nome).suffix.lower() in EXTENSOES_PROIBIDAS and Path(nome).name not in LIBERADOS_POR_NOME:
            problemas.append(f"{nome}: tipo de arquivo proibido (dado, documento ou chave)")
            continue
        if NOMES_PROIBIDOS.search(nome):
            problemas.append(f"{nome}: arquivo ou pasta proibida (.env, dados, saídas, registros)")
            continue
        if nome.endswith(".html") and "/templates/" not in f"/{nome}":
            problemas.append(f"{nome}: HTML fora de templates/ (relatório exportado não vai para o GitHub)")
            continue
        dados = conteudo(caminho, todos)
        if len(dados) > TAMANHO_MAXIMO:
            problemas.append(f"{nome}: maior que 1 MB")
            continue
        try:
            texto = dados.decode("utf-8")
        except UnicodeDecodeError:
            problemas.append(f"{nome}: arquivo binário")
            continue
        for n, linha in enumerate(texto.splitlines(), 1):
            if LIBERADO in linha or nome == "scripts/verificar_envio.py":
                continue
            for rotulo, padrao in PADROES:
                if padrao.search(linha):
                    problemas.append(f"{nome}:{n}: {rotulo}")
            if not nome.endswith(".py") and SEM_ASPAS.search(linha):
                problemas.append(f"{nome}:{n}: senha ou chave sem aspas (configuração)")
    return problemas


if __name__ == "__main__":
    achados = verificar(todos="--todos" in sys.argv)
    if achados:
        print("VERIFICAÇÃO DE ENVIO: BARRADO. Nada foi enviado. Corrija:")
        for a in achados:
            print("  -", a)
        sys.exit(1)
    print("Verificação de envio: nada sensível encontrado.")

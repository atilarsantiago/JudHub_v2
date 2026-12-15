"""Liga os ganchos do git que barram senhas e dados (commit e push) nesta cópia do código.

Uso (uma vez por cópia nova, em qualquer sistema):  python scripts/ligar_ganchos.py
Só liga, sempre para a pasta .githooks do próprio repositório; não há opção para desligar.
"""
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
if not all((RAIZ / ".githooks" / g).exists() for g in ("pre-commit", "commit-msg", "pre-push")):
    sys.exit("Faltam os ganchos em .githooks: atualize o código antes.")
subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=RAIZ, check=True)
print("Ganchos ligados: cada commit (arquivos e mensagem) e cada envio passam pela verificação de segredos.")

"""Verificações que o Django roda ao iniciar (runserver, migrate, test): sem elas a aplicação não sobe."""
import os
import subprocess

from django.conf import settings
from django.core.checks import Error, register


@register()
def ganchos_do_git_ligados(app_configs=None, **kwargs):
    """Regra de segredos: na máquina, os ganchos que barram dados e senhas (commit e push) têm que estar ligados."""
    if os.environ.get("GITHUB_ACTIONS") == "true" or not (settings.BASE_DIR / ".git").exists():
        return []  # verificação do GitHub e cópias sem git não fazem commit
    try:
        caminho = subprocess.run(["git", "config", "--get", "core.hooksPath"], cwd=settings.BASE_DIR,
                                 capture_output=True, text=True).stdout.strip()
    except OSError:
        caminho = ""
    faltam = [g for g in ("pre-commit", "commit-msg", "pre-push") if not (settings.BASE_DIR / ".githooks" / g).exists()]
    if caminho != ".githooks" or faltam:
        return [Error(
            "Os ganchos do git que barram senhas e dados não estão ligados nesta pasta.",
            hint="Rode:  python scripts/ligar_ganchos.py   (o scripts/instalar.ps1 faz isso).",
            id="judhub.E001",
        )]
    return []

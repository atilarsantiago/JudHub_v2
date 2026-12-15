# Abre o JudHub só nesta máquina: http://127.0.0.1:8000  (fases 0 e 1; acesso externo só na fase 2)
$app = Split-Path -Parent $PSScriptRoot
& "$app\.venv\Scripts\python.exe" "$app\manage.py" runserver 127.0.0.1:8000 --insecure  # --insecure: serve o visual da administração nesta máquina

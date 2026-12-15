# Instala o JudHub na máquina (Windows). Rodar dentro de C:\JudHub\app:  powershell -ExecutionPolicy Bypass -File scripts\instalar.ps1
$ErrorActionPreference = "Stop"
function Confere($passo) { if ($LASTEXITCODE -ne 0) { Write-Host "Falhou: $passo"; exit 1 } }
$app = Split-Path -Parent $PSScriptRoot
$dados = "C:\JudHub\dados"
New-Item -ItemType Directory -Force -Path $dados | Out-Null

# 1. Ambiente Python isolado
function Acha-Python {
    # "python" pode ser só o atalho da Microsoft Store: testa cada candidato e exige 3.12 ou mais novo
    $candidatos = @(@("py", "-3"), @("python"), @("python3"))
    Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "C:\Program Files\Python3*\python.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | ForEach-Object { $candidatos += ,@($_.FullName) }
    foreach ($c in $candidatos) {
        if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
        $extra = @($c | Select-Object -Skip 1)
        try { $ok = & $c[0] @extra -c "import sys; print(int(sys.version_info >= (3, 12)))" 2>$null } catch { continue }
        if ($LASTEXITCODE -eq 0 -and "$ok".Trim() -eq "1") { return ,$c }
    }
    return $null
}
if (-not (Test-Path "$app\.venv")) {
    $py = Acha-Python
    if (-not $py) { Write-Host "Falhou: Python 3.12 ou mais novo não encontrado. Instale com:  winget install --id Python.Python.3.12 -e --scope user"; exit 1 }
    $extra = @($py | Select-Object -Skip 1)
    & $py[0] @extra -m venv "$app\.venv"; Confere "criar ambiente Python"
}
& "$app\.venv\Scripts\python.exe" -m pip install --upgrade pip | Out-Null
& "$app\.venv\Scripts\python.exe" -m pip install -r "$app\requirements.txt"; Confere "instalar bibliotecas"

# 2. Arquivo .env (fica só na máquina; nunca vai para o GitHub)
if (-not (Test-Path "$app\.env")) {
    $chave = & "$app\.venv\Scripts\python.exe" -c "import secrets; print(secrets.token_urlsafe(50))"
    $temPg = $null -ne (Get-Command psql -ErrorAction SilentlyContinue)
    $banco = if ($temPg) { "postgres" } else { "sqlite" }
    (Get-Content -Encoding UTF8 "$app\.env.exemplo") `
        -replace '^JUDHUB_CHAVE_SECRETA=.*', "JUDHUB_CHAVE_SECRETA=$chave" `
        -replace '^JUDHUB_BANCO=.*', "JUDHUB_BANCO=$banco" | Set-Content -Encoding UTF8 "$app\.env"
    Write-Host "Criado $app\.env (banco: $banco). Se for postgres, preencha JUDHUB_BANCO_SENHA antes de seguir."
    if ($temPg) { exit 0 }
}

# 3. Banco, perfis e gancho que barra dados e senhas antes de cada commit
& "$app\.venv\Scripts\python.exe" "$app\manage.py" migrate; Confere "preparar o banco"
git -C $app config core.hooksPath .githooks; Confere "ligar o gancho do git"
Write-Host "Pronto. Crie o primeiro usuário:  .venv\Scripts\python.exe manage.py criar_usuario SEU_LOGIN `"Seu Nome`" --perfil Administrador"

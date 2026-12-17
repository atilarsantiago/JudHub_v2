# Instala o FarolJud na máquina (Windows). Rodar dentro de C:\JudHub\app:  powershell -ExecutionPolicy Bypass -File scripts\instalar.ps1
$ErrorActionPreference = "Stop"
function Confere($passo) { if ($LASTEXITCODE -ne 0) { Write-Host "Falhou: $passo"; exit 1 } }
$app = Split-Path -Parent $PSScriptRoot
$dados = Join-Path (Split-Path -Parent $app) "dados"   # a aplicação lê a configuração de <pasta acima do código>\dados\.env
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
# navegador sem tela que gera a versão externa do painel só com totais (como no original)
& "$app\.venv\Scripts\python.exe" -m playwright install chromium; Confere "instalar o navegador da versão externa"

# Ganchos que barram dados e senhas em cada commit e em cada envio (antes de qualquer outra coisa)
& "$app\.venv\Scripts\python.exe" "$app\scripts\ligar_ganchos.py"; Confere "ligar os ganchos do git (commit e push)"

# 2. Arquivo de configuração: fica em C:\JudHub\dados\.env, FORA da pasta do código, para nunca ir ao GitHub
$config = "$dados\.env"
$soltos = Get-ChildItem -Path $app -Recurse -Force -File -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -notmatch '\\(\.git|\.venv|venv|node_modules)\\' -and $_.FullName -ne "$app\.env" -and
                   ((($_.Name -like ".env*") -and ($_.Name -ne ".env.exemplo")) -or ($_.Name -like "*.env")) }
if ($soltos) {
    Write-Host "Falhou: arquivos de configuração dentro da pasta do código (a aplicação não sobe assim). Mova ou apague:"
    $soltos | ForEach-Object { Write-Host "  $($_.FullName)" }; exit 1
}
if (Test-Path "$app\.env") {
    if (Test-Path $config) { Write-Host "Falhou: existe $app\.env e também $config. Apague o de $app depois de conferir."; exit 1 }
    Move-Item "$app\.env" $config
    Write-Host "Movido o arquivo de configuração para $config (fora da pasta do código)."
}
if (-not (Test-Path $config)) {
    $chave = & "$app\.venv\Scripts\python.exe" -c "import secrets; print(secrets.token_urlsafe(50))"
    $temPg = $null -ne (Get-Command psql -ErrorAction SilentlyContinue)
    $banco = if ($temPg) { "postgres" } else { "sqlite" }
    (Get-Content -Encoding UTF8 "$app\.env.exemplo") `
        -replace '^JUDHUB_CHAVE_SECRETA=.*', "JUDHUB_CHAVE_SECRETA=$chave" `
        -replace '^JUDHUB_BANCO=.*', "JUDHUB_BANCO=$banco" | Set-Content -Encoding UTF8 $config
    Write-Host "Criado $config (banco: $banco). Se for postgres, preencha JUDHUB_BANCO_SENHA antes de seguir."
    if ($temPg) { exit 0 }
}

# 3. Banco e perfis (liga antes o PostgreSQL do instalar_postgres.ps1, se estiver desligado)
$pgctl = Join-Path (Split-Path -Parent $app) "postgres\bin\pg_ctl.exe"
$pgdata = "$dados\postgres"
if ((Test-Path $pgctl) -and (Test-Path "$pgdata\PG_VERSION")) {
    & $pgctl -D $pgdata status *> $null
    if ($LASTEXITCODE -ne 0) {
        # sem "| Out-Null": o servidor herdaria a saída e o PowerShell esperaria por ele para sempre
        $ini = Start-Process -FilePath $pgctl -PassThru -WindowStyle Hidden `
            -ArgumentList @("-D", "`"$pgdata`"", "-l", "`"$dados\postgres_registro.txt`"", "-w", "start")
        $null = $ini.Handle; $ini.WaitForExit()
        if ($ini.ExitCode -ne 0) { Write-Host "Falhou: ligar o PostgreSQL (veja $dados\postgres_registro.txt)"; exit 1 }
    }
}
& "$app\.venv\Scripts\python.exe" "$app\manage.py" migrate; Confere "preparar o banco"
& "$app\.venv\Scripts\python.exe" "$app\manage.py" criar_fontes_padrao; Confere "criar as fontes de dados padrão"
# 4. Volta automática: tarefa agendada só deste usuário (sem administrador) que religa o FarolJud se ele cair. Só com o
#    PostgreSQL: antes dele, o instalar_postgres.ps1 precisa da aplicação fechada (e cria a tarefa no fim)
if (Select-String -Path $config -Pattern '^JUDHUB_BANCO=postgres' -Quiet) {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$app\scripts\volta_automatica.ps1"
    if ($LASTEXITCODE -ne 0) { Write-Host "Aviso: não consegui criar a volta automática (veja a mensagem acima). O FarolJud funciona sem ela." }
}
if (-not (Select-String -Path $config -Pattern '^JUDHUB_BANCO=postgres' -Quiet)) {
    Write-Host "Banco provisório (SQLite). Para usar o PostgreSQL, sem precisar de administrador:  powershell -ExecutionPolicy Bypass -File scripts\instalar_postgres.ps1"
}
Write-Host "Pronto. Crie o primeiro usuário:  .venv\Scripts\python.exe manage.py criar_usuario --perfil Administrador -- SEU_LOGIN `"Seu Nome`""

# Instala o PostgreSQL só para o FarolJud, sem precisar de administrador, e troca o banco da aplicação para ele.
# Rodar dentro de C:\JudHub\app:  powershell -ExecutionPolicy Bypass -File scripts\instalar_postgres.ps1 [-Zip CAMINHO.zip]
#   -Python: outro python.exe (padrão: o do .venv da pasta do código)
#   -Zip: pacote oficial "postgresql-17.x-windows-x64-binaries.zip" (get.enterprisedb.com). Sem ele, o script baixa a versão abaixo.
# O que faz (pode rodar de novo: cada passo pula o que já está feito):
#   1. programas em C:\JudHub\postgres; banco em C:\JudHub\dados\postgres (só aceita conexão desta máquina);
#   2. senha do superusuário "postgres" gerada e guardada só em C:\JudHub\dados\segredos (acesso só deste usuário do Windows);
#   3. usuário e banco "judhub", com senha gerada e gravada só no arquivo de configuração em C:\JudHub\dados;
#   4. guarda o banco provisório (SQLite) em C:\JudHub\dados\arquivo, sem apagar, e prepara o banco novo (migrate).
# Nenhuma senha aparece na tela.
param([string]$Zip = "", [string]$Python = "")
$ErrorActionPreference = "Stop"
$VERSAO = "17.12-1"
function Falha($m) { Write-Host "Falhou: $m"; exit 1 }
function Confere($passo) { if ($LASTEXITCODE -ne 0) { Falha $passo } }
$app = Split-Path -Parent $PSScriptRoot
$raiz = Split-Path -Parent $app
$dados = Join-Path $raiz "dados"
$pg = Join-Path $raiz "postgres"
$pgdata = Join-Path $dados "postgres"
$segredos = Join-Path $dados "segredos"
$config = Join-Path $dados ".env"
$py = if ($Python) { $Python } else { "$app\.venv\Scripts\python.exe" }
if (-not (Test-Path $config)) { Falha "rode antes o scripts\instalar.ps1 (falta o arquivo de configuração em $dados)" }
function Gera-Senha { (& $py -c "import secrets; print(secrets.token_urlsafe(32))").Trim() }
$EU = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value  # identificador do usuário (vale também para conta de domínio)
function So-Este-Usuario($caminho) {
    # tira a herança de permissões e deixa só o usuário atual e o sistema (S-1-5-18), nesta pasta e em tudo dentro dela
    & icacls $caminho /inheritance:r /grant:r "*$($EU):(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" /Q | Out-Null; Confere "proteger $caminho"
    # o que já está dentro passa a herdar só isso (sem /reset, arquivos antigos manteriam as permissões de antes)
    if (Get-ChildItem -Force $caminho | Select-Object -First 1) {
        & icacls "$caminho\*" /reset /T /C /Q | Out-Null; Confere "proteger o conteúdo de $caminho"
    }
}
# a pasta de dados guarda o arquivo de configuração (senhas), o banco, o registro de auditoria antigo e as rodadas:
# nenhuma outra conta do Windows lê ou altera
So-Este-Usuario $dados

# 1. Programas
if ((Test-Path $pg) -and -not (Test-Path "$pg\bin\pg_ctl.exe")) { Falha "$pg existe pela metade (sem bin\pg_ctl.exe); renomeie a pasta e rode de novo" }
if (-not (Test-Path "$pg\bin\pg_ctl.exe")) {
    $tmp = Join-Path $dados "tmp\postgres_instalacao"
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    if (-not $Zip) {
        $Zip = Join-Path $tmp "postgresql-$VERSAO-windows-x64-binaries.zip"
        if (-not (Test-Path $Zip)) {
            Write-Host "Baixando o PostgreSQL $VERSAO (cerca de 370 MB) do site oficial; pode levar alguns minutos, sem barra de progresso..."
            # baixa em .parcial e só renomeia no fim: download interrompido não fica parecendo pacote pronto
            & curl.exe -sSfL -o "$Zip.parcial" "https://get.enterprisedb.com/postgresql/postgresql-$VERSAO-windows-x64-binaries.zip"; Confere "baixar o PostgreSQL"
            Move-Item -Force "$Zip.parcial" $Zip
        }
    }
    Write-Host "Descompactando..."
    $ext = Join-Path $tmp "extraido"
    if (Test-Path $ext) { Remove-Item -Recurse -Force $ext }
    Expand-Archive -Path $Zip -DestinationPath $ext
    if (-not (Test-Path "$ext\pgsql\bin\pg_ctl.exe")) { Falha "o pacote não tem pgsql\bin\pg_ctl.exe" }
    Move-Item "$ext\pgsql" $pg
    Remove-Item -Recurse -Force $tmp
}
So-Este-Usuario $pg  # ninguém mais troca os programas que rodam com este usuário

# 2. Banco (cluster) com a senha do superusuário guardada só em dados\segredos
New-Item -ItemType Directory -Force -Path $segredos | Out-Null
So-Este-Usuario $segredos
$arqSuper = Join-Path $segredos "postgres_superusuario.txt"
if (-not (Test-Path "$pgdata\PG_VERSION")) {
    if (Test-Path $pgdata) { Falha "$pgdata existe mas não é um banco do PostgreSQL; confira à mão" }
    $super = Gera-Senha
    Set-Content -Path $arqSuper -Value $super -NoNewline -Encoding ASCII
    $pwfile = Join-Path $segredos "initdb_senha.tmp"
    Set-Content -Path $pwfile -Value $super -NoNewline -Encoding ASCII
    try {
        & "$pg\bin\initdb.exe" -D $pgdata -U postgres "--pwfile=$pwfile" -E UTF8 --locale-provider=builtin --builtin-locale=C.UTF-8 --locale=C -A scram-sha-256 | Out-Null
        Confere "criar o banco"
    } finally { Remove-Item -Force $pwfile -ErrorAction SilentlyContinue }
    So-Este-Usuario $pgdata
    # só esta máquina
    Add-Content -Path "$pgdata\postgresql.conf" -Value "`nlisten_addresses = '127.0.0.1'`nport = 5432" -Encoding ASCII
}
if (-not (Test-Path $arqSuper)) { Falha "falta a senha do superusuário em $arqSuper" }

# 3. Ligar (se ainda não estiver ligado)
& "$pg\bin\pg_ctl.exe" -D $pgdata status *> $null
if ($LASTEXITCODE -ne 0) {
    # sem "| Out-Null": o servidor herdaria a saída e o PowerShell esperaria por ele para sempre
    $ini = Start-Process -FilePath "$pg\bin\pg_ctl.exe" -PassThru -WindowStyle Hidden `
        -ArgumentList @("-D", "`"$pgdata`"", "-l", "`"$(Join-Path $dados 'postgres_registro.txt')`"", "-w", "start")
    $null = $ini.Handle; $ini.WaitForExit()  # Handle: sem ele o ExitCode pode vir vazio
    if ($ini.ExitCode -ne 0) { Falha "ligar o PostgreSQL (veja $dados\postgres_registro.txt)" }
}

# 4. Usuário e banco judhub
$env:PGPASSWORD = (Get-Content -Raw $arqSuper).Trim()
try {
    $existe = "$(& "$pg\bin\psql.exe" -h 127.0.0.1 -U postgres -d postgres -tAc "SELECT 1 FROM pg_roles WHERE rolname = 'judhub'")".Trim()
    Confere "consultar o PostgreSQL"
    $linhas = @(Get-Content -Encoding UTF8 $config)
    $temSenha = [bool]($linhas | Where-Object { $_ -match '^JUDHUB_BANCO_SENHA=.+' })
    if ($existe -ne "1" -or -not $temSenha) {
        $senha = Gera-Senha
        # a senha vai pela entrada do psql (não aparece na linha de comando)
        # log_min_error_statement=panic: se o comando falhar, ele (com a senha) não vai para o registro do PostgreSQL
        # usuário que já existe sem a senha no arquivo (tentativa interrompida): ganha senha nova
        $cmd = if ($existe -eq "1") { "ALTER ROLE judhub LOGIN PASSWORD '$senha';" } else { "CREATE ROLE judhub LOGIN PASSWORD '$senha';" }
        "SET log_min_error_statement = panic; $cmd" | & "$pg\bin\psql.exe" -h 127.0.0.1 -U postgres -d postgres -q -v ON_ERROR_STOP=1 | Out-Null
        Confere "criar o usuário judhub"
        # JUDHUB_BANCO só passa para postgres no fim, depois que os dados do banco provisório chegarem
        $valores = @{ "JUDHUB_BANCO_NOME" = "judhub"; "JUDHUB_BANCO_USUARIO" = "judhub";
                      "JUDHUB_BANCO_SENHA" = $senha; "JUDHUB_BANCO_ENDERECO" = "127.0.0.1"; "JUDHUB_BANCO_PORTA" = "5432" }
        $novas = @(); $feitas = @{}
        foreach ($l in $linhas) {
            $k = ($l -split "=", 2)[0].Trim()
            if ($valores.ContainsKey($k)) { $novas += "$k=$($valores[$k])"; $feitas[$k] = 1 } else { $novas += $l }
        }
        foreach ($k in $valores.Keys) { if (-not $feitas.ContainsKey($k)) { $novas += "$k=$($valores[$k])" } }
        $parcial = "$config.parcial"
        Set-Content -Path $parcial -Value $novas -Encoding UTF8
        Move-Item -Force $parcial $config
        Write-Host "Usuário judhub criado; senha gravada só no arquivo de configuração em $dados."
    }
    $temBanco = "$(& "$pg\bin\psql.exe" -h 127.0.0.1 -U postgres -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = 'judhub'")".Trim()
    Confere "consultar o PostgreSQL"
    # CREATEDB: o "manage.py test" cria e apaga um banco de teste próprio (test_judhub)
    & "$pg\bin\psql.exe" -h 127.0.0.1 -U postgres -d postgres -q -c "ALTER ROLE judhub CREATEDB" | Out-Null; Confere "permitir o banco de teste"
    if ($temBanco -ne "1") {
        & "$pg\bin\createdb.exe" -h 127.0.0.1 -U postgres -O judhub -E UTF8 judhub; Confere "criar o banco judhub"
    }
} finally { Remove-Item Env:\PGPASSWORD -ErrorAction SilentlyContinue }

# 5. Banco provisório (SQLite): usuários e registro de auditoria passam para o PostgreSQL; o arquivo é guardado, sem apagar
$sqlite = Join-Path $dados "judhub.sqlite3"
$copia = Join-Path $segredos "migracao_sqlite.json"  # tem as senhas (codificadas) dos usuários: fica só na pasta protegida
if (Test-Path $sqlite) {
    if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
        Falha "a aplicação está aberta (porta 8000). Feche a janela do iniciar.ps1 e rode de novo"
    }
    # só aspas simples dentro do -c: o PowerShell 5.1 corta aspas duplas internas ao chamar programas
    $tabelas = & $py -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute('SELECT count(*) FROM sqlite_master WHERE name=?', ('auth_user',)).fetchone()[0])" $sqlite
    Confere "ler o banco provisório"
    if (Test-Path $copia) {
        Write-Host "Já existe a cópia do banco provisório de uma tentativa anterior: ela é que será carregada."
    } elseif ("$tabelas".Trim() -eq "1") {
        $env:PYTHONUTF8 = "1"; $env:JUDHUB_BANCO = "sqlite"
        try {
            & $py "$app\manage.py" dumpdata auth.user auditoria --natural-foreign --natural-primary -o "$copia.parcial"
            Confere "copiar os dados do banco provisório"
            Move-Item -Force "$copia.parcial" $copia
        } finally { Remove-Item Env:\JUDHUB_BANCO -ErrorAction SilentlyContinue; Remove-Item -Force "$copia.parcial" -ErrorAction SilentlyContinue }
    } else { Write-Host "O banco provisório está vazio (sem tabelas): nada a passar." }
    $arquivo = Join-Path $dados "arquivo"
    New-Item -ItemType Directory -Force -Path $arquivo | Out-Null
    $destino = Join-Path $arquivo ("judhub_sqlite_ate_" + (Get-Date -Format "yyyy-MM-dd_HHmmss") + ".sqlite3")
    Move-Item $sqlite $destino
    Write-Host "Banco provisório guardado em $destino (não foi apagado)."
}

# 6. Estrutura do banco novo e os dados do provisório (ainda sem trocar o arquivo de configuração)
$env:JUDHUB_BANCO = "postgres"; $env:PYTHONUTF8 = "1"
try {
    & $py "$app\manage.py" migrate; Confere "preparar o banco"
    if (Test-Path $copia) {
        $ocupado = & $py "$app\manage.py" shell --no-imports -v 0 -c "from django.contrib.auth.models import User; from auditoria.models import RegistroAuditoria as R; print(int(User.objects.exists() or R.objects.exists()))"
        Confere "consultar o PostgreSQL"
        if ("$(@($ocupado)[-1])".Trim() -ne "0") {
            Falha "o PostgreSQL já tem usuários ou registros; a cópia do banco provisório ficou em $copia para conferir à mão"
        }
        & $py "$app\manage.py" loaddata $copia; Confere "passar usuários e registro de auditoria para o PostgreSQL"
        Remove-Item -Force $copia
        Write-Host "Usuários e registro de auditoria do banco provisório passaram para o PostgreSQL."
    }
} finally { Remove-Item Env:\JUDHUB_BANCO -ErrorAction SilentlyContinue }

# 7. Só agora a aplicação passa a usar o PostgreSQL
$novas = Get-Content -Encoding UTF8 $config | ForEach-Object { if ($_ -match '^JUDHUB_BANCO=') { "JUDHUB_BANCO=postgres" } else { $_ } }
if (-not ($novas -match '^JUDHUB_BANCO=')) { $novas += "JUDHUB_BANCO=postgres" }
Set-Content -Path "$config.parcial" -Value $novas -Encoding UTF8; Move-Item -Force "$config.parcial" $config
Write-Host "Pronto: o FarolJud usa o PostgreSQL em $pgdata. O scripts\iniciar.ps1 liga o PostgreSQL se ele estiver desligado."
# 8. Volta automática (tarefa agendada só deste usuário, sem administrador): só agora, com a passagem para o PostgreSQL feita
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$app\scripts\volta_automatica.ps1"
if ($LASTEXITCODE -ne 0) { Write-Host "Aviso: não consegui criar a volta automática (veja a mensagem acima). O FarolJud funciona sem ela." }

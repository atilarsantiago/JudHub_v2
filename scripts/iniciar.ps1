# Abre o FarolJud só nesta máquina: http://127.0.0.1:8000  (fases 0 e 1; acesso externo só na fase 2)
# Liga antes o PostgreSQL instalado pelo scripts\instalar_postgres.ps1, se estiver desligado. Para fechar: Ctrl+C nesta janela.
$app = Split-Path -Parent $PSScriptRoot
# Um iniciar por vez nesta máquina (atalho e volta automática juntos não abrem dois FarolJud). A trava fica presa enquanto
# este script roda (ligando o banco, o agendador e o servidor) e sai quando ele termina por qualquer caminho (servidor parado,
# Ctrl+C, erro), mesmo que a janela continue aberta; se o processo morrer, o Windows a solta.
$travaIni = New-Object System.Threading.Mutex($false, "Local\JudHub_iniciar")
try { $temTrava = $travaIni.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $temTrava = $true }
if (-not $temTrava) { Write-Host "O FarolJud já está sendo aberto ou já está aberto em outra janela: nada a fazer."; Start-Sleep 5; exit 0 }
try {
$raiz = Split-Path -Parent $app
$pg = Join-Path $raiz "postgres\bin\pg_ctl.exe"
$pgdata = Join-Path $raiz "dados\postgres"
if ((Test-Path $pg) -and -not (Test-Path "$pgdata\PG_VERSION")) {
    Write-Host "Aviso: o PostgreSQL está instalado, mas o banco ainda não foi criado. Rode scripts\instalar_postgres.ps1."
}
if ((Test-Path $pg) -and (Test-Path "$pgdata\PG_VERSION")) {
    & $pg -D $pgdata status *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Ligando o PostgreSQL..."
        # sem "| Out-Null": o servidor herdaria a saída e o PowerShell esperaria por ele para sempre
        $ini = Start-Process -FilePath $pg -PassThru -WindowStyle Hidden `
            -ArgumentList @("-D", "`"$pgdata`"", "-l", "`"$(Join-Path $raiz 'dados\postgres_registro.txt')`"", "-w", "start")
        $null = $ini.Handle; $ini.WaitForExit()  # Handle: sem ele o ExitCode pode vir vazio
        if ($ini.ExitCode -ne 0) { Write-Host "Falhou: não consegui ligar o PostgreSQL. Veja $raiz\dados\postgres_registro.txt"; exit 1 }
    }
}
# Atualização automática: o agendador confere as fontes de dados e roda o motor quando algo muda. Roda à parte (continua
# mesmo sem navegador); se já houver um nesta máquina, o novo sai sozinho. Registro em dados\motor\agendador_registro.txt
$regAg = Join-Path $raiz "dados\motor\agendador_registro.txt"
New-Item -ItemType Directory -Force (Split-Path $regAg) | Out-Null
$agVivo = $false
try { $ag = Get-Content (Join-Path $raiz "dados\motor\agendador.json") -Raw -ErrorAction Stop | ConvertFrom-Json
      # mesmo número de processo E mesma hora de início: depois de reiniciar, o Windows reaproveita números
      $p = Get-Process -Id $ag.pid -ErrorAction Stop
      $inicio = ([DateTimeOffset]$p.StartTime).ToUnixTimeMilliseconds() / 1000.0
      if ($ag.criado -and [Math]::Abs($inicio - [double]$ag.criado) -le 2) { $agVivo = $true } } catch { }
if (-not $agVivo) {
    Start-Process -FilePath "$app\.venv\Scripts\python.exe" -WindowStyle Hidden -WorkingDirectory $app `
        -ArgumentList @("`"$app\manage.py`"", "agendador") -RedirectStandardOutput $regAg -RedirectStandardError "$regAg.erros"
    Write-Host "Atualização automática ligada."
} else { Write-Host "Atualização automática já estava ligada." }
Write-Host "FarolJud em http://127.0.0.1:8000  (Ctrl+C para fechar)"
# --insecure: serve o visual da administração nesta máquina
& "$app\.venv\Scripts\python.exe" "$app\manage.py" runserver 127.0.0.1:8000 --insecure
} finally { try { $travaIni.ReleaseMutex() } catch { }; $travaIni.Dispose() }   # a trava sai em qualquer saída (inclusive exit 1)

# Volta automática do FarolJud (tarefa agendada do Windows "FarolJud - manter no ar", só do usuário, sem administrador).
# Roda ao entrar na sessão, ao desbloquear a tela e a cada 15 minutos. Se o FarolJud, o banco e o agendador estiverem no ar,
# não faz nada. Se o FarolJud não responder, abre o iniciar.ps1 numa janela minimizada (como o atalho), que liga o banco e o
# agendador se preciso. Se só o banco ou só o agendador tiver caído, liga só ele. Nunca abre um segundo FarolJud nem um
# segundo agendador. Registro (só quando age): dados\motor\manter_no_ar.txt
param([string]$App = (Split-Path -Parent $PSScriptRoot))   # pasta do FarolJud (padrão: a deste script)
$ErrorActionPreference = "Stop"
$app = (Resolve-Path $App).Path
$raiz = Split-Path -Parent $app
$dados = Join-Path $raiz "dados"
$reg = Join-Path $dados "motor\manter_no_ar.txt"
$marca = Join-Path $dados "motor\manter_no_ar_abri.txt"   # existe enquanto uma abertura feita aqui não deu certo
function Anota($texto, [switch]$Espera) {
    try {
        if ($Espera -and (Test-Path $reg) -and ("$(Get-Content $reg -Tail 1 -Encoding UTF8)".EndsWith("  $texto"))) { return }   # não repete a mesma linha
        New-Item -ItemType Directory -Force (Split-Path $reg) | Out-Null
        if ((Test-Path $reg) -and (Get-Item $reg).Length -gt 1MB) { Move-Item -Force $reg "$reg.anterior" }
        Add-Content -Encoding UTF8 $reg ("{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $texto)
    } catch { }
}
# uma execução por vez (a tarefa pode disparar no logon e no desbloqueio quase juntos)
$trava = New-Object System.Threading.Mutex($false, "Local\JudHub_manter_no_ar")
try { $ok = $trava.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $ok = $true }
if (-not $ok) { exit 0 }
try {
    $py = Join-Path $app ".venv\Scripts\python.exe"
    $manage = Join-Path $app "manage.py"
    # processos do FarolJud desta pasta (runserver do iniciar.ps1 e agendador)
    $meus = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
        $_.CommandLine -and $_.CommandLine.IndexOf($manage, [StringComparison]::OrdinalIgnoreCase) -ge 0 })
    $temServidor = @($meus | Where-Object { $_.CommandLine -match 'runserver' }).Count -gt 0
    $noAr = $false
    try {
        # qualquer resposta HTTP (inclusive o redirecionamento para o login) é "no ar"
        $pedido = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:8000/")
        $pedido.AllowAutoRedirect = $false; $pedido.Timeout = 15000; $pedido.Proxy = $null
        $resp = $pedido.GetResponse(); $resp.Close(); $noAr = $true
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) { $_.Exception.Response.Close(); $noAr = $true }
    } catch { }
    if (-not $noAr) {
        # um iniciar.ps1 em andamento (ligando o banco, por exemplo) segura a trava Local\JudHub_iniciar
        $iniciando = $false
        try {
            $ti = [System.Threading.Mutex]::OpenExisting("Local\JudHub_iniciar")
            # existe; está presa? (se conseguir pegar, ninguém está iniciando: solta na hora)
            try { $livre = $ti.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $livre = $true }
            if ($livre) { $ti.ReleaseMutex() } else { $iniciando = $true }
            $ti.Dispose()
        } catch { }
        if ($temServidor -or $iniciando) {
            # o servidor existe mas não respondeu: pode estar começando (o iniciar.ps1 acabou de abrir). Não abre outro.
            Anota -Espera "FarolJud não respondeu, mas o servidor está aberto (começando?): nada feito"
            exit 0
        }
        # se a última abertura foi há menos de 1 hora e o FarolJud continua fora, a janela daquela tentativa mostra o motivo:
        # não abre outra (no máximo uma janela por hora enquanto a falha se repetir)
        # A marca guarda o processo da janela aberta: só espera se aquela janela ainda existe (saiu da sessão, reiniciou
        # ou fechou a janela: abre na hora). É apagada assim que o FarolJud responde.
        $esperar = $false
        if (Test-Path $marca) {
            try {
                $m = Get-Content $marca -Raw | ConvertFrom-Json
                $p = Get-Process -Id ([int]$m.pid) -ErrorAction Stop
                $esperar = ([math]::Abs(($p.StartTime - [datetime]$m.inicio).TotalSeconds) -lt 2) -and
                    (((Get-Date) - [datetime]$m.aberto).TotalMinutes -lt 60)
            } catch { $esperar = $false }
        }
        if ($esperar) {
            Anota -Espera "FarolJud continua fora do ar; já abri o iniciar.ps1 há menos de 1 hora (veja a janela minimizada do FarolJud): não abro outra"
            exit 0
        }
        $janela = Start-Process powershell.exe -PassThru -WindowStyle Minimized -WorkingDirectory $app `
            -ArgumentList @("-NoExit", "-ExecutionPolicy", "Bypass", "-File", "`"$(Join-Path $app 'scripts\iniciar.ps1')`"")
        Set-Content -Path $marca -Encoding UTF8 -Value (@{ pid = $janela.Id; inicio = $janela.StartTime.ToString("o");
            aberto = (Get-Date).ToString("o") } | ConvertTo-Json -Compress)
        Anota "FarolJud fora do ar: abri o iniciar.ps1"
        exit 0
    }
    # FarolJud no ar: confere o banco e o agendador
    if (Test-Path $marca) { Remove-Item -Force $marca -ErrorAction SilentlyContinue }   # a última abertura deu certo
    $pg = Join-Path $raiz "postgres\bin\pg_ctl.exe"
    $pgdata = Join-Path $dados "postgres"
    if ((Test-Path $pg) -and (Test-Path "$pgdata\PG_VERSION")) {
        $ErrorActionPreference = "Continue"; & $pg -D $pgdata status *> $null; $pgCodigo = $LASTEXITCODE; $ErrorActionPreference = "Stop"
        if ($pgCodigo -ne 0) {
            $ini = Start-Process -FilePath $pg -PassThru -WindowStyle Hidden `
                -ArgumentList @("-D", "`"$pgdata`"", "-l", "`"$(Join-Path $dados 'postgres_registro.txt')`"", "-w", "start")
            $null = $ini.Handle; $ini.WaitForExit()
            Anota ("banco estava parado: liguei (código {0})" -f $ini.ExitCode)
        }
    }
    $agVivo = $false
    try {
        $ag = Get-Content (Join-Path $dados "motor\agendador.json") -Raw -ErrorAction Stop | ConvertFrom-Json
        $p = Get-Process -Id $ag.pid -ErrorAction Stop
        $inicio = ([DateTimeOffset]$p.StartTime).ToUnixTimeMilliseconds() / 1000.0
        if ($ag.criado -and [Math]::Abs($inicio - [double]$ag.criado) -le 2) { $agVivo = $true }
    } catch { }
    if (-not $agVivo -and @($meus | Where-Object { $_.CommandLine -match 'agendador' }).Count -eq 0) {
        $regAg = Join-Path $dados "motor\agendador_registro.txt"
        Start-Process -FilePath $py -WindowStyle Hidden -WorkingDirectory $app `
            -ArgumentList @("`"$manage`"", "agendador") -RedirectStandardOutput $regAg -RedirectStandardError "$regAg.erros"
        Anota "agendador estava parado: liguei"
    }
} catch {
    Anota ("erro: " + $_.Exception.Message)
} finally {
    $trava.ReleaseMutex()
}

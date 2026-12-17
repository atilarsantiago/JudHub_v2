# Cria (ou atualiza) a tarefa agendada do Windows "FarolJud - manter no ar", só deste usuário e sem administrador: ao entrar
# na sessão, ao desbloquear a tela e a cada 15 minutos ela roda o scripts\garantir_no_ar.ps1, que religa o FarolJud se ele
# tiver caído (por exemplo depois de sair da sessão do Windows). Para tirar:  powershell -ExecutionPolicy Bypass -File scripts\volta_automatica.ps1 -Remover
param([switch]$Remover)
$ErrorActionPreference = "Stop"
$nome = "FarolJud - manter no ar"
# tarefa com o nome antigo da aplicação: sai, para nunca ficarem duas
$antiga = "JudHub - manter no ar"
if (Get-ScheduledTask -TaskName $antiga -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $antiga -Confirm:$false; Write-Host "Tarefa antiga '$antiga' removida."
}
$existe = $null -ne (Get-ScheduledTask -TaskName $nome -ErrorAction SilentlyContinue)
if ($Remover) {
    if ($existe) { Unregister-ScheduledTask -TaskName $nome -Confirm:$false; Write-Host "Volta automática desligada (tarefa '$nome' removida)." }
    else { Write-Host "Volta automática já estava desligada (tarefa '$nome' não existe)." }
    exit 0
}
$script = Join-Path $PSScriptRoot "garantir_no_ar.ps1"
$usuario = "$env:USERDOMAIN\$env:USERNAME"
# conhost --headless: roda o PowerShell sem abrir janela a cada 15 minutos
$acao = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\conhost.exe" -WorkingDirectory (Split-Path -Parent $PSScriptRoot) `
    -Argument "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$logon = New-ScheduledTaskTrigger -AtLogOn -User $usuario
$classe = Get-CimClass -Namespace ROOT\Microsoft\Windows\TaskScheduler -ClassName MSFT_TaskSessionStateChangeTrigger
$desbloqueio = New-CimInstance -CimClass $classe -ClientOnly -Property @{ StateChange = 8; UserId = $usuario }  # 8 = desbloqueio da sessão
$cada15 = New-ScheduledTaskTrigger -Once -At (Get-Date).Date -RepetitionInterval (New-TimeSpan -Minutes 15)
$quem = New-ScheduledTaskPrincipal -UserId $usuario -LogonType Interactive -RunLevel Limited
$config = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
$tarefa = New-ScheduledTask -Action $acao -Trigger @($logon, $desbloqueio, $cada15) -Principal $quem -Settings $config `
    -Description "FarolJud: religa o FarolJud (127.0.0.1:8000), o banco e o agendador se tiverem caído. Criada por scripts\volta_automatica.ps1."
Register-ScheduledTask -TaskName $nome -InputObject $tarefa -Force | Out-Null
Write-Host ("Volta automática " + $(if ($existe) { "atualizada" } else { "ligada" }) + ": tarefa '$nome' (ao entrar na sessão, ao desbloquear e a cada 15 minutos).")

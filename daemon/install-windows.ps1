<#
.SYNOPSIS
  Install and start AIHUB Host Daemon on Windows (Interactive Scheduled Task, hidden window).
#>
param(
  [string]$HubUrl = "http://127.0.0.1:8780",
  [string]$HostId = "WIN",
  [string]$Token = ""
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DaemonPath = Join-Path $ScriptDir "host-daemon.mjs"
$LogPath = Join-Path $ScriptDir "win-daemon.log"
$NodeExe = (Get-Command node -ErrorAction Stop).Source
$TaskName = "AIHUB-Host-Daemon"

$WrapperPath = Join-Path $ScriptDir "run-win-daemon.ps1"
$tokenArg = if ($Token) { "--token `"$Token`"" } else { "" }
@"
`$env:AI_HUB_URL = "$HubUrl"
`$env:AI_HUB_HOST = "$HostId"
while (`$true) {
  & "$NodeExe" --no-warnings "$DaemonPath" --hub "$HubUrl" --host "$HostId" $tokenArg *>> "$LogPath"
  Start-Sleep -Seconds 3
}
"@ | Set-Content -Path $WrapperPath -Encoding UTF8

# Stop previous task or AIHUB daemon node process only (never kill unrelated Codex artifact-session daemons)
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
  Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*$DaemonPath*" } | ForEach-Object {
  Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}

$action = New-ScheduledTaskAction -Execute "pwsh.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$WrapperPath`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
Start-ScheduledTask -TaskName $TaskName

Start-Sleep -Seconds 2
$alive = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*$DaemonPath*" }
if ($alive) {
  Write-Host "OK: AIHUB Windows Host Daemon is running (PID=$($alive.ProcessId)) -> $HubUrl" -ForegroundColor Green
} else {
  Write-Host "WARN: Daemon task started; check $LogPath if not yet online." -ForegroundColor Yellow
}

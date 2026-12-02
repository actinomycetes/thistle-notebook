param(
    [string]$UserId = "$env:USERDOMAIN\$env:USERNAME",
    [string]$SyncTime = "03:00",
    [string]$ServerTaskName = "LabWikiRagServer",
    [string]$SyncTaskName = "LabWikiSync"
)

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "register_windows_tasks.ps1 must be run from an Administrator PowerShell window."
}

$BackendDir = Split-Path -Parent $PSScriptRoot
$ServerScript = Join-Path $PSScriptRoot "run_server.ps1"
$SyncScript = Join-Path $PSScriptRoot "run_sync.ps1"

if (-not (Test-Path $ServerScript)) { throw "Missing script: $ServerScript" }
if (-not (Test-Path $SyncScript)) { throw "Missing script: $SyncScript" }

# 1. LabWikiRagServer: AtStartup, S4U logon (runs headless without storing password), unlimited runtime.
$serverAction = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$ServerScript`"" `
    -WorkingDirectory $BackendDir

$serverTrigger = New-ScheduledTaskTrigger -AtStartup

$serverPrincipal = New-ScheduledTaskPrincipal `
    -UserId $UserId `
    -LogonType S4U `
    -RunLevel Limited

$serverSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $ServerTaskName `
    -Action $serverAction `
    -Trigger $serverTrigger `
    -Principal $serverPrincipal `
    -Settings $serverSettings `
    -Description "Lab Wiki RAG FastAPI backend (auto-starts Ollama and uvicorn from repo scripts)." `
    -Force | Out-Null

# 2. LabWikiSync: Daily at 03:00 AM, S4U + Highest so it can restart LabWikiRagServer across Session 0.
$syncAction = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$SyncScript`"" `
    -WorkingDirectory $BackendDir

$syncTrigger = New-ScheduledTaskTrigger -Daily -At $SyncTime

$syncPrincipal = New-ScheduledTaskPrincipal `
    -UserId $UserId `
    -LogonType S4U `
    -RunLevel Highest

$syncSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 12)

Register-ScheduledTask `
    -TaskName $SyncTaskName `
    -Action $syncAction `
    -Trigger $syncTrigger `
    -Principal $syncPrincipal `
    -Settings $syncSettings `
    -Description "Nightly Lab Wiki RAG auto-update (origin/main), conditional server restart, and Confluence sync." `
    -Force | Out-Null

Write-Output "Registered scheduled tasks:"
Get-ScheduledTask -TaskName $ServerTaskName, $SyncTaskName |
    ForEach-Object {
        [PSCustomObject]@{
            TaskName           = $_.TaskName
            State              = $_.State
            UserId             = $_.Principal.UserId
            LogonType          = $_.Principal.LogonType
            RunLevel           = $_.Principal.RunLevel
            ExecutionTimeLimit = $_.Settings.ExecutionTimeLimit
            Arguments          = $_.Actions[0].Arguments
        }
    } | Format-Table -AutoSize

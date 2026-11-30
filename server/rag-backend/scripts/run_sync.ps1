param(
    [string]$WorkDir = $(if ($env:WIKI_SYNC_DIR) { $env:WIKI_SYNC_DIR } else { Split-Path -Parent $PSScriptRoot })
)

$ErrorActionPreference = "Stop"
Set-Location $WorkDir

$Python = Join-Path $WorkDir ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }

$LogFile = Join-Path $WorkDir "sync.log"
& $Python (Join-Path $WorkDir "sync_wiki.py") *>> $LogFile

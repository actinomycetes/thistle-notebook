param(
    [string]$WorkDir = $(if ($env:WIKI_SYNC_DIR) { $env:WIKI_SYNC_DIR } else { Split-Path -Parent $PSScriptRoot }),
    [string]$BindHost = $(if ($env:RAG_HOST) { $env:RAG_HOST } else { "127.0.0.1" }),
    [int]$Port = $(if ($env:RAG_PORT) { [int]$env:RAG_PORT } else { 8000 })
)

$ErrorActionPreference = "Stop"
Set-Location $WorkDir

$Python = Join-Path $WorkDir ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }

& $Python -m uvicorn rag_server:app --host $BindHost --port $Port

param(
    [string]$DataDir = $(if ($env:RAG_DATA_DIR) { $env:RAG_DATA_DIR } else { "C:\wiki-sync-data" }),
    [string]$VenvDir = $(if ($env:RAG_VENV_DIR) { $env:RAG_VENV_DIR } else { "" }),
    [string]$BindHost = $(if ($env:RAG_HOST) { $env:RAG_HOST } else { "127.0.0.1" }),
    [int]$Port = $(if ($env:RAG_PORT) { [int]$env:RAG_PORT } else { 8000 })
)

$ErrorActionPreference = "Stop"

$BackendDir = Split-Path -Parent $PSScriptRoot

# Refresh Machine + User PATH and ANTIWORDHOME so tools installed system-wide are visible under Task Scheduler.
$machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$combinedPath = @($machinePath, $userPath) | Where-Object { $_ -and $_.Trim() -ne "" }
if ($combinedPath.Count -gt 0) {
    $env:Path = ($combinedPath -join ";")
}
$antiwordHome = [Environment]::GetEnvironmentVariable("ANTIWORDHOME", "Machine")
if (-not $antiwordHome) {
    $antiwordHome = [Environment]::GetEnvironmentVariable("ANTIWORDHOME", "User")
}
if ($antiwordHome) {
    $env:ANTIWORDHOME = $antiwordHome
}

# Propagate Machine/User Ollama GPU & context settings so headless `ollama serve` inherits them under Task Scheduler.
foreach ($ollamaVar in @("OLLAMA_IGPU_ENABLE", "OLLAMA_VULKAN", "OLLAMA_CONTEXT_LENGTH", "OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE", "OLLAMA_NUM_PARALLEL", "OLLAMA_KEEP_ALIVE")) {
    $val = [Environment]::GetEnvironmentVariable($ollamaVar, "Machine")
    if (-not $val) {
        $val = [Environment]::GetEnvironmentVariable($ollamaVar, "User")
    }
    if ($val) {
        Set-Item -Path "Env:$ollamaVar" -Value $val
    }
}

# Resolve Python executable from configured venv, C:\wiki-sync\venv, or server/rag-backend/.venv.
$venvCandidates = @()
if ($VenvDir) { $venvCandidates += $VenvDir }
$venvCandidates += "C:\wiki-sync\venv"
$venvCandidates += (Join-Path $BackendDir ".venv")

$Python = $null
foreach ($candidate in $venvCandidates) {
    $exe = Join-Path $candidate "Scripts\python.exe"
    if (Test-Path $exe) {
        $Python = $exe
        break
    }
}
if (-not $Python) {
    throw "Could not locate Python venv executable in: $($venvCandidates -join ', ')"
}

if (-not (Test-Path $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}

$env:RAG_ENV_FILE = Join-Path $DataDir ".env"
$env:NO_PROXY = "127.0.0.1,localhost"
$env:no_proxy = "127.0.0.1,localhost"
Set-Location $BackendDir

# Read OLLAMA_BASE_URL from .env if configured, defaulting to local loopback.
$ollamaBaseUrl = "http://127.0.0.1:11434"
if (Test-Path $env:RAG_ENV_FILE) {
    foreach ($line in [System.IO.File]::ReadAllLines($env:RAG_ENV_FILE, [System.Text.Encoding]::UTF8)) {
        $trimmed = $line.TrimStart([char]0xFEFF).Trim()
        if ($trimmed -match '^OLLAMA_BASE_URL\s*=\s*(.+)$') {
            $parsedUrl = $Matches[1].Trim().Trim('"').Trim("'")
            if ($parsedUrl) { $ollamaBaseUrl = $parsedUrl.TrimEnd('/') }
            break
        }
    }
}

# Wait up to 20s for Ollama to become reachable, launching `ollama serve` hidden if needed.
$ollamaExe = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
if (-not (Test-Path $ollamaExe)) {
    $ollamaCmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($ollamaCmd) { $ollamaExe = $ollamaCmd.Source }
}

$ollamaUri = [System.Uri]$ollamaBaseUrl
for ($i = 0; $i -lt 10; $i++) {
    try {
        Invoke-RestMethod -Uri "$ollamaBaseUrl/api/tags" -TimeoutSec 2 | Out-Null
        break
    } catch {
        if ($i -eq 0 -and $ollamaUri.IsLoopback -and $ollamaExe -and (Test-Path $ollamaExe)) {
            if (-not $env:OLLAMA_HOST) { $env:OLLAMA_HOST = "$($ollamaUri.Host):$($ollamaUri.Port)" }
            if (-not $env:OLLAMA_NO_CLOUD) { $env:OLLAMA_NO_CLOUD = "1" }
            Start-Process -FilePath $ollamaExe -ArgumentList "serve" -WindowStyle Hidden
        }
        Start-Sleep -Seconds 2
    }
}

$LogFile = Join-Path $DataDir "server.log"
$ErrorActionPreference = "Continue"
& $Python -m uvicorn rag_server:app --host $BindHost --port $Port *>> $LogFile
exit $LASTEXITCODE

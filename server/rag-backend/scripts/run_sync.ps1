param(
    [string]$DataDir = $(if ($env:RAG_DATA_DIR) { $env:RAG_DATA_DIR } else { "C:\wiki-sync-data" }),
    [string]$VenvDir = $(if ($env:RAG_VENV_DIR) { $env:RAG_VENV_DIR } else { "" }),
    [string]$ServerTaskName = "LabWikiRagServer",
    [string]$HealthUrl = $(if ($env:RAG_HEALTH_URL) { $env:RAG_HEALTH_URL } else { "http://127.0.0.1:8000/api/health" }),
    [int]$LockStaleHours = 4,
    [int]$HealthTimeoutSeconds = 90
)

$ErrorActionPreference = "Stop"

$BackendDir = Split-Path -Parent $PSScriptRoot
$RepoRoot = Split-Path -Parent (Split-Path -Parent $BackendDir)

if (-not (Test-Path $DataDir)) {
    New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
}

$LogFile = Join-Path $DataDir "sync.log"
$LockFile = Join-Path $DataDir "sync.lock"

function Write-SyncLog {
    param([string]$Message)
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Write-Output "[$ts] $Message" *>> $LogFile
}

# Refresh Machine + User PATH and Machine ANTIWORDHOME so git, tesseract, antiword, and catppt
# are resolvable when executed non-interactively by Windows Task Scheduler.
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
    Write-SyncLog "ERROR: Could not locate Python venv executable in: $($venvCandidates -join ', ')"
    exit 1
}

# Ensure loopback calls bypass system proxies and git never hangs awaiting credentials.
$env:NO_PROXY = "127.0.0.1,localhost"
$env:no_proxy = "127.0.0.1,localhost"
$env:GIT_TERMINAL_PROMPT = "0"

function Read-EnvSetting {
    param([string]$EnvPath, [string]$Key)
    if (-not (Test-Path $EnvPath)) { return "" }
    foreach ($line in [System.IO.File]::ReadAllLines($EnvPath, [System.Text.Encoding]::UTF8)) {
        $trimmed = $line.TrimStart([char]0xFEFF).Trim()
        if (-not $trimmed -or $trimmed.StartsWith("#") -or ($trimmed.IndexOf("=") -lt 1)) { continue }
        $parts = $trimmed.Split("=", 2)
        if ($parts[0].Trim() -eq $Key) {
            return $parts[1].Trim().Trim('"').Trim("'")
        }
    }
    return ""
}

function Read-LabToken {
    param([string]$Path)
    if (-not (Test-Path $Path)) {
        throw "Lab token file not found: $Path"
    }
    $raw = [System.IO.File]::ReadAllText($Path, [System.Text.Encoding]::UTF8)
    return $raw.TrimStart([char]0xFEFF).Trim()
}

function Get-ServerHealth {
    param(
        [string]$Url,
        [string]$Token
    )
    $handler = $null
    $client = $null
    try {
        Add-Type -AssemblyName System.Net.Http -ErrorAction SilentlyContinue
        $uri = [System.Uri]$Url
        $isLoopback = $uri.IsLoopback
        $handler = New-Object System.Net.Http.HttpClientHandler
        if ($isLoopback) {
            $handler.UseProxy = $false
            $handler.Proxy = $null
        }
        $handler.AllowAutoRedirect = $false
        $client = New-Object System.Net.Http.HttpClient($handler)
        $client.Timeout = [TimeSpan]::FromSeconds(5)
        $req = New-Object System.Net.Http.HttpRequestMessage([System.Net.Http.HttpMethod]::Get, $uri)
        if ($Token) {
            $req.Headers.Authorization = New-Object System.Net.Http.Headers.AuthenticationHeaderValue("Bearer", $Token)
        }
        $resp = $client.SendAsync($req).GetAwaiter().GetResult()
        if (-not $resp.IsSuccessStatusCode) { return $null }
        $body = $resp.Content.ReadAsStringAsync().GetAwaiter().GetResult()
        return ($body | ConvertFrom-Json)
    } catch {
        return $null
    } finally {
        if ($client) { $client.Dispose() }
        if ($handler) { $handler.Dispose() }
    }
}

function Wait-ServerHealth {
    param(
        [string]$Url,
        [string]$Token,
        [int]$TimeoutSeconds
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $resp = Get-ServerHealth -Url $Url -Token $Token
        if ($resp -and $resp.status -eq "ok") {
            return $resp
        }
        Start-Sleep -Seconds 2
    }
    throw "Timed out after ${TimeoutSeconds}s waiting for $Url to return status == 'ok'."
}

function Wait-ReindexIdle {
    param(
        [string]$Url,
        [string]$Token,
        [int]$PollSeconds = 30,
        [int]$MaxUnreachablePolls = 5,
        [int]$MaxWaitMinutes = 660
    )
    # Require an explicit reindexing == false response before proceeding so a single transient
    # 5s health-check hiccup while the server saves embeddings cannot prematurely end the wait.
    $unreachable = 0
    $deadline = (Get-Date).AddMinutes($MaxWaitMinutes)
    while ((Get-Date) -lt $deadline) {
        $resp = Get-ServerHealth -Url $Url -Token $Token
        if ($resp -and $resp.status -eq "ok" -and $resp.reindexing -is [bool]) {
            $unreachable = 0
            if (-not $resp.reindexing) {
                return $resp
            }
            Write-SyncLog "Indexing still in progress on $ServerTaskName (indexed_chunks=$($resp.indexed_chunks)); waiting ${PollSeconds}s..."
        } else {
            $unreachable++
            Write-SyncLog "WARN: Health check unreachable while waiting for reindex ($unreachable/$MaxUnreachablePolls)..."
            if ($unreachable -ge $MaxUnreachablePolls) {
                throw "Reindex state unknown after $MaxUnreachablePolls health checks. Deferring sync."
            }
        }
        Start-Sleep -Seconds $PollSeconds
    }
    throw "Timed out after ${MaxWaitMinutes}m waiting for active reindex to finish."
}

function Invoke-Git {
    param([string[]]$GitArgs)
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = & git -C $RepoRoot @GitArgs 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevPref
    }
    return [PSCustomObject]@{
        ExitCode = $code
        Output   = (($output | ForEach-Object { "$_" }) -join "`n").Trim()
    }
}

function Restart-RagServer {
    Stop-ScheduledTask -TaskName $ServerTaskName -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2

    # Terminate only lingering uvicorn rag_server:app processes launched by this venv Python.
    $lingering = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object {
            $_.ProcessId -ne $PID -and
            $_.ExecutablePath -and ($_.ExecutablePath -ieq $Python) -and
            $_.CommandLine -and ($_.CommandLine -like "*-m uvicorn rag_server:app*")
        }
    foreach ($proc in $lingering) {
        Write-SyncLog "Stopping lingering RAG server process PID $($proc.ProcessId)..."
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Seconds 2
    Start-ScheduledTask -TaskName $ServerTaskName
}

# OS-held exclusive lockfile (automatically released by Windows on process exit/crash, immune to PID reuse).
$lockStream = $null
try {
    $lockStream = [System.IO.File]::Open($LockFile, [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::None)
    $lockStream.SetLength(0)
    $lockBytes = [System.Text.Encoding]::UTF8.GetBytes("pid=$PID started=$((Get-Date).ToString('o'))`n")
    $lockStream.Write($lockBytes, 0, $lockBytes.Length)
    $lockStream.Flush()
} catch {
    Write-SyncLog "Skipping sync: another process holds lockfile $LockFile ($($_.Exception.Message))."
    exit 0
}

try {
    Write-SyncLog "=== Sync started ==="

    # ------------------------------------------------------------------
    # Step 1: Auto-update repository to origin/main and restart if HEAD changed
    #         (fail closed if health is unknown; skip update/restart during active reindex)
    # ------------------------------------------------------------------
    $envFile = Join-Path $DataDir ".env"
    $configuredToken = Read-EnvSetting -EnvPath $envFile -Key "LAB_TOKEN_FILE"
    $tokenPath = if ($configuredToken) {
        if ([System.IO.Path]::IsPathRooted($configuredToken)) { $configuredToken } else { Join-Path $BackendDir $configuredToken }
    } else {
        Join-Path $DataDir "lab_token.txt"
    }
    $token = if (Test-Path $tokenPath) { Read-LabToken -Path $tokenPath } else { Read-EnvSetting -EnvPath $envFile -Key "LAB_ACCESS_TOKEN" }

    $currentHealth = $null
    if ($token) {
        for ($attempt = 1; $attempt -le 5; $attempt++) {
            $probe = Get-ServerHealth -Url $HealthUrl -Token $token
            if ($probe -and $probe.status -eq "ok" -and $probe.reindexing -is [bool]) {
                $currentHealth = $probe
                break
            }
            if ($attempt -lt 5) { Start-Sleep -Seconds 3 }
        }
    }

    if (-not $currentHealth) {
        throw "Initial health check did not return a verified status; deferring nightly update and sync to avoid interrupting an active build."
    }

    if ($currentHealth.reindexing) {
        Write-SyncLog "Active reindex detected on $ServerTaskName; skipping nightly repo update/restart today so indexing can finish cleanly."
        [void](Wait-ReindexIdle -Url $HealthUrl -Token $token -PollSeconds 30)
        Write-SyncLog "Previous indexing finished; proceeding directly to sync_wiki.py for newly added/updated files."
    } else {
        $prevRes = Invoke-Git -GitArgs @("rev-parse", "HEAD")
        if ($prevRes.ExitCode -ne 0) { throw "Cannot identify current revision before update." }
        $prevHead = $prevRes.Output

        $markerPath = Join-Path $DataDir "deployed-revision.txt"
        $deployedHead = if (Test-Path $markerPath) { [IO.File]::ReadAllText($markerPath).Trim() } else { "" }
        $updateOk = $true
        foreach ($gitCmd in @(
            @("fetch", "origin", "main"),
            @("checkout", "main"),
            @("pull", "--ff-only", "origin", "main")
        )) {
            $res = Invoke-Git -GitArgs $gitCmd
            if ($res.ExitCode -ne 0) {
                Write-SyncLog "WARN: git $($gitCmd -join ' ') failed (exit $($res.ExitCode)): $($res.Output)"
                $updateOk = $false
                break
            }
        }

        $afterRes = Invoke-Git -GitArgs @("rev-parse", "HEAD")
        if ($afterRes.ExitCode -ne 0) { throw "Cannot identify checked-out revision." }
        $afterHead = $afterRes.Output
        if (-not $updateOk -and $afterHead -ne $deployedHead) {
            throw "Update failed and the checked-out revision has no verified deployment. Deferring sync."
        }

        if ($deployedHead -ne $afterHead) {
            Write-SyncLog "Deploying $afterHead. Installing dependencies and restarting $ServerTaskName..."
            try {
                $reqFile = Join-Path $BackendDir "requirements.txt"
                $prevPref = $ErrorActionPreference
                $ErrorActionPreference = "Continue"
                try {
                    & $Python -m pip install -r $reqFile *>> $LogFile
                    $pipCode = $LASTEXITCODE
                } finally {
                    $ErrorActionPreference = $prevPref
                }
                if ($pipCode -ne 0) {
                    throw "pip install -r $reqFile failed with exit code $pipCode."
                }

                Restart-RagServer
                Write-SyncLog "Started $ServerTaskName; waiting for $HealthUrl..."

                if (-not $token) {
                    $token = Read-LabToken -Path $tokenPath
                }
                $health = Wait-ServerHealth -Url $HealthUrl -Token $token -TimeoutSeconds $HealthTimeoutSeconds
                [IO.File]::WriteAllText($markerPath, $afterHead)
                Write-SyncLog "Server healthy after update (indexed_chunks=$($health.indexed_chunks))."
            } catch {
                Write-SyncLog "ERROR: Deployment of $afterHead failed ($($_.Exception.Message)); rolling back to $prevHead..."
                if ($prevHead -and $prevHead -ne $afterHead) {
                    [void](Invoke-Git -GitArgs @("reset", "--hard", $prevHead))
                }
                Restart-RagServer
                [void](Wait-ServerHealth -Url $HealthUrl -Token $token -TimeoutSeconds $HealthTimeoutSeconds)
                throw
            }
        } elseif ($updateOk) {
            Write-SyncLog "Repo already up to date at $afterHead; skipping server restart."
        } else {
            Write-SyncLog "WARN: Continuing wiki sync on existing commit $afterHead."
        }
    }

    # ------------------------------------------------------------------
    # Step 2: Run wiki + attachment sync sequentially
    # ------------------------------------------------------------------
    $env:RAG_ENV_FILE = $envFile
    Set-Location $BackendDir

    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Python (Join-Path $BackendDir "sync_wiki.py") *>> $LogFile
        $syncCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevPref
    }

    if ($syncCode -ne 0) {
        Write-SyncLog "ERROR: sync_wiki.py exited with code $syncCode."
        exit $syncCode
    }

    Write-SyncLog "=== Sync completed successfully ==="
} catch {
    Write-SyncLog "ERROR: $($_.Exception.Message)"
    exit 1
} finally {
    if ($lockStream) {
        $lockStream.Dispose()
    }
}

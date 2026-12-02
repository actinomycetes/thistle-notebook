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
    try {
        $headers = @{ Authorization = "Bearer $Token" }
        return Invoke-RestMethod -Uri $Url -Headers $headers -TimeoutSec 5
    } catch {
        return $null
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
        [int]$MaxUnreachablePolls = 5
    )
    # Require an explicit reindexing == false response before proceeding so a single transient
    # 5s health-check hiccup while the server saves embeddings cannot prematurely end the wait.
    $unreachable = 0
    while ($true) {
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

# Stale-aware, PID-checked lockfile to prevent overlapping nightly/manual sync runs.
if (Test-Path $LockFile) {
    $lockItem = Get-Item $LockFile -ErrorAction SilentlyContinue
    if ($lockItem) {
        $lockAlive = $false
        try {
            $lockText = [System.IO.File]::ReadAllText($LockFile, [System.Text.Encoding]::UTF8)
            if ($lockText -match 'pid=(\d+)') {
                $existingPid = [int]$Matches[1]
                if (Get-Process -Id $existingPid -ErrorAction SilentlyContinue) {
                    $lockAlive = $true
                }
            }
        } catch {
            # Fall back to age check below.
        }
        $ageHours = ((Get-Date) - $lockItem.LastWriteTime).TotalHours
        if ($lockAlive) {
            Write-SyncLog "Skipping sync: lockfile $LockFile belongs to an active process (age: $([math]::Round($ageHours, 2))h)."
            exit 0
        }
        if ($ageHours -lt $LockStaleHours) {
            Write-SyncLog "Skipping sync: lockfile $LockFile is recent (age: $([math]::Round($ageHours, 2))h < ${LockStaleHours}h)."
            exit 0
        }
        Write-SyncLog "WARN: Removing stale lockfile $LockFile (age: $([math]::Round($ageHours, 2))h >= ${LockStaleHours}h)."
        Remove-Item -Path $LockFile -Force -ErrorAction SilentlyContinue
    }
}

$lockAcquired = $false
try {
    $lockPayload = "pid=$PID started=$((Get-Date).ToString('o'))"
    $fs = [System.IO.File]::Open($LockFile, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($lockPayload)
        $fs.Write($bytes, 0, $bytes.Length)
    } finally {
        $fs.Close()
    }
    $lockAcquired = $true
} catch {
    Write-SyncLog "Skipping sync: could not acquire lockfile $LockFile ($($_.Exception.Message))."
    exit 0
}

try {
    Write-SyncLog "=== Sync started ==="

    # ------------------------------------------------------------------
    # Step 1: Auto-update repository to origin/main and restart if HEAD changed
    #         (skip repo update/restart if a long reindex is currently active)
    # ------------------------------------------------------------------
    $tokenPath = Join-Path $DataDir "lab_token.txt"
    $token = if (Test-Path $tokenPath) { Read-LabToken -Path $tokenPath } else { "" }
    $currentHealth = if ($token) { Get-ServerHealth -Url $HealthUrl -Token $token } else { $null }

    if ($currentHealth -and $currentHealth.reindexing) {
        Write-SyncLog "Active reindex detected on $ServerTaskName; skipping nightly repo update/restart today so indexing can finish cleanly."
        [void](Wait-ReindexIdle -Url $HealthUrl -Token $token -PollSeconds 30)
        Write-SyncLog "Previous indexing finished; proceeding directly to sync_wiki.py for newly added/updated files."
    } else {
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

            Stop-ScheduledTask -TaskName $ServerTaskName -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 2

            # Terminate any lingering uvicorn process serving rag_server:app that survived Stop-ScheduledTask.
            $lingering = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
                Where-Object { $_.CommandLine -and ($_.CommandLine -like "*uvicorn*rag_server:app*" -or $_.CommandLine -like "*rag_server:app*") }
            foreach ($proc in $lingering) {
                Write-SyncLog "Stopping lingering RAG server process PID $($proc.ProcessId)..."
                Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
            }
            Start-Sleep -Seconds 2

            Start-ScheduledTask -TaskName $ServerTaskName
            Write-SyncLog "Started $ServerTaskName; waiting for $HealthUrl..."

            if (-not $token) {
                $token = Read-LabToken -Path $tokenPath
            }
            $health = Wait-ServerHealth -Url $HealthUrl -Token $token -TimeoutSeconds $HealthTimeoutSeconds
            [IO.File]::WriteAllText($markerPath, $afterHead)
            Write-SyncLog "Server healthy after update (indexed_chunks=$($health.indexed_chunks))."
        } elseif ($updateOk) {
            Write-SyncLog "Repo already up to date at $afterHead; skipping server restart."
        } else {
            Write-SyncLog "WARN: Continuing wiki sync on existing commit $afterHead."
        }
    }

    # ------------------------------------------------------------------
    # Step 2: Run wiki + attachment sync sequentially
    # ------------------------------------------------------------------
    $env:RAG_ENV_FILE = Join-Path $DataDir ".env"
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
    if ($lockAcquired -and (Test-Path $LockFile)) {
        Remove-Item -Path $LockFile -Force -ErrorAction SilentlyContinue
    }
}

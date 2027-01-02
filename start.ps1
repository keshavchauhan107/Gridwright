<#
.SYNOPSIS
  Starts the Gridwright app (port 8010) and its optional connector services: Gridwright Study (port 8095),
  Gridwright Vision (port 8090), Gridwright Voice (port 8096) and Gridwright 3D (port 8097), then opens the browser.

.DESCRIPTION
  Only the app is required. Each connector is optional: if its Python environment is missing, its port is busy
  or it fails to start, the script warns and goes on, and the app runs without that feature.
  - Gridwright Study (OpenDSS studies) starts first; the app is told where it is (GRIDWRIGHT_STUDY_URL). Without it
    the study tools answer that the service is not available. -NoStudy skips it.
  - Gridwright Vision (exact reading of drawings this platform exported) starts next; the app is told where it is
    (GRIDWRIGHT_VISION_URL). Without it drawing imports use the app's own vision-model pipeline. -NoVision skips it.
  - Gridwright Voice (speech-to-text and spoken replies for voice control, docs\voice-control.md) is optional in the same way: without it
    the app falls back to the browser's own speech recognition (Chrome/Edge). -NoVoice skips it. Its first start
    loads (and, the very first time, downloads) the Whisper model, so it is given up to 3 minutes.
  - Gridwright 3D (the 3D view, gridwright-3d\README.md) starts next; the app is told where it is
    (GRIDWRIGHT_SCENE_URL). Without it the map has no "3D" button. -No3D skips it. Poles stand on real ground when
    GRIDWRIGHT_3D_TERRAIN_DIR in gridwright-3d\.env names a folder with an elevation model.
  - Without GRIDWRIGHT_DATABASE_URL in backend\.env the app keeps everything in a SQLite file
    (backend\var\gridwright.db; an existing backend\var\workspace.nahb is imported into it on the first start).
  - With a PostgreSQL URL in backend\.env the app uses that database. If it cannot be reached (VPN, firewall,
    Azure allowed IPs), the app starts in LOCAL mode on a copy of backend\var\workspace.nahb kept in
    %USERPROFILE%\.gridplan-local, so nothing in the database or the original file changes. -Local forces that.
  - Servers already running on their ports are reused. Process ids and logs go to .run\ (stop with stop.ps1).

.EXAMPLE
  .\start.ps1                 # start the app and every connector that is installed, open http://localhost:8010
  .\start.ps1 -Build          # rebuild the Angular app first
  .\start.ps1 -Local          # never use the database
  .\start.ps1 -NoStudy        # do not start Gridwright Study
  .\start.ps1 -NoVision       # do not start Gridwright Vision
  .\start.ps1 -NoVoice        # do not start Gridwright Voice (voice control uses browser speech)
  .\start.ps1 -Relay          # use the local Relay thread summary pilot with a fresh app process
  .\start.ps1 -No3D           # do not start Gridwright 3D (no 3D view)
  .\start.ps1 -InstallAtLogon # also start automatically when you log in to Windows (scheduled task)
  .\start.ps1 -RemoveAtLogon  # remove that scheduled task
#>
[CmdletBinding()]
param(
    [int]$AppPort = 8010,
    [int]$StudyPort = 8095,
    [int]$VisionPort = 8090,
    [int]$VoicePort = 8096,
    [int]$ScenePort = 8097,
    [switch]$Local,
    [switch]$NoStudy,
    [switch]$NoVision,
    [switch]$NoVoice,
    [switch]$No3D,
    [switch]$Build,
    [switch]$NoBrowser,
    [switch]$InstallAtLogon,
    [switch]$RemoveAtLogon,
    [switch]$Relay,
    [int]$RelayPort = 8098
)

$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$RunDir = Join-Path $Root '.run'
$TaskName = 'Gridwright-Start'
$LegacyTaskName = 'GridPlanningAgent-Start'  # name used before the project was renamed
$AppPython = Join-Path $env:USERPROFILE '.venvs\gridwright\Scripts\python.exe'
$StudyPython = Join-Path $env:USERPROFILE '.venvs\gridwright-study\Scripts\python.exe'
$VisionPython = Join-Path $env:USERPROFILE '.venvs\gridwright-vision\Scripts\python.exe'
$VoicePython = Join-Path $env:USERPROFILE '.venvs\gridwright-voice\Scripts\python.exe'
$ScenePython = Join-Path $env:USERPROFILE '.venvs\gridwright-3d\Scripts\python.exe'
$LocalDir = Join-Path $env:USERPROFILE '.gridplan-local'

function Say([string]$Text, [string]$Color = 'Gray') { Write-Host $Text -ForegroundColor $Color }

# ------------------------------------------------------------------------------------------- start at logon
if ($RemoveAtLogon) {
    $removed = $false
    foreach ($name in @($TaskName, $LegacyTaskName)) {
        if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $name -Confirm:$false
            Say "Removed the scheduled task '$name'." Green
            $removed = $true
        }
    }
    if (-not $removed) { Say "No scheduled task '$TaskName' to remove." Yellow }
    return
}
if ($InstallAtLogon) {
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSCommandPath`" -NoBrowser" `
        -WorkingDirectory $Root
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 0)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Description 'Starts Gridwright and its connector services' -Force | Out-Null
    Say "Installed: the project now starts when $env:USERNAME logs in (task '$TaskName'). Remove with -RemoveAtLogon." Green
}

# ------------------------------------------------------------------------------------------- helpers
function Test-Health([int]$Port) {
    try { return (Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 3).status -eq 'ok' }
    catch { return $false }
}

function Test-PortBusy([int]$Port) {
    return [bool](Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
}

function Test-Tcp([string]$HostName, [int]$Port, [int]$TimeoutMs = 4000) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $task = $client.ConnectAsync($HostName, $Port)
        return $task.Wait($TimeoutMs) -and $client.Connected
    } catch { return $false } finally { $client.Dispose() }
}

function Wait-Health([int]$Port, [int]$Seconds, [string]$Name, [string]$Log, $Process) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-Health $Port) { return $true }
        if ($Process -and $Process.HasExited) { break }
        Start-Sleep -Milliseconds 1000
    }
    Say "$Name did not start. Last lines of $Log :" Red
    if (Test-Path $Log) { Get-Content $Log -Tail 15 | ForEach-Object { Say "  $_" DarkGray } }
    return $false
}

function Start-Server([string]$Name, [string]$Python, [string[]]$PyArgs, [string]$WorkDir, [hashtable]$Env) {
    $out = Join-Path $RunDir "$Name.log"
    $err = Join-Path $RunDir "$Name.err.log"
    $saved = @{}
    foreach ($k in $Env.Keys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k, 'Process'); [Environment]::SetEnvironmentVariable($k, $Env[$k], 'Process') }
    try {
        $p = Start-Process -FilePath $Python -ArgumentList $PyArgs -WorkingDirectory $WorkDir -WindowStyle Hidden `
            -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
    } finally {
        # A variable that was not set before is removed, not restored: PowerShell passes $null to .NET as '' and
        # PowerShell 7.5+/.NET 9 keeps an empty variable, which would leak into the next start (an empty
        # GRIDWRIGHT_WORKSPACE_FILE becomes Path('.') and a blank GRIDWRIGHT_DATABASE_URL hides the database).
        foreach ($k in $saved.Keys) {
            if ($null -eq $saved[$k]) { Remove-Item -Path "Env:$k" -ErrorAction SilentlyContinue }
            else { [Environment]::SetEnvironmentVariable($k, $saved[$k], 'Process') }
        }
    }
    return @{ process = $p; log = $err }  # uvicorn and structlog write to stderr
}

# ------------------------------------------------------------------------------------------- checks
New-Item -ItemType Directory -Force -Path $RunDir | Out-Null
if (-not (Test-Path $AppPython)) {
    Say "Missing Python environment: $AppPython" Red
    Say "Create it with (from the project folder):" Yellow
    Say "  `$env:UV_PROJECT_ENVIRONMENT='$env:USERPROFILE\.venvs\gridwright'; `$env:UV_LINK_MODE='copy'; cd backend; uv sync" Yellow
    exit 1
}
if ($Build) {
    Say 'Building the Angular app (frontend\dist)...' Cyan
    Push-Location (Join-Path $Root 'frontend')
    try { npx ng build; if ($LASTEXITCODE -ne 0) { throw 'ng build failed' } } finally { Pop-Location }
}
if (-not (Test-Path (Join-Path $Root 'frontend\dist\gridwright\browser\index.html'))) {
    Say 'The app has not been built yet: run .\start.ps1 -Build' Yellow
}

$pidFile = Join-Path $RunDir 'pids.json'
function Save-Pid([string]$Name, [int]$Id) {
    # written as soon as a server starts, so stop.ps1 finds it even if a later step fails
    $known = @{}
    if (Test-Path $pidFile) { (Get-Content $pidFile -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $known[$_.Name] = $_.Value } }
    $known[$Name] = $Id
    $known | ConvertTo-Json | Set-Content $pidFile -Encoding UTF8
}

# ------------------------------------------------------------------------------------------- Gridwright Study (optional)
$studyUp = $false
$studyNote = 'not started (-NoStudy): study tools are unavailable'
if (-not $NoStudy) {
    if (Test-Health $StudyPort) {
        Say "Gridwright Study already running on port $StudyPort." Green
        $studyUp = $true
    } elseif (Test-PortBusy $StudyPort) {
        Say "Port $StudyPort is used by another program; Gridwright Study skipped (pass -StudyPort to move it)." Yellow
        $studyNote = "skipped: port $StudyPort busy (study tools are unavailable)"
    } elseif (-not (Test-Path $StudyPython)) {
        Say "Gridwright Study skipped: missing Python environment $StudyPython" Yellow
        Say "  Create it with: `$env:UV_PROJECT_ENVIRONMENT='$env:USERPROFILE\.venvs\gridwright-study'; `$env:UV_LINK_MODE='copy'; cd gridwright-study; uv sync --extra api --extra mcp --extra optimize" Yellow
        $studyNote = 'skipped: no Python environment (study tools are unavailable)'
    } else {
        Say "Starting Gridwright Study on port $StudyPort..." Cyan
        $s = Start-Server 'gridwright-study' $StudyPython @('-m', 'gridwright_study.cli', 'serve', '--port', "$StudyPort") `
            (Join-Path $Root 'gridwright-study') @{ PYTHONIOENCODING = 'utf-8' }
        Save-Pid 'gridwright-study' $s.process.Id
        if (Wait-Health $StudyPort 60 'Gridwright Study' $s.log $s.process) {
            Say "  Gridwright Study ready: http://localhost:$StudyPort/health" Green
            $studyUp = $true
        } else {
            Say "  Going on without Gridwright Study: study tools are unavailable." Yellow
            $studyNote = 'failed to start (see .run\gridwright-study.err.log); study tools are unavailable'
        }
    }
}

# ------------------------------------------------------------------------------------------- Gridwright Vision (optional)
$visionUp = $false
$visionNote = 'not started (-NoVision)'
if (-not $NoVision) {
    if (Test-Health $VisionPort) {
        Say "gridwright-vision already running on port $VisionPort." Green
        $visionUp = $true
    } elseif (Test-PortBusy $VisionPort) {
        Say "Port $VisionPort is used by another program; gridwright-vision skipped (pass -VisionPort to move it)." Yellow
        $visionNote = "skipped: port $VisionPort busy"
    } elseif (-not (Test-Path $VisionPython)) {
        Say "gridwright-vision skipped: missing Python environment $VisionPython" Yellow
        Say "  Create it with: `$env:UV_PROJECT_ENVIRONMENT='$env:USERPROFILE\.venvs\gridwright-vision'; `$env:UV_LINK_MODE='copy'; cd gridwright-vision; uv sync --extra api --extra ocr --extra pdf" Yellow
        $visionNote = 'skipped: no Python environment'
    } else {
        Say "Starting gridwright-vision on port $VisionPort..." Cyan
        $v = Start-Server 'gridwright-vision' $VisionPython @('-m', 'gridwright_vision.cli', 'serve', '--port', "$VisionPort") `
            (Join-Path $Root 'gridwright-vision') @{ PYTHONIOENCODING = 'utf-8' }
        Save-Pid 'gridwright-vision' $v.process.Id
        if (Wait-Health $VisionPort 60 'gridwright-vision' $v.log $v.process) {
            Say "  gridwright-vision ready: http://localhost:$VisionPort/health" Green
            $visionUp = $true
        } else {
            Say "  Going on without gridwright-vision: drawing imports use the app's vision-model pipeline." Yellow
            $visionNote = 'failed to start (see .run\gridwright-vision.err.log)'
        }
    }
}

# ------------------------------------------------------------------------------------------- Gridwright Voice (optional)
$voiceUp = $false
$voiceNote = 'not started (-NoVoice): voice control uses browser speech'
if (-not $NoVoice) {
    if (Test-Health $VoicePort) {
        Say "Gridwright Voice already running on port $VoicePort." Green
        $voiceUp = $true
    } elseif (Test-PortBusy $VoicePort) {
        Say "Port $VoicePort is used by another program; Gridwright Voice skipped (pass -VoicePort to move it)." Yellow
        $voiceNote = "skipped: port $VoicePort busy (browser speech is used)"
    } elseif (-not (Test-Path $VoicePython)) {
        Say "Gridwright Voice skipped: missing Python environment $VoicePython" Yellow
        Say "  Create it with: `$env:UV_PROJECT_ENVIRONMENT='$env:USERPROFILE\.venvs\gridwright-voice'; `$env:UV_LINK_MODE='copy'; cd gridwright-voice; uv sync --extra api --extra stt" Yellow
        $voiceNote = 'skipped: no Python environment (browser speech is used)'
    } else {
        Say "Starting Gridwright Voice on port $VoicePort (loads the speech model)..." Cyan
        $g = Start-Server 'gridwright-voice' $VoicePython @('-m', 'gridwright_voice.cli', 'serve', '--port', "$VoicePort") `
            (Join-Path $Root 'gridwright-voice') @{ PYTHONIOENCODING = 'utf-8' }
        Save-Pid 'gridwright-voice' $g.process.Id
        if (Wait-Health $VoicePort 180 'Gridwright Voice' $g.log $g.process) {
            Say "  Gridwright Voice ready: http://localhost:$VoicePort/health" Green
            $voiceUp = $true
        } else {
            Say "  Going on without Gridwright Voice: voice control uses the browser's speech recognition." Yellow
            $voiceNote = 'failed to start (see .run\gridwright-voice.err.log); browser speech is used'
        }
    }
}

# ------------------------------------------------------------------------------------------- Gridwright 3D (optional)
$sceneUp = $false
$sceneNote = 'not started (-No3D): no 3D view'
if (-not $No3D) {
    if (Test-Health $ScenePort) {
        Say "Gridwright 3D already running on port $ScenePort." Green
        $sceneUp = $true
    } elseif (Test-PortBusy $ScenePort) {
        Say "Port $ScenePort is used by another program; Gridwright 3D skipped (pass -ScenePort to move it)." Yellow
        $sceneNote = "skipped: port $ScenePort busy (no 3D view)"
    } elseif (-not (Test-Path $ScenePython)) {
        Say "Gridwright 3D skipped: missing Python environment $ScenePython" Yellow
        Say "  Create it with: `$env:UV_PROJECT_ENVIRONMENT='$env:USERPROFILE\.venvs\gridwright-3d'; `$env:UV_LINK_MODE='copy'; cd gridwright-3d; uv sync" Yellow
        $sceneNote = 'skipped: no Python environment (no 3D view)'
    } else {
        Say "Starting Gridwright 3D on port $ScenePort..." Cyan
        $d = Start-Server 'gridwright-3d' $ScenePython @('-m', 'gridwright_3d.cli', 'serve', '--port', "$ScenePort") `
            (Join-Path $Root 'gridwright-3d') @{ PYTHONIOENCODING = 'utf-8' }
        Save-Pid 'gridwright-3d' $d.process.Id
        if (Wait-Health $ScenePort 60 'Gridwright 3D' $d.log $d.process) {
            Say "  Gridwright 3D ready: http://localhost:$ScenePort/health" Green
            $sceneUp = $true
        } else {
            Say "  Going on without Gridwright 3D: the map has no 3D view." Yellow
            $sceneNote = 'failed to start (see .run\gridwright-3d.err.log); no 3D view'
        }
    }
}

# ------------------------------------------------------------------------------------------- app
$appEnv = @{
    PYTHONIOENCODING       = 'utf-8'
    GRIDWRIGHT_PORT          = "$AppPort"
}
if ($studyUp) { $appEnv.GRIDWRIGHT_STUDY_URL = "http://127.0.0.1:$StudyPort" }
if ($visionUp) { $appEnv.GRIDWRIGHT_VISION_URL = "http://127.0.0.1:$VisionPort" }
if ($voiceUp) { $appEnv.GRIDWRIGHT_VOICE_URL = "http://127.0.0.1:$VoicePort" }
if ($sceneUp) { $appEnv.GRIDWRIGHT_SCENE_URL = "http://127.0.0.1:$ScenePort" }
if ($Relay) {
    if (Test-PortBusy $AppPort) { throw 'Relay requires a fresh backend process. The app port is busy.' }
    $relayPython = Join-Path $env:USERPROFILE '.venvs\gridwright-relay\Scripts\python.exe'
    if (-not (Test-Path $relayPython)) { throw 'Run uv sync in gridwright-relay first (see its README).' }
    if (Test-PortBusy $RelayPort) { throw "Relay port $RelayPort is busy. Use -RelayPort to select a free port." }
    $relayKey = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
    $relayServer = Start-Server 'gridwright-relay' $relayPython @('-m', 'gridwright_relay.cli', 'serve', '--port', "$RelayPort") `
        (Join-Path $Root 'gridwright-relay') @{ GRIDWRIGHT_RELAY_API_KEY = $relayKey }
    Save-Pid 'gridwright-relay' $relayServer.process.Id
    if (-not (Wait-Health $RelayPort 30 'Gridwright Relay' $relayServer.log $relayServer.process)) {
        throw 'Relay failed to start. See .run/gridwright-relay.err.log.'
    }
    $appEnv.GRIDWRIGHT_RELAY_URL = "http://127.0.0.1:$RelayPort"
    $appEnv.GRIDWRIGHT_RELAY_API_KEY = $relayKey
    Say "Gridwright Relay ready on port $RelayPort (local thread summaries)." Green
}
$mode = 'database'
if (-not $Local) {
    $envFile = Join-Path $Root 'backend\.env'
    $dbLine = if (Test-Path $envFile) { Select-String -Path $envFile -Pattern '^\s*GRIDWRIGHT_DATABASE_URL\s*=\s*\S' | Select-Object -First 1 }
    if (-not $dbLine -or $dbLine.Line -match '=\s*sqlite') {
        $mode = 'sqlite'  # no URL: the app keeps everything in its SQLite file (backend\var\gridwright.db)
    } else {
        $m = [regex]::Match($dbLine.Line, '@([^:/@]+)(?::(\d+))?/')
        if ($m.Success) {
            $dbHost = $m.Groups[1].Value
            $dbPort = if ($m.Groups[2].Success) { [int]$m.Groups[2].Value } else { 5432 }
            Say "Checking the database ($($dbHost.Split('.')[0])..., port $dbPort)..." Cyan
            if (-not (Test-Tcp $dbHost $dbPort)) {
                Say "  The database cannot be reached from this machine (VPN, firewall or the server's allowed IPs)." Yellow
                $Local = $true
            }
        }
    }
}
if ($Local) {
    $mode = 'local'
    New-Item -ItemType Directory -Force -Path $LocalDir | Out-Null
    $ws = Join-Path $LocalDir 'workspace.nahb'
    $original = Join-Path $Root 'backend\var\workspace.nahb'
    if (-not (Test-Path $ws) -and (Test-Path $original)) {
        Copy-Item $original $ws
        Say "  Copied backend\var\workspace.nahb to $ws (edits stay in the copy)." Yellow
    }
    # a single space, not '': an empty value deletes the variable and the app would read the URL from backend\.env
    # (the app's settings treat a blank URL as "no database")
    $appEnv.GRIDWRIGHT_DATABASE_URL = ' '
    $appEnv.GRIDWRIGHT_WORKSPACE_FILE = $ws
    Say "  LOCAL mode: workspace $ws, no database." Yellow
}

if (Test-Health $AppPort) {
    Say "Gridwright already running on port $AppPort (left as it is)." Green
    $has3D = try { [bool](Invoke-RestMethod -Uri "http://127.0.0.1:$AppPort/api/v1/meta" -TimeoutSec 10).scenes } catch { $true }
    if ($sceneUp -and -not $has3D) {
        Say "  It was started without Gridwright 3D and has no 3D view. Run .\stop.ps1 and then .\start.ps1 to get it." Yellow
    }
} elseif (Test-PortBusy $AppPort) {
    Say "Port $AppPort is used by another program; stop it or pass -AppPort." Red; exit 1
} else {
    Say "Starting Gridwright on port $AppPort ($mode mode; first start can take a minute)..." Cyan
    $a = Start-Server 'gridwright' $AppPython @('-m', 'gridwright.cli', 'serve') (Join-Path $Root 'backend') $appEnv
    Save-Pid 'gridwright' $a.process.Id
    if (-not (Wait-Health $AppPort 300 'Gridwright' $a.log $a.process)) { exit 1 }
    Say "  App ready: http://localhost:$AppPort" Green
}


Say ''
Say "Gridwright app    : http://localhost:$AppPort   ($mode mode)" Green
if ($studyUp) { Say "Gridwright Study  : http://localhost:$StudyPort/health" Green } else { Say "Gridwright Study  : $studyNote" Yellow }
if ($visionUp) { Say "Gridwright Vision : http://localhost:$VisionPort/health" Green } else { Say "Gridwright Vision : $visionNote" Yellow }
if ($voiceUp) { Say "Gridwright Voice  : http://localhost:$VoicePort/health" Green } else { Say "Gridwright Voice  : $voiceNote" Yellow }
if ($sceneUp) { Say "Gridwright 3D     : http://localhost:$ScenePort/health" Green } else { Say "Gridwright 3D     : $sceneNote" Yellow }
Say "Logs              : $RunDir" Gray
Say "Stop              : .\stop.ps1" Gray
if (-not $NoBrowser) { Start-Process "http://localhost:$AppPort" }

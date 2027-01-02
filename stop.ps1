<#
.SYNOPSIS
  Stops Gridwright and connectors including optional Relay using the process IDs saved by start.ps1.
  -Ports also stops listeners on the app, Study, Vision, Voice and 3D ports. Relay uses its saved PID only.
#>
[CmdletBinding()]
param([switch]$Ports, [int]$AppPort = 8010, [int]$StudyPort = 8095, [int]$VisionPort = 8090, [int]$VoicePort = 8096,
      [int]$ScenePort = 8097)

$pidFile = Join-Path $PSScriptRoot '.run\pids.json'
$stopped = 0
if (Test-Path $pidFile) {
    $known = Get-Content $pidFile -Raw | ConvertFrom-Json
    foreach ($p in $known.PSObject.Properties) {
        if (Get-Process -Id $p.Value -ErrorAction SilentlyContinue) {
            & taskkill.exe /PID $p.Value /T /F | Out-Null  # /T: also the worker processes
            Write-Host "Stopped $($p.Name) (pid $($p.Value))." -ForegroundColor Green
            $stopped++
        }
    }
    Remove-Item $pidFile
}
if ($Ports) {
    foreach ($port in @($AppPort, $StudyPort, $VisionPort, $VoicePort, $ScenePort)) {
        Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
            & taskkill.exe /PID $_.OwningProcess /T /F | Out-Null
            Write-Host "Stopped the process on port $port (pid $($_.OwningProcess))." -ForegroundColor Green
            $stopped++
        }
    }
}
if (-not $stopped) { Write-Host 'Nothing to stop.' -ForegroundColor Yellow }

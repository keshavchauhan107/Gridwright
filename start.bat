@echo off
rem Double-click to start Gridwright and the Gridwright Study service (see start.ps1 for options).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
echo.
pause

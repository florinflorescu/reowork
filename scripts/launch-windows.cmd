@echo off
setlocal
rem Use powershell.exe directly: no execution-policy change and no npm.ps1.
if not exist "%~dp0..\.venv\Scripts\python.exe" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1"
    if errorlevel 1 goto failed
)
if not exist "%~dp0..\config.yaml" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install-windows.ps1"
    if errorlevel 1 goto failed
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-windows.ps1" %*
if errorlevel 1 goto failed
exit /b 0
:failed
echo.
echo ReoWork could not start. Read the diagnostic above.
echo Run scripts\diagnose-windows.ps1 for details; see README.md for fixes.
pause
exit /b 1

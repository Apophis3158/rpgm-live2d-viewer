@echo off
setlocal
cd /d "%~dp0"

where pwsh >nul 2>nul
if not errorlevel 1 (
  pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
  exit /b %errorlevel%
)
where powershell >nul 2>nul
if not errorlevel 1 (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
  exit /b %errorlevel%
)

py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 (
  py -3 server.py
  goto done
)
python -c "import sys" >nul 2>nul
if not errorlevel 1 (
  python server.py
  goto done
)

echo [x] Python 3.8+ not found. Run: python server.py
pause
exit /b 1

:done
if errorlevel 1 pause
exit /b %errorlevel%

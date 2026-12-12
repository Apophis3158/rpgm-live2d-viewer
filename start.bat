@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title RPGM Live2D Viewer

rem Delegate interpreter discovery to PowerShell when available
where pwsh >nul 2>nul
if not errorlevel 1 goto use_pwsh
where powershell >nul 2>nul
if not errorlevel 1 goto use_winps
goto find_python

:use_pwsh
pwsh -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
exit /b %errorlevel%

:use_winps
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
exit /b %errorlevel%

rem ---- Fallback: locate Python directly when PowerShell is unavailable ----
:find_python
set "PYEXE="
python -c "import sys" >nul 2>nul && set "PYEXE=python.exe"
if not defined PYEXE for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do if not defined PYEXE if exist "%%D\python.exe" set "PYEXE=%%D\python.exe"
if not defined PYEXE for /d %%D in ("%ProgramFiles%\Python3*") do if not defined PYEXE if exist "%%D\python.exe" set "PYEXE=%%D\python.exe"

if not defined PYEXE (
  echo [x] No usable Python 3 installation found.
  echo     Note: python.exe in PATH may only be the Microsoft Store stub alias.
  echo     Install Python 3.8+ or set L2D_PYTHON to the full path of python.exe.
  echo.
  pause
  exit /b 1
)

rem L2D_IDLE=0: terminal owns the server lifetime
set "L2D_IDLE=0"

echo ==========================================
echo   RPGM Live2D Viewer
echo   Close this window or press Ctrl+C to stop
echo ==========================================
echo.

"%PYEXE%" server.py
set RC=%errorlevel%

echo.
echo Server exited (code %RC%).
pause
exit /b %RC%

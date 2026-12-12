#!/usr/bin/env pwsh
# RPGM Live2D Viewer — foreground launcher.
# Closing this terminal (or Ctrl+C) stops the service.

param(
    # Only resolve the interpreter and print it, then exit.
    [switch]$Probe
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

# ---------------------------------------------------------------------------
# Find a real Python 3 installation.
#
# On Windows, python.exe in %LOCALAPPDATA%\Microsoft\WindowsApps can be a 0-byte
# App Execution Alias that opens the Microsoft Store (exit code 9009).
# Every candidate must be executed once to verify it is real.
# ---------------------------------------------------------------------------

$probeCode = 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'

function Test-Candidate {
    param([string[]]$Cmd)
    $exe = $Cmd[0]
    $pre = @()
    if ($Cmd.Count -gt 1) { $pre = $Cmd[1..($Cmd.Count - 1)] }
    try {
        & $exe @pre -c $probeCode 1>$null 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

# Read-Host throws under -NonInteractive (scheduled tasks, redirected stdin).
function Wait-Key {
    try { Read-Host 'Press Enter to close' | Out-Null } catch { }
}

$candidates = @()
if ($env:L2D_PYTHON) { $candidates += , @($env:L2D_PYTHON) }
$candidates += , @('py', '-3')
$candidates += , @('python')
$candidates += , @('python3')

$globs = @(
    "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
    "$env:ProgramFiles\Python3*\python.exe",
    "${env:ProgramFiles(x86)}\Python3*\python.exe",
    'C:\Python3*\python.exe'
)
foreach ($g in $globs) {
    Get-ChildItem -Path $g -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending |
        ForEach-Object { $candidates += , @($_.FullName) }
}

$found = $null
foreach ($c in $candidates) {
    if (Test-Candidate $c) { $found = $c; break }
}

if (-not $found) {
    Write-Host '[x] No usable Python 3 installation found.' -ForegroundColor Red
    Write-Host ''
    Write-Host '    Note: python.exe / py.exe in PATH may be the Microsoft Store stub alias.' -ForegroundColor DarkGray
    Write-Host ''
    Write-Host '    Fix using one of:' -ForegroundColor DarkGray
    Write-Host '      winget install Python.Python.3.12' -ForegroundColor DarkGray
    Write-Host '      Install from python.org with "Add python.exe to PATH"' -ForegroundColor DarkGray
    Write-Host '      Or set L2D_PYTHON to the full path of python.exe' -ForegroundColor DarkGray
    if (-not $Probe) { Wait-Key }
    exit 1
}

$pyExe = $found[0]
$pyArgs = @()
if ($found.Count -gt 1) { $pyArgs = $found[1..($found.Count - 1)] }

if ($Probe) {
    $ver = & $pyExe @pyArgs -c 'import sys;print(sys.version.split()[0])'
    Write-Host ("python = {0} {1} (version {2})" -f $pyExe, ($pyArgs -join ' '), $ver)
    exit 0
}

try { $Host.UI.RawUI.WindowTitle = 'RPGM Live2D Viewer' } catch { }

# Disable idle auto-exit: the terminal owns the lifetime now.
$env:L2D_IDLE = '0'

Write-Host '==========================================' -ForegroundColor DarkGray
Write-Host '  RPGM Live2D Viewer' -ForegroundColor Cyan
Write-Host '  Close this window or press Ctrl+C to stop' -ForegroundColor DarkGray
Write-Host '==========================================' -ForegroundColor DarkGray
Write-Host ''

$rc = 0
try {
    & $pyExe @pyArgs server.py
    $rc = $LASTEXITCODE
} catch {
    Write-Host ('[x] ' + $_.Exception.Message) -ForegroundColor Red
    $rc = 1
} finally {
    Write-Host ''
    Write-Host ('Server exited (code ' + $rc + ').') -ForegroundColor DarkGray
}

Wait-Key
exit $rc

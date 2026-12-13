#!/usr/bin/env pwsh
# Optional Windows launcher: locates Python 3.8+ and starts server.py.

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Find-Python {
    $probe = 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)'
    $candidates = @()
    if ($env:L2D_PYTHON) { $candidates += , @($env:L2D_PYTHON) }
    $candidates += , @('py', '-3')
    $candidates += , @('python')
    $candidates += , @('python3')
    @(
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "$env:ProgramFiles\Python3*\python.exe",
        "${env:ProgramFiles(x86)}\Python3*\python.exe",
        'C:\Python3*\python.exe'
    ) | ForEach-Object {
        Get-ChildItem -Path $_ -ErrorAction SilentlyContinue |
            Sort-Object FullName -Descending |
            ForEach-Object { $candidates += , @($_.FullName) }
    }

    foreach ($c in $candidates) {
        $exe = $c[0]
        $pre = @($c | Select-Object -Skip 1)
        try {
            & $exe @pre -c $probe 1>$null 2>$null
            if ($LASTEXITCODE -eq 0) { return , $c }
        } catch {}
    }
    return $null
}

$py = Find-Python
if (-not $py) {
    Write-Host '[x] Python 3.8+ not found. Install Python or set L2D_PYTHON.' -ForegroundColor Red
    try { Read-Host 'Press Enter to close' | Out-Null } catch {}
    exit 1
}

$exe = $py[0]
$pre = @($py | Select-Object -Skip 1)
& $exe @pre server.py
$rc = $LASTEXITCODE
if ($rc -ne 0) {
    try { Read-Host 'Press Enter to close' | Out-Null } catch {}
}
exit $rc

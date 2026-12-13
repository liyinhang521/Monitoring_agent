$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $projectRoot
try {
    if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
        & python -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 environment creation failed.' }
    }
    & .\.venv\Scripts\python.exe -m pip install -r backend\requirements-lock.txt
    if ($LASTEXITCODE -ne 0) { throw 'Platform dependency installation failed.' }
    & .\.venv\Scripts\python.exe -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'Platform dependencies are inconsistent.' }
    if (-not (Test-Path -LiteralPath 'frontend\dist\index.html')) { throw 'Built website is missing. Run Prepare-Development.ps1 in the full source project.' }
    Write-Output 'Ready. Run scripts\Start-Platform.ps1 -OpenBrowser.'
} finally { Pop-Location }

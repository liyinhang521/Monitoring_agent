param([int]$Port = 8765, [switch]$OpenBrowser)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonExecutable = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExecutable)) {
    throw '未找到虚拟环境。请先运行 scripts\Prepare-Development.ps1（源码工作区）或 scripts\Prepare-Platform.ps1（网站包）。'
}
$ErrorActionPreference = 'Continue'
& $pythonExecutable -c 'import sys' 2>$null
$pythonReady = $LASTEXITCODE -eq 0
$ErrorActionPreference = 'Stop'
if (-not $pythonReady) {
    throw '虚拟环境无法运行（通常是在其他电脑或已删除的 Python 上创建）。请重新运行 scripts\Prepare-Development.ps1 重建后再启动。'
}
if (-not (Test-Path -LiteralPath (Join-Path $projectRoot 'frontend\dist\index.html'))) {
    throw '缺少前端构建产物。请在 frontend 目录运行 npm run build，或直接运行 scripts\Prepare-Development.ps1。'
}
if ($OpenBrowser) { Start-Process "http://127.0.0.1:$Port" }
& $pythonExecutable (Join-Path $PSScriptRoot 'run_server.py') --dev --port $Port
exit $LASTEXITCODE

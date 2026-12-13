$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$minimumPython = [version]'3.12'
Push-Location -LiteralPath $projectRoot
try {
    Write-Host '[1/4] 检查 Python 虚拟环境（.venv）…'
    $venvPython = '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venvPython) {
        $ErrorActionPreference = 'Continue'
        & $venvPython -c 'import sys' 2>$null
        $usable = $LASTEXITCODE -eq 0
        $ErrorActionPreference = 'Stop'
        if (-not $usable) {
            Write-Host '      现有 .venv 无法运行（通常来自其他电脑），正在重建…'
            Remove-Item -LiteralPath '.venv' -Recurse -Force
        }
    }
    if (-not (Test-Path -LiteralPath $venvPython)) {
        $launcher = Get-Command py -ErrorAction SilentlyContinue
        if ($launcher) { & py -3.12 -m venv .venv } else { & python -m venv .venv }
        if ($LASTEXITCODE -ne 0) { throw '创建 Python 虚拟环境失败。请确认已安装 Python 3.12（64 位）。' }
    }
    $activePython = & .\.venv\Scripts\python.exe -c 'import sys; print("%d.%d" % sys.version_info[:2])'
    if ([version]$activePython -lt $minimumPython) {
        throw "虚拟环境中的 Python 为 $activePython，本项目至少需要 Python 3.12。请安装 3.12 后删除 .venv 并重新运行本脚本。"
    }

    Write-Host "[2/4] 安装后端依赖（Python $activePython）…"
    & .\.venv\Scripts\python.exe -m pip install -r backend\requirements-lock.txt
    if ($LASTEXITCODE -ne 0) { throw '后端依赖安装失败。请检查网络访问与已批准的 Python 包源。' }

    Write-Host '[3/4] 安装前端依赖并构建页面…'
    Push-Location -LiteralPath 'frontend'
    try {
        & npm.cmd ci --ignore-scripts
        if ($LASTEXITCODE -ne 0) { throw '前端依赖安装失败。请确认已安装 Node.js 并能访问已批准的 npm 源。' }
        & npm.cmd run build
        if ($LASTEXITCODE -ne 0) { throw '前端构建失败，请查看上方 npm 输出。' }
    } finally { Pop-Location }

    Write-Host '[4/4] 构建本机机器人程序…'
    $dotnetCommand = Get-Command dotnet -ErrorAction SilentlyContinue
    $dotnetExecutable = if ($dotnetCommand) { $dotnetCommand.Source } else { Join-Path $env:ProgramFiles 'dotnet\dotnet.exe' }
    if (-not (Test-Path -LiteralPath $dotnetExecutable)) { throw '未找到 .NET 10 SDK，构建机器人需要它。' }
    & $dotnetExecutable build robot\Robot.csproj --configuration Release
    if ($LASTEXITCODE -ne 0) { throw '机器人程序构建失败，请查看上方 dotnet 输出。' }
    Write-Host '准备完成。运行 scripts\Start-Platform.ps1 -OpenBrowser 启动中台。'
} finally { Pop-Location }

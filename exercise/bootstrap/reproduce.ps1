# reproduce.ps1 —— Windows PowerShell 一键复现入口（薄包装，核心逻辑在 reproduce.py）
# 用法：powershell -ExecutionPolicy Bypass -File reproduce.ps1 [参数透传，如 --keep-artifacts]
# 或在 PowerShell 里：.\reproduce.ps1

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

# 优先用仓库 .venv 的 python（uv sync 已装好依赖）；否则退回 py 启动器 / python。
$venvPy = Join-Path $PSScriptRoot "..\..\.venv\Scripts\python.exe"
if (Test-Path $venvPy) {
    $py = $venvPy
    $pyArgs = @()
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $py = "py"
    $pyArgs = @("-3")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $py = "python"
    $pyArgs = @()
} else {
    Write-Error "[reproduce] 找不到 Python，请先安装 Python 3.10+（https://www.python.org/downloads/）"
    exit 2
}

& $py @pyArgs reproduce.py @args
exit $LASTEXITCODE

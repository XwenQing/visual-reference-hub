$ErrorActionPreference = 'Stop'
$deskInstallDir = if ($env:REFERENCE_HUB_INSTALL_DIR) { $env:REFERENCE_HUB_INSTALL_DIR } else { Join-Path $HOME 'VisualReferenceHub' }
$deskInstallDir = [IO.Path]::GetFullPath($deskInstallDir)
$deskRepo = 'https://github.com/XwenQing/visual-reference-hub.git'
function Invoke-DeskCommand {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Installation step failed: $Program" }
}
if (!(Get-Command git -ErrorAction SilentlyContinue)) { throw 'Please install Git for Windows, then retry.' }
if (Test-Path (Join-Path $deskInstallDir '.git')) {
    $deskOrigin = & git -C $deskInstallDir remote get-url origin
    if ($LASTEXITCODE -ne 0 -or $deskOrigin -notin @($deskRepo, $deskRepo.Replace('.git', ''))) { throw 'Repository origin does not match.' }
    $deskChanges = & git -C $deskInstallDir status --porcelain
    if ($LASTEXITCODE -ne 0 -or $deskChanges) { throw 'Save local changes before updating.' }
    Invoke-DeskCommand git @('-C', $deskInstallDir, 'pull', '--ff-only', 'origin', 'main')
} else {
    if (Test-Path $deskInstallDir) { throw 'Destination exists. Set REFERENCE_HUB_INSTALL_DIR to a new directory.' }
    Invoke-DeskCommand git @('clone', '--depth', '1', '--branch', 'main', '--', $deskRepo, $deskInstallDir)
}
Push-Location -LiteralPath $deskInstallDir
try {
    $deskPython = Join-Path $deskInstallDir '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $deskPython -PathType Leaf)) {
        if (Get-Command uv -ErrorAction SilentlyContinue) {
            Invoke-DeskCommand uv @('python', 'install', '3.12')
            Invoke-DeskCommand uv @('venv', '--python', '3.12', '.venv')
        } elseif (Get-Command py -ErrorAction SilentlyContinue) {
            Invoke-DeskCommand py @('-3.12', '-m', 'venv', '.venv')
        } elseif (Get-Command python3.12 -ErrorAction SilentlyContinue) {
            Invoke-DeskCommand python3.12 @('-m', 'venv', '.venv')
        } else { throw 'Install Python 3.12 or uv, then run this installer again.' }
    }
    Invoke-DeskCommand $deskPython @('-c', 'import sys; assert sys.version_info[:2] == (3, 12)')
    $deskIndex = if ($env:REFERENCE_HUB_PIP_INDEX) { $env:REFERENCE_HUB_PIP_INDEX } elseif ($env:UV_DEFAULT_INDEX) { $env:UV_DEFAULT_INDEX } else { 'https://pypi.tuna.tsinghua.edu.cn/simple' }
    $env:UV_HTTP_TIMEOUT = if ($env:UV_HTTP_TIMEOUT) { $env:UV_HTTP_TIMEOUT } else { '60' }
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv pip install --python $deskPython --native-tls --default-index $deskIndex -r requirements.txt -r requirements-mcp.txt
        if ($LASTEXITCODE -ne 0) {
            Invoke-DeskCommand uv @('pip', 'install', '--python', $deskPython, '--native-tls', '-r', 'requirements.txt', '-r', 'requirements-mcp.txt')
        }
    } else {
        & $deskPython -m pip install --timeout 60 -i $deskIndex -r requirements.txt -r requirements-mcp.txt
        if ($LASTEXITCODE -ne 0) {
            Invoke-DeskCommand $deskPython @('-m', 'pip', 'install', '--timeout', '60', '-r', 'requirements.txt', '-r', 'requirements-mcp.txt')
        }
    }
    $env:PYTHONUTF8 = '1'
    Invoke-DeskCommand $deskPython @('scripts/setup_codex.py')
    try { Start-Process 'http://127.0.0.1:8766/' } catch {}
} finally { Pop-Location }

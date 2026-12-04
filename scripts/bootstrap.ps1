# Desktop installer only. Downloads public releases; never changes GitHub accounts.
$ErrorActionPreference = 'Stop'
& {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    if (-not [Environment]::Is64BitOperatingSystem) { throw '需要 64 位 Windows。' }
    $deskWork = Join-Path ([IO.Path]::GetTempPath()) ('ReferenceHub-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $deskWork | Out-Null
    try {
        $deskMirrorText = if (Test-Path Env:REFERENCE_HUB_MIRRORS) { $env:REFERENCE_HUB_MIRRORS } else { 'https://ghfast.top/,https://gh-proxy.com/' }
        $deskPrefixes = @('')
        foreach ($deskPrefix in ($deskMirrorText -split ',')) {
            $deskPrefix = $deskPrefix.Trim()
            if (-not $deskPrefix -or $deskPrefix -eq 'direct') { continue }
            if ($deskPrefix -notmatch '^https://[A-Za-z0-9.-]+(:[0-9]+)?/?$') { throw '镜像必须是无账户信息的 HTTPS 域名。' }
            $deskPrefixes += $deskPrefix.TrimEnd('/') + '/'
        }
        Write-Host '正在测速 GitHub 直连及镜像（镜像会接收公开下载请求）…'
        $deskProbe = 'https://github.com/XwenQing/visual-reference-hub/releases/latest/download/SHA256SUMS.txt'
        $deskRanked = @(foreach ($deskPrefix in ($deskPrefixes | Select-Object -Unique)) {
            $deskWatch = [Diagnostics.Stopwatch]::StartNew()
            try {
                $null = Invoke-WebRequest -UseBasicParsing -Uri ($deskPrefix + $deskProbe) -TimeoutSec 7 -Headers @{Range='bytes=0-65535'}
                [pscustomobject]@{ Prefix=$deskPrefix; Seconds=$deskWatch.Elapsed.TotalSeconds }
            } catch { Write-Host '一条线路不可达，继续测速。' }
        }) | Sort-Object Seconds
        if (-not $deskRanked) { throw '所有下载线路均不可达；请设置 REFERENCE_HUB_MIRRORS 或检查网络。' }
        Write-Host ('最快线路：' + $(if ($deskRanked[0].Prefix) { $deskRanked[0].Prefix } else { 'GitHub 直连' }))
        function Get-DeskDownload([string]$Url, [string]$Destination) {
            foreach ($deskNode in $deskRanked) {
                try {
                    Write-Host ('下载 ' + [IO.Path]::GetFileName($Url) + '（可见进度）')
                    # Windows PowerShell displays Invoke-WebRequest download progress.
                    $ProgressPreference = 'Continue'
                    Invoke-WebRequest -UseBasicParsing -Uri ($deskNode.Prefix + $Url) -OutFile ($Destination + '.part') -TimeoutSec 1800
                    Move-Item -Force ($Destination + '.part') $Destination
                    return
                } catch { Write-Host '下载失败，切换下一条线路。' }
            }
            throw '所有下载线路均失败。'
        }
        $deskMetadata = Join-Path $deskWork 'release.json'
        Get-DeskDownload 'https://api.github.com/repos/XwenQing/visual-reference-hub/releases/latest' $deskMetadata
        $deskRelease = Get-Content -Raw -LiteralPath $deskMetadata | ConvertFrom-Json
        $deskTag = $deskRelease.tag_name
        if ($deskTag -notmatch '^v?\d+\.\d+\.\d+$') { throw '发布版本格式无效。' }
        $deskName = 'ReferenceDesk-' + ($deskTag -replace '^v','') + '-windows-x64-setup.exe'
        $deskBase = 'https://github.com/XwenQing/visual-reference-hub/releases/download/' + $deskTag
        $deskSums = Join-Path $deskWork 'SHA256SUMS.txt'
        $deskInstaller = Join-Path $deskWork $deskName
        Get-DeskDownload ($deskBase + '/SHA256SUMS.txt') $deskSums
        Get-DeskDownload ($deskBase + '/' + $deskName) $deskInstaller
        $deskMatches = @(Get-Content -LiteralPath $deskSums | Where-Object { $_ -match ('^([0-9a-fA-F]{64})\s+\*?' + [regex]::Escape($deskName) + '$') })
        if ($deskMatches.Count -ne 1) { throw 'SHA256SUMS.txt 缺少唯一有效的校验记录。' }
        $deskExpected = ($deskMatches[0] -split '\s+')[0]
        $deskActual = (Get-FileHash -LiteralPath $deskInstaller -Algorithm SHA256).Hash
        if ($deskActual -ne $deskExpected) { throw 'SHA-256 校验失败，立即中止，不运行安装包！' }
        Write-Host 'SHA-256 校验通过。校验文件来自同一发布线路；请使用你信任的镜像。'
        $deskSetup = Start-Process -FilePath $deskInstaller -ArgumentList '/S' -Wait -PassThru
        if ($deskSetup.ExitCode -ne 0) { throw ('安装失败，退出码：' + $deskSetup.ExitCode) }
        # The shipped NSIS installer supports an existing per-user installation path.
        $deskRoot = (Get-ItemProperty -Path 'HKCU:\Software\VisualReferenceHub' -Name InstallDir).InstallDir
        $deskPython = Join-Path $deskRoot 'runtime\python.exe'
        $deskPythonw = Join-Path $deskRoot 'runtime\pythonw.exe'
        $deskEntry = Join-Path $deskRoot 'app\desktop.py'
        if (-not (Test-Path -LiteralPath $deskPython) -or -not (Test-Path -LiteralPath $deskEntry)) { throw '未找到安装后的运行时。' }
        $deskCodex = Get-Command codex -ErrorAction SilentlyContinue
        if ($deskCodex) {
            & $deskCodex.Source mcp add visual-reference-hub -- $deskPython -B -X utf8 $deskEntry --mcp
            if ($LASTEXITCODE -ne 0) { throw '已安装，但 Codex MCP 注册失败；请在工作台查看接入命令。' }
        } else {
            Write-Host ('未找到 Codex；安装后运行：codex mcp add visual-reference-hub -- "' + $deskPython + '" -B -X utf8 "' + $deskEntry + '" --mcp')
        }
        Start-Process -FilePath $deskPythonw -ArgumentList @('-B','-X','utf8',('"' + $deskEntry + '"'))
        Start-Process 'http://127.0.0.1:8766/'
        Write-Host '验证：codex mcp list；在 Codex 调用 get_setup_verify → get_platform_status → run_download_preflight。'
        Write-Host '首次平台登录和扫码请本人完成；已保存的会话过期或平台验证时需重新登录。'
    } finally {
        Remove-Item -LiteralPath $deskWork -Recurse -Force
    }
}

# BiliOrderSong 旧版升级到支持自动更新版本的脚本（无需安装 Python）
# 支持便携版（BiliOrderSong-Portable.exe）与文件夹版（BiliOrderSong.exe）
[CmdletBinding()]
param(
    [string]$TargetDir = "",
    [string]$LocalPackage = "",
    [string]$DownloadDir = "",
    [string]$Tag = "",
    [string]$Repo = "amaneyunomi/bilibili-diangeji",
    [string]$Mirror = "自动选择",
    [switch]$NoRestart,
    [switch]$NonInteractive
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $scriptDir) { $scriptDir = (Get-Location).Path }
$logDir = Join-Path $env:TEMP "BiliOrderSongLegacyUpdate"
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$logFile = Join-Path $logDir ("update_" + (Get-Date -Format "yyyyMMdd_HHmmss") + ".log")
Start-Transcript -Path $logFile -Force | Out-Null

function Write-Step([string]$msg) {
    Write-Host ("[升级] " + $msg) -ForegroundColor Cyan
}

$script:MirrorPresets = @(
    [pscustomobject]@{ Key = "gh-proxy.com"; Name = "gh-proxy.com"; Prefix = "https://gh-proxy.com/"; SupportsApi = $true },
    [pscustomobject]@{ Key = "ghproxy.net"; Name = "ghproxy.net"; Prefix = "https://ghproxy.net/"; SupportsApi = $false },
    [pscustomobject]@{ Key = "ghproxy.com"; Name = "ghproxy.com"; Prefix = "https://ghproxy.com/"; SupportsApi = $false },
    [pscustomobject]@{ Key = "ghfast.top"; Name = "ghfast.top"; Prefix = "https://ghfast.top/"; SupportsApi = $false }
)

function Resolve-MirrorSelection([string]$Value) {
    $text = if ($null -eq $Value) { "" } else { $Value.Trim() }
    if ([string]::IsNullOrWhiteSpace($text) -or $text -match '^(自动选择|自动|auto)$') {
        return [pscustomobject]@{ IsAuto = $true; Prefix = ""; Name = "自动选择" }
    }
    if ($text -match '^(GitHub 官方直连|官方直连|直连|官方|direct|github)$') {
        return [pscustomobject]@{ IsAuto = $false; Prefix = ""; Name = "GitHub 官方直连" }
    }
    foreach ($preset in $script:MirrorPresets) {
        if ($text -ieq $preset.Key -or $text -ieq $preset.Name -or $text -ieq $preset.Prefix.TrimEnd('/')) {
            return [pscustomobject]@{ IsAuto = $false; Prefix = $preset.Prefix; Name = $preset.Name }
        }
    }
    if ($text -match '^https?://') {
        $prefix = $text.TrimEnd('/') + '/'
        return [pscustomobject]@{ IsAuto = $false; Prefix = $prefix; Name = $text }
    }
    $available = ($script:MirrorPresets | ForEach-Object { $_.Key }) -join "、"
    throw "未知的更新源：$Value。可选值：自动选择、GitHub 官方直连、$available，或直接填写 https:// 开头的镜像前缀 URL。"
}

function Convert-ToMirrorUrl([string]$Url, [string]$Prefix) {
    if ([string]::IsNullOrWhiteSpace($Prefix)) { return $Url }
    $base = $Prefix.TrimEnd('/')
    if ($Url.StartsWith($base + '/', [StringComparison]::OrdinalIgnoreCase)) { return $Url }
    return $base + '/' + $Url
}

function Get-MetadataSources([object]$Selection) {
    $sources = New-Object System.Collections.Generic.List[object]
    $sources.Add([pscustomobject]@{ Name = "GitHub 官方 API（直连）"; Prefix = "" })
    if ($Selection.IsAuto) {
        foreach ($preset in $script:MirrorPresets) {
            if ($preset.SupportsApi) { $sources.Add([pscustomobject]@{ Name = $preset.Name; Prefix = $preset.Prefix }) }
        }
    } elseif ($Selection.Prefix) {
        $matchedPreset = $script:MirrorPresets | Where-Object { $_.Prefix -ieq $Selection.Prefix } | Select-Object -First 1
        if (-not $matchedPreset -or $matchedPreset.SupportsApi) {
            $sources.Add([pscustomobject]@{ Name = $Selection.Name; Prefix = $Selection.Prefix })
        }
        foreach ($preset in $script:MirrorPresets) {
            if ($preset.SupportsApi -and $preset.Prefix -ine $Selection.Prefix) {
                $sources.Add([pscustomobject]@{ Name = $preset.Name; Prefix = $preset.Prefix })
            }
        }
    }
    return $sources
}

function Get-DownloadSources([object]$Selection) {
    $sources = New-Object System.Collections.Generic.List[object]
    if ($Selection.IsAuto) {
        $sources.Add([pscustomobject]@{ Name = "GitHub 官方直连"; Prefix = "" })
        foreach ($preset in $script:MirrorPresets) {
            $sources.Add([pscustomobject]@{ Name = $preset.Name; Prefix = $preset.Prefix })
        }
        return $sources
    }
    if ($Selection.Prefix) {
        $sources.Add([pscustomobject]@{ Name = $Selection.Name; Prefix = $Selection.Prefix })
        $sources.Add([pscustomobject]@{ Name = "GitHub 官方直连"; Prefix = "" })
        foreach ($preset in $script:MirrorPresets) {
            if ($preset.Prefix -ine $Selection.Prefix) {
                $sources.Add([pscustomobject]@{ Name = $preset.Name; Prefix = $preset.Prefix })
            }
        }
        return $sources
    }
    $sources.Add([pscustomobject]@{ Name = "GitHub 官方直连"; Prefix = "" })
    return $sources
}

function Invoke-GitHubApiRequest([string]$Endpoint) {
    $baseUrl = "https://api.github.com/repos/$Repo/releases$Endpoint"
    $headers = @{ "User-Agent" = "BiliOrderSong-LegacyUpdater"; "Accept" = "application/vnd.github+json" }
    $selection = Resolve-MirrorSelection $Mirror
    $sources = Get-MetadataSources $selection
    $errors = New-Object System.Collections.Generic.List[string]
    foreach ($source in $sources) {
        $uri = Convert-ToMirrorUrl $baseUrl $source.Prefix
        try {
            Write-Step "正在从 $($source.Name) 获取 Release 信息..."
            return Invoke-RestMethod -Uri $uri -Headers $headers -TimeoutSec 15
        } catch {
            $status = $null
            try {
                if ($_.Exception.Response -and $_.Exception.Response.StatusCode) {
                    $status = [int]$_.Exception.Response.StatusCode
                }
            } catch { }
            if ($status -eq 404 -and -not $source.Prefix) {
                throw "__HTTP404__"
            }
            $errors.Add("$($source.Name): $($_.Exception.Message)")
            Write-Step "更新源 $($source.Name) 获取 Release 信息失败，尝试下一个..."
        }
    }
    throw ("无法获取 GitHub Release 信息：`n" + ($errors -join "`n"))
}

function Invoke-DownloadWithFallback([string]$Url, [string]$OutFile, [int64]$ExpectedSize = 0) {
    $selection = Resolve-MirrorSelection $Mirror
    $sources = Get-DownloadSources $selection
    $errors = New-Object System.Collections.Generic.List[string]
    $curlExe = Join-Path $env:SystemRoot "System32\curl.exe"
    $hasCurl = Test-Path -LiteralPath $curlExe
    $ProgressPreference = "SilentlyContinue"
    try {
        foreach ($source in $sources) {
            $downloadUrl = Convert-ToMirrorUrl $Url $source.Prefix
            try {
                if (Test-Path -LiteralPath $OutFile) {
                    Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue
                }
                Write-Step "正在从 $($source.Name) 下载更新包..."
                if ($hasCurl) {
                    & $curlExe -sS -L -f --connect-timeout 15 --max-time 1800 -A "BiliOrderSong-LegacyUpdater" -o $OutFile $downloadUrl
                    if ($LASTEXITCODE -ne 0) { throw "curl 下载失败（退出码 $LASTEXITCODE）" }
                } else {
                    Invoke-WebRequest -Uri $downloadUrl -OutFile $OutFile -Headers @{ "User-Agent" = "BiliOrderSong-LegacyUpdater" } -TimeoutSec 1800
                }
                if (-not (Test-Path -LiteralPath $OutFile)) { throw "下载后文件不存在" }
                $actualSize = (Get-Item -LiteralPath $OutFile).Length
                if ($actualSize -le 0) { throw "下载文件为空" }
                if ($ExpectedSize -gt 0 -and $actualSize -ne $ExpectedSize) {
                    throw "文件大小不匹配（应为 $ExpectedSize 字节，实际 $actualSize 字节）"
                }
                Write-Step "下载完成（来源：$($source.Name)）"
                return
            } catch {
                $errors.Add("$($source.Name): $($_.Exception.Message)")
                Write-Host ("[升级] 下载源 " + $source.Name + " 失败，尝试下一个： " + $_.Exception.Message) -ForegroundColor Yellow
                if (Test-Path -LiteralPath $OutFile) {
                    Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue
                }
            }
        }
        throw ("所有下载源均失败：`n" + ($errors -join "`n"))
    } finally {
        $ProgressPreference = "Continue"
    }
}

function Find-TargetDir {
    param([string]$Hint)
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($Hint) { $candidates.Add($Hint) }
    if ($scriptDir) {
        $candidates.Add($scriptDir)
        $candidates.Add((Split-Path -Parent $scriptDir))
        $candidates.Add((Join-Path $scriptDir "BiliOrderSong"))
        $candidates.Add((Join-Path (Split-Path -Parent $scriptDir) "BiliOrderSong"))
    }
    $desktop = [Environment]::GetFolderPath("Desktop")
    if ($desktop) {
        $candidates.Add($desktop)
        $candidates.Add((Join-Path $desktop "BiliOrderSong"))
    }
    $candidates.Add((Join-Path $env:USERPROFILE "Downloads"))
    $candidates.Add((Join-Path $env:USERPROFILE "Downloads\BiliOrderSong"))

    foreach ($dir in $candidates) {
        if ($dir -and (Test-Path -LiteralPath $dir)) {
            $resolved = (Resolve-Path -LiteralPath $dir).Path
            if ((Test-Path -LiteralPath (Join-Path $resolved "BiliOrderSong.exe"))) { return $resolved }
            if (Test-Path -LiteralPath (Join-Path $resolved "BiliOrderSong-Portable.exe")) { return $resolved }
            $sub = Get-ChildItem -LiteralPath $resolved -Directory -Filter "BiliOrderSong*" -ErrorAction SilentlyContinue
            foreach ($s in $sub) {
                if (Test-Path -LiteralPath (Join-Path $s.FullName "BiliOrderSong.exe")) { return $s.FullName }
            }
        }
    }
    return $null
}

function Test-IsPortable([string]$Dir) {
    return (Test-Path -LiteralPath (Join-Path $Dir "BiliOrderSong-Portable.exe")) -and
           (-not (Test-Path -LiteralPath (Join-Path $Dir "BiliOrderSong.exe")))
}

function Get-TargetExe([string]$Dir) {
    if (Test-Path -LiteralPath (Join-Path $Dir "BiliOrderSong.exe")) {
        return Join-Path $Dir "BiliOrderSong.exe"
    }
    return Join-Path $Dir "BiliOrderSong-Portable.exe"
}

function Test-PeFile([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    $item = Get-Item -LiteralPath $Path
    if ($item.Length -lt 1MB) { return $false }
    $stream = [System.IO.File]::OpenRead($Path)
    try {
        $b0 = $stream.ReadByte()
        $b1 = $stream.ReadByte()
        return ($b0 -eq 0x4D -and $b1 -eq 0x5A)
    } finally {
        $stream.Close()
    }
}

function Expand-ZipSafe([string]$ZipPath, [string]$DestDir) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        $destFull = [IO.Path]::GetFullPath($DestDir)
        foreach ($entry in $archive.Entries) {
            $rel = $entry.FullName -replace '/', '\'
            $targetPath = [IO.Path]::GetFullPath((Join-Path $destFull $rel))
            if (-not $targetPath.StartsWith($destFull + '\', [StringComparison]::OrdinalIgnoreCase)) {
                throw "压缩包包含非法路径：$rel"
            }
            if ([string]::IsNullOrEmpty($entry.Name)) {
                New-Item -ItemType Directory -Path $targetPath -Force | Out-Null
            } else {
                New-Item -ItemType Directory -Path (Split-Path $targetPath -Parent) -Force | Out-Null
                $src = $entry.Open()
                try {
                    $dst = [System.IO.File]::Create($targetPath)
                    try { $src.CopyTo($dst) } finally { $dst.Dispose() }
                } finally { $src.Dispose() }
            }
        }
    } finally {
        $archive.Dispose()
    }
}

function Repair-Shortcuts([string]$ResolvedTarget, [string]$MergedExe) {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $publicDesktop = Join-Path $env:PUBLIC "Desktop"
    $dirs = @($desktop, $publicDesktop, $ResolvedTarget, (Split-Path -Parent $ResolvedTarget)) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Unique
    $shell = New-Object -ComObject WScript.Shell
    foreach ($dir in $dirs) {
        foreach ($lnk in (Get-ChildItem -LiteralPath $dir -Filter "*.lnk" -File -ErrorAction SilentlyContinue)) {
            try {
                $sc = $shell.CreateShortcut($lnk.FullName)
                $tp = $sc.TargetPath
                if ($tp -and ([IO.Path]::GetFileName($tp) -ieq "BiliOrderSong-Portable.exe" -or [IO.Path]::GetFileName($tp) -ieq "BiliOrderSong.exe")) {
                    if (-not $tp.Equals($MergedExe, [StringComparison]::OrdinalIgnoreCase)) {
                        $sc.TargetPath = $MergedExe
                        $sc.WorkingDirectory = $ResolvedTarget
                        $sc.Save()
                        Write-Step "已修复快捷方式：$($lnk.FullName)"
                    }
                }
            } catch { }
        }
    }
    if ($desktop -and (Test-Path -LiteralPath $desktop)) {
        $hasNew = $false
        foreach ($lnk in (Get-ChildItem -LiteralPath $desktop -Filter "*.lnk" -File -ErrorAction SilentlyContinue)) {
            try {
                $sc = $shell.CreateShortcut($lnk.FullName)
                if ($sc.TargetPath -and $sc.TargetPath.Equals($MergedExe, [StringComparison]::OrdinalIgnoreCase)) { $hasNew = $true }
            } catch { }
        }
        if (-not $hasNew) {
            $newLnk = Join-Path $desktop "B站弹幕点歌助手.lnk"
            $sc = $shell.CreateShortcut($newLnk)
            $sc.TargetPath = $MergedExe
            $sc.WorkingDirectory = $ResolvedTarget
            $sc.IconLocation = "$MergedExe,0"
            $sc.Save()
            Write-Step "已在桌面创建快捷方式：$newLnk"
        }
    }
}

$workDir = Join-Path $env:TEMP ("BiliOrderSongLegacyUpdate_" + [Guid]::NewGuid().ToString("N"))
$exitCode = 0

try {
    Write-Step "BiliOrderSong 旧版升级工具启动"
    $resolvedTarget = $null
    if ($TargetDir) {
        if (-not (Test-Path -LiteralPath $TargetDir)) { throw "指定的目录不存在：$TargetDir" }
        $resolvedTarget = (Resolve-Path -LiteralPath $TargetDir).Path
        if (-not (Test-Path -LiteralPath (Get-TargetExe $resolvedTarget))) {
            throw "指定目录下未找到 BiliOrderSong.exe 或 BiliOrderSong-Portable.exe：$resolvedTarget"
        }
    } else {
        $resolvedTarget = Find-TargetDir ""
        while (-not $resolvedTarget -and -not $NonInteractive) {
            Write-Host "未能自动找到旧版安装目录。" -ForegroundColor Yellow
            $inputDir = Read-Host "请把旧版所在文件夹路径粘贴进来（包含 BiliOrderSong.exe 或 BiliOrderSong-Portable.exe）"
            if (-not $inputDir) { throw "未提供安装目录" }
            $inputDir = $inputDir.Trim('"').Trim()
            if (Test-Path -LiteralPath $inputDir) {
                $resolvedTarget = (Resolve-Path -LiteralPath $inputDir).Path
                if (-not (Test-Path -LiteralPath (Get-TargetExe $resolvedTarget))) {
                    Write-Host "该文件夹内没有找到主程序，请重新输入。" -ForegroundColor Red
                    $resolvedTarget = $null
                }
            } else {
                Write-Host "路径不存在，请重新输入。" -ForegroundColor Red
            }
        }
        if (-not $resolvedTarget) { throw "未能找到旧版安装目录，请使用 -TargetDir 指定目录。" }
    }

    $isPortable = Test-IsPortable $resolvedTarget
    $targetExe = Get-TargetExe $resolvedTarget
    $editionName = if ($isPortable) { "旧版便携版（合并后将升级为文件夹版）" } else { "文件夹版" }
    Write-Step "检测到旧版位置：$resolvedTarget（$editionName）"

    # 第一步：先关闭所有正在运行的点歌程序，避免合并覆盖文件被占用
    Write-Step "第一步：正在关闭正在运行的 BiliOrderSong 程序..."
    $allProcs = Get-CimInstance Win32_Process -Filter "Name like 'BiliOrderSong%'" -ErrorAction SilentlyContinue
    foreach ($p in $allProcs) {
        if ($p.ExecutablePath -and $p.ExecutablePath.StartsWith($PSHOME, [StringComparison]::OrdinalIgnoreCase)) { continue }
        Write-Step "关闭进程 PID=$($p.ProcessId)（$($p.ExecutablePath)）"
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Seconds 2

    # 第二步：从 Release 下载最新发行版压缩包（.zip）到本地
    New-Item -ItemType Directory -Path $workDir -Force | Out-Null
    $localSaveDir = if ($DownloadDir) {
        New-Item -ItemType Directory -Path $DownloadDir -Force | Out-Null
        (Resolve-Path -LiteralPath $DownloadDir).Path
    } else { $scriptDir }
    $packagePath = ""
    $tagLabel = "local"

    if ($LocalPackage) {
        if (-not (Test-Path -LiteralPath $LocalPackage)) { throw "本地压缩包不存在：$LocalPackage" }
        $packagePath = (Resolve-Path -LiteralPath $LocalPackage).Path
        if (-not $packagePath.ToLower().EndsWith(".zip")) {
            throw "本流程统一使用发行版压缩包（.zip），请提供 BiliOrderSong-win64.zip 压缩包。"
        }
        Write-Step "第二步：使用本地发行版压缩包：$packagePath"
    } else {
        Write-Step "正在通过镜像源查询 GitHub 最新 Release（$Repo）..."
        $release = $null
        if ($Tag) {
            $release = Invoke-GitHubApiRequest "/tags/$Tag"
        } else {
            try {
                $release = Invoke-GitHubApiRequest "/latest"
            } catch {
                Write-Step "latest 接口返回不可用，尝试从 Releases 列表获取..."
                $list = Invoke-GitHubApiRequest "?per_page=20"
                $release = $list | Where-Object { -not $_.draft -and -not $_.prerelease } | Select-Object -First 1
            }
        }
        if (-not $release) { throw "未在 GitHub 上找到可用的 Release，请确认仓库已发布新版。" }
        $tagLabel = [string]$release.tag_name
        $safeTag = ($tagLabel -replace '[\\/:*?"<>|]', '_')
        Write-Step ("找到最新发行版：" + $tagLabel)

        $zipAssets = @($release.assets | Where-Object { $_.name.ToLower().EndsWith(".zip") -and $_.name.ToLower() -ne "legacy-updater.zip" })
        if ($zipAssets.Count -eq 0) {
            throw "该 Release 中没有 .zip 发行版压缩包，请前往 $($release.html_url) 手动下载。"
        }
        $asset = $zipAssets | Sort-Object -Property @{ Expression = {
            $n = $_.name.ToLower()
            $score = 0
            if ($n -eq "biliordersong-win64.zip") { $score += 100 }
            if ($n -like "*win64*") { $score += 10 }
            if ($n -like "*win*") { $score += 5 }
            if ($n -like "*source*") { $score -= 50 }
            return $score
        } } -Descending | Select-Object -First 1

        $packagePath = Join-Path $localSaveDir ("BiliOrderSong-win64-" + $safeTag + ".zip")
        Write-Step "第二步：下载发行版压缩包 $($asset.name) 到本地：$packagePath（约 $([math]::Round($asset.size / 1MB, 1)) MB）"
        $expectedSize = if ($null -ne $asset.size) { [int64]$asset.size } else { 0 }
        Invoke-DownloadWithFallback $asset.browser_download_url $packagePath $expectedSize
        Write-Step "发行版压缩包已保存到本地：$packagePath"
    }

    # 第三步：解压并合并覆盖到旧版所在目录
    Write-Step "第三步：正在解压压缩包并合并到 $resolvedTarget ..."
    $unpackDir = Join-Path $workDir "unpacked"
    Expand-ZipSafe $packagePath $unpackDir
    $innerExe = Get-ChildItem -Path $unpackDir -Filter "BiliOrderSong.exe" -File -Recurse | Select-Object -First 1
    if (-not $innerExe) { throw "压缩包内未找到 BiliOrderSong.exe，压缩包格式不正确" }
    $innerRoot = $innerExe.Directory.FullName

    # 若旧目录是单文件便携版，备份旧 Portable EXE 到本地脚本目录，避免用户再次双击旧的便携版
    $legacyPortable = Join-Path $resolvedTarget "BiliOrderSong-Portable.exe"
    if (Test-Path -LiteralPath $legacyPortable) {
        $bakDir = Join-Path $localSaveDir ("legacy_backup_" + (Get-Date -Format "yyyyMMdd_HHmmss"))
        New-Item -ItemType Directory -Path $bakDir -Force | Out-Null
        Move-Item -LiteralPath $legacyPortable -Destination (Join-Path $bakDir "BiliOrderSong-Portable.exe") -Force
        Write-Step "旧的单文件便携版已移出并备份到：$bakDir"
    }

    # 先合并主目录文件，再镜像同步 _internal，清理旧版残留的 DLL/pyd 防止依赖冲突
    robocopy $innerRoot $resolvedTarget /E /IS /IT /R:3 /W:1 /XD "_internal" | Out-Null
    if ($LASTEXITCODE -gt 7) { throw "合并主目录文件失败（robocopy 代码 $LASTEXITCODE）" }

    $innerSrcInternal = Join-Path $innerRoot "_internal"
    $innerDstInternal = Join-Path $resolvedTarget "_internal"
    if (Test-Path -LiteralPath $innerSrcInternal) {
        robocopy $innerSrcInternal $innerDstInternal /MIR /R:3 /W:1 | Out-Null
        if ($LASTEXITCODE -gt 7) { throw "同步 _internal 运行库失败（robocopy 代码 $LASTEXITCODE）" }
    }
    elseif (Test-Path -LiteralPath (Join-Path $innerDstInternal "python312.dll")) {
        Remove-Item -LiteralPath $innerDstInternal -Recurse -Force -ErrorAction SilentlyContinue
        Write-Step "已清理旧版 Python 运行库残留目录 _internal"
    }

    $mergedExe = Join-Path $resolvedTarget "BiliOrderSong.exe"
    if (-not (Test-PeFile $mergedExe)) { throw "合并后未找到有效的 BiliOrderSong.exe" }

    Repair-Shortcuts $resolvedTarget $mergedExe

    Write-Step "升级完成！程序已合并更新到最新发行版并支持「关于软件」自动更新（登录状态与配置保持不变）。" -ForegroundColor Green
    Write-Host "升级日志保存在：$logFile"
    Write-Host "新版主程序路径：$mergedExe"
    if (-not $NoRestart) {
        Start-Process -FilePath $mergedExe -WorkingDirectory $resolvedTarget
        Write-Step "已重新启动软件。"
    }
} catch {
    $exitCode = 1
    Write-Host ("[升级失败] " + $_.Exception.Message) -ForegroundColor Red
    Write-Host "日志文件：$logFile"
} finally {
    if (Test-Path -LiteralPath $workDir) {
        Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    Stop-Transcript -ErrorAction SilentlyContinue | Out-Null
}

exit $exitCode

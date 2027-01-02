# .NET 10 打包脚本：构建便携版（自包含单文件）与完整版（文件夹 zip）
param(
    [switch]$SkipTest,
    [string]$Configuration = "Release"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "==> dotnet test" -ForegroundColor Cyan
if (-not $SkipTest) {
    dotnet test tests/BiliOrderSong.Tests/BiliOrderSong.Tests.csproj -c $Configuration
    if ($LASTEXITCODE -ne 0) { throw "dotnet test 失败" }
}

$publishDir = Join-Path $root "out/publish"
if (Test-Path "dist") { Remove-Item "dist" -Recurse -Force -ErrorAction SilentlyContinue }
if (Test-Path $publishDir) { Remove-Item $publishDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path "dist", $publishDir | Out-Null

Write-Host "==> 发布便携版 (SingleFile self-contained)" -ForegroundColor Cyan
$portableOut = Join-Path $publishDir "portable"
dotnet publish src/BiliOrderSong/BiliOrderSong.csproj -c $Configuration -r win-x64 --self-contained true `
    -p:PublishSingleFile=true -p:EnableCompressionInSingleFile=true `
    -p:IncludeNativeLibrariesForSelfExtract=true `
    -p:DebugType=none -p:DebugSymbols=false `
    -o $portableOut
if ($LASTEXITCODE -ne 0) { throw "便携版发布失败" }
Copy-Item (Join-Path $portableOut "BiliOrderSong.exe") (Join-Path $root "dist/BiliOrderSong-Portable.exe") -Force

Write-Host "==> 发布完整版 (Folder self-contained)" -ForegroundColor Cyan
$folderOut = Join-Path $publishDir "folder"
dotnet publish src/BiliOrderSong/BiliOrderSong.csproj -c $Configuration -r win-x64 --self-contained true `
    -p:PublishSingleFile=false -p:DebugType=none -p:DebugSymbols=false `
    -o $folderOut
if ($LASTEXITCODE -ne 0) { throw "完整版发布失败" }

foreach ($doc in @("快速使用说明.txt", "进阶使用说明.md")) {
    if (Test-Path $doc) { Copy-Item $doc $folderOut -Force }
}

Write-Host "==> 发布独立更新程序 (BiliOrderSongUpdater.exe)" -ForegroundColor Cyan
$updaterOut = Join-Path $publishDir "updater"
dotnet publish src/BiliOrderSongUpdater/BiliOrderSongUpdater.csproj -c $Configuration -r win-x64 --self-contained true `
    -p:PublishSingleFile=true -p:EnableCompressionInSingleFile=true `
    -p:IncludeNativeLibrariesForSelfExtract=true `
    -p:DebugType=none -p:DebugSymbols=false `
    -o $updaterOut
if ($LASTEXITCODE -ne 0) { throw "更新程序发布失败" }
Copy-Item (Join-Path $updaterOut "BiliOrderSongUpdater.exe") (Join-Path $root "dist/BiliOrderSongUpdater.exe") -Force

$zipPath = Join-Path $root "dist/BiliOrderSong-win64.zip"
$pyCode = @"
import os, zipfile
src, dst = r'''$folderOut''', r'''$zipPath'''
with zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    for name in sorted(os.listdir(src)):
        p = os.path.join(src, name)
        if os.path.isfile(p):
            zi = zipfile.ZipInfo(name)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            zi.flag_bits |= 0x800
            with open(p, 'rb') as f:
                z.writestr(zi, f.read(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
"@
$pyScript = Join-Path $env:TEMP ("bos_zip_" + [Guid]::NewGuid().ToString("N").Substring(0, 8) + ".py")
[System.IO.File]::WriteAllText($pyScript, $pyCode, (New-Object System.Text.UTF8Encoding $false))
try {
    python $pyScript
    if ($LASTEXITCODE -ne 0) { throw "创建 zip 失败" }
} finally {
    Remove-Item -LiteralPath $pyScript -Force -ErrorAction SilentlyContinue
}
Copy-Item $folderOut (Join-Path $root "dist/BiliOrderSong") -Recurse -Force
foreach ($doc in @("快速使用说明.txt", "进阶使用说明.md")) {
    if (Test-Path $doc) { Copy-Item $doc "dist" -Force }
}

$versionCode = (Select-String -Path "src/BiliOrderSong.Core/Models/AppVersion.cs" -Pattern 'VersionCode\s*=\s*(\d+)').Matches[0].Groups[1].Value
$versionText = (Select-String -Path "src/BiliOrderSong.Core/Models/AppVersion.cs" -Pattern 'Version\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
@{
    versionName = $versionText
    versionCode = [int]$versionCode
} | ConvertTo-Json | ForEach-Object { [System.IO.File]::WriteAllText((Join-Path $root "dist/version.json"), $_, (New-Object System.Text.UTF8Encoding $false)) }

Write-Host "==> 自检运行 (--offscreen-test)" -ForegroundColor Cyan
foreach ($exe in @("dist/BiliOrderSong-Portable.exe", "dist/BiliOrderSong/BiliOrderSong.exe")) {
    $proc = Start-Process -FilePath $exe -ArgumentList "--offscreen-test" -PassThru
    if (-not $proc.WaitForExit(40000)) { $proc.Kill(); throw "$exe --offscreen-test 超时" }
    if ($proc.ExitCode -ne 0) { throw "$exe --offscreen-test 失败，退出码 $($proc.ExitCode)" }
    Write-Host "  $exe 自检通过" -ForegroundColor Green
}

Get-ChildItem "dist/BiliOrderSong-Portable.exe", "dist/BiliOrderSong-win64.zip", "dist/version.json" | Select-Object Name, @{N="MB";E={[math]::Round($_.Length/1MB,2)}}

$upProc = Start-Process -FilePath "dist/BiliOrderSongUpdater.exe" -ArgumentList "--selftest" -PassThru
if (-not $upProc.WaitForExit(20000)) { $upProc.Kill(); throw "BiliOrderSongUpdater --selftest 超时" }
if ($upProc.ExitCode -ne 0) { throw "BiliOrderSongUpdater --selftest 失败，退出码 $($upProc.ExitCode)" }
Write-Host "  dist/BiliOrderSongUpdater.exe 自检通过" -ForegroundColor Green

$iscc = Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"
if (-not (Test-Path $iscc)) {
    foreach ($c in @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe")) {
        if (Test-Path $c) { $iscc = $c; break }
    }
}
if (Test-Path $iscc) {
    Write-Host "==> 构建标准安装程序 (Inno Setup)" -ForegroundColor Cyan
    & $iscc (Join-Path $root "installer\BiliOrderSong.iss") | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup 安装包构建失败" }
    Write-Host "  dist\BiliOrderSong-Setup-$versionText.exe 构建完成" -ForegroundColor Green
} else {
    Write-Host "未安装 Inno Setup 6，跳过标准安装包构建（可执行 winget install JRSoftware.InnoSetup）" -ForegroundColor Yellow
}

Get-ChildItem "dist/BiliOrderSong-Portable.exe", "dist/BiliOrderSong-win64.zip", "dist/BiliOrderSongUpdater.exe", "dist/version.json"

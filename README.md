# B站直播弹幕点歌助手

基于 .NET 10 与 C# WPF 开发的桌面弹幕点歌工具（原生 GUI，非 WebUI）。支持网易云音乐和 B 站扫码登录、网易云歌曲与 B 站视频（仅音频）点歌、空闲歌单自动播放，并内置 OBS 透明叠加层。

开源仓库：https://github.com/amaneyunomi/bilibili-diangeji

## 功能

- 网易云扫码登录：Cookie 本地保存并自动恢复，兼容旧版配置与登录状态；默认不上传播放记录，不计入网易云「最近播放」。
- 网易云点歌：支持歌名搜索、纯 song ID（如 `3675689365`）和完整歌曲链接（如 `https://music.163.com/song?id=3675689365`）。
- B 站扫码登录与视频点播：默认网页扫码直连弹幕服务器，开放平台密钥作为备选；发送 `点播 BV号` 仅播放音轨，不渲染视频画面。
- 指令前缀：所有点歌请求必须带前缀（默认 `点歌` 和 `点播`），裸歌名、裸 ID 或裸链接不触发。
- 播放控制：支持切歌、暂停、继续、音量调节，以及空闲歌单的顺序播放或随机播放。
- 弹幕与 OBS 叠加层：桌面弹幕预览、多条件筛选、弹幕样式与显示时长设置；OBS 浏览器源使用透明背景叠加层并支持歌词、封面与弹幕推送。
- 自动更新：从 GitHub Release 的 `version.json` 读取 `versionCode` 比较版本，更新说明取自 Release Note；支持切换 GitHub 镜像源（默认「自动选择」），可多线程分片加速下载。

## 弹幕指令

| 指令示例 | 说明 |
| --- | --- |
| `点歌 海阔天空` | 按歌名点网易云歌曲 |
| `点歌 3675689365` | 按网易云 song ID 点歌 |
| `点歌 https://music.163.com/song?id=3675689365` | 按网易云歌曲链接点歌 |
| `点播 BV17x411w7KC` | 点播 B 站视频（仅播放音频） |
| `切歌` / `暂停` / `播放` | 播放控制 |

## 安装与运行

Windows 10/11 x64 用户可在 GitHub Releases 下载：

- `BiliOrderSong-Portable.exe`：单文件便携版，直接运行。
- `BiliOrderSong-win64.zip`：完整版压缩包，解压后运行 `BiliOrderSong.exe`。
- `BiliOrderSong-Setup-1.0.5.exe`：标准 Windows 安装程序（简体中文向导，支持选择安装目录、桌面快捷方式、开始菜单和卸载程序，默认安装到当前用户的 `Programs` 目录无需管理员权限）。

配置文件和登录会话保存在 `%APPDATA%\BiliOrderSong`（可用环境变量 `BILI_ORDER_DATA_DIR` 覆盖），升级覆盖程序目录不会丢失配置和登录状态。

## 从源码构建

需要安装 .NET 10 SDK。

```powershell
dotnet restore BiliOrderSong.slnx
dotnet test tests/BiliOrderSong.Tests/BiliOrderSong.Tests.csproj
dotnet run --project src/BiliOrderSong/BiliOrderSong.csproj
```

打包便携版与完整版（输出到 `dist/`，并生成 `version.json`）：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/build_dotnet.ps1
```

也可直接双击 `build_exe.bat`。

## 目录结构

- `src/BiliOrderSong.Core`：核心逻辑，包括网易云与 B 站接口、扫码登录、音频解码播放、点歌队列、OBS 本地服务、自动更新。
- `src/BiliOrderSong`：WPF 桌面界面与窗口。
- `tests/BiliOrderSong.Tests`：xUnit 单元测试与接口集成测试。
- `scripts/build_dotnet.ps1`：发布脚本。
- `.github/workflows/build.yml`：GitHub Actions 自动构建与 Release 上传流程。

## 版本与发布规则

版本号和版本代码定义在 `src/BiliOrderSong.Core/Models/AppVersion.cs`：

- `Version`：展示给用户的版本号（如 `1.0.3`）。
- `VersionCode`：仅供程序内部比较，不在界面显示，也不写入 Release Note。每次发布新版本必须将其加 1。

发布流程：

1. 递增 `AppVersion.Version` 与 `AppVersion.VersionCode`。
2. 创建并推送对应 tag（如 `v1.0.3`），GitHub Actions 会自动测试、构建并把 `BiliOrderSong-Portable.exe`、`BiliOrderSong-win64.zip`、`version.json` 上传到同名 Release。
3. Release Note 正文只写更新说明；客户端优先读取 Release 附件 `version.json` 中的 `versionCode` 判断是否有新版本。

## 旧版本升级

支持自动更新的旧版客户端会在检查更新时发现 `versionCode` 更高的新版本，下载 zip 或便携 exe 后自动关闭程序、合并文件并重启，旧 Python 运行库目录 `_internal` 会被自动清理。

不支持自动更新的 Python 旧版，使用独立更新程序 `BiliOrderSongUpdater.exe` 升级到当前最新的 .NET 10 架构（无需 PowerShell、批处理或 Python 环境）：

1. 从最新 Release 的附件中单独下载 `BiliOrderSongUpdater.exe`（它是一次性升级工具，不占主程序压缩包体积）。
2. 双击运行，程序会自动查找旧版安装目录；若未找到可点击「浏览」手动选择包含旧 `BiliOrderSong.exe` 或 `BiliOrderSong-Portable.exe` 的目录。
3. 点击「开始升级」：更新程序会自动关闭正在运行的旧程序，通过当前选择的更新源下载最新 Release 压缩包并合并覆盖到旧目录，清理旧 Python `_internal` 运行库，备份旧单文件便携版，更新快捷方式后自动启动新版。
4. 配置与登录状态（保存在 `%APPDATA%\BiliOrderSong`）完全不受影响。

命令行静默用法：`BiliOrderSongUpdater.exe --silent --dir "D:\旧版目录" --mirror "自动选择" [--norestart]`。


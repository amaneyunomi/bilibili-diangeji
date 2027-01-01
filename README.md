# B站直播弹幕点歌助手

一个基于 Python + PySide6 的桌面弹幕点歌工具（原生 GUI，非 WebUI）。支持网易云音乐和 B 站扫码登录、网易云歌曲与 B 站视频（仅音频）点歌、空闲歌单自动播放，并内置 OBS 浏览器源透明叠加层。


开源仓库：https://github.com/amaneyunomi/bilibili-diangeji

## 功能概览

- 桌面原生 GUI：播放控制、点歌队列、手动点歌、模拟弹幕测试、运行日志、黑名单与点歌历史均在桌面窗口内完成。
- 网易云扫码登录：使用网易云音乐 App 扫码登录，Cookie 本地保存并自动恢复；支持搜索歌名、纯 song ID、完整歌曲链接点歌。
- 不上传播放记录：默认不向网易云上报听歌日志，点歌和空闲歌单不会计入网易云账号的「最近播放」与听歌统计；如需计入可在设置中勾选开启。
- B 站扫码登录：默认通过 B 站 TV 端接口扫码直连弹幕 WebSocket，无需申请开放平台密钥；登录主播本人且房间号留空时自动获取直播间号并赋予管理员权限。同时保留 B 站开放平台密钥作为备选接入方式。
- B 站视频点播（仅音频）：发送 `点播 BV号` 即可后台解析并下载音轨播放，不渲染视频画面，音轨自动本地缓存。
- 空闲歌单与插队：无人点歌时循环播放指定网易云歌单，观众点歌自动插队优先播放。
- 歌词同步与叠加层：内置本地 HTTP + SSE 服务，向 OBS 浏览器源实时推送封面、标题、点歌人、进度、歌词和提示气泡。
- 关于软件与自动更新：左侧「关于软件」页声明开源仓库并提供快捷链接，支持从 GitHub Releases 检查更新、下载更新包并自动完成替换与重启。
- 多更新源切换：支持 GitHub 官方直连及多个常用 GitHub 下载加速镜像（参考 [GitHub 镜像站指南](https://freevaults.com/github-mirror-daily-updates/)），默认「自动选择」会在直连失败时自动尝试可用镜像。

## 弹幕指令

所有点歌请求都必须带指令前缀，裸 ID、裸链接或裸 BV 号不会触发点播。指令词均可在设置页自定义。

| 指令示例 | 说明 |
| --- | --- |
| `点歌 海阔天空` | 按歌名搜索点网易云歌曲 |
| `点歌 3675689365` | 按网易云 song ID 精确点歌 |
| `点歌 https://music.163.com/song?id=3675689365` | 按网易云歌曲链接点歌 |
| `点播 BV17x411w7KC` | 点播 B 站视频（只播音频，可接 BV 号、`BV号 p=2` 或链接） |
| `切歌` | 点歌人本人、管理员可切；空闲歌单时任何人可切（非管理员 4 秒内重复发送只生效一次） |
| `暂停` / `播放` | 点歌人本人或管理员暂停 / 继续播放 |

## 快速开始

### 直接使用 EXE

在 `dist/` 目录下任选一种方式运行（Windows 10/11 x64）：
- `dist/BiliOrderSong-Portable.exe`：单文件便携版，直接双击运行。
- `dist/BiliOrderSong-win64.zip`：文件夹压缩版，解压后运行其中的 `BiliOrderSong.exe`。

### 源码运行

要求 Python 3.10+（推荐 3.12）。注意项目锁定 `PySide6==6.8.3`，因为新版 PySide6 已移除 `QtMultimedia`。

```bash
python -m pip install -r requirements.txt
python main.py
```

也可双击 `install_deps.bat` 安装依赖、`run.bat` 启动。

### 基本配置流程

1. 登录网易云：进入「网易云音乐」页，点击「网易云扫码登录」并用网易云音乐 App 扫码确认。黑胶 VIP 歌曲需登录账号本身具备 VIP 权限；无版权或仅提供试听的歌曲会自动跳过。
2. 连接弹幕：进入「弹幕与点歌设置」页，选择「扫码账号直连」，点击「B站扫码登录」用手机哔哩哔哩 App 扫码确认。主播本人可留空房间号，直接点击「保存并连接弹幕」。
3. 管理员设置：登录的 B 站账号本人自动拥有管理员权限；如需房管协助切歌，在「管理员 UID」中填入对应 UID。

## 发布新版本与自动更新版本号规则

软件判断是否为最新版本时，**优先按 `versionCode`（整数，每次发布递增 1）比较**：远端 `versionCode` 大于本地 `app/version.py` 中的 `VERSION_CODE` 才判定有新版本；`versionCode` 相同或更小时，即使 tag 字符串更大也不视为新版本。仅当 Release 未提供 `versionCode` 时，才回退比较 tag 语义化版本号。

发布流程：
1. 运行 `python scripts/bump_version.py --patch` 自动递增 `VERSION_CODE`（并更新版本展示号），打包并上传 `dist/BiliOrderSong-Portable.exe`（正确文件名为 `BiliOrderSong-Portable.exe`）与 `dist/BiliOrderSong-win64.zip` 到 GitHub Release。
2. **更新说明直接写 GitHub Release 正文（Release Note）**，软件会自动获取并展示给用户，不要在 Release Note 里放 `versionCode`。
3. **版本代码通过 Release 附件 `version.json` 提供**：在 Release 附件中上传 `version.json`，内容如 `{"versionName": "1.0.2", "versionCode": 3}`（软件只从该附件或 tag 中读取 `versionCode` 判断是否为最新版本）。

## 旧版本升级到支持自动更新

没有内置「关于软件 / 自动更新」功能的旧版，可用 `scripts/update_legacy.ps1`（或双击 `scripts/update_legacy.bat`）直接升级到最新 Release：

1. 把 `scripts/update_legacy.ps1` 和 `scripts/update_legacy.bat` 放到旧版 EXE 所在文件夹（或者放在任意位置后手动选择旧版目录）。
2. 双击 `update_legacy.bat`（无需安装 Python），脚本会**先关闭正在运行的点歌程序**，再通过 GitHub 镜像源从最新 Release 下载发行版压缩包（`BiliOrderSong-win64.zip`）保存到本地，解压合并到旧版目录并自动重启软件（若旧版是单文件便携版，旧 `BiliOrderSong-Portable.exe` 会自动备份移出，新版入口为同目录下的 `BiliOrderSong.exe`）。
   - 若直连 GitHub 网络不稳定，可附加 `-Mirror "自动选择"`（默认）或 `-Mirror "https://ghproxy.net/"` 等镜像前缀指定加速源。
3. 登录状态、直播间配置和歌单保存在 `%APPDATA%\BiliOrderSong`（或旧版配置目录），不受覆盖升级影响。
4. 若网络无法直连 GitHub，也可先通过镜像站手动下载好 `BiliOrderSong-win64.zip` 压缩包，再运行（`-TargetDir` 指定要合并到的旧版目录）：

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/update_legacy.ps1 -TargetDir "D:\Tools\BiliOrderSong" -LocalPackage "D:\Downloads\BiliOrderSong-win64.zip"
   ```

## 在 OBS 中接入

本程序不是 OBS 原生插件，无需复制文件到 `obs-plugins` 目录，通过浏览器源和桌面音频配合工作：

1. 保持本程序运行并连接弹幕，在程序顶部点击「复制 OBS 地址」（默认 `http://127.0.0.1:8000/overlay`）。
2. 打开 OBS，在「来源」面板点击 `+`，选择「浏览器」（Browser Source）。
3. 不要勾选「本地文件」，在 URL 栏粘贴刚才复制的地址，宽度和高度建议设为 `420` 与 `860`，点击确定。
4. 叠加层背景本身透明；音乐由程序直接输出到扬声器，OBS 通过「桌面音频」正常采集即可（请勿静音桌面音频）。
5. 若浏览器源不刷新，可在 OBS 中右键该浏览器源选择「刷新当前源」。

## 打包为 EXE

需先安装 PyInstaller（`python -m pip install pyinstaller`）。可双击 `build_exe.bat` 一键构建两种版本，或分别执行：

```bash
# 单文件便携版 -> dist/BiliOrderSong-Portable.exe
python -m PyInstaller --noconfirm --clean BiliOrderSong-OneFile.spec

# 文件夹版 -> dist/BiliOrderSong/BiliOrderSong.exe
python -m PyInstaller --noconfirm --clean BiliOrderSong.spec
```

### GitHub Actions 自动构建

仓库已配置 `.github/workflows/build.yml`：

- 每次推送到 `main` 分支或提交 Pull Request 时自动触发：运行全部单元测试 → 打包便携版与文件夹版 EXE → 运行 `--offscreen-test` 自检 → 将 `BiliOrderSong-Portable.exe`、`BiliOrderSong-win64.zip` 和 `legacy-updater.zip` 上传为 Actions Artifacts（保留 14 天）。
- 推送以 `v` 开头的标签（如 `v1.0.2`）时，除构建外还会自动在对应 Release 中上传上述三个附件（同名覆盖），方便直接作为自动更新的下载源。
- 也可在 GitHub 网页的「Actions → 自动构建 → Run workflow」手动触发构建。

## 数据目录

- 源码运行：保存在项目根目录 `data/`。
- EXE 运行：保存在 `%APPDATA%\BiliOrderSong\`。
- 可通过环境变量 `BILI_ORDER_DATA_DIR` 自定义存储目录。
- 目录内的 `netease_session.json` 和 `bili_session.json` 是账号登录凭证，请勿泄露给他人。

## 目录结构

```text
main.py                    入口（含单实例锁、Qt 媒体后端配置）
app/config.py              配置模型与持久化
app/core/queue.py          点歌队列与规则校验
app/core/player.py         QMediaPlayer 音频播放封装
app/core/service.py        指令解析、队列调度、空闲歌单与歌词同步
app/netease/              网易云加密、NCBL 日志与 API 客户端
app/bilibili/              B 站扫码登录、WBI 签名、弹幕协议与视频音轨解析
app/obs/                   本地 HTTP + SSE 服务与透明叠加层页面
app/gui/                   PySide6 主窗口、页面与扫码对话框
tests/                     pytest 测试用例
```

## 运行测试

```bash
python -m pytest tests/ -q
```

## 参考与声明

- 功能参考：[bilibili-ordersong-plugin](https://github.com/git-xiaoan/bilibili-ordersong-plugin)
- 网易云扫码登录与加密参考：[cloudy](https://github.com/nya-owo/cloudy)（AGPL-3.0）及其插件 [cloudy-netease](https://github.com/nya-owo/cloudy-netease)
- B 站扫码登录参考：[PiliPlus](https://github.com/bggRGjQaUbCoE/PiliPlus)

本项目仅供学习与技术交流，与哔哩哔哩、网易云音乐官方无关，音乐版权归各权利人所有。新用户请先阅读 `快速使用说明.txt`，详细功能说明、常见问题与进阶配置请阅读 `进阶使用说明.md`。

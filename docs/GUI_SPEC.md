# PySide6 原生桌面 GUI 开发规格（Wave 2 GUI 子代理严格遵循）

## 总要求
- **必须是真正的原生桌面 GUI（PySide6 `QtWidgets`），绝对禁止主界面用 WebView / QWebEngine / HTML 网页（WebUI）**！
- 所有联网操作（扫码轮询、搜索、检查登录态、歌单加载等）必须异步执行（可用 `QThread` 或 `concurrent.futures.ThreadPoolExecutor` + `Signal` 回主线程，或调用 `OrderSongService` 已提供的异步接口），**严禁在主线程调用阻塞网络请求导致界面卡死**。
- 界面全部中文，美观现代（QSS 深色主题，网易云红 `#ec4141` 点缀，圆角按钮、卡片化分组，清晰的状态徽标）。
- 文件范围：`app/gui/main_window.py`（`MainWindow`）、`app/gui/` 下其他辅助文件（如 `qr_dialog.py`、`settings_page.py`、`styles.py`、`widgets.py` 等，自行组织）。
- 入口 `main.py` 已经写好，调用方式：
  ```python
  from app.gui.main_window import MainWindow
  window = MainWindow()   # 无参构造
  window.show()
  ```
  关闭窗口时必须安全停止服务（`closeEvent` 调用 `self.service.stop()`，并处理后台线程清理，避免退出时崩溃或卡死）。

## `MainWindow` 必须对接的核心服务接口（已实现，不要修改）
`from app.core.service import OrderSongService`
`from app.config import AppConfig, ConfigStore`

构造时创建 `self.store = ConfigStore()` 和 `self.service = OrderSongService(store=self.store, parent=self)`（`OrderSongService` 默认会自己创建 `ConfigStore` 和 `NeteaseClient`，传入同一个 `store` 保持一致）。
`service` 提供：
- Qt 信号（主线程发射）：
  - `queueChanged(list)` -> `list[OrderItem]`（点歌等待队列）
  - `nowPlayingChanged(object)` -> `OrderItem | None`（当前播放项，`item.song.name`、`item.song.artist`、`item.song.duration`、`item.song.cover_url`、`item.song.sid`、`item.uname`、`item.is_idle`）
  - `danmakuStatusChanged(str, str)` -> `(state, detail)`，state 取值 `connecting/connected/reconnecting/disconnected/error`
  - `danmakuMessageReceived(object)` -> `DanmakuMessage`（`uid/uname/msg/is_admin`）
  - `loginStatusChanged(dict)` -> 含 `user_id/nickname/avatar_url/logged_in` 或 `{"logged_in": False}`
  - `noticeEmitted(str, str)` -> `(text, level)`，`level` 为 `info/success/warn/error`
  - `logAppended(str)` -> 带时间戳日志字符串
- 方法：
  - `service.start()`（在窗口 `__init__` 末尾或 `showEvent` 首次显示时调用一次）
  - `service.stop()`
  - `service.connect_danmaku()` / `service.disconnect_danmaku()` / `service.danmaku_connected()` / `service.danmaku_state()`
  - `service.handle_danmaku_message(msg: DanmakuMessage)`（弹幕测试与真实弹幕共用入口）
  - `service.manual_order(keyword: str, uid: str = "manual", uname: str = "主播手动点歌")`（手动搜索点歌，自动入队播放）
  - `service.skip_current()` / `service.pause_or_resume()` / `service.pause()` / `service.resume()`
  - `service.remove_queue_item(order_id: str)` / `service.clear_queue()` / `service.refresh_idle_playlist()`
  - `service.obs_overlay_url() -> str` / `service.overlay_url() -> str` / `service.restart_obs()`
  - `service.get_history() -> (users_list, songs_list)`（用户列表项含 `uid, uname, count`，歌曲列表项含 `sid, sname, sartist, count`）
  - `service.add_user_blacklist(uid, uname)` / `service.remove_user_blacklist(uid)`
  - `service.add_song_blacklist(sid, sname)` / `service.remove_song_blacklist(sid)`
  - 属性：`service.store`（`ConfigStore`，`.config: AppConfig`、`.update(**kwargs)`、`.read_json`、`.write_json`、`.data_dir`）、`service.config`、`service.netease`（`NeteaseClient`）、`service.order_queue`、`service.current_item`、`service.player`（`.position_sec() -> float`、`.duration_sec() -> float`、`.is_playing()`、`.is_paused()`）
- 网易云登录客户端 `service.netease`（`app.netease.client.NeteaseClient`）：
  - `get_qr_key() -> str`
  - `get_qr_url(key) -> str`（内容形如 `https://music.163.com/login?codekey=<key>`）
  - `check_qr_login(key) -> dict`：`{"status": "waiting"|"scanned"|"success"|"expired", ...}`；`success` 时有 `"user": {"user_id","nickname","avatar_url"}`
  - `get_account() -> dict | None`（`user_id, nickname, avatar_url`）
  - `is_logged_in() -> bool`
  - `logout() -> None`
- 生成二维码图片：使用已安装的 `qrcode` 库（`qrcode.QRCode(...)` 生成矩阵或 PIL Image），转为 `QPixmap` 显示（**不要把 base64 字符串直接当 QPixmap 用而不验证**，最稳妥是自己用 `qrcode` 渲染矩阵到 `QImage`/`QPixmap` 或 PIL -> `QBuffer` -> `QPixmap.loadFromData`）。二维码下方显示状态文字（「请使用网易云音乐 App 扫码」、「已扫码，请在手机上确认」、登录成功/二维码已过期请刷新等）。

## 主窗口布局建议（默认尺寸 1080x720，最小 960x640）
采用 `QMainWindow` + 左侧 `QListWidget` 导航栏（或顶部 `QTabWidget`）+ 右侧 `QStackedWidget` 多页面，顶部放全局状态栏（网易云账号登录状态、弹幕连接状态、OBS 叠加层地址+一键复制/打开浏览器按钮），底部放状态栏消息。包含以下 5 个页面：

1. **播放与队列（主页）**：
   - 左侧大卡片：当前封面（`service.netease` 或 `QNetworkAccessManager`/`requests` 后台加载 `cover_url` 并缓存，注意请求图片也要在子线程），歌名、歌手、专辑、点歌人（空闲歌单显示「空闲歌单」）、大号进度条与 `mm:ss / mm:ss`（用 500ms QTimer 更新 `service.player.position_sec()`）、控制按钮：`暂停/继续`、`切下一首`、`清空等待队列`。
   - 右侧「点歌等待队列」表格（列：序号、歌名、歌手、点歌人、操作/右键菜单「移除该首」），支持选中后点「移除选中」按钮；表格底部显示队列总数。队列变化时更新，不要每次更新闪烁滚动位置乱跳（无变化不重绘）。
   - 下方或旁边「手动点歌测试」输入框 + 「点歌」按钮（调 `service.manual_order(keyword)`）+「模拟弹幕发送」区域（昵称输入框默认「测试观众」、弹幕内容输入框默认「点歌起风了」、发送按钮调用 `service.handle_danmaku_message(DanmakuMessage(uid="test_123", uname=昵称, msg=内容))`，并在旁边提示支持的指令）。

2. **弹幕指令与连接状态（或合并到主页/日志页）**：
   - 实时弹幕流列表（最近 200 条，滚动显示 `时间 [昵称]: 消息`）、点歌操作通知气泡/日志（`noticeEmitted` 用非模态方式显示或高亮，严禁弹一堆 `QMessageBox` 阻塞！）。
   - 运行日志文本框（`QPlainTextEdit` 只读，连接 `service.logAppended`，最多保留 1000 行）。
   - 显示弹幕连接状态、网易云登录状态、快速连接/断开按钮。

3. **网易云音乐设置（含扫码登录）**：
   - 账号区：显示当前登录状态与昵称（可异步 `service.netease.get_account()` 检查），按钮：「网易云扫码登录」（弹出模态/非模态对话框或内嵌区域，后台线程获取 `get_qr_key()` 并用 `QTimer` 每 2 秒异步调 `check_qr_login(key)` 轮询，状态机处理 waiting/scanned/success/expired，超时 4 分钟自动停止；`success` 后更新界面登录状态、关闭对话框或显示成功信息并触发 `service._check_login_async()` / 发射刷新、并自动 `service.refresh_idle_playlist()`）、「退出登录」（确认后调 `logout()` 并刷新 UI）。
   - 播放音质下拉框（`standard` 标准 / `higher` 较高 / `exhigh` 极高 / `lossless` 无损），对应 `cfg.play_quality`。
   - 空闲歌单 ID 输入框 + 「保存并加载」按钮（保存到 `store.update(idle_playlist_id=...)` 并 `service.refresh_idle_playlist()`），附带说明「无人点歌时自动循环播放该歌单，可粘贴网易云歌单链接或纯数字 ID（自动提取数字 ID）」。注意支持粘贴 `https://music.163.com/playlist?id=123456` 自动正则提取 `id=`。

4. **点歌与弹幕设置**：
   - B站开放平台配置分组：`access_key_id`（项目密钥 ID）、`access_key_secred`（密钥 Secret，密码显示+眼睛切换或明文可切换）、`app_id`（默认 1711708120386，整数输入框 `QSpinBox` 范围要够大如 1 到 999999999999999，建议用 `QLineEdit` 或 `QDoubleSpinBox` 精度不够！**强烈建议 `app_id` 用 `QLineEdit` 并校验纯数字**，因为 1711708120386 超过 32 位 int 上限 2147483647，`QSpinBox` 默认上限装不下！）、`room_code`（主播身份码）、`admin_uids`（管理员 UID 列表，逗号或空格分隔，存为 `list[str]`）、「保存并连接弹幕」按钮（保存后调 `service.connect_danmaku()`）与「断开弹幕」按钮。附获取说明文字（B站直播创作者服务中心 https://open-live.bilibili.com/open-manage ，身份码在开播设置页复制）。
   - 点歌规则分组：`user_max_order`（单人最多同时点歌数，`QSpinBox` 1-100）、`global_max_order`（全局限时最大队列数 1-500）、`order_max_duration`（歌曲时长上限秒数，0 为不限，`QSpinBox` 0-7200，步长 30）、`over_limit_skip`（超时限播秒数，0 为不启用，`QSpinBox` 0-7200，说明「允许点播但最多只播放 N 秒就自动切下一首；若 `order_max_duration` 已大于 0，超长歌曲会在点歌时直接被拒绝」。要允许超时长歌曲限播时把 `order_max_duration` 设为 0 并配置本项）。附带简洁清晰的说明标签。
   - 自定义指令分组：点歌指令（默认「点歌」）、切歌指令（默认「切歌」）、暂停指令（默认「暂停」）、继续指令（默认「播放」），保存按钮（调 `store.update(...)`）。
   - 权限规则说明：观众切歌只能切自己的歌（空闲歌单时大家可切下一首，管理员可切任何歌）；暂停/播放同理。

5. **黑名单与历史记录 / OBS 设置**（可以独立一个「黑名单与历史」页 + OBS 卡片放在设置或主页顶部）：
   - 用户黑名单：表格（UID、昵称）+「手动添加用户黑名单（UID、昵称）」+「移除选中」。
   - 歌曲黑名单：表格（SID、歌名）+「手动添加歌曲黑名单（歌曲ID、歌名）」+「移除选中」；历史点歌歌曲列表右键「加入黑名单」。
   - 历史点歌用户（昵称、UID、次数）与历史点歌歌曲（歌名、歌手、次数）两个只读表格，带「刷新」按钮，历史用户支持选中后「加入黑名单」。
   - OBS 叠加层卡片：显示 `service.obs_overlay_url()`（只读输入框 + 「复制地址」+「在浏览器中预览」`QDesktopServices.openUrl` + 「复制 OBS 使用说明」），OBS 开关 `obs_enabled`、端口 `obs_port`（`QSpinBox` 1024-65535）、最大显示条数 `overlay_max_items`（1-20）及「应用并重启 OBS 服务」按钮（`store.update(...)` 后 `service.restart_obs()`）。说明如何在 OBS 添加浏览器源（URL 填该地址，宽 420 高 860，勾选透明背景或页面已默认透明）。

## 稳定性细节
- 所有 `QThreadPool`/`ThreadPoolExecutor` 提交的任务在窗口关闭时尽量取消或忽略结果（`self._closing` 标志保护），避免程序退出时访问已销毁的 `QLabel`/`QWidget` 报 `RuntimeError: wrapped C/C++ object ... has been deleted`（回调里用 `shiboken6.isValid(widget)` 或 try/except RuntimeError 保护）。
- `closeEvent` 中：停止所有 UI 定时器、标记关闭标志、调用 `self.service.stop()`、接受关闭事件。确保退出耗时 < 3 秒。
- 不要弹出模态 `QMessageBox` 报告正常的点歌失败或网络失败（会卡住无人值守直播）；改用页面内状态标签/日志区/通知栏展示。只有「退出登录」等危险确认操作可用确认框。


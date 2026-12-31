# 模块接口契约（所有开发代理必须严格遵守）

项目根目录：`E:\project\bilidgj`（Windows，Python 3.12）。
技术栈：**PySide6 6.8.3（原生 GUI，禁止 WebUI 作为主界面）+ requests + pycryptodome + qrcode + brotli + websocket-client / websockets**。
所有注释、日志与 UI 文案优先使用中文。禁止在模块导入时启动网络请求或阻塞主线程。不要执行 `git commit` / `git checkout` 等 Git 写操作。

## 已存在的基础模块（只读，不要修改）

### `app/models.py`
- `SongInfo(sid: str, name: str, artist: str, duration: float, album: str = "", cover_url: str = "", platform: str = "wy")`：`.to_dict()` / `SongInfo.from_dict(d)`
- `OrderItem(song: SongInfo, uid: str, uname: str, order_id: str, created_at: float)`：`.is_idle`（`uid == "0"`），`.to_dict()` / `OrderItem.from_dict(d)`
- `DanmakuMessage(uid: str, uname: str, msg: str, is_admin: bool = False, timestamp: float)` / `.to_dict()`

### `app/config.py`
- `AppConfig` 字段：`access_key_id`, `access_key_secred`, `app_id` (1711708120386), `room_code`, `admin_uids: list[str]`, `user_max_order: int=3`, `global_max_order: int=20`, `order_max_duration: int=600`（秒，0 为不限）, `over_limit_skip: int=0`（秒，>0 时播放到该秒数自动切歌）, `command_order="点歌"`, `command_skip="切歌"`, `command_pause="暂停"`, `command_resume="播放"`, `idle_playlist_id=""`, `play_quality="standard"`, `volume=80`, `user_blacklist: list[dict]`（`{"uid":..., "uname":...}`）, `song_blacklist: list[dict]`（`{"sid":..., "sname":...}`）, `obs_host="127.0.0.1"`, `obs_port=8000`, `obs_enabled=True`, `overlay_max_items=8`
- `ConfigStore(data_dir=None)`：`.data_dir: Path`, `.config_path`, `.config: AppConfig`, `.load()`, `.save(cfg=None)`, `.update(**changes)`, `.read_json(filename, default=None)` / `.write_json(filename, obj)`。环境变量 `BILI_ORDER_DATA_DIR` 可重定向数据目录（测试务必用 tmp_path 或该环境变量隔离）。

### `app/core/queue.py`
- `OrderQueue(config_provider: Callable[[], AppConfig])`：`.snapshot()`, `.to_list()`, `.peek()`, `len(q)`, `.add(song, uid, uname, is_idle=False) -> (OrderItem|None, reason: str)`, `.pop_next()`, `.remove_order(order_id)`, `.remove_user_song(uid, keyword="")`, `.clear()`。

---

## Agent A：网易云音乐模块 `app/netease/`（负责人：netease_client）

暴露 `app/netease/client.py` 中的 `NeteaseClient`（同步方法，供后台线程调用；不要在方法内触碰 Qt 控件）：

```python
class NeteaseClient:
    def __init__(self, store: ConfigStore | None = None, cookie_path: Path | str | None = None): ...
    def get_qr_key(self) -> str: ...                  # unikey，失败抛 NeteaseError
    def get_qr_url(self, key: str) -> str: ...        # https://music.163.com/login?codekey=<key>
    def check_qr_login(self, key: str) -> dict: ...
        # {"status": "waiting"} -> 801
        # {"status": "scanned", "nickname": str, "avatar": str} -> 802
        # {"status": "success", "user": {"user_id","nickname","avatar_url"}, "cookie": "..."} -> 803（已保存cookie）
        # {"status": "expired"} -> 800
    def get_account(self) -> dict | None: ...         # {"user_id": str, "nickname": str, "avatar_url": str} 或 None
    def is_logged_in(self) -> bool: ...
    def logout(self) -> None: ...
    def search_song(self, keyword: str, limit: int = 5) -> list[SongInfo]: ...
    def get_song_url(self, song_id: str | int, level: str | None = None) -> str | None: ...
    def get_playlist_tracks(self, playlist_id: str | int, limit: int = 200) -> list[SongInfo]: ...
    def get_song_detail(self, song_ids: list[str | int]) -> list[SongInfo]: ...
```

- 异常：`NeteaseError(Exception)`（带 `.code: int | None`），`from app.netease.client import NeteaseClient, NeteaseError` 可用。
- 加密（参考 Cloudy `netease` 插件）：
  - `SITE = "https://music.163.com"`，`EAPI = "https://interfacepc.music.163.com"`，`EAPI_KEY = "e82ckenh8dichen8"`
  - EAPI：AES-128-ECB + PKCS7，hex **大写**；`text` 为紧凑 JSON（含 `header`、`e_r: False`）；`digest = md5(f"nobody{path}use{text}md5forencrypt")`；`plain = f"{path}-36cd479b6b5-{text}-36cd479b6b5-{digest}"`；POST `EAPI + path.replace("/api/", "/eapi/")`，body `params=<hex>`，header 带 `os="pc"`, `appver="3.1.17.204416"`, `deviceId`（持久化 52 位大写 HEX）, `requestId` 等。
  - WEAPI：双层 AES-128-CBC key=`0CoJUm6Qyw8W8jud` iv=`0102030405060708`；RSA modulus `0xe0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725152b3ab17a876aea8a5aa76d2e417629ec4ee341f56135fccf695280104e0312ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7`，e=65537，反转 16 字节随机 key 的 hex 转整数模幂，结果 pad 到 256 位 hex；POST `SITE + path.replace("/api/", "/weapi/")?csrf_token=...`，form `params` + `encSecKey`。
  - 接口：
    - 扫码 key：`eapi("/api/login/qrcode/unikey", {"type": 3})`，失败回退 weapi `/api/login/qrcode/unikey`（`{"type": 3}`）。
    - 扫码检查：`eapi("/api/login/qrcode/client/login", {"key": key, "type": 3})`，允许 `[800,801,802,803]`；803 时从 `Set-Cookie`（多个响应头，用 `resp.headers.get_all("Set-Cookie")` 或 `resp.raw.headers.getlist("Set-Cookie")` 或 `resp.cookies`）提取 `MUSIC_U`、`__csrf`、`NMTID` 等保存；兼容响应 JSON 的 `cookie` 字段字符串。
    - 账号信息：web GET `/api/nuser/account/get` 或 POST `/api/user/account`，profile 中 `userId/nickname/avatarUrl`；没有 profile 说明未登录返回 None。
    - 搜索：web POST `/api/cloudsearch/pc`（`s=keyword, type=1, limit, offset=0, total=True`，Content-Type form-urlencoded，UA/Referer 模拟浏览器，失败可回退 weapi）解析 `result.songs`（`id, name, ar` 或 `artists` 列表、`al` 或 `album`、`dt` 毫秒 -> 秒）。
    - 播放地址：`eapi("/api/song/enhance/player/url/v1", {"ids": f"[{id}]", "level": level or "standard", "encodeType": "mp3"})`，要求 `data[0].url` 非空且 `freeTrialInfo is None`（避免拿到 VIP 试听片段），失败可回退 weapi `/api/song/enhance/player/url/v1`。
    - 歌单：`/api/v6/playlist/detail`（`{"id": pid, "n": 1000}`）或 weapi `/api/playlist/track/all`（`{"id": pid, "limit": limit, "offset": 0}`）；tracks 不全时用 `/api/song/detail`（`{"c": json.dumps([{"id": int(x)} for x in ids])}` 或 weapi）批量补全。解析 JSON 时注意 16 位以上整数 ID 精度丢失，解析前将长整数转为字符串（自定义 `json.loads` 正则处理或 `parse_int`）。
- Cookie 持久化：默认 `store.data_dir / "netease_session.json"`（cookies dict + deviceId），每次响应自动合并 Set-Cookie 并保存；构造时自动加载。
- 测试：`tests/test_netease_crypto.py`、`tests/test_netease_client.py`：EAPI 解密自洽验证、WEAPI 结构校验、mock 响应测试扫码各状态/Set-Cookie 保存/搜索解析/freeTrialInfo 过滤/歌单解析。单测不依赖联网。另外请实际联网运行一次 `get_qr_key()` 冒烟测试确认真实接口能拿到 unikey（打印是否成功及 key 长度即可，不要输出完整 cookie，测试后清理临时 data 目录中的 cookie 文件或保持未登录态）。

---

## Agent B：B站弹幕模块 `app/bilibili/`（负责人：bilibili_danmaku）

暴露 `app/bilibili/danmaku.py` 中的 `BilibiliDanmakuClient`：

```python
class BilibiliDanmakuClient:
    def __init__(self, access_key_id: str, access_key_secret: str, app_id: int, room_code: str,
                 admin_uids: list[str] | None = None): ...
    def start(self) -> None: ...   # 非阻塞，后台线程运行
    def stop(self) -> None: ...    # 停止线程、断开 WS、尽力调用 gameEnd，最多阻塞约3秒
    def update_credentials(self, access_key_id: str, access_key_secret: str, app_id: int, room_code: str,
                           admin_uids: list[str] | None = None) -> None: ...
    def set_callbacks(self, on_message=None, on_status=None, on_log=None) -> None: ...
        # on_message(DanmakuMessage) -> None
        # on_status(state: str, detail: str = "") -> None  # state: "connecting", "connected", "reconnecting", "disconnected", "error"
        # on_log(text: str) -> None
```

要求：
1. `app/bilibili/auth.py`：`build_signed_headers(access_key_id, access_key_secret, body_bytes: bytes, timestamp=None, nonce=None) -> dict`。
   - `x-bili-timestamp` 为**秒级** Unix 时间戳字符串；`x-bili-content-md5` 为 `body_bytes` 的 MD5 hex。
   - 固定顺序 6 个 key：`x-bili-accesskeyid`, `x-bili-content-md5`, `x-bili-signature-method`(HMAC-SHA256), `x-bili-signature-nonce`, `x-bili-signature-version`(1.0), `x-bili-timestamp`，拼 `key:value` 以 `\n` 连接，HMAC-SHA256(secret) 得 hex 放 `Authorization`。同时带 `Content-Type: application/json`, `Accept: application/json` 和各 `x-bili-*` 头。
   - 官方测试向量（写进单测）：timestamp=`1624594467`, nonce=`ad184c09-095f-91c3-0849-230dd3744045`, md5=`fa6837e35b2f591865b288dfd859ce9d`, key=`xxxx`, secret=`JzOzZfSHeYYnAMZ` -> Authorization `a81c50234b6bbf15bc56e387ee4f19c6f871af2f70b837dc56db16517d4a341f`。
2. HTTP API（requests，timeout=10，base `https://live-open.biliapi.com`）：
   - `POST /v2/app/start`：`{"code": room_code, "app_id": app_id}`，使用 `raw = json.dumps(body, separators=(",", ":")).encode("utf-8")` 并对 `raw` 签名和 `data=raw` 发送。返回 `code==0` 时 data 含 `game_info.game_id`, `websocket_info.wss_link` (list), `websocket_info.auth_body`, `anchor_info.open_id`, `anchor_info.room_id`；非 0 抛出带中文说明的 `BiliOpenApiError`。
   - `POST /v2/app/heartbeat`：`{"game_id": game_id}`，每 20s 一次；同时 WS 每 20s 发心跳包（operation=2, version=1, body=b"{}"）。
   - `POST /v2/app/end`：`{"app_id": app_id, "game_id": game_id}`。
3. 弹幕协议 `app/bilibili/protocol.py`：
   - `pack_packet(body: bytes, operation: int, protocol_version: int = 1, sequence: int = 1) -> bytes`：`struct.pack("!IHHII", ...)`。
   - `BiliPacketBuffer.feed(data: bytes) -> list[tuple[int, int, bytes]]`：流式缓冲处理半包/粘包；`version == 2` 时先尝试 brotli.decompress，失败再 zlib.decompress，然后递归解析解压结果中的内层包（内层通常 version=0, operation=5），扁平返回所有内层 `(operation, version, body)`（未压缩包直接返回）。顶层 `unpack_packets(data: bytes)` 直接对完整 buffer 解包。
   - `parse_message(operation: int, body: bytes, admin_uids=None) -> DanmakuMessage | dict | None` 或独立 `extract_danmaku(payload: dict, admin_uids=None) -> DanmakuMessage | None`：支持 `cmd == "LIVE_OPEN_PLATFORM_DM"`（`data.open_id`, `data.uname`, `data.msg`）和普通 `DANMU_MSG`（`info[1]`, `info[2][0]`, `info[2][1]`），并支持舰长/房管（可选 `is_admin` 判断）。`operation==8` 鉴权响应校验 `code==0`。
4. WebSocket：用 `websocket-client`（`create_connection(url, timeout=15, header=...)` 后循环 `recv()`，或使用 `WebSocketApp`），注意开启 SSL 且忽略不必要代理干扰（如本机环境变量代理导致 wss 连接失败，需评估 `http_proxy_host` 处理或 `NO_PROXY`，但不要硬编码破坏用户正常代理）。`wss_link` 遍历尝试（优先 `wss://` 且 DNS 可解析，不要写死 `wss_link[2]`）。鉴权 body 为 `auth_body` 原始字符串 UTF-8（version=1, operation=7）。
5. 断线自动重连（指数退避 2s,4s,8s... 上限 30s），`stop()` 设置 Event 立即唤醒停止。所有回调异常用 try/except 包裹，避免回调异常弄挂网络线程。
6. 单测 `tests/test_bilibili_auth.py`、`tests/test_bilibili_protocol.py`：官方签名向量、打包解包、zlib/brotli 嵌套包、半包粘包、`LIVE_OPEN_PLATFORM_DM` 与 `DANMU_MSG` 解析、鉴权包检查。不要求真连 B 站。

---

## Agent C：OBS 叠加层本地服务与页面 `app/obs/`（负责人：obs_overlay）

暴露 `app/obs/server.py`：

```python
class ObsOverlayServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 8000, state_provider=None): ...
        # state_provider: 可选 callable() -> dict，HTTP GET /api/state 时返回最新状态快照
    def start(self) -> str: ...          # 启动后台服务，返回 overlay_url()
    def stop(self) -> None: ...
    def is_running(self) -> bool: ...
    def overlay_url(self) -> str: ...    # 如 http://127.0.0.1:8000/overlay
    def broadcast_state(self, state: dict) -> None: ...
    def broadcast_notice(self, text: str, level: str = "info") -> None: ...
        # level: info/success/warn/error，广播 {"type": "notice", "text":..., "level":..., "ts": time.time()}
```

状态 dict 约定：
```python
{
    "type": "state",
    "playing": True,
    "paused": False,
    "position_sec": 12.3,
    "duration_sec": 240.0,
    "current": {"sid": "123", "name": "歌名", "artist": "歌手", "duration": 240, "cover_url": "https://...", "platform": "wy"},
    "queue": [],
    "notices": [],
    "login": {"logged_in": True, "nickname": "网易云昵称"},
    "danmaku": {"connected": True, "detail": "已连接"},
    "settings": {"theme_color": "#ec4141", "title": "弹幕点歌台", "max_items": 8, "show_login": False},
}
```

要求：
- HTTP：标准库 `http.server.ThreadingHTTPServer` 提供页面和 `/api/state`；WebSocket：`websockets`（用 `websockets.sync.server.serve` 在独立线程运行最简单可靠，broadcast 时用线程安全方式向每个连接的 socket 发送，发送失败清理连接；服务端需处理客户端不主动发消息的情况，用 ping_interval/ping_timeout 保活）。当传入 `port=0` 时绑定 OS 分配的随机端口，`overlay_url()` 返回真实端口。非零端口冲突时可顺延 port..port+10。
- 客户端页面：优先 WebSocket（`ws://<host>:<port>/ws`），断线重连 WS 的同时用每 2 秒轮询 `/api/state` 兜底；收到 `{"type": "state", ...}` 更新界面，收到 `{"type": "notice", ...}` 弹出浮动提示气泡（5-8 秒消失，可堆叠，避免重复提示）。
- 页面文件 `app/obs/static/overlay.html`（CSS/JS 可内嵌或分文件）：
  - 背景完全透明（`html, body { background: transparent; margin: 0; overflow: hidden; }`），适配 OBS 浏览器源 420x900 或 500x900 窗口。
  - 深色半透明毛玻璃圆角卡片 + 网易云红点缀，包含：正在播放卡片（封面、歌名、歌手、点歌人、进度条与时间）、点歌队列列表（序号、歌名、歌手、点歌人、空闲标记「歌单」，最多 `settings.max_items` 条）、当前歌词行（如有 `lyric_line` 则显示）、右下角/底部通知气泡容器。
  - `GET /` 302 重定向到 `/overlay`；`GET /overlay` 返回 HTML；`GET /healthz` 返回 `{"ok": true}`；`GET /api/state` 返回 `state_provider()`（未提供时返回最后一次 broadcast_state 的缓存，都没有则返回空默认状态）。
  - 静态文件路径使用 `Path(__file__).resolve().parent / "static"`（兼容 PyInstaller）。
- `broadcast_state` / `broadcast_notice` 线程安全且绝不因客户端断开抛异常，耗时 < 0.2s（可用队列由 WS 线程消费或捕获所有 socket 异常）。
- 单测 `tests/test_obs_server.py`：`port=0` 启动，`/healthz`、`/overlay`、`/` 重定向、`/api/state`（含 state_provider）正常；用 `websockets.sync.client.connect` 或 `websocket.create_connection` 连接 `ws://127.0.0.1:<port>/ws` 收到 `broadcast_state` 和 `broadcast_notice`；`stop()` 干净退出。

---

## 核心编排层契约（由主代理编写 `app/core/player.py` 和 `app/core/service.py`，GUI 子代理只调用不修改）

### `app/core/player.py` -> `AudioPlayer(QObject)`（基于 `PySide6.QtMultimedia.QMediaPlayer` + `QAudioOutput`）
Qt Signals:
- `stateChanged(bool playing, bool paused)`：playing 表示有歌曲在播放器中（含暂停），paused 表示处于暂停状态
- `positionChanged(float position_sec, float duration_sec)`
- `finished()`：当前歌曲播放结束（自然播完，非手动切歌触发）
- `errorOccurred(str message)`：播放出错
- `lyricLineChanged(str line)`：当前歌词行（可选，无歌词为空字符串）

方法：
- `play_url(url: str, duration_hint: float = 0) -> None`
- `pause() -> None`、`resume() -> None`、`stop() -> None`
- `set_volume(volume: int) -> None`（0-100）
- `is_playing() -> bool`、`is_paused() -> bool`
- `position_sec() -> float`、`duration_sec() -> float`
- `seek(position_sec: float) -> None`

### `app/core/service.py` -> `OrderSongService(QObject)`
在 GUI 主线程创建（父对象可传入 `parent`），内部使用 Qt 信号对外通知，所有网络调用均在后台工作线程完成，绝不卡死 UI。
Qt Signals:
- `queueChanged(list)`：参数为 `list[OrderItem]`（点歌队列快照，队首即当前播放项或即将播放项）
- `nowPlayingChanged(object)`：`OrderItem | None`（当前正在播放的项）
- `danmakuStatusChanged(str, str)`：`(state, detail)`（state: connected/connecting/reconnecting/disconnected/error）
- `danmakuMessageReceived(object)`：收到弹幕 `DanmakuMessage`
- `loginStatusChanged(dict)`：`NeteaseClient.get_account()` 返回的 user dict（未登录为 `{}`）或含 `logged_in` 状态
- `noticeEmitted(str, str)`：`(text, level)`，level: info/success/warn/error（点歌成功、失败原因、切歌、暂停等操作反馈，同时推送到 OBS 与 GUI 日志）
- `logAppended(str)`：日志文本（已带时间戳）

方法（GUI 可直接调用）：
- `start() -> None`：启动 OBS 叠加层服务（若 `cfg.obs_enabled`）、加载网易云 Cookie 并异步检查登录态、加载空闲歌单；若 B 站三要素（access_key_id, access_key_secred, room_code）已填写则自动连接弹幕；自动开始播放循环。
- `stop() -> None`：停止弹幕、播放与 OBS 服务，保存配置（幂等）。
- `connect_danmaku() -> None`：先 `store.save()` 最新配置，停止旧连接并启动新的 `BilibiliDanmakuClient`。
- `disconnect_danmaku() -> None`
- `danmaku_connected() -> bool` / `danmaku_state() -> tuple[str, str]`（state, detail）
- `handle_danmaku_message(msg: DanmakuMessage) -> None`：公开方法，方便「指令测试」按钮直接模拟弹幕测试指令解析！
- `manual_order(keyword: str, uid: str = "manual", uname: str = "主播手动点歌") -> None`：异步搜索并入队（供 GUI 手动点歌测试）
- `skip_current() -> None`：切歌（下一首）
- `pause_or_resume() -> None`：暂停/继续切换
- `pause() -> None`、`resume() -> None`
- `remove_queue_item(order_id: str) -> None`：从队列移除指定项（若为当前播放项则切下一首）
- `clear_queue() -> None`：清空等待队列（或全部）
- `refresh_idle_playlist() -> None`：重新加载 `cfg.idle_playlist_id` 对应的网易云歌单
- `obs_overlay_url() -> str`：返回 OBS 叠加层 URL（若 OBS 未启用则先启动再返回）
- `restart_obs() -> None`：修改端口后重启 OBS 服务
- `overlay_state() -> dict`：生成符合 Agent C 约定的 state dict（含 `lyric_line`）
- 属性/只读访问：`service.store: ConfigStore`、`service.config: AppConfig`（`store.config`）、`service.netease: NeteaseClient`、`service.order_queue: OrderQueue`、`service.lyric_line: str`
- 弹幕指令行为（`handle_danmaku_message`）：
  - 文本以 `cfg.command_order`（默认 `点歌`）开头：解析剩余关键词（支持可选平台前缀 `wy` / `网易` / `网易云` 忽略之；去空白）。非空则后台调 `netease.search_song(keyword)` 并取首个可获取播放链接的结果加入队列。通知格式：`"「昵称」点歌《歌名》 - 歌手 成功"` 或失败原因（带昵称前缀）。
  - 文本等于 `cfg.command_skip`（`切歌`）：普通观众只能切掉「自己点的当前歌曲」（若当前播放项是该观众的非空闲歌曲；若当前是空闲歌单则仅管理员/点歌队列拥有者规则——简单明确规则：若当前项 `uid == msg.uid` 或 `msg.is_admin` 或 `str(msg.uid) in cfg.admin_uids` 则切歌；若当前空闲播放中则允许任何观众点歌插队而非随意切，但为方便直播互动，空闲歌单播放时允许观众发送切歌切到下一首点歌或下一首空闲歌。规则实现需在代码注释写清楚）。
  - 文本等于 `cfg.command_pause`（`暂停`）/ `cfg.command_resume`（`播放`）：仅管理员可操作全局暂停/播放（或自己点的歌暂停/播放，推荐管理员才能暂停全局，普通用户提示需管理员权限——参考仓库是只能操作自己的歌，管理员可操作任何人的；此处按参考仓库规则 + 当前歌曲归属判断）。
  - `msg.is_admin` 由 `cfg.admin_uids` 包含 `msg.uid` 判定（service 收到 B 站回调后统一补判一次 `is_admin`）。

### `main.py`（项目根目录入口，由主代理编写）
支持 `python main.py` 启动 PySide6 桌面应用（`QApplication`、中文字体、Fusion 或自定义深色主题、设置应用图标、显示主窗口 `MainWindow` 并自动调用 `service.start()`，退出时调用 `service.stop()`）。
支持可选命令行参数 `--offscreen-test`（用于冒烟自检，显示窗口 2 秒后自动退出并返回 0）。

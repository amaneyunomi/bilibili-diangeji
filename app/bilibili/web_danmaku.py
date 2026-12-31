from __future__ import annotations

import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import requests
import websocket

from app.models import DanmakuMessage

from .protocol import (
    OP_AUTH,
    OP_AUTH_REPLY,
    OP_DANMAKU_MESSAGE,
    OP_HEARTBEAT,
    OP_HEARTBEAT_REPLY,
    BiliPacketBuffer,
    BiliProtocolError,
    pack_packet,
    parse_auth_reply,
    parse_message,
)
from .web_client import USER_AGENT_WEB, wbi_sign

ROOM_INIT_URL = "https://api.live.bilibili.com/room/v1/Room/room_init"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
DANMU_INFO_URL = "https://api.live.bilibili.com/xlive/web-room/v1/index/getDanmuInfo"

API_TIMEOUT = 10
WS_CONNECT_TIMEOUT = 15
WS_RECV_TIMEOUT = 1.0
AUTH_TIMEOUT = 12.0
HEARTBEAT_INTERVAL = 20.0
RECONNECT_BASE_DELAY = 2
RECONNECT_MAX_DELAY = 30
WBI_CACHE_SECONDS = 600


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class BiliWebDanmakuClient:
    """普通网页直播间弹幕 WebSocket 客户端（支持登录 Cookie 与游客模式）。"""

    def __init__(
        self,
        room_id: str | int,
        cookie_provider: Callable[[], dict[str, str]] | None = None,
        buvid_provider: Callable[[], str] | None = None,
        uid_provider: Callable[[], int | str] | None = None,
        admin_uids: list[str] | None = None,
        session: Any | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._room_id = str(room_id or "").strip()
        self._cookie_provider = cookie_provider
        self._buvid_provider = buvid_provider
        self._uid_provider = uid_provider
        self._admin_uids = [str(x) for x in (admin_uids or []) if str(x).strip()]

        self._on_message: Callable[[DanmakuMessage], None] | None = None
        self._on_status: Callable[[str, str], None] | None = None
        self._on_log: Callable[[str], None] | None = None

        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._ws: Any | None = None
        self._last_status: tuple[str, str] = ("disconnected", "")
        self._attempt_counter = 0

        self._session = session or requests.Session()
        if hasattr(self._session, "headers"):
            self._session.headers.update({"User-Agent": USER_AGENT_WEB})
        self._wbi_keys: tuple[str, str] | None = None
        self._wbi_fetched_at = 0.0

    # ------------------------------------------------------------------ 回调与状态
    def set_callbacks(
        self,
        on_message: Callable[[DanmakuMessage], None] | None = None,
        on_status: Callable[[str, str], None] | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        with self._lock:
            self._on_message = on_message
            self._on_status = on_status
            self._on_log = on_log

    def _log(self, text: str) -> None:
        with self._lock:
            callback = self._on_log
        if callback is not None:
            try:
                callback(str(text))
            except Exception:
                pass

    def _emit_status(self, state: str, detail: str = "") -> None:
        with self._lock:
            self._last_status = (state, detail)
            callback = self._on_status
        if callback is not None:
            try:
                callback(state, detail)
            except Exception:
                pass

    def _emit_message(self, message: DanmakuMessage) -> None:
        with self._lock:
            callback = self._on_message
        if callback is not None:
            try:
                callback(message)
            except Exception:
                pass

    @property
    def last_status(self) -> tuple[str, str]:
        with self._lock:
            return self._last_status

    def is_running(self) -> bool:
        with self._lifecycle_lock:
            return self._thread is not None and self._thread.is_alive()

    def update_credentials(self, room_id: str | int, admin_uids: list[str] | None = None) -> None:
        with self._lock:
            changed = str(room_id or "").strip() != self._room_id
            self._room_id = str(room_id or "").strip()
            if admin_uids is not None:
                self._admin_uids = [str(x) for x in admin_uids if str(x).strip()]
        if changed:
            self._log(f"B 站直播间房间号已更新为 {self._room_id}，重连后生效")

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                self._log("B 站弹幕客户端已在运行，忽略重复启动")
                return
            if not self._room_id:
                msg = "请填写直播间房间号，或先扫码登录 B 站账号"
                self._emit_status("error", msg)
                return
            stop_event = threading.Event()
            self._stop_event = stop_event
            thread = threading.Thread(
                target=self._run,
                args=(stop_event,),
                name="BiliWebDanmakuThread",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        with self._lifecycle_lock:
            thread = self._thread
            if thread is None:
                return
            if self._stop_event is not None:
                self._stop_event.set()
            with self._lock:
                ws = self._ws
            self._shutdown_ws(ws)
        if thread is threading.current_thread():
            return
        thread.join(timeout=2.6)
        with self._lifecycle_lock:
            if self._thread is thread and not thread.is_alive():
                self._thread = None

    def _run(self, stop_event: threading.Event) -> None:
        self._attempt_counter = 0
        try:
            self._emit_status("connecting", f"正在连接直播间 {self._room_id} 弹幕...")
            self._log(f"B 站网页弹幕客户端启动，目标房间号：{self._room_id}")
            while not stop_event.is_set():
                try:
                    self._connect_and_listen(stop_event)
                    break
                except BiliProtocolError as exc:
                    if stop_event.is_set():
                        break
                    delay = min(RECONNECT_MAX_DELAY, RECONNECT_BASE_DELAY ** (self._attempt_counter + 1))
                    self._attempt_counter = min(self._attempt_counter + 1, 5)
                    self._log(f"弹幕协议/鉴权错误：{exc}；{delay} 秒后重试")
                    self._emit_status("reconnecting", f"{exc}；{delay} 秒后重试")
                    if stop_event.wait(delay):
                        break
                except Exception as exc:
                    if stop_event.is_set():
                        break
                    delay = min(RECONNECT_MAX_DELAY, RECONNECT_BASE_DELAY ** (self._attempt_counter + 1))
                    self._attempt_counter = min(self._attempt_counter + 1, 5)
                    reason = str(exc).strip() or exc.__class__.__name__
                    self._log(f"弹幕连接异常：{reason}；{delay} 秒后重连")
                    self._emit_status("reconnecting", f"{reason}；{delay} 秒后重连")
                    if stop_event.wait(delay):
                        break
        finally:
            with self._lock:
                ws = self._ws
                self._ws = None
            self._shutdown_ws(ws)
            self._emit_status("disconnected", "已断开连接")
            self._log("B 站弹幕客户端已停止")

    # ------------------------------------------------------------------ HTTP 接口
    def _cookie_str(self) -> str:
        if self._cookie_provider is None:
            return ""
        try:
            cookies = self._cookie_provider() or {}
            return "; ".join(f"{k}={v}" for k, v in cookies.items() if v)
        except Exception:
            return ""

    def _http_get(self, url: str, params: dict[str, Any] | None = None, referer: str = "https://live.bilibili.com/") -> dict[str, Any]:
        headers = {
            "User-Agent": USER_AGENT_WEB,
            "Referer": referer,
        }
        cookie = self._cookie_str()
        if cookie:
            headers["Cookie"] = cookie
        response = self._session.get(url, params=params, headers=headers, timeout=API_TIMEOUT)
        if hasattr(response, "raise_for_status"):
            response.raise_for_status()
        elif getattr(response, "status_code", 200) >= 400:
            raise ConnectionError(f"HTTP {response.status_code}")
        payload = response.json()
        if not isinstance(payload, dict):
            raise ConnectionError(f"接口返回格式异常：{url}")
        return payload

    def _resolve_room_id(self, room_id: str) -> int:
        payload = self._http_get(ROOM_INIT_URL, {"id": room_id}, "https://live.bilibili.com/")
        if payload.get("code") != 0:
            raise ConnectionError(f"查询直播间信息失败：{payload.get('message') or payload.get('code')}")
        data = payload.get("data") or {}
        real_id = _to_int(data.get("room_id"), 0)
        if real_id <= 0:
            raise ConnectionError(f"直播间房间号无效：{room_id}")
        return real_id

    def _get_wbi_keys(self) -> tuple[str, str]:
        now = time.time()
        with self._lock:
            if self._wbi_keys and now - self._wbi_fetched_at < WBI_CACHE_SECONDS:
                return self._wbi_keys
        payload = self._http_get(NAV_URL, None, "https://www.bilibili.com/")
        wbi_img = (payload.get("data") or {}).get("wbi_img") or {}
        img_key = Path(urlparse(str(wbi_img.get("img_url") or "")).path).stem
        sub_key = Path(urlparse(str(wbi_img.get("sub_url") or "")).path).stem
        if not img_key or not sub_key:
            raise ConnectionError("获取 WBI 签名密钥失败")
        with self._lock:
            self._wbi_keys = (img_key, sub_key)
            self._wbi_fetched_at = now
        return img_key, sub_key

    # ------------------------------------------------------------------ WebSocket
    def _connect_and_listen(self, stop_event: threading.Event) -> None:
        real_room_id = self._resolve_room_id(self._room_id)
        img_key, sub_key = self._get_wbi_keys()
        params = wbi_sign({"id": real_room_id, "type": 0}, img_key, sub_key)
        info = self._http_get(DANMU_INFO_URL, params, f"https://live.bilibili.com/{real_room_id}")
        if info.get("code") != 0:
            raise ConnectionError(
                f"获取弹幕服务器信息失败：code={info.get('code')} {info.get('message') or ''}"
            )
        data = info.get("data") or {}
        token = str(data.get("token") or "")
        host_list = data.get("host_list") or []
        endpoints: list[tuple[str, int]] = []
        for host_info in host_list:
            if isinstance(host_info, dict) and host_info.get("host"):
                endpoints.append((str(host_info["host"]), _to_int(host_info.get("wss_port"), 443) or 443))
        if not token:
            raise ConnectionError("弹幕服务器未返回鉴权 token")
        if not endpoints:
            endpoints.append(("broadcastlv.chat.bilibili.com", 443))

        last_error: Exception | None = None
        for host, port in endpoints[:5]:
            if stop_event.is_set():
                return
            url = f"wss://{host}:{port}/sub"
            self._log(f"正在连接弹幕服务器：{url}")
            try:
                ws = self._create_ws_connection(url, self._cookie_str())
            except Exception as exc:
                last_error = exc
                self._log(f"连接 {url} 失败：{exc}")
                continue
            with self._lock:
                self._ws = ws
            try:
                self._listen_ws(ws, real_room_id, token, stop_event)
                return
            finally:
                self._shutdown_ws(ws)
                with self._lock:
                    if self._ws is ws:
                        self._ws = None
        if last_error is not None:
            raise last_error

    def _listen_ws(
        self,
        ws: Any,
        real_room_id: int,
        token: str,
        stop_event: threading.Event,
    ) -> None:
        buvid = ""
        if self._buvid_provider is not None:
            try:
                buvid = str(self._buvid_provider() or "")
            except Exception:
                buvid = ""
        uid = 0
        if self._uid_provider is not None:
            try:
                uid = _to_int(self._uid_provider(), 0)
            except Exception:
                uid = 0

        auth_obj = {
            "uid": uid,
            "roomid": real_room_id,
            "protover": 3,
            "buvid": buvid,
            "key": token,
            "platform": "web",
            "type": 2,
        }
        auth_body = json.dumps(auth_obj, separators=(",", ":")).encode("utf-8")
        ws.send_binary(pack_packet(auth_body, OP_AUTH, 1, 1))

        admins: list[str] = []
        with self._lock:
            admins.extend(self._admin_uids)
        if uid != 0 and str(uid) not in admins:
            admins.append(str(uid))

        buffer = BiliPacketBuffer()
        authed = False
        auth_deadline = time.monotonic() + AUTH_TIMEOUT
        last_heartbeat = time.monotonic()

        while not stop_event.is_set():
            now = time.monotonic()
            if not authed:
                if now > auth_deadline:
                    raise BiliProtocolError("等待弹幕服务器鉴权回复超时")
            elif now - last_heartbeat >= HEARTBEAT_INTERVAL:
                last_heartbeat = now
                try:
                    ws.send_binary(pack_packet(b"[object Object]", OP_HEARTBEAT, 1, 1))
                except Exception as exc:
                    raise ConnectionError(f"发送心跳失败：{exc}") from exc

            try:
                raw = ws.recv()
            except (websocket.WebSocketTimeoutException, TimeoutError, socket.timeout):
                continue
            except Exception as exc:
                if stop_event.is_set():
                    return
                raise ConnectionError(f"弹幕 WebSocket 接收异常：{exc}") from exc

            if not raw:
                raise ConnectionError("弹幕服务器已关闭连接")
            if isinstance(raw, str):
                raw = raw.encode("utf-8")

            try:
                packets = buffer.feed(raw)
            except BiliProtocolError as exc:
                self._log(f"弹幕包解析警告：{exc}")
                continue

            for operation, _version, body in packets:
                if stop_event.is_set():
                    return
                if operation == OP_AUTH_REPLY:
                    if not authed:
                        parse_auth_reply(body)
                        authed = True
                        self._attempt_counter = 0
                        last_heartbeat = time.monotonic()
                        self._emit_status("connected", f"B 站直播间 {real_room_id} 弹幕已连接")
                        self._log("弹幕鉴权成功")
                    continue
                if not authed:
                    continue
                if operation == OP_DANMAKU_MESSAGE:
                    parsed = parse_message(operation, body, admins)
                    if isinstance(parsed, DanmakuMessage):
                        self._emit_message(parsed)
                elif operation == OP_HEARTBEAT_REPLY:
                    continue

    def _create_ws_connection(self, url: str, cookie_str: str = "") -> Any:
        headers = [
            f"User-Agent: {USER_AGENT_WEB}",
            "Origin: https://live.bilibili.com",
            "Accept-Language: zh-CN,zh;q=0.9",
        ]
        if cookie_str:
            headers.append(f"Cookie: {cookie_str}")
        has_proxy = any(
            os.environ.get(k)
            for k in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY")
        )
        option_candidates: list[dict[str, Any]] = [{}]
        if has_proxy:
            option_candidates.append({"http_no_proxy": ["*"]})
        last_error: Exception | None = None
        for options in option_candidates:
            try:
                ws = websocket.create_connection(
                    url,
                    timeout=WS_CONNECT_TIMEOUT,
                    header=headers,
                    **options,
                )
                ws.settimeout(WS_RECV_TIMEOUT)
                return ws
            except Exception as exc:
                last_error = exc
                if options or not has_proxy:
                    break
                self._log(f"通过代理连接失败，尝试忽略代理直连：{exc}")
        raise last_error if last_error else ConnectionError("无法创建 WebSocket 连接")

    @staticmethod
    def _shutdown_ws(ws: Any | None) -> None:
        if ws is None:
            return
        for method in ("shutdown", "close"):
            fn = getattr(ws, method, None)
            if callable(fn):
                try:
                    fn()
                    return
                except Exception:
                    pass

from __future__ import annotations

import json
import os
import socket
import threading
import time
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

import requests
import websocket

from app.models import DanmakuMessage

from .auth import build_signed_headers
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

BASE_URL = "https://live-open.biliapi.com"
API_TIMEOUT = 10
WS_CONNECT_TIMEOUT = 15
WS_RECV_TIMEOUT = 1.0
AUTH_TIMEOUT = 12.0
HEARTBEAT_INTERVAL = 20.0
RECONNECT_MAX_DELAY = 30

WS_HEADERS = [
    "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language: zh-CN,zh;q=0.9",
]


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class BiliOpenApiError(Exception):
    """B 站开放平台接口调用错误。"""

    def __init__(
        self,
        message: str,
        code: int | str | None = None,
        raw: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.raw = raw or {}


class BilibiliDanmakuClient:
    def __init__(
        self,
        access_key_id: str,
        access_key_secret: str,
        app_id: int,
        room_code: str,
        admin_uids: list[str] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.RLock()
        self._access_key_id = str(access_key_id or "")
        self._access_key_secret = str(access_key_secret or "")
        self._app_id = _to_int(app_id, 0)
        self._room_code = str(room_code or "")
        self._admin_uids: list[str] = [str(x) for x in (admin_uids or []) if x is not None]

        self._on_message: Callable[[DanmakuMessage], None] | None = None
        self._on_status: Callable[[str, str], None] | None = None
        self._on_log: Callable[[str], None] | None = None

        self._thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._ws: websocket.WebSocket | None = None
        self._active_game: tuple[str, str, int, str] | None = None
        self._last_status: tuple[str, str] = ("disconnected", "")
        self._attempt_counter = 0

    # ------------------------------------------------------------------ 回调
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
        if callback is None:
            return
        try:
            callback(str(text))
        except Exception:
            pass

    def _emit_status(self, state: str, detail: str = "") -> None:
        with self._lock:
            self._last_status = (state, detail)
            callback = self._on_status
        if callback is None:
            return
        try:
            callback(state, detail)
        except Exception:
            pass

    def _emit_message(self, message: DanmakuMessage) -> None:
        with self._lock:
            callback = self._on_message
        if callback is None:
            return
        try:
            callback(message)
        except Exception:
            pass

    # ------------------------------------------------------------------ 状态与凭据
    @property
    def last_status(self) -> tuple[str, str]:
        with self._lock:
            return self._last_status

    def is_running(self) -> bool:
        with self._lifecycle_lock:
            return self._thread is not None and self._thread.is_alive()

    def update_credentials(
        self,
        access_key_id: str,
        access_key_secret: str,
        app_id: int,
        room_code: str,
        admin_uids: list[str] | None = None,
    ) -> None:
        with self._lock:
            changed = (
                str(access_key_id or "") != self._access_key_id
                or str(access_key_secret or "") != self._access_key_secret
                or _to_int(app_id, 0) != self._app_id
                or str(room_code or "") != self._room_code
            )
            self._access_key_id = str(access_key_id or "")
            self._access_key_secret = str(access_key_secret or "")
            self._app_id = _to_int(app_id, 0)
            self._room_code = str(room_code or "")
            self._admin_uids = [str(x) for x in (admin_uids or []) if x is not None]
        if changed:
            self._log("B 站弹幕凭据已更新，将在下次连接时生效")
        else:
            self._log("B 站弹幕凭据已更新")

    def _snapshot(self) -> tuple[str, str, int, str]:
        with self._lock:
            return (
                self._access_key_id,
                self._access_key_secret,
                self._app_id,
                self._room_code,
            )

    def _admin_uids_snapshot(self) -> list[str]:
        with self._lock:
            return list(self._admin_uids)

    def _validate_credentials(self) -> str | None:
        with self._lock:
            access_key_id = self._access_key_id
            access_key_secret = self._access_key_secret
            room_code = self._room_code
        missing: list[str] = []
        if not access_key_id:
            missing.append("AccessKeyId")
        if not access_key_secret:
            missing.append("AccessKeySecret")
        if not room_code:
            missing.append("直播间身份码（room_code）")
        if not missing:
            return None
        return "请填写 B 站开放平台配置：" + "、".join(missing)

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                self._log("B 站弹幕客户端已在运行，忽略重复启动")
                return
            missing_error = self._validate_credentials()
            if missing_error:
                self._log(missing_error)
                self._emit_status("error", missing_error)
                self._thread = None
                return
            stop_event = threading.Event()
            self._stop_event = stop_event
            thread = threading.Thread(
                target=self._run,
                args=(stop_event,),
                name="BilibiliDanmakuThread",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def stop(self) -> None:
        with self._lifecycle_lock:
            thread = self._thread
            if thread is None:
                return
            stop_event = self._stop_event
            if stop_event is not None:
                stop_event.set()
            with self._lock:
                ws = self._ws
            self._shutdown_ws(ws)
        if thread is threading.current_thread():
            return
        thread.join(timeout=2.6)
        if thread.is_alive():
            # 网络线程可能卡在 HTTP 请求中，停止流程里再尽力结束一次场次
            self._end_game_best_effort(timeout=0.4)
            return
        with self._lifecycle_lock:
            if self._thread is thread:
                self._thread = None

    # ------------------------------------------------------------------ 网络主循环
    def _run(self, stop_event: threading.Event) -> None:
        missing_error = self._validate_credentials()
        if missing_error:
            self._log(missing_error)
            self._emit_status("error", missing_error)
            return

        self._attempt_counter = 0
        try:
            if stop_event.is_set():
                return
            self._log("B 站弹幕客户端启动，正在连接弹幕服务器...")
            self._emit_status("connecting", "正在连接 B 站弹幕服务器...")
            while not stop_event.is_set():
                try:
                    self._connect_and_listen(stop_event)
                    break
                except Exception as exc:
                    if stop_event.is_set():
                        break
                    delay = min(RECONNECT_MAX_DELAY, 2 ** (self._attempt_counter + 1))
                    self._attempt_counter = min(self._attempt_counter + 1, 5)
                    reason = str(exc).strip() or exc.__class__.__name__
                    self._log(f"B 站弹幕连接异常：{reason}；将在 {delay} 秒后重连")
                    self._emit_status("reconnecting", f"{reason}；{delay} 秒后重连")
                    if stop_event.wait(delay):
                        break
        finally:
            with self._lock:
                ws = self._ws
                self._ws = None
            self._shutdown_ws(ws)
            self._end_game_best_effort(timeout=1.5)
            self._emit_status("disconnected", "已断开连接")
            self._log("B 站弹幕客户端已停止")

    def _connect_and_listen(self, stop_event: threading.Event) -> None:
        access_key_id, access_key_secret, app_id, room_code = self._snapshot()
        info = self._game_start(access_key_id, access_key_secret, app_id, room_code)
        game_id = info["game_id"]
        with self._lock:
            self._active_game = (access_key_id, access_key_secret, app_id, game_id)
        try:
            ws = self._open_websocket(info["wss_links"], stop_event)
            with self._lock:
                self._ws = ws
            try:
                auth_body = info["auth_body"]
                if isinstance(auth_body, (dict, list)):
                    auth_body = json.dumps(auth_body, separators=(",", ":"))
                auth_bytes = str(auth_body).encode("utf-8")
                ws.send_binary(pack_packet(auth_bytes, OP_AUTH, 1, 1))
                self._log("弹幕 WebSocket 已连接，已发送鉴权包")

                buffer = BiliPacketBuffer()
                authed = False
                auth_deadline = time.monotonic() + AUTH_TIMEOUT
                last_heartbeat = time.monotonic()

                while not stop_event.is_set():
                    now = time.monotonic()
                    if not authed:
                        if now > auth_deadline:
                            raise BiliOpenApiError("等待 B 站弹幕服务器鉴权回复超时")
                    elif now - last_heartbeat >= HEARTBEAT_INTERVAL:
                        last_heartbeat = now
                        try:
                            ws.send_binary(pack_packet(b"{}", OP_HEARTBEAT, 1, 1))
                        except Exception as exc:
                            raise ConnectionError(f"发送弹幕心跳包失败：{exc}") from exc
                        self._heartbeat_game(access_key_id, access_key_secret, game_id)

                    try:
                        raw = ws.recv()
                    except (websocket.WebSocketTimeoutException, TimeoutError, socket.timeout):
                        continue
                    except Exception as exc:
                        if stop_event.is_set():
                            return
                        raise ConnectionError(f"弹幕 WebSocket 接收失败：{exc}") from exc

                    if not raw:
                        raise ConnectionError("B 站弹幕服务器已关闭连接")
                    if isinstance(raw, str):
                        raw = raw.encode("utf-8")

                    try:
                        packets = buffer.feed(raw)
                    except BiliProtocolError:
                        if stop_event.is_set():
                            return
                        raise

                    for operation, _version, body in packets:
                        if stop_event.is_set():
                            return
                        if operation == OP_AUTH_REPLY:
                            reply = parse_auth_reply(body)
                            if not authed:
                                authed = True
                                self._attempt_counter = 0
                                self._log("B 站弹幕鉴权成功")
                                self._emit_status("connected", "B 站弹幕已连接")
                                last_heartbeat = time.monotonic()
                            continue
                        if not authed:
                            continue
                        if operation == OP_DANMAKU_MESSAGE:
                            try:
                                parsed = parse_message(
                                    operation, body, self._admin_uids_snapshot()
                                )
                            except Exception as exc:
                                self._log(f"弹幕消息解析失败：{exc}")
                                continue
                            if isinstance(parsed, DanmakuMessage):
                                self._emit_message(parsed)
                        elif operation == OP_HEARTBEAT_REPLY:
                            continue
                return
            finally:
                self._shutdown_ws(ws)
                with self._lock:
                    if self._ws is ws:
                        self._ws = None
        finally:
            self._end_game_best_effort(timeout=1.5)

    # ------------------------------------------------------------------ 开放平台 HTTP 接口
    def _post_api(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        timeout: float = API_TIMEOUT,
        access_key_id: str | None = None,
        access_key_secret: str | None = None,
    ) -> dict[str, Any]:
        if access_key_id is None or access_key_secret is None:
            snapshot_id, snapshot_secret, _app_id, _room_code = self._snapshot()
            if access_key_id is None:
                access_key_id = snapshot_id
            if access_key_secret is None:
                access_key_secret = snapshot_secret

        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = build_signed_headers(access_key_id, access_key_secret, raw)
        url = BASE_URL + path
        try:
            response = requests.post(url, data=raw, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            raise BiliOpenApiError(f"请求 B 站开放平台接口失败（{path}）：{exc}") from exc

        try:
            result = response.json()
        except ValueError as exc:
            snippet = (response.text or "").strip()[:200]
            raise BiliOpenApiError(
                f"B 站开放平台接口返回非 JSON 响应（{path}，HTTP {response.status_code}）：{snippet}"
            ) from exc
        if not isinstance(result, dict):
            raise BiliOpenApiError(f"B 站开放平台接口返回格式异常（{path}）")

        code = result.get("code")
        if code != 0 and str(code) != "0":
            message = result.get("message") or result.get("msg") or "未知错误"
            raise BiliOpenApiError(
                f"B 站开放平台接口返回错误（{path}，code={code}）：{message}",
                code=code,
                raw=result,
            )
        return result

    def _game_start(
        self,
        access_key_id: str,
        access_key_secret: str,
        app_id: int,
        room_code: str,
    ) -> dict[str, Any]:
        result = self._post_api(
            "/v2/app/start",
            {"code": room_code, "app_id": app_id},
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
        )
        data = result.get("data")
        if not isinstance(data, dict):
            raise BiliOpenApiError("B 站开放平台启动接口未返回 data 数据")
        game_info = data.get("game_info") if isinstance(data.get("game_info"), dict) else {}
        websocket_info = (
            data.get("websocket_info") if isinstance(data.get("websocket_info"), dict) else {}
        )
        anchor_info = data.get("anchor_info") if isinstance(data.get("anchor_info"), dict) else {}
        game_id = game_info.get("game_id")
        wss_links = websocket_info.get("wss_link") or []
        auth_body = websocket_info.get("auth_body") or ""
        if not game_id:
            raise BiliOpenApiError("B 站开放平台启动接口未返回 game_id")
        if not isinstance(wss_links, (list, tuple)) or not wss_links:
            raise BiliOpenApiError("B 站开放平台启动接口未返回可用的弹幕服务器地址（wss_link）")
        if not auth_body:
            raise BiliOpenApiError("B 站开放平台启动接口未返回鉴权信息（auth_body）")
        return {
            "game_id": game_id,
            "wss_links": list(wss_links),
            "auth_body": auth_body,
            "anchor_info": anchor_info,
        }

    def _heartbeat_game(self, access_key_id: str, access_key_secret: str, game_id: str) -> None:
        try:
            self._post_api(
                "/v2/app/heartbeat",
                {"game_id": game_id},
                access_key_id=access_key_id,
                access_key_secret=access_key_secret,
            )
        except Exception as exc:
            self._log(f"B 站开放平台项目心跳失败（已忽略）：{exc}")

    def _end_game_best_effort(self, timeout: float = 1.5) -> None:
        with self._lock:
            active = self._active_game
            self._active_game = None
        if active is None:
            return
        access_key_id, access_key_secret, app_id, game_id = active
        try:
            self._post_api(
                "/v2/app/end",
                {"app_id": app_id, "game_id": game_id},
                timeout=timeout,
                access_key_id=access_key_id,
                access_key_secret=access_key_secret,
            )
            self._log("已调用 B 站开放平台 gameEnd 结束场次")
        except Exception as exc:
            self._log(f"调用 B 站开放平台 gameEnd 失败（已忽略）：{exc}")

    # ------------------------------------------------------------------ WebSocket
    @staticmethod
    def _shutdown_ws(ws: websocket.WebSocket | None) -> None:
        if ws is None:
            return
        try:
            ws.shutdown()
        except Exception:
            pass

    @staticmethod
    def _has_proxy_env() -> bool:
        for key in (
            "https_proxy",
            "HTTPS_PROXY",
            "http_proxy",
            "HTTP_PROXY",
            "all_proxy",
            "ALL_PROXY",
        ):
            if os.environ.get(key):
                return True
        return False

    @staticmethod
    def _host_resolvable(url: str) -> bool:
        try:
            parsed = urlparse(url)
            host = parsed.hostname
            if not host:
                return False
            default_port = 443 if parsed.scheme.lower() == "wss" else 80
            port = parsed.port or default_port
            socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            return True
        except Exception:
            return False

    def _order_wss_links(self, links: Iterable[Any]) -> list[str]:
        seen: set[str] = set()
        valid: list[str] = []
        for link in links or []:
            if not isinstance(link, str):
                continue
            text = link.strip()
            if text and text not in seen:
                seen.add(text)
                valid.append(text)

        wss_links = [url for url in valid if url.lower().startswith("wss://")]
        other_links = [url for url in valid if url not in wss_links]
        resolvable: list[str] = []
        unresolvable: list[str] = []
        for url in wss_links:
            if self._host_resolvable(url):
                resolvable.append(url)
            else:
                unresolvable.append(url)
                self._log(f"弹幕服务器地址 DNS 解析失败，仍保留为备选：{url}")
        return resolvable + unresolvable + other_links

    def _create_ws_connection(self, url: str) -> websocket.WebSocket:
        option_candidates: list[dict[str, Any]] = [{}]
        if self._has_proxy_env():
            # 先沿用用户系统代理；连不上时再忽略代理直连，避免本机代理环境变量干扰
            option_candidates.append({"http_no_proxy": ["*"]})
        last_error: Exception | None = None
        for options in option_candidates:
            try:
                ws = websocket.create_connection(
                    url,
                    timeout=WS_CONNECT_TIMEOUT,
                    header=list(WS_HEADERS),
                    **options,
                )
                ws.settimeout(WS_RECV_TIMEOUT)
                return ws
            except Exception as exc:
                last_error = exc
                if options:
                    break
                if len(option_candidates) > 1:
                    self._log(f"通过系统代理连接弹幕服务器失败，尝试忽略代理直连：{exc}")
        if last_error is None:
            last_error = ConnectionError("无法创建 WebSocket 连接")
        raise last_error

    def _open_websocket(
        self,
        wss_links: Iterable[Any],
        stop_event: threading.Event,
    ) -> websocket.WebSocket:
        candidates = self._order_wss_links(wss_links)
        if not candidates:
            raise BiliOpenApiError("没有可用的弹幕服务器地址（wss_link 为空）")
        errors: list[str] = []
        for url in candidates:
            if stop_event.is_set():
                raise ConnectionError("已停止连接")
            try:
                self._log(f"尝试连接弹幕服务器：{url}")
                return self._create_ws_connection(url)
            except Exception as exc:
                errors.append(f"{url}：{exc}")
                self._log(f"连接弹幕服务器失败：{url}（{exc}）")
        summary = "；".join(errors[:3])
        raise BiliOpenApiError(f"所有弹幕服务器地址均连接失败：{summary}")

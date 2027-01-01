from __future__ import annotations

import copy
import json
import math
import queue
import re
import select
import socket
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_OVERLAY_FILE = _STATIC_DIR / "overlay.html"
_DANMAKU_FILE = _STATIC_DIR / "danmaku.html"
_VALID_NOTICE_LEVELS = {"info", "success", "warn", "error"}
_MAX_CLIENT_QUEUE = 64
_MAX_DANMAKU_HISTORY = 100
_SSE_PING_INTERVAL = 2.0
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def _to_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _to_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _to_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _normalize_color(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return f"#{value & 0xFFFFFF:06x}" if value >= 0 else ""
    text = str(value).strip()
    if not text:
        return ""
    if _HEX_COLOR_RE.fullmatch(text):
        return text.lower()
    if text.isdigit():
        try:
            number = int(text)
        except ValueError:
            return ""
        return f"#{number & 0xFFFFFF:06x}"
    return ""


def _normalize_danmaku(raw: dict[str, Any]) -> dict[str, Any]:
    kind = _to_text(raw.get("kind")).strip().lower().replace("-", "_") or "danmaku"
    if kind == "superchat":
        kind = "super_chat"
    timestamp = raw.get("timestamp")
    if (
        isinstance(timestamp, bool)
        or not isinstance(timestamp, (int, float))
        or not math.isfinite(float(timestamp))
    ):
        timestamp = time.time()
    guard_level = _to_int(raw.get("guard_level"), 0)
    if guard_level not in (1, 2, 3):
        guard_level = 0
    return {
        "uid": _to_text(raw.get("uid")),
        "uname": _to_text(raw.get("uname")),
        "msg": _to_text(raw.get("msg")),
        "is_admin": _to_bool(raw.get("is_admin")),
        "timestamp": float(timestamp),
        "kind": kind,
        "price": max(0.0, _to_float(raw.get("price"), 0.0)),
        "gift_num": max(0, _to_int(raw.get("gift_num"), 0)),
        "gift_name": _to_text(raw.get("gift_name")),
        "guard_level": guard_level,
        "medal_name": _to_text(raw.get("medal_name")),
        "medal_level": max(0, _to_int(raw.get("medal_level"), 0)),
        "medal_color": _normalize_color(raw.get("medal_color")),
        "user_level": max(0, _to_int(raw.get("user_level"), 0)),
        "is_vip": _to_bool(raw.get("is_vip")),
        "is_room_admin": _to_bool(raw.get("is_room_admin")),
        "color": _normalize_color(raw.get("color")),
    }


def default_state() -> dict[str, Any]:
    """返回未收到任何状态时的空默认状态。"""
    return {
        "type": "state",
        "playing": False,
        "paused": False,
        "position_sec": 0.0,
        "duration_sec": 0.0,
        "current": None,
        "queue": [],
        "notices": [],
        "login": {"logged_in": False, "nickname": ""},
        "danmaku": {"connected": False, "detail": ""},
        "settings": {
            "theme_color": "#ec4141",
            "title": "弹幕点歌台",
            "max_items": 8,
            "show_login": False,
        },
    }


class _OverlayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, server_address, handler_cls, owner: "ObsOverlayServer"):
        self.owner = owner
        super().__init__(server_address, handler_cls)


class _OverlayRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BiliOrderOverlay/1.0"
    sys_version = ""

    @property
    def owner(self) -> "ObsOverlayServer":
        return self.server.owner  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    # ---------- 基础响应工具 ----------
    def _send_common_headers(
        self,
        content_type: str | None = None,
        content_length: int | None = None,
        extra: dict[str, str] | None = None,
    ) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Cache-Control")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        if content_type:
            self.send_header("Content-Type", content_type)
        if content_length is not None:
            self.send_header("Content-Length", str(content_length))
        if extra:
            for key, value in extra.items():
                self.send_header(key, value)
        self.send_header("Connection", "close")
        self.close_connection = True

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        extra: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self._send_common_headers(content_type, len(body), extra)
        self.end_headers()
        if body:
            self.wfile.write(body)
            self.wfile.flush()

    def _send_json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_text(self, status: int, text: str) -> None:
        self._send_bytes(status, text.encode("utf-8"), "text/plain; charset=utf-8")

    # ---------- 路由 ----------
    def do_OPTIONS(self) -> None:
        try:
            self.send_response(204)
            self._send_common_headers(None, 0)
            self.end_headers()
        except OSError:
            pass

    def do_GET(self) -> None:
        try:
            path = urlparse(self.path).path or "/"
            if path == "/":
                self._serve_redirect("/overlay")
            elif path in ("/overlay", "/overlay.html", "/index.html"):
                self._serve_overlay()
            elif path in ("/danmaku", "/danmaku.html", "/chat"):
                self._serve_danmaku()
            elif path == "/api/state":
                self._send_json(self.owner.resolve_state())
            elif path == "/api/danmaku":
                self._send_json({"ok": True, "items": self.owner.recent_danmaku()})
            elif path == "/healthz":
                self._send_json({"ok": True})
            elif path == "/events":
                self._serve_events()
            elif path == "/favicon.ico":
                self._send_bytes(204, b"", "image/x-icon")
            else:
                self._send_json({"ok": False, "error": "not found"}, status=404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except OSError:
            pass

    def _serve_redirect(self, location: str) -> None:
        self.send_response(302)
        self._send_common_headers(None, 0, {"Location": location})
        self.end_headers()

    def _serve_overlay(self) -> None:
        try:
            body = _OVERLAY_FILE.read_bytes()
        except OSError:
            self._send_text(500, "叠加层页面文件缺失，请检查 app/obs/static/overlay.html")
            return
        self._send_bytes(
            200,
            body,
            "text/html; charset=utf-8",
            {"X-Content-Type-Options": "nosniff"},
        )

    def _serve_danmaku(self) -> None:
        try:
            body = _DANMAKU_FILE.read_bytes()
        except OSError:
            self._send_text(500, "弹幕姬页面文件缺失，请检查 app/obs/static/danmaku.html")
            return
        self._send_bytes(
            200,
            body,
            "text/html; charset=utf-8",
            {"X-Content-Type-Options": "nosniff"},
        )

    # ---------- SSE 实时推送 ----------
    def _serve_events(self) -> None:
        owner = self.owner
        client_queue: "queue.Queue[str | None]" = queue.Queue(maxsize=_MAX_CLIENT_QUEUE)
        owner.register_client(client_queue)
        try:
            try:
                self.connection.settimeout(5.0)
            except OSError:
                pass
            self.send_response(200)
            self._send_common_headers(
                "text/event-stream; charset=utf-8",
                None,
                {
                    "Transfer-Encoding": "chunked",
                    "X-Accel-Buffering": "no",
                    "X-Content-Type-Options": "nosniff",
                },
            )
            self.end_headers()

            initial = owner.resolve_state()
            self._write_sse(initial)

            last_ping = time.monotonic()
            while not owner._stop_event.is_set():
                try:
                    data = client_queue.get(timeout=0.5)
                except queue.Empty:
                    if self._peer_closed():
                        break
                    if time.monotonic() - last_ping >= _SSE_PING_INTERVAL:
                        try:
                            self._write_chunk(b": ping\n\n")
                        except OSError:
                            break
                        last_ping = time.monotonic()
                    continue
                if data is None:
                    break
                try:
                    self._write_chunk(f"data: {data}\n\n".encode("utf-8"))
                except OSError:
                    break
            try:
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                pass
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            owner.unregister_client(client_queue)

    def _peer_closed(self) -> bool:
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
        except (OSError, ValueError):
            return True
        if not readable:
            return False
        try:
            data = self.connection.recv(1, socket.MSG_PEEK)
        except (BlockingIOError, socket.timeout):
            return False
        except OSError:
            return True
        if data == b"":
            return True
        try:
            self.connection.recv(4096)
        except OSError:
            pass
        return False

    def _write_chunk(self, payload: bytes) -> None:
        self.wfile.write(f"{len(payload):X}\r\n".encode("ascii") + payload + b"\r\n")
        self.wfile.flush()

    def _write_sse(self, payload: Any) -> None:
        data = json.dumps(payload, ensure_ascii=False, default=str)
        self._write_chunk(f"data: {data}\n\n".encode("utf-8"))


class ObsOverlayServer:
    """OBS 叠加层本地服务：单端口 HTTP + SSE 实时推送。"""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8000,
        state_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.host = str(host or "127.0.0.1")
        try:
            self.port = int(port)
        except (TypeError, ValueError):
            self.port = 8000
        if self.port < 0:
            self.port = 0
        self.state_provider = state_provider

        self._lock = threading.RLock()
        self._server: _OverlayHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._actual_port: int | None = None
        self._running = False
        self._stop_event = threading.Event()

        self._clients_lock = threading.Lock()
        self._clients: set["queue.Queue[str | None]"] = set()

        self._state_lock = threading.Lock()
        self._last_state: dict[str, Any] | None = None
        self._danmaku_lock = threading.Lock()
        self._recent_danmaku: deque[dict[str, Any]] = deque(maxlen=_MAX_DANMAKU_HISTORY)

    # ---------- 生命周期 ----------
    def start(self) -> str:
        with self._lock:
            if self.is_running():
                return self.overlay_url()
            self._stop_event.clear()
            server = self._bind_server()
            self._server = server
            self._actual_port = int(server.server_address[1])
            self._running = True
            thread = threading.Thread(
                target=self._serve_loop,
                args=(server,),
                name="ObsOverlayHTTP",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return self.overlay_url()

    def stop(self) -> None:
        with self._lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._running = False
            self._stop_event.set()

        self._wake_all_clients()
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3.0)
        with self._clients_lock:
            self._clients.clear()

    def is_running(self) -> bool:
        with self._lock:
            return bool(
                self._running
                and self._server is not None
                and self._thread is not None
                and self._thread.is_alive()
            )

    def overlay_url(self) -> str:
        with self._lock:
            port = self._actual_port if self._actual_port is not None else self.port
        host = self.host
        if host in ("0.0.0.0", ""):
            host = "127.0.0.1"
        elif host == "::":
            host = "::1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{port}/overlay"

    def danmaku_overlay_url(self) -> str:
        base = self.overlay_url()
        if base.endswith("/overlay"):
            return base[: -len("/overlay")] + "/danmaku"
        return base.rstrip("/") + "/danmaku"

    def _bind_server(self) -> _OverlayHTTPServer:
        if self.port == 0:
            ports = [0]
        else:
            upper = min(self.port + 10, 65535)
            ports = list(range(self.port, upper + 1))
        last_error: OSError | None = None
        for candidate in ports:
            try:
                return _OverlayHTTPServer((self.host, candidate), _OverlayRequestHandler, self)
            except OSError as exc:
                last_error = exc
        raise OSError(
            f"无法在 {self.host}:{self.port} 至 {self.port + 10} 绑定 OBS 叠加层端口：{last_error}"
        ) from last_error

    def _serve_loop(self, server: _OverlayHTTPServer) -> None:
        try:
            server.serve_forever(poll_interval=0.1)
        except Exception:
            pass
        finally:
            with self._lock:
                if self._server is server:
                    self._running = False

    # ---------- 状态与广播 ----------
    def resolve_state(self) -> dict[str, Any]:
        provider = self.state_provider
        if provider is not None:
            try:
                state = provider()
            except Exception:
                state = None
            if isinstance(state, dict) and state:
                try:
                    return copy.deepcopy(state)
                except Exception:
                    return dict(state)
        with self._state_lock:
            if self._last_state is not None:
                try:
                    return copy.deepcopy(self._last_state)
                except Exception:
                    return dict(self._last_state)
        return default_state()

    def broadcast_state(self, state: dict[str, Any]) -> None:
        if not isinstance(state, dict):
            return
        try:
            payload = copy.deepcopy(state)
        except Exception:
            payload = dict(state)
        payload["type"] = "state"
        with self._state_lock:
            self._last_state = payload
        self._push(payload)

    def broadcast_notice(self, text: str, level: str = "info") -> None:
        level_value = str(level or "info").strip().lower()
        if level_value not in _VALID_NOTICE_LEVELS:
            level_value = "info"
        payload = {
            "type": "notice",
            "text": str(text),
            "level": level_value,
            "ts": time.time(),
        }
        self._push(payload)

    def broadcast_danmaku(self, msg: Any) -> None:
        if msg is None:
            return
        raw: Any = msg
        if not isinstance(raw, dict):
            to_dict = getattr(raw, "to_dict", None)
            if not callable(to_dict):
                return
            try:
                raw = to_dict()
            except Exception:
                return
        if not isinstance(raw, dict):
            return
        try:
            raw_copy = copy.deepcopy(raw)
        except Exception:
            raw_copy = dict(raw)
        data = _normalize_danmaku(raw_copy)
        payload = {"type": "danmaku", "data": data, "ts": time.time()}
        with self._danmaku_lock:
            self._recent_danmaku.append(data)
        self._push(payload)

    def recent_danmaku(self) -> list[dict[str, Any]]:
        with self._danmaku_lock:
            items = list(self._recent_danmaku)
        try:
            return copy.deepcopy(items)
        except Exception:
            return [dict(item) for item in items]

    # ---------- 客户端管理 ----------
    def register_client(self, client_queue: "queue.Queue[str | None]") -> None:
        with self._clients_lock:
            self._clients.add(client_queue)

    def unregister_client(self, client_queue: "queue.Queue[str | None]") -> None:
        with self._clients_lock:
            self._clients.discard(client_queue)

    def client_count(self) -> int:
        with self._clients_lock:
            return len(self._clients)

    def _wake_all_clients(self) -> None:
        with self._clients_lock:
            clients = list(self._clients)
        for client_queue in clients:
            self._enqueue(client_queue, None)

    def _push(self, payload: dict[str, Any]) -> None:
        try:
            data = json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            return
        with self._clients_lock:
            clients = list(self._clients)
        for client_queue in clients:
            self._enqueue(client_queue, data)

    @staticmethod
    def _enqueue(client_queue: "queue.Queue[str | None]", item: str | None) -> None:
        try:
            client_queue.put_nowait(item)
        except queue.Full:
            try:
                client_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                client_queue.put_nowait(item)
            except queue.Full:
                pass

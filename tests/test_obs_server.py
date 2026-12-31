from __future__ import annotations

import json
import socket
import threading
import time
from urllib.parse import urlparse

import pytest
import requests

from app.obs.server import ObsOverlayServer, default_state


def _base_url(server: ObsOverlayServer) -> str:
    url = server.start()
    assert url.endswith("/overlay")
    return url[: -len("/overlay")]


class SSECollector:
    """后台读取 SSE 流并记录 (monotonic_time, payload)。"""

    def __init__(self, url: str) -> None:
        self.url = url
        self.messages: list[tuple[float, dict]] = []
        self._lock = threading.Lock()
        self.done = threading.Event()
        self.error: Exception | None = None
        self.response: requests.Response | None = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> "SSECollector":
        self.thread.start()
        return self

    def _run(self) -> None:
        try:
            self.response = requests.get(
                self.url,
                stream=True,
                timeout=5,
                headers={"Accept": "text/event-stream"},
            )
            if self.response.status_code != 200:
                raise RuntimeError(f"SSE 状态码异常: {self.response.status_code}")
            for line in self.response.iter_lines(decode_unicode=True):
                if not line:
                    continue
                if line.startswith("data:"):
                    payload = json.loads(line[5:].strip())
                    with self._lock:
                        self.messages.append((time.monotonic(), payload))
        except Exception as exc:  # noqa: BLE001
            self.error = exc
        finally:
            self.done.set()

    def snapshot(self) -> list[tuple[float, dict]]:
        with self._lock:
            return list(self.messages)

    def wait_for(self, predicate, timeout: float = 2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for ts, payload in self.snapshot():
                if predicate(payload):
                    return ts, payload
            if self.done.is_set():
                break
            time.sleep(0.01)
        return None

    def close(self) -> None:
        if self.response is not None:
            try:
                self.response.close()
            except Exception:
                pass
        self.thread.join(timeout=3.0)


@pytest.fixture
def overlay_server():
    server = ObsOverlayServer(host="127.0.0.1", port=0)
    base = _base_url(server)
    try:
        yield server, base
    finally:
        server.stop()


def test_http_routes_headers_and_html(overlay_server):
    server, base = overlay_server
    assert server.is_running()
    parsed = urlparse(base)
    assert parsed.port and parsed.port > 0
    assert server.overlay_url() == f"http://127.0.0.1:{parsed.port}/overlay"

    health = requests.get(f"{base}/healthz", timeout=3)
    assert health.status_code == 200
    assert health.json() == {"ok": True}
    assert health.headers.get("Access-Control-Allow-Origin") == "*"
    cache_control = health.headers.get("Cache-Control", "")
    assert "no-store" in cache_control and "no-cache" in cache_control
    assert health.headers.get("Pragma") == "no-cache"

    page = requests.get(f"{base}/overlay", timeout=3)
    assert page.status_code == 200
    content_type = page.headers.get("Content-Type", "")
    assert content_type.startswith("text/html")
    assert "charset=utf-8" in content_type.lower()
    assert page.headers.get("Access-Control-Allow-Origin") == "*"
    assert "no-store" in page.headers.get("Cache-Control", "")
    html = page.text
    assert "弹幕点歌台" in html
    assert "textContent" in html
    assert "innerHTML" not in html
    assert "background: transparent" in html
    assert "overflow: hidden" in html
    assert "点歌 + 歌名" in html
    assert "/events" in html
    assert "/api/state" in html

    redirect = requests.get(f"{base}/", timeout=3, allow_redirects=False)
    assert redirect.status_code == 302
    assert redirect.headers.get("Location") == "/overlay"
    assert redirect.headers.get("Access-Control-Allow-Origin") == "*"

    followed = requests.get(f"{base}/", timeout=3)
    assert followed.status_code == 200
    assert followed.url.endswith("/overlay")
    assert "弹幕点歌台" in followed.text

    state_resp = requests.get(f"{base}/api/state", timeout=3)
    assert state_resp.status_code == 200
    assert state_resp.headers.get("Access-Control-Allow-Origin") == "*"
    state = state_resp.json()
    assert state["type"] == "state"
    assert state["playing"] is False
    assert state["current"] is None
    assert state["queue"] == []
    assert state["settings"]["theme_color"] == "#ec4141"
    assert state["settings"]["title"] == "弹幕点歌台"

    missing = requests.get(f"{base}/not-exist", timeout=3)
    assert missing.status_code == 404

    server.stop()
    assert not server.is_running()
    with pytest.raises(requests.RequestException):
        requests.get(f"{base}/healthz", timeout=1)


def test_state_provider_priority_and_cache_fallback():
    holder: dict[str, object] = {
        "state": {
            "type": "state",
            "playing": True,
            "current": {"name": "提供者歌曲", "artist": "提供者歌手"},
            "queue": [],
            "settings": {"title": "来自 Provider", "theme_color": "#3366ff"},
        }
    }

    def provider():
        value = holder["state"]
        if isinstance(value, Exception):
            raise value
        return value

    server = ObsOverlayServer(port=0, state_provider=provider)
    base = _base_url(server)
    try:
        resp = requests.get(f"{base}/api/state", timeout=3)
        assert resp.json()["current"]["name"] == "提供者歌曲"

        cached = {
            "type": "state",
            "playing": False,
            "paused": False,
            "current": {"name": "缓存歌曲", "artist": "缓存歌手"},
            "queue": [{"name": "缓存队列"}],
            "settings": {"title": "缓存标题"},
        }
        server.broadcast_state(cached)

        holder["state"] = {}
        resp = requests.get(f"{base}/api/state", timeout=3)
        assert resp.json()["current"]["name"] == "缓存歌曲"
        assert resp.json()["queue"][0]["name"] == "缓存队列"

        holder["state"] = RuntimeError("provider 故障")
        resp = requests.get(f"{base}/api/state", timeout=3)
        assert resp.json()["current"]["name"] == "缓存歌曲"

        holder["state"] = {"type": "state", "playing": False, "current": None, "queue": []}
        resp = requests.get(f"{base}/api/state", timeout=3)
        assert resp.json() == holder["state"]
    finally:
        server.stop()

    plain = ObsOverlayServer(port=0)
    plain_base = _base_url(plain)
    try:
        state = requests.get(f"{plain_base}/api/state", timeout=3).json()
        assert state == default_state()
    finally:
        plain.stop()


def test_sse_broadcast_state_and_notice_realtime():
    server = ObsOverlayServer(port=0)
    initial = {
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
        "settings": {"theme_color": "#ec4141", "title": "初始状态", "max_items": 8, "show_login": False},
    }
    server.broadcast_state(initial)
    base = _base_url(server)
    collector = SSECollector(f"{base}/events").start()
    collector2 = SSECollector(f"{base}/events").start()
    try:
        first = collector.wait_for(
            lambda m: m.get("type") == "state" and m.get("settings", {}).get("title") == "初始状态",
            timeout=2.0,
        )
        assert first is not None, f"未收到初始缓存 state: {collector.error}"
        assert collector2.wait_for(
            lambda m: m.get("type") == "state" and m.get("settings", {}).get("title") == "初始状态",
            timeout=2.0,
        ) is not None

        new_state = {
            "type": "state",
            "playing": True,
            "paused": False,
            "position_sec": 12.3,
            "duration_sec": 240.0,
            "current": {
                "sid": "123",
                "name": "测试歌曲",
                "artist": "测试歌手",
                "duration": 240.0,
                "cover_url": "",
                "platform": "wy",
                "uname": "点歌观众",
                "is_idle": False,
            },
            "queue": [
                {
                    "song": {"sid": "2", "name": "下一首", "artist": "歌手B", "duration": 200},
                    "uname": "观众B",
                    "is_idle": False,
                }
            ],
            "lyric_line": "第一行歌词",
            "notices": [],
            "login": {"logged_in": True, "nickname": "主播"},
            "danmaku": {"connected": True, "detail": "已连接"},
            "settings": {"theme_color": "#ff8800", "title": "弹幕点歌台", "max_items": 8},
        }
        sent_at = time.monotonic()
        server.broadcast_state(new_state)
        got = collector.wait_for(
            lambda m: m.get("type") == "state" and (m.get("current") or {}).get("name") == "测试歌曲",
            timeout=1.0,
        )
        assert got is not None, f"1 秒内未收到 state 推送: {collector.error}"
        received_at, payload = got
        assert received_at - sent_at < 1.0
        assert payload["playing"] is True
        assert payload["position_sec"] == pytest.approx(12.3)
        assert payload["current"]["uname"] == "点歌观众"
        assert payload["current"]["is_idle"] is False
        assert payload["lyric_line"] == "第一行歌词"
        assert collector2.wait_for(
            lambda m: m.get("type") == "state" and (m.get("current") or {}).get("name") == "测试歌曲",
            timeout=1.0,
        ) is not None

        notice_sent_at = time.monotonic()
        server.broadcast_notice("「点歌观众」点歌《测试歌曲》成功", "success")
        notice = collector.wait_for(
            lambda m: m.get("type") == "notice" and "测试歌曲" in m.get("text", ""),
            timeout=1.0,
        )
        assert notice is not None, f"1 秒内未收到 notice 推送: {collector.error}"
        notice_at, notice_payload = notice
        assert notice_at - notice_sent_at < 1.0
        assert notice_payload["type"] == "notice"
        assert notice_payload["level"] == "success"
        assert isinstance(notice_payload["ts"], (int, float))
        assert collector2.wait_for(
            lambda m: m.get("type") == "notice" and "测试歌曲" in m.get("text", ""),
            timeout=1.0,
        ) is not None

        server.broadcast_notice("未知级别提示", "weird-level")
        normalized = collector.wait_for(
            lambda m: m.get("type") == "notice" and m.get("text") == "未知级别提示",
            timeout=1.0,
        )
        assert normalized is not None
        assert normalized[1]["level"] == "info"

        server.broadcast_notice("", "info")
        server.broadcast_notice("异常级别对象", None)
        assert collector.wait_for(
            lambda m: m.get("type") == "notice" and m.get("text") == "异常级别对象",
            timeout=1.0,
        ) is not None

        collector2.close()
        deadline = time.monotonic() + 2.0
        while server.client_count() > 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.client_count() <= 1
        server.broadcast_notice("断开后仍可广播", "info")
        assert collector.wait_for(
            lambda m: m.get("type") == "notice" and m.get("text") == "断开后仍可广播",
            timeout=1.0,
        ) is not None

        server.stop()
        assert collector.done.wait(2.0), "stop() 后 SSE 连接应被关闭"
        assert not server.is_running()
    finally:
        collector.close()
        collector2.close()
        server.stop()


def test_broadcast_is_fast_and_safe_without_clients():
    server = ObsOverlayServer(port=0)
    base = _base_url(server)
    collector = SSECollector(f"{base}/events").start()
    try:
        assert collector.wait_for(lambda m: m.get("type") == "state", timeout=2.0) is not None
        start = time.perf_counter()
        for index in range(200):
            server.broadcast_state({"type": "state", "current": {"name": f"歌曲{index}"}, "queue": []})
            server.broadcast_notice(f"通知{index}", "info")
        elapsed = time.perf_counter() - start
        assert elapsed < 1.0, f"广播耗时过长: {elapsed:.3f}s"
        assert server.client_count() == 1
    finally:
        collector.close()
        server.stop()

    server2 = ObsOverlayServer(port=0)
    try:
        start = time.perf_counter()
        server2.broadcast_state({"type": "state", "current": None, "queue": []})
        server2.broadcast_notice("无客户端", "warn")
        assert time.perf_counter() - start < 0.05
    finally:
        server2.stop()


def test_port_in_use_falls_back_within_ten_ports():
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    occupied_port = blocker.getsockname()[1]

    server = ObsOverlayServer(host="127.0.0.1", port=occupied_port)
    try:
        url = server.start()
        actual_port = urlparse(url).port
        assert actual_port is not None
        assert occupied_port < actual_port <= occupied_port + 10
        assert server.is_running()
        assert requests.get(f"http://127.0.0.1:{actual_port}/healthz", timeout=3).json() == {"ok": True}
        assert server.start() == url
    finally:
        server.stop()
        blocker.close()

    assert not server.is_running()
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", actual_port))
    finally:
        probe.close()


def test_stop_idempotent_and_restart_on_random_port():
    server = ObsOverlayServer(port=0)
    server.stop()
    assert not server.is_running()

    url1 = server.start()
    port1 = urlparse(url1).port
    assert port1 and port1 > 0
    assert server.is_running()
    server.stop()
    assert not server.is_running()
    server.stop()

    url2 = server.start()
    port2 = urlparse(url2).port
    try:
        assert port2 and port2 > 0
        assert server.is_running()
        assert requests.get(f"http://127.0.0.1:{port2}/healthz", timeout=3).status_code == 200
    finally:
        server.stop()

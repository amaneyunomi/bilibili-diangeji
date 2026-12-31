from __future__ import annotations

import hashlib
import json
import struct
import time
from pathlib import Path
from unittest.mock import MagicMock

import brotli
import pytest

from app.bilibili.protocol import (
    OP_AUTH_REPLY,
    OP_DANMAKU_MESSAGE,
    BiliPacketBuffer,
    pack_packet,
)
from app.bilibili.web_client import (
    APP_KEY,
    APP_SEC,
    BiliWebLoginClient,
    app_sign,
    generate_buvid,
    wbi_sign,
)
from app.bilibili.web_danmaku import BiliWebDanmakuClient


def test_app_sign_matches_md5_sorted_query():
    params = {"local_id": "0", "platform": "android", "mobi_app": "android_hd"}
    signed = app_sign(params, ts=1700000000)
    assert "sign" in signed
    assert "sign" not in params
    base = dict(params, appkey=APP_KEY, ts="1700000000")
    expected_query = "&".join(f"{k}={base[k]}" for k in sorted(base))
    expected = hashlib.md5((expected_query + APP_SEC).encode()).hexdigest()
    assert signed["sign"] == expected


def test_wbi_sign_filters_special_chars():
    params = {"id": 123, "msg": "a!b'c(d)*e"}
    signed = wbi_sign(params, "7cd084941338484aae1ad9425b84077c", "4932caff0ff746eab6042ad3e5f91fc8", wts=1700000000)
    assert signed["msg"] == "abcde"
    assert "w_rid" in signed
    assert len(signed["w_rid"]) == 32


def test_generate_buvid_format():
    b = generate_buvid()
    assert b.startswith("XY")
    assert len(b) == 37
    assert b[2:].isalnum()


class FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, post_payloads=None, get_routes=None):
        self.headers = {}
        self.cookies = MagicMock()
        store: dict[str, str] = {}
        self.cookies.get_dict.side_effect = lambda: dict(store)
        self.cookies.set.side_effect = lambda k, v, **kw: store.__setitem__(k, v)
        self.cookies.clear.side_effect = lambda: store.clear()
        self._store = store
        self.post_payloads = list(post_payloads or [])
        self.get_routes = dict(get_routes or {})
        self.posts: list[tuple] = []
        self.gets: list[tuple] = []

    def __iter__(self):
        return iter([])

    def post(self, url, params=None, headers=None, timeout=None):
        self.posts.append((url, params, headers))
        item = self.post_payloads.pop(0)
        return item if isinstance(item, FakeResponse) else FakeResponse(item)

    def get(self, url, params=None, headers=None, timeout=None):
        self.gets.append((url, params, headers))
        for key, val in self.get_routes.items():
            if key in url:
                return val if isinstance(val, FakeResponse) else FakeResponse(val)
        return FakeResponse({"code": -404, "message": "not found"})


@pytest.mark.parametrize(
    "code,expected",
    [(86039, "waiting"), (86101, "waiting"), (86090, "scanned"), (86038, "expired"), (-999, "error")],
)
def test_poll_qr_non_success_states(tmp_path, code, expected):
    session = FakeSession(post_payloads=[{"code": code, "message": "提示"}])
    client = BiliWebLoginClient(session=session, data_dir=tmp_path)
    result = client.poll_qr("abc")
    assert result["status"] == expected
    assert "sign" in session.posts[0][1]
    assert session.posts[0][2]["app-key"] == "android_hd"


def test_poll_qr_success_extracts_cookies_and_persists(tmp_path):
    session = FakeSession(
        post_payloads=[
            {
                "code": 0,
                "data": {
                    "mid": 777,
                    "cookie_info": {
                        "cookies": [
                            {"name": "SESSDATA", "value": "sess123"},
                            {"name": "bili_jct", "value": "csrf123"},
                            {"name": "DedeUserID", "value": "777"},
                        ]
                    },
                },
            }
        ],
        get_routes={
            "/nav": {
                "code": 0,
                "data": {"isLogin": True, "mid": 777, "uname": "主播昵称", "face": "https://face"},
            }
        },
    )
    client = BiliWebLoginClient(session=session, data_dir=tmp_path)
    res = client.poll_qr("auth-code")
    assert res["status"] == "success"
    assert res["user"]["nickname"] == "主播昵称"
    assert res["user"]["user_id"] == "777"
    assert client.is_logged_in() is True
    assert session.get_routes["/nav"]
    assert (tmp_path / "bili_session.json").exists()

    # 重新实例化能从文件恢复 cookie
    client2 = BiliWebLoginClient(session=FakeSession(), data_dir=tmp_path)
    assert client2.is_logged_in() is True

    client.logout()
    assert not (tmp_path / "bili_session.json").exists()
    assert client.is_logged_in() is False


def test_get_my_live_room_id_reads_lowercase_roomid(tmp_path):
    session = FakeSession(
        get_routes={
            "/nav": {"code": 0, "data": {"isLogin": True, "mid": 2, "uname": "A"}},
            "getRoomInfoOld": {"code": 0, "data": {"roomStatus": 1, "roomid": 1024}},
        }
    )
    session.cookies.set("SESSDATA", "x")
    client = BiliWebLoginClient(session=session, data_dir=tmp_path)
    assert client.get_my_live_room_id() == "1024"

    session2 = FakeSession(
        get_routes={
            "/nav": {"code": 0, "data": {"isLogin": True, "mid": 3, "uname": "B"}},
            "getRoomInfoOld": {"code": 0, "data": {"roomStatus": 0, "roomid": 0}},
        }
    )
    session2.cookies.set("SESSDATA", "x")
    client2 = BiliWebLoginClient(session=session2, data_dir=tmp_path)
    assert client2.get_my_live_room_id() == ""


def test_packet_buffer_handles_version_2_and_3_compressed_nested():
    inner1 = pack_packet(b'{"cmd":"DANMU_MSG"}', OP_DANMAKU_MESSAGE, 0, 1)
    inner2 = pack_packet(b'{"cmd":"DANMU_MSG","info":[]}', OP_DANMAKU_MESSAGE, 0, 1)
    comp2 = pack_packet(brotli.compress(inner1), OP_DANMAKU_MESSAGE, 2, 1)
    comp3 = pack_packet(brotli.compress(inner2), OP_DANMAKU_MESSAGE, 3, 1)
    stream = comp2 + comp3
    buf = BiliPacketBuffer()
    got = []
    for i in range(0, len(stream), 7):
        got.extend(buf.feed(stream[i:i + 7]))
    assert len(got) == 2
    assert all(op == OP_DANMAKU_MESSAGE for op, _, _ in got)
    assert buf.pending_bytes == 0


class FakeWebSocket:
    def __init__(self, packets: list[bytes]):
        self.sent: list[bytes] = []
        self._packets = list(packets)
        self.closed = False

    def settimeout(self, t):
        pass

    def send_binary(self, data: bytes):
        self.sent.append(data)

    def recv(self):
        if self._packets:
            return self._packets.pop(0)
        time.sleep(0.01)
        raise TimeoutError("timeout")

    def shutdown(self):
        self.closed = True

    def close(self):
        self.closed = True


def test_web_danmaku_client_resolves_short_room_and_parses_dm():
    session = FakeSession(
        get_routes={
            "room_init": {"code": 0, "data": {"room_id": 7734200}},
            "/nav": {
                "code": 0,
                "data": {
                    "wbi_img": {
                        "img_url": "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                        "sub_url": "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6042ad3e5f91fc8.png",
                    }
                },
            },
            "getDanmuInfo": {
                "code": 0,
                "data": {
                    "token": "tok-1",
                    "host_list": [{"host": "test.bilibili.com", "wss_port": 443}],
                },
            },
        }
    )
    auth_reply = pack_packet(b'{"code":0}', OP_AUTH_REPLY, 1, 1)
    dm_body = json.dumps(
        {"cmd": "DANMU_MSG", "info": [[0, 0, 0, 0, int(time.time() * 1000)], "点歌 晴天", [12345, "观众甲"]]}
    ).encode("utf-8")
    dm_pkt = pack_packet(dm_body, OP_DANMAKU_MESSAGE, 0, 1)
    comp_dm = pack_packet(brotli.compress(dm_pkt), OP_DANMAKU_MESSAGE, 3, 1)
    fake_ws = FakeWebSocket([auth_reply + comp_dm])

    messages = []
    statuses = []
    client = BiliWebDanmakuClient(
        room_id="6",
        session=session,
        admin_uids=["999"],
        uid_provider=lambda: "777",
    )
    client._create_ws_connection = lambda url, cookie="": fake_ws  # type: ignore[method-assign]
    client.set_callbacks(on_message=messages.append, on_status=lambda s, d: statuses.append(s))

    orig_parse = __import__("app.bilibili.web_danmaku", fromlist=["parse_message"]).parse_message

    def tracked_parse(op, body, admins):
        result = orig_parse(op, body, admins)
        stop_event.is_set.return_value = True
        return result

    import app.bilibili.web_danmaku as wd
    orig = wd.parse_message
    wd.parse_message = tracked_parse
    stop_event = MagicMock()
    stop_event.is_set.return_value = False
    try:
        client._connect_and_listen(stop_event)
    finally:
        wd.parse_message = orig

    assert session.gets[0][1] == {"id": "6"}
    assert len(fake_ws.sent) == 1
    auth_len = struct.unpack("!I", fake_ws.sent[0][:4])[0]
    auth_json = json.loads(fake_ws.sent[0][16:auth_len].decode("utf-8"))
    assert auth_json["roomid"] == 7734200
    assert auth_json["protover"] == 3
    assert auth_json["key"] == "tok-1"
    assert auth_json["uid"] == 777
    assert len(messages) == 1
    assert messages[0].uname == "观众甲"
    assert messages[0].msg == "点歌 晴天"
    assert "connected" in statuses

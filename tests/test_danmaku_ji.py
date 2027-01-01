import os
import sys
import time

import pytest
import requests
from PySide6.QtWidgets import QApplication

from app.bilibili.protocol import extract_danmaku
from app.gui.danmaku_widgets import (
    DanmakuFeedWidget,
    DanmakuOverlayWindow,
    format_danmaku_segments,
    segments_to_html,
)
from app.models import DanmakuMessage
from app.obs.server import ObsOverlayServer


@pytest.fixture(scope="module")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication(sys.argv)
    yield app


def test_danmaku_message_roundtrip_with_kind_fields():
    msg = DanmakuMessage(
        uid="42", uname="老板", msg="好听", kind="super_chat", price=30.0,
        medal_name="牌子", medal_level=18, medal_color="#ff0000",
    )
    restored = DanmakuMessage.from_dict(msg.to_dict())
    assert restored.kind == "super_chat"
    assert restored.price == 30.0
    assert restored.medal_name == "牌子"
    assert restored.medal_level == 18


def test_extract_super_chat_gift_and_guard():
    sc = extract_danmaku({
        "cmd": "SUPER_CHAT_MESSAGE",
        "data": {"uid": 1, "price": 50, "message": "点歌 晴天",
                 "user_info": {"uname": "金主"}},
    })
    assert sc is not None and sc.kind == "super_chat" and sc.price == 50.0

    gift = extract_danmaku({
        "cmd": "SEND_GIFT",
        "data": {"uid": 2, "uname": "土豪", "giftName": "小花花", "num": 5, "total_coin": 5000},
    })
    assert gift is not None and gift.kind == "gift" and gift.gift_num == 5
    assert gift.price == pytest.approx(5.0)


def test_segments_html_escapes_user_content():
    msg = DanmakuMessage(uid="1", uname="<script>x</script>", msg="<b>点歌</b>")
    html_text = segments_to_html(format_danmaku_segments(msg))
    assert "<script>" not in html_text
    assert "&lt;script&gt;" in html_text


def test_feed_and_overlay_widgets(qapp):
    feed = DanmakuFeedWidget()
    feed.append_message(DanmakuMessage(uid="1", uname="a", msg="点歌 晴天"))
    feed.append_message(DanmakuMessage(uid="2", uname="b", msg="", kind="gift", gift_name="辣条", gift_num=1))
    assert len(feed.messages) == 2

    feed.set_show_gifts(False)
    assert len(feed.messages) == 1

    overlay = DanmakuOverlayWindow()
    overlay.append_message(DanmakuMessage(uid="1", uname="a", msg="你好"))
    deadline = time.time() + 2
    while not overlay.messages and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert len(overlay.messages) == 1
    overlay.close()
    feed.close()


def test_obs_danmaku_route_and_broadcast():
    server = ObsOverlayServer(host="127.0.0.1", port=0)
    try:
        server.start()
        url = server.danmaku_overlay_url()
        page = requests.get(url, timeout=3)
        assert page.status_code == 200
        assert "弹幕" in page.text
        server.broadcast_danmaku(DanmakuMessage(uid="1", uname="测试", msg="点歌 晴天"))
        api = requests.get(url.replace("/danmaku", "/api/danmaku"), timeout=3).json()
        assert any(item.get("uname") == "测试" for item in (api.get("items") or api.get("data") or [])) or "测试" in str(api)
    finally:
        server.stop()

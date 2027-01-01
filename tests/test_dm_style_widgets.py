from __future__ import annotations

import time

from app.gui.danmaku_widgets import (
    DANMAKU_STYLES,
    DanmakuFeedWidget,
    DanmakuOverlayWindow,
    normalize_danmaku_style,
)
from app.models import DanmakuMessage


def test_styles_normalization_and_presets():
    keys = [key for key, _label in DANMAKU_STYLES]
    assert keys == ["modern", "classic", "minimal", "fly"]
    assert normalize_danmaku_style("classic") == "classic"
    assert normalize_danmaku_style("unknown-style") == "modern"


def test_feed_style_config_and_signal(qapp):
    feed = DanmakuFeedWidget()
    feed.append_message(DanmakuMessage(uid="1", uname="测试", msg="点歌 晴天"))
    received = []
    feed.styleChanged.connect(received.append)

    feed.set_style_config({"style": "classic", "bg_opacity": 0.6, "stroke": True})
    assert feed.get_style_config()["style"] == "classic"
    assert len(feed.messages) == 1

    idx = feed.style_combo.findData("minimal")
    feed.style_combo.setCurrentIndex(idx)
    assert received and received[-1]["style"] == "minimal"
    assert len(feed.messages) == 1
    feed.close()


def test_overlay_style_switch_and_fly(qapp):
    overlay = DanmakuOverlayWindow()
    overlay.resize(480, 360)
    overlay.show()
    qapp.processEvents()

    for style in ("classic", "minimal", "modern"):
        overlay.set_style_config({"style": style})
        assert overlay.get_style_config()["style"] == style
        overlay.add_test_messages()
        qapp.processEvents()
        assert len(overlay._entries) >= 1

    overlay.set_style_config({"style": "fly"})
    overlay.append_message(DanmakuMessage(uid="1", uname="横飞用户", msg="23333333"))
    deadline = time.time() + 2.0
    while not overlay.fly_items and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    assert overlay.fly_items, "fly style should spawn flying items"
    assert len(overlay.active_fly_widgets()) == len(overlay.fly_items)
    assert len(overlay.messages) >= 1

    overlay.set_style_config({"style": "classic"})
    assert overlay.fly_items == []
    overlay.append_message(DanmakuMessage(uid="2", uname="列表用户", msg="回来了"))
    qapp.processEvents()
    assert len(overlay._entries) >= 1
    overlay.clear_messages()
    assert overlay.messages == [] and overlay._entries == []
    overlay.close()

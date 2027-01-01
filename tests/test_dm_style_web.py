import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import requests

from app.models import DanmakuMessage
from app.obs.server import ObsOverlayServer

HTML_PATH = Path(__file__).resolve().parents[1] / "app" / "obs" / "static" / "danmaku.html"


@pytest.fixture
def dm_server():
    server = ObsOverlayServer(host="127.0.0.1", port=0)
    try:
        server.start()
        yield server
    finally:
        server.stop()


def test_danmaku_html_has_style_presets_and_custom_params(dm_server):
    resp = requests.get(dm_server.danmaku_overlay_url() + "?style=classic&namecolor=ffcc00&bgalpha=0.3", timeout=3)
    assert resp.status_code == 200
    html = resp.text
    for token in (
        'data-dm-style',
        '"classic"',
        '"minimal"',
        '"fly"',
        'namecolor',
        'textcolor',
        'bgcolor',
        'bgalpha',
        'stroke',
        'speed',
        '@keyframes dm-fly',
        'window.__dmStyleInfo',
    ):
        assert token in html


def test_danmaku_script_node_syntax(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    html = HTML_PATH.read_text(encoding="utf-8")
    match = re.search(r"<script>(.*?)</script>", html, re.S)
    assert match
    script_file = tmp_path / "danmaku.js"
    script_file.write_text(match.group(1), encoding="utf-8")
    proc = subprocess.run([node, "--check", str(script_file)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def _start_edge(pw):
    last_err = None
    for kwargs in ({"channel": "msedge"}, {}):
        try:
            return pw.chromium.launch(headless=True, **kwargs)
        except Exception as exc:  # pragma: no cover
            last_err = exc
    raise RuntimeError(f"no browser available: {last_err}")


def test_danmaku_web_styles_in_real_browser(dm_server):
    playwright = pytest.importorskip("playwright.sync_api")
    try:
        pw = playwright.sync_playwright().start()
        browser = _start_edge(pw)
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"playwright browser unavailable: {exc}")

    base = dm_server.danmaku_overlay_url()
    try:
        page = browser.new_page(viewport={"width": 1280, "height": 600})

        # 1. classic
        page.goto(base + "?style=classic&namecolor=ffcc00&bgalpha=0.3", wait_until="domcontentloaded")
        page.wait_for_function("window.__dmStyleInfo && window.__dmStyleInfo.style === 'classic'")
        info = page.evaluate("window.__dmStyleInfo")
        assert info["nameColor"] == "#ffcc00"
        assert abs(info["bgAlpha"] - 0.3) < 1e-6
        assert info["stroke"] is True
        assert page.evaluate("document.documentElement.dataset.dmStyle") == "classic"

        # Inject via real broadcast so /api/danmaku + SSE path is covered too
        dm_server.broadcast_danmaku(DanmakuMessage(uid="1", uname="测试用户", msg="点歌 晴天"))
        dm_server.broadcast_danmaku(
            DanmakuMessage(uid="2", uname="金主", msg="好耶", kind="super_chat", price=50)
        )
        dm_server.broadcast_danmaku(
            DanmakuMessage(uid="3", uname="观众", msg="", kind="gift", gift_name="辣条", gift_num=2)
        )
        page.wait_for_function("window.__dmDebug.getEntryCount() >= 3", timeout=5000)
        rows = page.locator(".dm-item.dm-simple")
        assert rows.count() >= 3
        texts = [rows.nth(i).inner_text() for i in range(rows.count())]
        assert any("测试用户" in t and "点歌 晴天" in t for t in texts)
        assert any("SC" in t and "好耶" in t for t in texts)
        assert any("礼物" in t and "辣条" in t for t in texts)
        bg = rows.nth(0).evaluate("el => getComputedStyle(el).backgroundColor")
        assert "0.3" in bg

        # 2. minimal
        page.goto(base + "?style=minimal&textcolor=00ffcc", wait_until="domcontentloaded")
        page.wait_for_function("window.__dmStyleInfo && window.__dmStyleInfo.style === 'minimal'")
        dm_server.broadcast_danmaku(DanmakuMessage(uid="4", uname="极简", msg="透明测试"))
        page.wait_for_function("window.__dmDebug.getEntryCount() >= 1", timeout=5000)
        bg_min = page.locator(".dm-item.dm-simple").first.evaluate("el => getComputedStyle(el).backgroundColor")
        assert bg_min == "rgba(0, 0, 0, 0)"
        dm_style_color = page.locator(".dm-item.dm-simple .dm-text").first.evaluate("el => getComputedStyle(el).color")
        assert "0, 255, 204" in dm_style_color

        # 3. fly
        page.goto(base + "?style=fly&speed=300&font=24", wait_until="domcontentloaded")
        page.wait_for_function("window.__dmStyleInfo && window.__dmStyleInfo.style === 'fly'")
        assert page.evaluate("window.__dmStyleInfo.maxItems") == 30
        for i in range(6):
            dm_server.broadcast_danmaku(DanmakuMessage(uid=str(100 + i), uname=f"飞{i}", msg=f"横飞弹幕{i}"))
        page.wait_for_function("window.__dmDebug.getFlyCount() >= 3", timeout=5000)
        count = page.locator(".fly-dm").count()
        assert count >= 3
        # non-fly vertical list should stay empty in fly mode
        assert page.evaluate("window.__dmDebug.getEntryCount()") == 0

        # 4. invalid style falls back to modern
        page.goto(base + "?style=bogus", wait_until="domcontentloaded")
        page.wait_for_function("window.__dmStyleInfo")
        assert page.evaluate("window.__dmStyleInfo.style") == "modern"

        page.close()
    finally:
        browser.close()
        pw.stop()

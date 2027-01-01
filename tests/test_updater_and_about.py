from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from app.core import updater
from app.gui.about_page import AboutPage
from app.version import APP_VERSION, REPO_NAME, REPO_OWNER, REPO_URL


def test_version_comparison():
    assert updater.parse_version("v1.2.3") == (1, 2, 3)
    assert updater.parse_version("1.0") == (1, 0, 0)
    assert updater.parse_version("v2026.12.31") == (2026, 12, 31)
    assert updater.is_newer_version("v1.0.1", "1.0.0")
    assert updater.is_newer_version("v1.1.0", "1.0.9")
    assert not updater.is_newer_version("1.0.0", "1.0.0")
    assert not updater.is_newer_version("v1.0.0", "1.0.0")
    assert not updater.is_newer_version("v0.9.9", "1.0.0")


def test_pick_asset_prefers_portable_or_zip():
    assets = [
        {"name": "source.tar.gz", "url": "https://x/tar.gz"},
        {"name": "BiliOrderSong-win64.zip", "url": "https://x/zip", "size": 100},
        {"name": "BiliOrderSong-Portable.exe", "url": "https://x/exe", "size": 50},
    ]
    assert updater.pick_asset(assets, prefer_zip=True)["name"] == "BiliOrderSong-win64.zip"
    assert updater.pick_asset(assets, prefer_zip=False)["name"] == "BiliOrderSong-Portable.exe"
    assert updater.pick_asset([], prefer_zip=False) is None


class _FakeResp:
    def __init__(self, status_code: int, payload, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = {"Content-Length": str(len(b"".join(payload)))} if isinstance(payload, list) and payload and isinstance(payload[0], bytes) else {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1):
        if isinstance(self._payload, list):
            for b in self._payload:
                yield b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        for suffix, resp in self.routes.items():
            if url.endswith(suffix):
                if isinstance(resp, Exception):
                    raise resp
                return resp
        raise AssertionError(f"unexpected url {url}")


def _release_item(tag="v2.0.0", prerelease=False, draft=False):
    return {
        "tag_name": tag,
        "name": f"Release {tag}",
        "body": "修复 bug\n新增功能",
        "html_url": f"{REPO_URL}/releases/tag/{tag}",
        "prerelease": prerelease,
        "draft": draft,
        "assets": [
            {
                "name": "BiliOrderSong-win64.zip",
                "browser_download_url": f"https://github.com/{REPO_OWNER}/{REPO_NAME}/releases/download/{tag}/BiliOrderSong-win64.zip",
                "size": 1024,
            }
        ],
    }


def test_fetch_latest_release_direct():
    sess = _FakeSession({"/releases/latest": _FakeResp(200, _release_item("v1.1.0"))})
    rel = updater.fetch_latest_release(session=sess, timeout=5)
    assert rel is not None and rel.tag == "v1.1.0"
    assert len(sess.calls) == 1


def test_fetch_latest_release_fallback_list_skips_draft_and_prerelease():
    items = [
        _release_item("v3.0.0", prerelease=True),
        _release_item("v2.5.0", draft=True),
        _release_item("v2.1.0"),
        _release_item("v1.9.0"),
    ]
    sess = _FakeSession(
        {
            "/releases/latest": _FakeResp(404, {}),
            "per_page=20": _FakeTestResp(items),
        }
    )
    # match param urls in fallback
    class Sess(_FakeSession):
        def get(self, url, **kwargs):
            if url.endswith("/releases/latest"):
                return _FakeResp(404, {})
            return _FakeResp(200, items)

    rel = updater.fetch_latest_release(session=Sess({}))
    assert rel is not None and rel.tag == "v2.1.0"

    rel_pre = updater.fetch_latest_release(session=Sess({}), include_prerelease=True)
    assert rel_pre.tag in ("v3.0.0", "v2.5.0", "v2.1.0")  # draft 2.5.0 也会被跳过，最高非草稿为 v3.0.0
    assert rel_pre.tag == "v3.0.0"


class _FakeTestResp:
    def __init__(self, items):
        self.items = items


def test_fetch_latest_release_empty_repo_returns_none():
    class Sess:
        def get(self, url, **kwargs):
            if url.endswith("/releases/latest"):
                return _FakeResp(404, {})
            return _FakeResp(200, [])

    assert updater.fetch_latest_release(session=Sess()) is None


def test_download_asset_progress_and_cancel(tmp_path, monkeypatch):
    data = b"x" * (300 * 1024)
    asset = {"name": "BiliOrderSong-Portable.exe", "url": "https://dl.test/pkg.exe", "size": len(data)}
    progress = []

    def fake_get(url, **kwargs):
        return _FakeResp(200, [data[:100000], data[100000:]])

    monkeypatch.setattr(updater.requests, "get", fake_get)
    out = updater.download_asset(asset, tmp_path, progress_cb=lambda r, t: progress.append((r, t)))
    assert out.read_bytes() == data
    assert len(progress) == 2

    cancelled = []
    monkeypatch.setattr(
        updater.requests,
        "get",
        lambda url, **kw: _FakeResp(200, [data[:50000], data[50000:]]),
    )
    with pytest.raises(InterruptedError):
        updater.download_asset(asset, tmp_path / "cancelled", cancel_check=lambda: True)
    assert not (tmp_path / "cancelled" / asset["name"]).exists()


def test_about_page_repo_and_check_ui(qapp, store):
    store.update(auto_check_update=True)
    page = AboutPage(store, None)
    labels = page.findChildren(type(page.status_label))
    texts = [l.text() for l in labels]
    assert any(REPO_URL in t for t in texts)
    assert page.auto_check_box.isChecked() is True

    page.auto_check_box.setChecked(False)
    assert store.config.auto_check_update is False

    rel = updater.ReleaseInfo(
        tag="v99.0.0",
        name="测试新版",
        notes="新增关于页面与自动更新",
        html_url=f"{REPO_URL}/releases/tag/v99.0.0",
        assets=[],
    )
    page._on_check_result((rel, False))
    assert "v99.0.0" in page.status_label.text()
    assert page.download_btn.isEnabled() is True
    assert "新增关于页面" in page.notes_edit.toPlainText()

    page._on_check_result((None, False))
    assert "暂未发布" in page.status_label.text()
    page.deleteLater()


def test_main_window_has_four_nav_items_without_numbers(qapp, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
    from app.config import ConfigStore
    from app.gui.main_window import MainWindow
    from tests.test_main_window import DummyNetease, DummyObs, DummyPlayer
    from app.core.service import OrderSongService

    st = ConfigStore(tmp_path)
    st.update(idle_playlist_id="")
    svc = OrderSongService(store=st, netease=DummyNetease(), player=DummyPlayer(), obs_factory=DummyObs)
    monkeypatch.setattr(svc, "start", lambda: None)
    win = MainWindow(store=st, service=svc)
    assert win.stack.count() == 4
    assert win.nav_list.count() == 4
    texts = [win.nav_list.item(i).text() for i in range(4)]
    assert all(not t[:1].isdigit() for t in texts)
    assert not hasattr(win, "obs_url_top_edit")
    assert "关于" in win.nav_list.item(3).text()
    win.nav_list.setCurrentRow(3)
    qapp.processEvents()
    assert win.stack.currentWidget() is win.about_page

    # 界面中不显示 versionCode
    about_texts = [lbl.text() for lbl in win.about_page.findChildren(type(win.about_page.status_label))]
    assert all("代码号" not in t and "版本代码" not in t for t in about_texts)
    win.close()
    qapp.processEvents()


def test_version_code_priority_over_tag():
    from app.version import VERSION_CODE

    assert VERSION_CODE >= 1

    # notes 中的 versionCode 不参与判断（保持 Release Note 纯净），从 tag 中读取兼容值
    r = updater.ReleaseInfo("v0.1", "旧标签但新构建", "versionCode: 5", "https://example.com", [])
    assert updater.is_update_available(r, current_code=VERSION_CODE) is False
    assert updater.clean_release_notes("修复 bug\nversionCode: 5\n新增功能") == "修复 bug\n新增功能"

    r_tag = updater.ReleaseInfo("v1.0.0-versionCode:5", "标签带代码号", "", "https://example.com", [])
    assert updater.is_update_available(r_tag, current_code=VERSION_CODE) is True
    assert r_tag.version_code == 5

    # 高 tag 但 version.json 代码号相同则不更新
    r2 = updater.ReleaseInfo("v99.9.9", "高tag同代码号", "正常更新说明", "https://example.com", [])
    r2.version_code = 1
    assert updater.is_update_available(r2, current_code=1) is False

    r3 = updater.ReleaseInfo("v0.5", "低代码号", "正常更新说明", "https://example.com", [])
    r3.version_code = 2
    assert updater.is_update_available(r3, current_code=2) is False
    assert updater.is_update_available(r3, current_code=3) is False


def test_version_code_from_version_json_asset(monkeypatch):
    from app.version import VERSION_CODE

    class _Resp:
        status_code = 200

        def json(self):
            return {"versionName": "1.2.0", "versionCode": 42}

    monkeypatch.setattr(updater.requests, "get", lambda url, **kw: _Resp())
    r = updater.ReleaseInfo(
        tag="v1.2.0",
        name="1.2.0",
        notes="",
        html_url="",
        assets=[{"name": "version.json", "url": "https://example.com/version.json"}],
    )
    assert updater.is_update_available(r, current_code=VERSION_CODE) is True
    assert r.version_code == 42
    assert updater.is_update_available(r, current_code=42) is False
    assert updater.is_update_available(r, current_code=100) is False


def test_mirror_url_builders_and_default_choice():
    from app.config import AppConfig

    assert AppConfig().update_mirror == "自动选择"
    raw = "https://github.com/amaneyunomi/bilibili-diangeji/releases/download/v1/a.exe"
    assert updater.apply_mirror_to_url(raw, "") == raw
    assert updater.apply_mirror_to_url(raw, "https://ghproxy.net/") == "https://ghproxy.net/" + raw
    assert updater.apply_mirror_to_url("https://ghproxy.net/" + raw, "https://ghproxy.net") == "https://ghproxy.net/" + raw
    assert updater.normalize_mirror_choice("auto") == "自动选择"
    assert updater.normalize_mirror_choice("ghproxy-net") == "ghproxy-net"

    auto_urls = updater.download_url_candidates(raw, "自动选择")
    assert auto_urls[0] == raw
    assert any(u.startswith("https://gh-proxy.com/") for u in auto_urls)
    assert any(u.startswith("https://ghproxy.net/") for u in auto_urls)

    direct_urls = updater.download_url_candidates(raw, "direct")
    assert direct_urls == [raw]

    manual_urls = updater.download_url_candidates(raw, "ghproxy-net")
    assert manual_urls[0].startswith("https://ghproxy.net/")
    assert raw in manual_urls

    api_auto = updater.api_mirror_candidates("自动选择")
    assert all(opt["supports_api"] for opt in api_auto)
    api_dl_only = updater.api_mirror_candidates("ghproxy-net")
    assert api_dl_only and all(opt["supports_api"] for opt in api_dl_only)


def test_download_asset_falls_back_to_mirror(tmp_path, monkeypatch):
    raw = "https://github.com/owner/repo/releases/download/v1/pkg.exe"
    data = b"MZ" + b"\x00" * 1024
    seen_urls = []

    def fake_get(url, **kw):
        seen_urls.append(url)
        if url == raw:
            raise updater.requests.ConnectionError("direct timeout")
        assert url.startswith("https://")
        return _FakeResp(200, [data[:200], data[200:]])

    monkeypatch.setattr(updater.requests, "get", fake_get)
    asset = {"name": "pkg.exe", "url": raw, "size": len(data)}
    out = updater.download_asset(asset, tmp_path, mirror="自动选择")
    assert out.read_bytes() == data
    assert seen_urls[0] == raw
    assert seen_urls[1].endswith(raw)


def test_fetch_latest_release_uses_api_mirror_when_direct_fails():
    raw = "https://api.github.com/repos/amaneyunomi/bilibili-diangeji/releases/latest"

    class MirrorSession:
        def __init__(self):
            self.urls = []

        def get(self, url, **kw):
            self.urls.append(url)
            if url == raw:
                raise updater.requests.ConnectionError("api unreachable")
            assert url.startswith("https://gh-proxy.com/")
            return _FakeResp(200, _release_item("v2.2.0"))

    sess = MirrorSession()
    rel = updater.fetch_latest_release(session=sess, mirror="gh-proxy")
    assert rel is not None and rel.tag == "v2.2.0"


def test_about_page_mirror_combo_saves_config(qapp, store):
    store.update(update_mirror="自动选择")
    page = AboutPage(store, None)
    assert page.mirror_combo.currentData() == "自动选择"
    idx = page.mirror_combo.findData("ghproxy-net")
    assert idx >= 0
    page.mirror_combo.setCurrentIndex(idx)
    assert store.config.update_mirror == "ghproxy-net"
    assert "ghproxy.net" in page.status_label.text()
    page.deleteLater()

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app.config import ConfigStore
from app.core.service import OrderSongService
from app.gui.pages import MusicSettingsPage
from app.models import OrderItem, SongInfo
from app.netease.client import NeteaseClient, NeteaseError
from app.netease.ncbl import build_play_record, encode_ncbl


def test_default_config_disables_netease_scrobble(tmp_path):
    store = ConfigStore(tmp_path)
    assert store.config.netease_scrobble is False
    store.update(netease_scrobble=True)
    assert ConfigStore(tmp_path).config.netease_scrobble is True
    store.update(netease_scrobble=False)
    assert ConfigStore(tmp_path).config.netease_scrobble is False


def test_client_blocks_play_log_uploads_when_disabled(tmp_path, monkeypatch):
    store = ConfigStore(tmp_path)
    client = NeteaseClient(store=store, cookie_path=tmp_path / "sess.json")
    sent = []

    def fake_request(method, url, **kwargs):
        sent.append((method, url, kwargs))
        return SimpleNamespace(status_code=200, text='{"code":200}', content=b"", cookies={})

    monkeypatch.setattr(client.session, "request", fake_request)

    # Direct report_play returns False without sending any HTTP request
    assert client.report_play("347230", 250000, 100, False) is False
    assert sent == []

    # Even raw clientlog / weblog requests are blocked at transport layer
    for url in (
        "https://clientlog3.music.163.com/api/clientlog/encrypt/upload?multiupload=true",
        "https://music.163.com/api/clientlog/encrypt/upload",
        "https://music.163.com/weapi/feedback/weblog",
    ):
        with pytest.raises(NeteaseError):
            client._request("POST", url, data={})
    assert sent == []

    # Non-play-log APIs (like song url fetch) still work normally
    monkeypatch.setattr(client, "_eapi", lambda *a, **kw: {"code": 200, "data": [{"url": "https://m701.music.126.net/test.mp3"}]})
    url = client.get_song_url("347230")
    assert url and "test.mp3" in url


def test_service_never_scrobbles_by_default_across_full_lifecycle(qapp, tmp_path):
    store = ConfigStore(tmp_path)
    store.update(obs_enabled=False, idle_playlist_id="")
    assert store.config.netease_scrobble is False

    reports = []

    class FakeNC:
        def is_logged_in(self):
            return True

        def get_account(self):
            return {"user_id": "1"}

        def get_song_url(self, sid, level="standard"):
            return f"https://m701.music.126.net/{sid}.mp3"

        def report_play(self, *args, **kwargs):
            reports.append((args, kwargs))
            return True

    srv = OrderSongService(store=store, netease=FakeNC())
    played = []
    srv.player.play_url = lambda url, d=0: played.append(url)
    srv.player.stop = lambda: None
    srv.player.set_volume = lambda v: None
    srv._load_lyric_async = lambda sid: None

    item = OrderItem(song=SongInfo("347230", "海阔天空", "Beyond", 260), uid="u1", uname="甲")
    srv._current_item = item
    srv._loading_order_id = item.order_id
    srv._advance_seq = 1

    srv._on_stream_resolved(f"{item.order_id}|1", "https://m701.music.126.net/347230.mp3")
    time.sleep(0.2)
    srv._finish_scrobble(ended=False)
    srv.pause()
    srv.resume()
    srv._on_player_finished()
    time.sleep(0.2)

    assert played == ["https://m701.music.126.net/347230.mp3"]
    assert reports == []
    srv.stop()


def test_service_scrobbles_only_when_user_opts_in(qapp, tmp_path):
    store = ConfigStore(tmp_path)
    store.update(obs_enabled=False, idle_playlist_id="", netease_scrobble=True)
    reports = []

    class FakeNC:
        def is_logged_in(self):
            return True

        def get_account(self):
            return {"user_id": "1"}

        def report_play(self, sid, dur_ms, seconds, ended):
            reports.append((str(sid), seconds, ended))
            return True

    srv = OrderSongService(store=store, netease=FakeNC())
    srv.player.play_url = lambda url, d=0: None
    srv.player.stop = lambda: None
    srv.player.set_volume = lambda v: None

    srv._current_item = OrderItem(song=SongInfo("347230", "海阔天空", "Beyond", 260), uid="u1", uname="甲")
    srv._start_scrobble_for_current()
    time.sleep(0.2)
    assert ("347230", None, False) in reports

    srv._scrobble_state["started_mono"] -= 35  # pretend 35 seconds played
    srv._finish_scrobble(ended=False)
    time.sleep(0.2)
    assert any(sid == "347230" and sec and sec >= 30 and ended is False for sid, sec, ended in reports)
    srv.stop()


def test_music_settings_page_scrobble_checkbox(qapp, tmp_path):
    store = ConfigStore(tmp_path)
    page = MusicSettingsPage(store, SimpleNamespace())
    page.load_from_config(store.config)
    assert page.scrobble_checkbox.isChecked() is False

    page.scrobble_checkbox.click()
    assert store.config.netease_scrobble is True
    assert ConfigStore(tmp_path).config.netease_scrobble is True

    page.load_from_config(ConfigStore(tmp_path).config)
    assert page.scrobble_checkbox.isChecked() is True

    page.scrobble_checkbox.click()
    assert store.config.netease_scrobble is False
    page.deleteLater()


def test_ncbl_frame_and_record_format():
    line, rec = build_play_record("3675689365", 109000, "standard", seconds=30, ended=False, timestamp_ms=1700000000000)
    assert "\x01_pld\x01" in line
    assert rec["time"] == 30 and rec["end"] == "ui" and rec["bitrate"] == 128

    frame = encode_ncbl(b'{"test":1}', line.encode("utf-8"), bytes(range(32)), bytes(range(16)), 7)
    assert frame[:4] == b"NCBL"

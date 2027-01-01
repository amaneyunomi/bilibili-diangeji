from __future__ import annotations

import pytest

from app.config import AppConfig
from app.models import SongInfo
from tests.test_service import FakeNetease, FakeObs, FakePlayer, pump
from app.core.service import OrderSongService


def test_config_idle_play_random_default_and_parse():
    cfg = AppConfig()
    assert cfg.idle_play_random is False
    assert AppConfig.from_dict({"idle_play_random": True}).idle_play_random is True
    assert AppConfig.from_dict({"idle_play_random": False}).idle_play_random is False


def test_idle_shuffle_pool_no_repeat_per_round(qapp, store):
    store.update(idle_play_random=True, idle_playlist_id="611634913")
    tracks = [SongInfo(sid=str(i), name=f"歌{i}", artist="歌手", duration=100) for i in range(10)]

    class Netease(FakeNetease):
        def get_playlist_tracks(self, playlist_id, limit=200):
            assert playlist_id == "611634913"
            return tracks

    player = FakePlayer()
    srv = OrderSongService(store=store, netease=Netease(), player=player, obs_factory=FakeObs)
    srv._load_idle_playlist_async()
    pump(200)
    assert len(srv._idle_tracks) == 10

    auto_first = [srv._current_item.song.sid] if (srv._current_item and srv._current_item.is_idle) else []
    first_round = auto_first + [srv._next_idle_item().song.sid for _ in range(10 - len(auto_first))]
    assert sorted(first_round, key=int) == [str(i) for i in range(10)]
    second_round = [srv._next_idle_item().song.sid for _ in range(10)]
    assert sorted(second_round, key=int) == [str(i) for i in range(10)]
    assert srv._idle_tracks and all(item for item in second_round)

    # 顺序模式下按列表顺序循环
    store.update(idle_play_random=False)
    srv._idle_index = 0
    ordered = [srv._next_idle_item().song.sid for _ in range(5)]
    assert ordered == ["0", "1", "2", "3", "4"]
    srv.stop()


def test_music_settings_page_idle_random_toggle(qapp, store):
    from app.gui.pages import MusicSettingsPage

    store.update(idle_play_random=False)
    page = MusicSettingsPage(store, FakeNetease())
    assert not hasattr(page, "idle_random_checkbox")
    page.deleteLater()


def test_playback_page_idle_mode_combo(qapp, store, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QListWidget
    from app.gui.main_window import MainWindow

    monkeypatch.setenv("BILI_ORDER_DATA_DIR", str(tmp_path / "data"))
    store.update(idle_play_random=False)
    win = MainWindow(store=store)
    try:
        items = [win.nav_list.item(i).text() for i in range(win.nav_list.count())]
        assert items == ["点歌台", "设置", "弹幕", "关于软件"]
        assert win.idle_mode_combo.currentText() == "顺序播放"
        win.idle_mode_combo.setCurrentIndex(1)
        assert store.config.idle_play_random is True
        win.idle_mode_combo.setCurrentIndex(0)
        assert store.config.idle_play_random is False
    finally:
        win.close()

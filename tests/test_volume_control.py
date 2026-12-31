from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QObject, Signal

from app.config import ConfigStore
from app.core.service import OrderSongService


class VolumePlayer(QObject):
    finished = Signal()
    errorOccurred = Signal(str)
    positionChanged = Signal(float, float)
    stateChanged = Signal(bool, bool)

    def __init__(self):
        super().__init__()
        self.volumes: list[int] = []

    def set_volume(self, v):
        self.volumes.append(int(v))

    def play_url(self, url, duration_hint=0):
        pass

    def stop(self):
        pass

    def pause(self):
        pass

    def resume(self):
        pass

    def is_paused(self):
        return False

    def is_playing(self):
        return False

    def position_sec(self):
        return 0.0

    def duration_sec(self):
        return 100.0


class DummyNetease:
    def is_logged_in(self):
        return False

    def get_account(self):
        return None

    def get_playlist_tracks(self, pid, limit=200):
        return []


class DummyObs:
    def __init__(self, *a, **kw):
        pass

    def start(self):
        return "http://127.0.0.1:1/overlay"

    def stop(self):
        pass

    def is_running(self):
        return False

    def overlay_url(self):
        return ""

    def broadcast_state(self, s):
        pass

    def broadcast_notice(self, t, level="info"):
        pass


def _make_service(store):
    player = VolumePlayer()
    srv = OrderSongService(
        store=store,
        netease=DummyNetease(),
        player=player,
        obs_factory=DummyObs,
    )
    return srv, player


def test_service_set_volume_clamps_persists_and_signals(qapp, store):
    srv, player = _make_service(store)
    received = []
    srv.volumeChanged.connect(received.append)

    assert srv.set_volume(35) == 35
    assert player.volumes[-1] == 35
    assert store.config.volume == 35
    assert received == [35]

    assert srv.set_volume(150) == 100
    assert srv.get_volume() == 100
    assert srv.set_volume(-10) == 0
    assert srv.get_volume() == 0
    assert store.config.volume == 0

    # 持久化验证：重新从磁盘加载配置
    reloaded = ConfigStore(data_dir=store.data_dir)
    assert reloaded.config.volume == 0
    srv.stop()


def test_main_window_volume_slider_and_mute(qapp, store, monkeypatch):
    from app.gui.main_window import MainWindow

    store.update(volume=60)
    srv, player = _make_service(store)
    monkeypatch.setattr(srv, "start", lambda: None)
    win = MainWindow(store=store, service=srv)
    try:
        win.show()
        qapp.processEvents()
        assert win.volume_slider.value() == 60
        assert win.volume_value_label.text() == "60%"

        win.volume_slider.setValue(25)
        assert player.volumes[-1] == 25
        assert store.config.volume == 25
        assert win.volume_value_label.text() == "25%"
        assert win.mute_btn.text() == "静音"

        # 静音保存之前音量，再次点击恢复
        win.mute_btn.click()
        assert win.volume_slider.value() == 0
        assert store.config.volume == 0
        assert win.mute_btn.text() == "取消静音"

        win.mute_btn.click()
        assert win.volume_slider.value() == 25
        assert store.config.volume == 25
        assert win.mute_btn.text() == "静音"

        # 外部 service 改音量也同步到 UI
        srv.set_volume(90)
        qapp.processEvents()
        assert win.volume_slider.value() == 90
        assert win.volume_value_label.text() == "90%"

        # 切歌后仍保持设置后的音量
        from app.models import OrderItem, SongInfo

        srv.order_queue.add(SongInfo("s1", "歌", "人", 100), "u1", "U")
        srv._advance_queue()
        deadline = time.time() + 2.0
        while time.time() < deadline and not player.volumes:
            qapp.processEvents()
            time.sleep(0.01)
        assert store.config.volume == 90
    finally:
        win.close()
        qapp.processEvents()

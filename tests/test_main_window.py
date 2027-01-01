from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QObject, Signal

from app.core.service import OrderSongService
from app.gui.main_window import MainWindow
from app.models import DanmakuMessage, OrderItem, SongInfo


class _DummyPlayerSignals(QObject):
    stateChanged = Signal(bool, bool)
    positionChanged = Signal(float, float)
    finished = Signal()
    errorOccurred = Signal(str)


class DummyPlayer:
    def __init__(self) -> None:
        self._s = _DummyPlayerSignals()
        self.stateChanged = self._s.stateChanged
        self.positionChanged = self._s.positionChanged
        self.finished = self._s.finished
        self.errorOccurred = self._s.errorOccurred

    def set_volume(self, v):
        pass

    def pause(self):
        pass

    def resume(self):
        pass

    def pause_or_resume(self):
        pass

    def stop(self):
        pass

    def is_paused(self):
        return False

    def is_playing(self):
        return False

    def position_sec(self):
        return 10.0

    def duration_sec(self):
        return 100.0


class DummyNetease:
    def is_logged_in(self):
        return False

    def get_account(self):
        return None


class DummyObs:
    def __init__(self, *args, **kwargs) -> None:
        self._running = True

    def start(self):
        return "http://127.0.0.1:12345/overlay"

    def stop(self):
        self._running = False

    def is_running(self):
        return self._running

    def overlay_url(self):
        return "http://127.0.0.1:12345/overlay"

    def broadcast_state(self, s):
        pass

    def broadcast_notice(self, t, level="info"):
        pass


@pytest.fixture()
def window(qapp, store, monkeypatch):
    store.update(idle_playlist_id="")
    svc = OrderSongService(
        store=store,
        netease=DummyNetease(),
        player=DummyPlayer(),
        obs_factory=DummyObs,
        danmaku_factory=lambda *a, **kw: type("D", (), {"start": lambda s: None, "stop": lambda s: None})(),
    )
    monkeypatch.setattr(svc, "start", lambda: None)
    win = MainWindow(store=store, service=svc)
    win.show()
    yield win
    win.close()


def _process(ms: int = 100) -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def test_window_pages_and_navigation(window):
    assert "点歌" in window.windowTitle()
    assert window.stack.count() == 4
    assert window.nav_list.count() == 4
    for i in range(4):
        window.nav_list.setCurrentRow(i)
        _process(20)
        assert window.stack.currentIndex() == i


def test_queue_updates_and_now_playing(window):
    items = [
        OrderItem(song=SongInfo("1", "测试歌曲A", "歌手甲", 180), uid="u1", uname="小明"),
        OrderItem(song=SongInfo("2", "测试歌曲B", "歌手乙", 200), uid="u2", uname="小红"),
    ]
    window.service.queueChanged.emit(items)
    window.service.nowPlayingChanged.emit(items[0])
    _process(50)
    assert window.queue_table.rowCount() == 2
    assert "测试歌曲A" in window.now_name_label.text()
    assert "小明" in window.now_orderer_label.text()


def test_danmaku_status_and_notice(window):
    window.service.danmakuStatusChanged.emit("connected", "已连接直播间")
    window.service.noticeEmitted.emit("点歌成功", "success")
    _process(50)
    assert "已连接" in window.danmaku_badge.text()


def test_close_calls_service_stop(window):
    called = []
    orig_stop = window.service.stop
    window.service.stop = lambda: (called.append(True), orig_stop())[1]
    window.close()
    assert called == [True]

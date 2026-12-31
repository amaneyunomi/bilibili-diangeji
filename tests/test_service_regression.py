from __future__ import annotations

import time

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from app.core.service import OrderSongService
from app.models import OrderItem, SongInfo


class _FakePlayerSignals(QObject):
    finished = Signal()
    errorOccurred = Signal(str)
    positionChanged = Signal(float, float)


class RegPlayer:
    def __init__(self) -> None:
        self._sig = _FakePlayerSignals()
        self.finished = self._sig.finished
        self.errorOccurred = self._sig.errorOccurred
        self.positionChanged = self._sig.positionChanged
        self.playing = False
        self.paused = False
        self.urls: list[str] = []

    def set_volume(self, v: int) -> None:
        pass

    def stop(self) -> None:
        self.playing = False
        self.paused = False

    def play_url(self, url: str, duration_hint: float = 0) -> None:
        self.urls.append(url)
        self.playing = True

    def pause(self) -> None:
        self.paused = True
        self.playing = False

    def resume(self) -> None:
        self.paused = False
        self.playing = True

    def is_playing(self) -> bool:
        return self.playing

    def is_paused(self) -> bool:
        return self.paused

    def position_sec(self) -> float:
        return 0.0

    def duration_sec(self) -> float:
        return 100.0


class RegNetease:
    def is_logged_in(self) -> bool:
        return False

    def get_account(self):
        return None

    def get_song_url(self, sid, level="standard"):
        return f"https://cdn.example.com/{sid}.mp3"


class RegObs:
    def __init__(self, *args, **kwargs) -> None:
        pass

    def start(self) -> str:
        return "http://127.0.0.1:1/overlay"

    def stop(self) -> None:
        pass

    def is_running(self) -> bool:
        return False

    def overlay_url(self) -> str:
        return "http://127.0.0.1:1/overlay"

    def broadcast_state(self, s) -> None:
        pass

    def broadcast_notice(self, t, level="info") -> None:
        pass


def _pump(ms: int) -> None:
    app = QApplication.instance()
    deadline = time.time() + ms / 1000.0
    while time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)


def test_failed_url_delayed_skip_does_not_cut_next_user_song(qapp, store):
    player = RegPlayer()
    srv = OrderSongService(
        store=store,
        netease=RegNetease(),
        player=player,
        obs_factory=RegObs,
    )
    item_a = OrderItem(song=SongInfo("A", "坏歌A", "甲", 100), uid="u1", uname="甲")
    item_b = OrderItem(song=SongInfo("B", "好歌B", "乙", 100), uid="u2", uname="乙")
    item_c = OrderItem(song=SongInfo("C", "好歌C", "丙", 100), uid="u3", uname="丙")
    srv._current_item = item_a
    srv.order_queue.add(item_b.song, "u2", "乙")
    srv.order_queue.add(item_c.song, "u3", "丙")

    srv._on_stream_resolved(item_a.order_id, None)
    _pump(50)
    srv.skip_current()
    assert srv._current_item and srv._current_item.song.sid == "B"

    _pump(600)
    assert srv._current_item and srv._current_item.song.sid == "B"
    assert srv._current_item.song.name == "好歌B"


def test_manual_order_uid_is_not_idle(qapp, store):
    item = OrderItem(song=SongInfo("m1", "手动歌", "歌手", 100), uid="manual", uname="主播")
    assert not item.is_idle

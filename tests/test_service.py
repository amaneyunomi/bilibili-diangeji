import time
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.core.service import OrderSongService
from app.models import DanmakuMessage, SongInfo


class FakeNetease:
    def __init__(self):
        self.logged = True

    def is_logged_in(self):
        return self.logged

    def get_account(self):
        return {"user_id": "42", "nickname": "\u6d4b\u8bd5\u8d26\u53f7", "avatar_url": ""} if self.logged else None

    def search_song(self, keyword, limit=5):
        if "\u4e0d\u5b58\u5728" in keyword:
            return []
        return [
            SongInfo(sid=f"sid_{keyword}", name=f"\u6b4c\u66f2{keyword}", artist="\u6b4c\u624b", duration=120),
        ]

    def get_song_url(self, song_id, level="standard"):
        return "https://example.com/fake.mp3"

    def get_playlist_tracks(self, playlist_id, limit=200):
        return [SongInfo(sid="idle1", name="\u7a7a\u95f2\u66f2", artist="\u7eaf\u97f3\u4e50", duration=100)]


class FakePlayer:
    def __init__(self):
        self.stopped = False
        self.playing = False
        self.paused = False
        self.last_url = None
        from PySide6.QtCore import QObject, Signal
        class _S(QObject):
            finished = Signal()
            errorOccurred = Signal(str)
            positionChanged = Signal(float, float)
        self._sig = _S()
        self.finished = self._sig.finished
        self.errorOccurred = self._sig.errorOccurred
        self.positionChanged = self._sig.positionChanged

    def set_volume(self, v):
        pass

    def stop(self):
        self.stopped = True
        self.playing = False
        self.paused = False

    def play_url(self, url, duration_hint=0):
        self.last_url = url
        self.playing = True
        self.stopped = False

    def pause(self):
        self.paused = True
        self.playing = False

    def resume(self):
        self.paused = False
        self.playing = True

    def is_playing(self):
        return self.playing

    def is_paused(self):
        return self.paused

    def position_sec(self):
        return 5.0

    def duration_sec(self):
        return 120.0


class FakeObs:
    def __init__(self, host, port, state_provider):
        self.url = f"http://{host}:{port}/overlay"
        self._running = False
        self.states = []
        self.notices = []

    def start(self):
        self._running = True
        return self.url

    def stop(self):
        self._running = False

    def is_running(self):
        return self._running

    def overlay_url(self):
        return self.url

    def broadcast_state(self, s):
        self.states.append(s)

    def broadcast_notice(self, t, level="info"):
        self.notices.append((t, level))


@pytest.fixture()
def service(qapp, store):
    store.update(user_max_order=2, global_max_order=10, idle_playlist_id="123")
    fake_netease = FakeNetease()
    fake_player = FakePlayer()
    srv = OrderSongService(
        store=store,
        netease=fake_netease,
        player=fake_player,
        obs_factory=FakeObs,
        danmaku_factory=lambda *a, **kw: None,
    )
    srv.start()
    yield srv
    srv.stop()


def pump(ms=250):
    app = QApplication.instance()
    start = time.time()
    while (time.time() - start) * 1000 < ms:
        app.processEvents()
        time.sleep(0.01)


def test_order_command_flow(service):
    service.handle_danmaku_message(DanmakuMessage(uid="u1", uname="\u5c0f\u660e", msg="\u70b9\u6b4c\u8d77\u98ce\u4e86"))
    pump(600)
    assert service.current_item is not None
    assert service.current_item.song.name == "\u6b4c\u66f2\u8d77\u98ce\u4e86"
    assert service.current_item.uname == "\u5c0f\u660e"
    assert service.overlay_state()["current"]["name"] == "\u6b4c\u66f2\u8d77\u98ce\u4e86"
    assert service.player.last_url == "https://example.com/fake.mp3"


def test_platform_prefix_and_duration_reject(service, store):
    store.update(order_max_duration=50)
    service.handle_danmaku_message(DanmakuMessage(uid="u1", uname="\u5c0f\u660e", msg="\u70b9\u6b4cwy\u6d4b\u8bd5\u66f2"))
    pump(500)
    assert len(service.order_queue) == 0
    assert service.current_item is None or service.current_item.is_idle


def test_skip_permission_rules(service):
    service.handle_danmaku_message(DanmakuMessage(uid="owner", uname="\u70b9\u6b4c\u4eba", msg="\u70b9\u6b4c\u6674\u5929"))
    pump(500)
    assert service.current_item and service.current_item.song.name == "\u6b4c\u66f2\u6674\u5929"
    cur_order_id = service.current_item.order_id

    # stranger cannot skip
    service.handle_danmaku_message(DanmakuMessage(uid="stranger", uname="\u8def\u4eba", msg="\u5207\u6b4c"))
    pump(100)
    assert service.current_item and service.current_item.order_id == cur_order_id

    # admin can skip
    service.store.update(admin_uids=["boss"])
    service.handle_danmaku_message(DanmakuMessage(uid="boss", uname="\u7ba1\u7406", msg="\u5207\u6b4c"))
    pump(500)
    assert service.current_item is None or service.current_item.order_id != cur_order_id


def test_idle_playlist_and_lyric_parser(service):
    lines = service._parse_lrc("[00:01.20]\u7b2c\u4e00\u53e5\n[00:05.00]\u7b2c\u4e8c\u53e5")
    assert lines == [(1.2, "\u7b2c\u4e00\u53e5"), (5.0, "\u7b2c\u4e8c\u53e5")]

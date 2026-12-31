from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QObject, Signal

from app.core.service import OrderSongService
from app.models import DanmakuMessage, SongInfo


class FakeNeteaseById:
    def __init__(self, known: dict[str, SongInfo] | None = None) -> None:
        self.known = known or {
            "3675689365": SongInfo(
                sid="3675689365",
                name="ヘルプミー",
                artist="NEKOZUME / 雨衣 / 重音テト",
                duration=109.0,
            )
        }
        self.detail_calls: list[list[str]] = []
        self.search_calls: list[str] = []

    def is_logged_in(self):
        return False

    def get_account(self):
        return None

    def get_song_detail(self, song_ids):
        ids = [str(x) for x in song_ids]
        self.detail_calls.append(ids)
        return [self.known[i] for i in ids if i in self.known]

    def search_song(self, keyword, limit=10):
        self.search_calls.append(keyword)
        return [SongInfo(sid="kw1", name=f"关键词:{keyword}", artist="歌手", duration=100)]

    def get_song_url(self, sid, level="standard"):
        return f"https://music.example.com/{sid}.mp3"

    def get_lyric(self, sid):
        return ""

    def get_playlist_tracks(self, pid, limit=200):
        return []


class FakePlayer(QObject):
    finished = Signal()
    errorOccurred = Signal(str)
    positionChanged = Signal(float, float)

    def set_volume(self, v):
        pass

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
        return 0.0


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


@pytest.fixture()
def service(qapp, store):
    store.update(order_max_duration=0)
    fake = FakeNeteaseById()
    srv = OrderSongService(
        store=store,
        netease=fake,
        player=FakePlayer(),
        obs_factory=DummyObs,
    )
    yield srv, fake
    srv.stop()


def pump(qapp, ms=250):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        qapp.processEvents()
        time.sleep(0.01)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("3675689365", "3675689365"),
        ("https://music.163.com/song?id=3675689365", "3675689365"),
        ("https://music.163.com/song?id=3675689365&uct2=abc", "3675689365"),
        ("http://music.163.com/m/song?id=3675689365&userid=1", "3675689365"),
        ("https://music.163.com/#/song?id=3675689365", "3675689365"),
        ("https://music.163.com/song/3675689365", "3675689365"),
        ("点歌 https://music.163.com/song?id=3675689365", "3675689365"),
        ("http://music.163.com/m/song?id=3675689365", "3675689365"),
        ("id=3675689365", "3675689365"),
        ("id: 3675689365", "3675689365"),
        ("晴天", None),
        ("123", None),
        ("https://music.163.com/playlist?id=3778678", None),
    ],
)
def test_extract_song_id(text, expected):
    assert OrderSongService.extract_song_id(text) == expected


def test_danmaku_order_by_pure_song_id(qapp, service):
    srv, fake = service
    srv.handle_danmaku_message(DanmakuMessage(uid="u1", uname="观众A", msg="点歌 3675689365"))
    pump(qapp, 350)
    assert fake.detail_calls == [["3675689365"]]
    assert fake.search_calls == []
    assert srv.current_item is not None
    assert srv.current_item.song.sid == "3675689365"
    assert srv.current_item.song.name == "ヘルプミー"
    assert srv.current_item.song.platform == "wy"


def test_danmaku_order_by_web_link(qapp, service):
    srv, fake = service
    srv.handle_danmaku_message(
        DanmakuMessage(
            uid="u2",
            uname="观众B",
            msg="点歌 https://music.163.com/song?id=3675689365",
        )
    )
    pump(qapp, 350)
    assert fake.detail_calls == [["3675689365"]]
    assert fake.search_calls == []
    assert srv.current_item and srv.current_item.song.sid == "3675689365"


def test_danmaku_order_wy_prefix_link(qapp, service):
    srv, fake = service
    srv.handle_danmaku_message(
        DanmakuMessage(uid="u3", uname="C", msg="点歌wy https://music.163.com/song?id=3675689365")
    )
    pump(qapp, 350)
    assert fake.detail_calls == [["3675689365"]]
    assert srv.current_item and srv.current_item.song.sid == "3675689365"


def test_invalid_song_id_falls_back_to_keyword_search(qapp, service):
    srv, fake = service
    srv.handle_danmaku_message(DanmakuMessage(uid="u4", uname="D", msg="点歌 999999999999"))
    pump(qapp, 350)
    assert fake.detail_calls == [["999999999999"]]
    assert fake.search_calls == ["999999999999"]


def test_manual_order_accepts_song_url_and_id(qapp, service):
    srv, fake = service
    srv.manual_order("点歌 https://music.163.com/song?id=3675689365")
    pump(qapp, 350)
    assert srv.current_item and srv.current_item.song.sid == "3675689365"
    assert srv.current_item.uid == "manual"

    srv.manual_order("点歌 3675689365")
    pump(qapp, 200)
    assert fake.detail_calls[-1] == ["3675689365"]


def test_prefix_is_mandatory_for_danmaku_and_manual(qapp, service):
    srv, fake = service
    notices = []
    srv.noticeEmitted.connect(lambda text, level: notices.append(text))

    # 弹幕不带点歌前缀：纯数字 ID、歌曲链接、歌名都不应触发
    for raw in ("3675689365", "https://music.163.com/song?id=3675689365", "点", " 3675689365 "):
        srv.handle_danmaku_message(DanmakuMessage(uid="u9", uname="路人", msg=raw))
    pump(qapp, 200)
    assert srv.current_item is None
    assert len(srv.order_queue) == 0
    assert fake.detail_calls == []
    assert fake.search_calls == []

    # 手动输入框同样必须带前缀
    srv.manual_order("https://music.163.com/song?id=3675689365")
    srv.manual_order("3675689365")
    srv.manual_order("晴天")
    srv.manual_order("BV17x411w7KC")
    pump(qapp, 200)
    assert srv.current_item is None
    assert len(srv.order_queue) == 0
    assert fake.detail_calls == []
    assert fake.search_calls == []
    assert any("必须带前缀" in t for t in notices)

    # 加上前缀后正常触发
    srv.manual_order("点歌 3675689365")
    pump(qapp, 350)
    assert srv.current_item and srv.current_item.song.sid == "3675689365"

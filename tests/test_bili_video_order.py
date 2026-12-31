from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import QObject, Signal

from app.config import AppConfig
from app.core.service import OrderSongService
from app.models import DanmakuMessage, OrderItem, SongInfo


class FakeVideoClient:
    def __init__(self, fail: bool = False, p_index: int = 1) -> None:
        self.fail = fail
        self.p_index = p_index
        self.calls: list[str] = []

    def resolve(self, text: str) -> dict:
        self.calls.append(text)
        if self.fail or "BADBV" in text or "BADBV123456" in text:
            raise RuntimeError("稿件不存在或已删除")
        import re as _re

        m = _re.search(r"BV1[A-Za-z0-9]{9}", text)
        bvid = m.group(0) if m else "BV17x411w7KC"
        return {
            "bvid": bvid,
            "aid": 170001,
            "cid": 12345,
            "p": self.p_index,
            "title": "测试B站视频标题",
            "artist": "某UP主",
            "duration": 120.0,
            "cover_url": "https://i0.hdslb.com/bfs/archive/test.jpg",
            "url": "https://cn.example.bilivideo.com/audio.m4s?token=abc",
            "backup_url": "",
        }


class FakeBiliLogin:
    def get_cookies(self) -> dict[str, str]:
        return {"SESSDATA": "cookie-val"}


class FakeNetease:
    def __init__(self) -> None:
        self.searches: list[str] = []
        self.lyric_calls: list[str] = []

    def is_logged_in(self) -> bool:
        return True

    def get_account(self):
        return {"user_id": "1", "nickname": "wy"}

    def search_song(self, keyword: str, limit: int = 10):
        self.searches.append(keyword)
        return [SongInfo(f"wy_{len(self.searches)}", f"歌{keyword}", "歌手", 100)]

    def get_song_url(self, sid: str, level: str = "standard"):
        return f"https://music.example.com/{sid}.mp3"

    def get_lyric(self, sid: str):
        self.lyric_calls.append(sid)
        return "[00:01.00]歌词内容"

    def get_playlist_tracks(self, pid, limit=200):
        return []


class FakePlayer(QObject):
    finished = Signal()
    errorOccurred = Signal(str)
    positionChanged = Signal(float, float)
    stateChanged = Signal(bool, bool)

    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []
        self.playing = False
        self.paused = False
        self.volume = 80

    def set_volume(self, v):
        self.volume = v

    def play_url(self, url, duration_hint=0):
        self.urls.append(url)
        self.playing = True

    def pause(self):
        self.paused = True
        self.playing = False

    def resume(self):
        self.paused = False
        self.playing = True

    def stop(self):
        self.playing = False
        self.paused = False

    def is_paused(self):
        return self.paused

    def is_playing(self):
        return self.playing

    def position_sec(self):
        return 0.0

    def duration_sec(self):
        return 120.0


class DummyObs:
    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        return "http://127.0.0.1:1/overlay"

    def stop(self):
        pass

    def is_running(self):
        return False

    def overlay_url(self):
        return "http://127.0.0.1:1/overlay"

    def broadcast_state(self, s):
        pass

    def broadcast_notice(self, t, level="info"):
        pass


@pytest.fixture()
def service(qapp, store):
    store.update(command_bili_video="点播", order_max_duration=0, user_max_order=5, global_max_order=10)
    netease = FakeNetease()
    video = FakeVideoClient()
    player = FakePlayer()
    srv = OrderSongService(
        store=store,
        netease=netease,
        bili_video=video,
        bili_login=FakeBiliLogin(),
        player=player,
        obs_factory=DummyObs,
    )
    srv._idle_tracks = []
    fake_m4a = Path(store.data_dir) / "fake_cached_audio.m4a"
    fake_m4a.write_bytes(b"audio" * 5000)
    from unittest.mock import patch as _patch

    patcher = _patch.object(srv, "_fetch_bili_audio_local", return_value=fake_m4a.as_uri())
    patcher.start()
    yield srv
    patcher.stop()
    srv.stop()


def pump(qapp, ms: int = 300) -> None:
    end = time.time() + ms / 1000.0
    while time.time() < end:
        qapp.processEvents()
        time.sleep(0.01)


def fake_download_ok(resp_data: bytes = b"fake-audio-data-0123456789abcdef" * 1000):
    class FakeResp:
        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=262144):
            yield resp_data

    with patch("requests.get", return_value=FakeResp()) as mock_get:
        yield mock_get


def test_danmaku_dianbo_bv_command_enqueues_and_plays_audio_only(qapp, store, service):
    # 临时恢复真实下载方法并用 requests.get mock 验证完整下载缓存链路
    real_fetch = type(service)._fetch_bili_audio_local.__get__(service, type(service))
    with patch("requests.get", side_effect=lambda url, **kw: type("R", (), {
        "raise_for_status": lambda self: None,
        "iter_content": lambda self, chunk_size=262144: iter([b"x" * 50000]),
    })()) as mock_get, patch.object(service, "_fetch_bili_audio_local", side_effect=real_fetch):
        service.handle_danmaku_message(
            DanmakuMessage(uid="u100", uname="观众甲", msg="点播 BV17x411w7KC")
        )
        pump(qapp, 600)

    assert service.bili_video.calls
    assert service.netease.searches == []
    assert service.current_item is not None
    assert service.current_item.song.platform == "bili"
    assert service.current_item.song.sid == "BV17x411w7KC"
    assert service.current_item.song.name == "测试B站视频标题"
    assert service.current_item.song.artist == "某UP主"
    assert service.current_item.uname == "观众甲"
    assert len(service.player.urls) == 1
    played = service.player.urls[0]
    assert played.startswith("file:///")
    cache_dir = Path(store.data_dir) / "bili_audio_cache"
    files = list(cache_dir.glob("*.m4a"))
    assert len(files) == 1
    # 确保请求音频流时带了 Referer 与 Cookie 防盗链头
    headers = mock_get.call_args.kwargs["headers"]
    assert headers["Referer"] == "https://www.bilibili.com/"
    assert "SESSDATA=cookie-val" in headers["Cookie"]
    # 视频点播不走网易云歌词
    pump(qapp, 100)
    assert service.netease.lyric_calls == []
    assert service.lyric_line == ""


def test_dianbo_invalid_input_emits_notice_without_queue(qapp, service):
    notices = []
    service.noticeEmitted.connect(lambda text, level: notices.append((text, level)))

    service.handle_danmaku_message(DanmakuMessage(uid="u1", uname="A", msg="点播"))
    pump(qapp, 100)
    assert any("BV号" in t for t, _ in notices)
    assert len(service.order_queue) == 0

    notices.clear()
    service.handle_danmaku_message(DanmakuMessage(uid="u1", uname="A", msg="点播 BADBV123456"))
    pump(qapp, 300)
    assert len(service.order_queue) == 0
    assert any("点播失败" in t for t, _ in notices)


def test_dianbo_respects_duration_limit_and_duplicate_and_blacklist(qapp, store, service):
    store.update(order_max_duration=60)
    notices = []
    service.noticeEmitted.connect(lambda text, level: notices.append(text))

    service.handle_danmaku_message(DanmakuMessage(uid="u1", uname="A", msg="点播 BV17x411w7KC"))
    pump(qapp, 300)
    assert len(service.order_queue) == 0
    assert any("时长" in t for t in notices)

    store.update(order_max_duration=0)
    service.handle_danmaku_message(DanmakuMessage(uid="u1", uname="A", msg="点播 BV17x411w7KC"))
    pump(qapp, 300)
    # 第一次加入播放当前（从空队列直接开始播放），再点一次会检查队列去重
    assert service.current_item and service.current_item.song.sid == "BV17x411w7KC"
    store.update(user_max_order=10)
    service._current_item = None
    service.handle_danmaku_message(DanmakuMessage(uid="u2", uname="B", msg="点播 BV17x411w7KC"))
    pump(qapp, 200)
    service.handle_danmaku_message(DanmakuMessage(uid="u3", uname="C", msg="点播 BV17x411w7KC"))
    pump(qapp, 300)
    assert len(service.order_queue) == 1


def test_custom_bili_video_command_keyword(qapp, store, service):
    store.update(command_bili_video="视频")
    service.handle_danmaku_message(DanmakuMessage(uid="u9", uname="自定义", msg="视频 BV17x411w7KC"))
    pump(qapp, 300)
    assert service.bili_video.calls[-1] == "BV17x411w7KC"
    assert service.current_item is not None and service.current_item.song.platform == "bili"


def test_manual_order_supports_dianbo_and_bv_url(qapp, service):
    service.manual_order("点播 BV17x411w7KC")
    pump(qapp, 300)
    assert service.current_item and service.current_item.song.platform == "bili"
    assert service.current_item.uid == "manual"

    service.manual_order("点播 https://www.bilibili.com/video/BV1xx411c7mD")
    pump(qapp, 300)
    assert service.order_queue.peek() is not None
    assert service.order_queue.peek().song.platform == "bili"
    assert service.current_item.song.platform == "bili"


def test_switching_from_bili_video_back_to_netease_restores_lyrics(qapp, store, service):
    service.handle_danmaku_message(DanmakuMessage(uid="u1", uname="A", msg="点播 BV17x411w7KC"))
    pump(qapp, 300)
    assert service.current_item.song.platform == "bili"

    service.manual_order("点歌 普通歌曲")
    pump(qapp, 300)
    assert len(service.order_queue) == 1
    service.skip_current()
    pump(qapp, 500)
    assert service.current_item.song.platform == "wy"
    service.player.positionChanged.emit(5.0, 120.0)
    pump(qapp, 50)
    assert service.lyric_line == "歌词内容"

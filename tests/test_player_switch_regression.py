from __future__ import annotations

import time
import wave
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtMultimedia import QMediaPlayer

from app.core.player import AudioPlayer


def _make_wav(path: Path, seconds: int = 5) -> str:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(b"\x01\x00" * (22050 * seconds))
    return path.as_uri()


def _pump(app, ms: int) -> None:
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def test_play_url_does_not_emit_premature_finished(qapp, tmp_path):
    """回归测试：play_url 切源停旧媒体时，不能向 service 发出迟到/误报的 finished 信号。"""
    urls = [_make_wav(tmp_path / f"t{i}.wav", seconds=10) for i in range(4)]
    player = AudioPlayer()
    finished_count = []
    player.finished.connect(lambda: finished_count.append(time.time()))

    player.play_url(urls[0], 10)
    _pump(qapp, 300)
    assert finished_count == []

    # 连续切源（模拟切到下一首、B站点播与网易云切换）
    player.play_url(urls[1], 10)
    _pump(qapp, 100)
    player.play_url(urls[2], 10)
    _pump(qapp, 300)
    assert finished_count == [], f"切源时不应产生误报 finished: {finished_count}"
    assert player.is_playing()

    # 模拟迟到的旧 StoppedState 回调到达
    player._on_playback_state_changed(QMediaPlayer.PlaybackState.StoppedState)
    # 恢复真实状态（真实播放器内部状态并没有停）
    player._player.play()
    _pump(qapp, 150)
    assert finished_count == [], "过期 StoppedState 不应触发 finished 切歌"

    player.stop()
    _pump(qapp, 100)
    assert finished_count == [], "手动 stop 不应触发 finished"
    player.deleteLater()
    qapp.processEvents()


def test_service_bili_order_loading_not_interrupted_by_ensure_playback(qapp, store, monkeypatch):
    """回归测试：B站点播音轨还在下载/解析时，_ensure_playback 不能误判为未播放而切进空闲歌单。"""
    from app.core.service import OrderSongService
    from app.models import SongInfo

    store.update(order_max_duration=0, idle_playlist_id="123")
    service = OrderSongService(store=store)

    class NeteaseStub:
        def is_logged_in(self):
            return False

        def get_playlist_tracks(self, pid, limit=200):
            return [SongInfo("idle1", "空闲A", "甲", 120), SongInfo("idle2", "空闲B", "乙", 120)]

        def get_song_url(self, sid, level="standard"):
            return f"https://example.com/{sid}.mp3"

        def get_lyric(self, sid):
            return ""

    service.netease = NeteaseStub()
    service._idle_tracks = service.netease.get_playlist_tracks("123")
    service._idle_index = 0
    service.bili_video.resolve = lambda text: {
        "bvid": "BV17x411w7KC",
        "p": 1,
        "cid": 123,
        "title": "测试B站视频",
        "artist": "UP",
        "duration": 100,
        "cover_url": "",
        "url": "https://upos.example/a.m4s",
    }

    # 让 B 站音轨解析慢一些（后台线程 1 秒）
    def slow_fetch(song):
        time.sleep(0.8)
        return "file:///fake_bili.m4a"

    monkeypatch.setattr(service, "_fetch_bili_audio_local", slow_fetch)
    played = []
    monkeypatch.setattr(service.player, "play_url", lambda url, dur=0: played.append(url))
    monkeypatch.setattr(service.player, "is_playing", lambda: False)
    monkeypatch.setattr(service.player, "is_paused", lambda: False)

    service.handle_danmaku_message(
        __import__("app.models", fromlist=["DanmakuMessage"]).DanmakuMessage(
            uid="u1", uname="观众", msg="点播 BV17x411w7KC"
        )
    )
    _pump(qapp, 150)
    assert service.current_item and service.current_item.song.platform == "bili"

    # 音轨还在下载中时触发 ensure_playback，不应把 B 站点播切掉
    service._ensure_playback()
    assert service.current_item and service.current_item.song.platform == "bili"

    _pump(qapp, 1000)
    assert service.current_item and service.current_item.song.platform == "bili"
    assert played == ["file:///fake_bili.m4a"]
    service.stop()
    qapp.processEvents()


def test_danmaku_skip_rate_limited_for_same_non_admin(qapp, store):
    from app.core.service import OrderSongService
    from app.models import DanmakuMessage, SongInfo

    store.update(order_max_duration=0)
    srv = OrderSongService(store=store)
    srv._idle_tracks = []
    # 放两首网易云点播在队列/播放中
    srv.order_queue.add(SongInfo("s1", "当前歌", "甲", 100), "u1", "点歌人")
    srv.order_queue.add(SongInfo("s2", "下一首", "乙", 100), "u2", "点歌人2")
    monkeypatch_play = lambda url, dur=0: None
    srv.player.play_url = monkeypatch_play
    srv._advance_queue()

    # 同一个观众 1 秒内连续发 3 次切歌：只应切一次
    for _ in range(3):
        srv.handle_danmaku_message(DanmakuMessage(uid="u1", uname="点歌人", msg="切歌"))
    qapp.processEvents()
    assert srv.current_item and srv.current_item.song.sid == "s2"

    # 管理员连续切不受限
    srv.store.update(admin_uids=["boss"])
    srv.order_queue.add(SongInfo("s3", "第三首", "丙", 100), "u3", "点歌人3")
    srv.handle_danmaku_message(DanmakuMessage(uid="boss", uname="管理", msg="切歌", is_admin=True))
    qapp.processEvents()
    assert srv.current_item and srv.current_item.song.sid == "s3"
    srv.stop()
    qapp.processEvents()

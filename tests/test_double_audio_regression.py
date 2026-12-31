from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.core.player import AudioPlayer
from app.core.service import OrderSongService
from app.models import OrderItem, SongInfo


class _DummyNetease:
    def is_logged_in(self):
        return True

    def get_account(self):
        return {"user_id": "1"}

    def get_song_url(self, sid, level="standard"):
        return f"https://example.com/{sid}.mp3"


def test_player_pause_intent_survives_delayed_playback(qapp, monkeypatch):
    """在流仍在加载时点击暂停，即使底层稍后回调 PlayingState，也必须保持暂停静音。"""
    p = AudioPlayer()
    paused_calls = []
    monkeypatch.setattr(p._player, "pause", lambda: paused_calls.append(1))
    monkeypatch.setattr(p._player, "play", lambda: None)
    monkeypatch.setattr(p._player, "stop", lambda: None)
    monkeypatch.setattr(p._player, "setSource", lambda _u: None)
    monkeypatch.setattr(
        p._player,
        "playbackState",
        lambda: __import__("PySide6.QtMultimedia", fromlist=["QMediaPlayer"]).QMediaPlayer.PlaybackState.PlayingState,
    )

    p.play_url("https://example.com/slow_stream.mp3")
    p.pause()
    assert p.is_paused() or p._pause_requested
    # Simulate Media Foundation finishing loading and entering PlayingState later
    from PySide6.QtMultimedia import QMediaPlayer
    monkeypatch.setattr(p._player, "playbackState", lambda: QMediaPlayer.PlaybackState.PlayingState)
    p._on_playback_state_changed(QMediaPlayer.PlaybackState.PlayingState)
    assert len(paused_calls) >= 1

    p.resume()
    assert not p._pause_requested
    p.stop()


def test_service_loading_pause_prevents_autoplay_when_url_resolves(qapp, store, monkeypatch):
    store.update(obs_enabled=False, idle_playlist_id="")
    srv = OrderSongService(store=store, netease=_DummyNetease(), bili_login=None)
    monkeypatch.setattr(srv.player, "set_volume", lambda *_: None)
    played = []
    paused = []
    monkeypatch.setattr(srv.player, "play_url", lambda url, d=0: played.append(url))
    monkeypatch.setattr(srv.player, "pause", lambda: paused.append(1))
    monkeypatch.setattr(srv.player, "resume", lambda: None)
    monkeypatch.setattr(srv.player, "stop", lambda: None)
    monkeypatch.setattr(srv.player, "is_playing", lambda: bool(played))
    monkeypatch.setattr(srv.player, "is_paused", lambda: bool(paused and not played))

    item = OrderItem(song=SongInfo("101", "测试歌", "歌手", 120), uid="u1", uname="点歌人")
    srv._current_item = item
    srv._loading_order_id = item.order_id
    srv._advance_seq = 5

    # User clicks pause on main window while stream URL is still resolving
    srv.pause_or_resume()
    assert srv._pause_requested is True

    # URL arrives late
    srv._on_stream_resolved(f"{item.order_id}|5", "https://cdn.test/song.mp3")
    assert played == ["https://cdn.test/song.mp3"]
    assert paused, "暂停意愿必须生效，不能在 URL 回来后直接出声"

    # Clicking pause button again resumes
    srv.pause_or_resume()
    assert srv._pause_requested is False
    srv.stop()


def test_stale_stream_resolved_callback_is_ignored(qapp, store, monkeypatch):
    store.update(obs_enabled=False, idle_playlist_id="")
    srv = OrderSongService(store=store, netease=_DummyNetease())
    monkeypatch.setattr(srv.player, "set_volume", lambda *_: None)
    played = []
    monkeypatch.setattr(srv.player, "play_url", lambda url, d=0: played.append(url))
    monkeypatch.setattr(srv.player, "stop", lambda: None)

    item_a = OrderItem(song=SongInfo("A", "歌A", "甲", 120), uid="u1", uname="甲")
    srv._current_item = item_a
    srv._loading_order_id = item_a.order_id
    srv._advance_seq = 3

    # Old request seq=1 finishes after user already skipped to seq=3
    srv._on_stream_resolved(f"{item_a.order_id}|1", "https://cdn.test/old.mp3")
    assert played == []

    # Different order_id also ignored
    srv._on_stream_resolved("nonexistent|3", "https://cdn.test/other.mp3")
    assert played == []
    srv.stop()


def test_advance_queue_stops_previous_audio_first(qapp, store, monkeypatch):
    store.update(obs_enabled=False, idle_playlist_id="")
    srv = OrderSongService(store=store, netease=_DummyNetease())
    events = []
    monkeypatch.setattr(srv.player, "stop", lambda: events.append("stop"))
    monkeypatch.setattr(srv.player, "set_volume", lambda *_: None)
    monkeypatch.setattr(srv.player, "play_url", lambda url, d=0: events.append(f"play:{url}"))
    monkeypatch.setattr(srv, "_load_lyric_async", lambda sid: None)
    monkeypatch.setattr(srv, "_fetch_stream_url", lambda sid: f"https://cdn/{sid}.mp3")
    monkeypatch.setattr(
        srv,
        "_executor",
        type("SyncExec", (), {"submit": lambda self, fn, *a, **kw: fn(), "shutdown": lambda self, **kw: None})(),
    )

    srv.order_queue.add(SongInfo("s1", "歌1", "歌手", 100), "u1", "甲")
    srv._advance_queue()
    qapp.processEvents()
    assert events[0] == "stop", f"推进队列前必须先停止旧音源，实际调用顺序: {events}"
    assert any(e.startswith("play:") for e in events)
    srv.stop()


def test_single_instance_second_launch_exits_immediately():
    env = dict(
        __import__("os").environ,
        BILI_ORDER_DATA_DIR=str(Path("build/_single_instance_test_data").resolve()),
    )
    proc1 = subprocess.Popen(
        [sys.executable, "main.py"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Give the first instance time to listen on the local socket
        time.sleep(5)
        assert proc1.poll() is None, "第一个实例应持续运行"
        proc2 = subprocess.Popen(
            [sys.executable, "main.py"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        code2 = proc2.wait(timeout=10)
        assert code2 == 0, "第二个实例应立即退出并激活已有窗口，绝不创建第二个播放器"
        assert proc1.poll() is None, "原实例应保持运行"
    finally:
        proc1.terminate()
        try:
            proc1.wait(timeout=10)
        except Exception:
            proc1.kill()
        import shutil
        shutil.rmtree("build/_single_instance_test_data", ignore_errors=True)

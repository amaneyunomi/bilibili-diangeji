from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from app.config import ConfigStore
from app.core.service import OrderSongService
from app.models import DanmakuMessage, SongInfo


class FakeNetease:
    def __init__(self) -> None:
        self.logged = True
        self.url_by_sid: dict[str, object] = {}
        self.url_calls: list[str] = []
        self.search_calls: list[str] = []

    def is_logged_in(self) -> bool:
        return self.logged

    def get_account(self):
        if not self.logged:
            return None
        return {"user_id": "42", "nickname": "测试账号", "avatar_url": ""}

    def search_song(self, keyword: str, limit: int = 5) -> list[SongInfo]:
        self.search_calls.append(keyword)
        if "不存在" in keyword:
            return []
        return [
            SongInfo(
                sid=f"sid_{keyword}",
                name=f"歌曲{keyword}",
                artist="歌手",
                duration=120,
            )
        ]

    def get_song_url(self, song_id: str, level: str = "standard"):
        self.url_calls.append(song_id)
        if song_id in self.url_by_sid:
            value = self.url_by_sid[song_id]
            if isinstance(value, Exception):
                raise value
            return value
        return f"https://example.com/{song_id}.mp3"

    def get_playlist_tracks(self, playlist_id, limit: int = 200):
        return []

    def get_lyric(self, song_id):
        return ""


class FakePlayer(QObject):
    finished = Signal()
    errorOccurred = Signal(str)
    positionChanged = Signal(float, float)

    def __init__(self) -> None:
        super().__init__()
        self.stopped = False
        self.playing = False
        self.paused = False
        self.last_url: str | None = None
        self.play_calls: list[tuple[str, float]] = []
        self.volumes: list[int] = []
        self.position = 5.0
        self.duration = 120.0
        self.on_stop_position: float | None = None

    def set_volume(self, volume: int) -> None:
        self.volumes.append(volume)

    def stop(self) -> None:
        self.stopped = True
        self.playing = False
        self.paused = False
        pending = self.on_stop_position
        if pending is not None:
            self.on_stop_position = None
            self.positionChanged.emit(pending, self.duration)

    def play_url(self, url: str, duration_hint: float = 0) -> None:
        self.last_url = url
        self.play_calls.append((url, duration_hint))
        self.playing = True
        self.paused = False
        self.stopped = False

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
        return self.position

    def duration_sec(self) -> float:
        return self.duration

    def seek(self, position_sec: float) -> None:
        self.position = position_sec


class FakeObs:
    def __init__(self, host: str, port: int, state_provider) -> None:
        self.url = f"http://{host}:{port}/overlay"
        self.state_provider = state_provider
        self._running = False
        self.states: list[dict] = []
        self.notices: list[tuple[str, str]] = []

    def start(self) -> str:
        self._running = True
        return self.url

    def stop(self) -> None:
        self._running = False

    def is_running(self) -> bool:
        return self._running

    def overlay_url(self) -> str:
        return self.url

    def broadcast_state(self, state: dict) -> None:
        self.states.append(state)

    def broadcast_notice(self, text: str, level: str = "info") -> None:
        self.notices.append((text, level))


class SignalRecorder(QObject):
    def __init__(self, service: OrderSongService) -> None:
        super().__init__()
        self.notices: list[tuple[str, str]] = []
        self.queue_events: list[list] = []
        self.now_playing: list[object] = []
        self.logs: list[str] = []
        service.noticeEmitted.connect(self._on_notice)
        service.queueChanged.connect(self._on_queue_changed)
        service.nowPlayingChanged.connect(self._on_now_playing)
        service.logAppended.connect(self._on_log)

    def _on_notice(self, text: str, level: str) -> None:
        self.notices.append((text, level))

    def _on_queue_changed(self, items: list) -> None:
        self.queue_events.append(list(items))

    def _on_now_playing(self, item: object) -> None:
        self.now_playing.append(item)

    def _on_log(self, line: str) -> None:
        self.logs.append(line)

    def notices_with(self, level: str | None = None, contains: str = "") -> list[tuple[str, str]]:
        return [
            (text, lvl)
            for text, lvl in self.notices
            if (level is None or lvl == level) and contains in text
        ]


def wait_until(predicate, timeout: float = 2.0, interval: float = 0.01) -> bool:
    app = QApplication.instance()
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(interval)
    app.processEvents()
    return bool(predicate())


def wait_for(predicate, timeout: float = 2.0, message: str = "") -> None:
    if not wait_until(predicate, timeout):
        raise AssertionError(message or "等待条件超时")


@pytest.fixture()
def env(qapp, store):
    store.update(user_max_order=5, global_max_order=20, obs_enabled=True)
    netease = FakeNetease()
    player = FakePlayer()
    created_obs: list[FakeObs] = []

    def obs_factory(host, port, state_provider):
        obs = FakeObs(host, port, state_provider)
        created_obs.append(obs)
        return obs

    service = OrderSongService(
        store=store,
        netease=netease,
        player=player,
        obs_factory=obs_factory,
        danmaku_factory=lambda *a, **kw: None,
    )
    service.start()
    recorder = SignalRecorder(service)
    yield SimpleNamespace(
        service=service,
        store=store,
        netease=netease,
        player=player,
        obs_factory=obs_factory,
        obs=created_obs,
        recorder=recorder,
    )
    service.stop()


def send_order(env, keyword: str, uid: str = "u1", uname: str = "小明") -> None:
    env.service.handle_danmaku_message(
        DanmakuMessage(uid=uid, uname=uname, msg=f"点歌{keyword}")
    )


def wait_playing(env, name: str, timeout: float = 2.0) -> None:
    wait_for(
        lambda: env.service.current_item is not None
        and env.service.current_item.song.name == name
        and env.player.is_playing(),
        timeout,
        f"期望正在播放《{name}》，当前={env.service.current_item}",
    )


def play_song(env, keyword: str, uid: str = "u1", uname: str = "小明") -> None:
    send_order(env, keyword, uid=uid, uname=uname)
    wait_playing(env, f"歌曲{keyword}")


def test_user_max_order_limit_rejects_second_and_warns(env):
    env.store.update(user_max_order=1)
    play_song(env, "暖场", uid="u0", uname="主播")

    send_order(env, "第一首", uid="u1", uname="小明")
    wait_for(lambda: len(env.service.order_queue) == 1, message="第一首应进入等待队列")

    send_order(env, "第二首", uid="u1", uname="小明")
    wait_for(
        lambda: any(
            "上限" in text and level == "warn"
            for text, level in env.recorder.notices
        ),
        message=f"期望出现上限 warn 提示，实际通知: {env.recorder.notices}",
    )
    assert len(env.service.order_queue) == 1
    assert env.service.order_queue.peek().song.name == "歌曲第一首"
    assert env.service.current_item.song.name == "歌曲暖场"


def test_duplicate_song_in_queue_rejected(env):
    play_song(env, "暖场", uid="u0", uname="主播")

    send_order(env, "晴天", uid="u1", uname="小明")
    wait_for(lambda: len(env.service.order_queue) == 1, message="第一首晴天应入队")

    send_order(env, "晴天", uid="u2", uname="小红")
    wait_for(
        lambda: any(
            "已经在点歌列表" in text and level == "warn"
            for text, level in env.recorder.notices
        ),
        message=f"期望重复歌曲 warn 提示，实际通知: {env.recorder.notices}",
    )
    assert len(env.service.order_queue) == 1
    assert env.service.order_queue.peek().uid == "u1"


def test_song_blacklist_blocks_order(env):
    env.service.add_song_blacklist("sid_毒歌", "歌曲毒歌")
    send_order(env, "毒歌", uid="u1", uname="小明")
    wait_for(
        lambda: any(
            "黑名单" in text and level == "warn"
            for text, level in env.recorder.notices
        ),
        message=f"期望歌曲黑名单 warn 提示，实际通知: {env.recorder.notices}",
    )
    assert len(env.service.order_queue) == 0
    assert env.service.current_item is None

    # 仅按歌名关键词匹配黑名单同样生效
    env.service.remove_song_blacklist("sid_毒歌")
    env.service.add_song_blacklist("any_sid", "毒歌")
    send_order(env, "毒歌", uid="u1", uname="小明")
    wait_for(
        lambda: len(env.recorder.notices_with("warn", "黑名单")) >= 2,
        message="期望按歌名匹配的黑名单提示",
    )
    assert len(env.service.order_queue) == 0

    env.service.remove_song_blacklist("any_sid")
    send_order(env, "毒歌", uid="u1", uname="小明")
    wait_playing(env, "歌曲毒歌")


def test_user_blacklist_blocks_order(env):
    env.service.add_user_blacklist("bad", "坏人")
    send_order(env, "晴天", uid="bad", uname="坏人")
    wait_for(
        lambda: any(
            "黑名单" in text and level == "warn"
            for text, level in env.recorder.notices
        ),
        message=f"期望用户黑名单 warn 提示，实际通知: {env.recorder.notices}",
    )
    assert len(env.service.order_queue) == 0
    assert env.service.current_item is None

    env.service.remove_user_blacklist("bad")
    send_order(env, "晴天", uid="bad", uname="坏人")
    wait_playing(env, "歌曲晴天")


def test_url_none_auto_skips_to_next_without_loop(env):
    play_song(env, "第一首", uid="u1", uname="甲")
    send_order(env, "无版权", uid="u2", uname="乙")
    wait_for(lambda: len(env.service.order_queue) == 1, message="无版权歌曲应入队")
    env.netease.url_by_sid["sid_无版权"] = None

    env.player.finished.emit()
    wait_for(
        lambda: env.service.current_item is not None
        and env.service.current_item.song.name == "歌曲无版权",
        message="切歌后应尝试播放无版权歌曲",
    )
    wait_for(
        lambda: env.service.current_item is None,
        timeout=2.0,
        message="获取地址返回 None 后应自动跳过并清空当前项",
    )
    wait_for(
        lambda: any(
            "暂无可用版权" in text and level == "warn"
            for text, level in env.recorder.notices
        ),
        message=f"期望自动跳过 warn 提示，实际通知: {env.recorder.notices}",
    )

    calls_after_failure = list(env.netease.url_calls)
    # 再等待一段时间，确认不会因空队列陷入快速重试死循环
    wait_until(lambda: False, timeout=0.6)
    assert env.netease.url_calls == calls_after_failure
    assert env.service.current_item is None
    assert not env.player.is_playing()


def test_url_exception_auto_skips_to_next_song(env):
    play_song(env, "第一首", uid="u1", uname="甲")

    send_order(env, "异常曲", uid="u2", uname="乙")
    wait_for(lambda: len(env.service.order_queue) == 1, message="异常曲应入队")
    send_order(env, "正常曲", uid="u3", uname="丙")
    wait_for(lambda: len(env.service.order_queue) == 2, message="正常曲应入队")
    env.netease.url_by_sid["sid_异常曲"] = RuntimeError("接口挂了")

    env.player.finished.emit()
    wait_playing(env, "歌曲正常曲", timeout=3.0)
    assert env.service.current_item.song.name == "歌曲正常曲"
    assert any("获取播放地址异常" in line for line in env.recorder.logs)
    wait_for(
        lambda: any(
            "暂无可用版权" in text and level == "warn"
            for text, level in env.recorder.notices
        ),
        message=f"期望异常自动跳过 warn 提示，实际通知: {env.recorder.notices}",
    )


def test_player_error_advances_to_next(env):
    play_song(env, "出错曲", uid="u1", uname="甲")
    send_order(env, "接续曲", uid="u2", uname="乙")
    wait_for(lambda: len(env.service.order_queue) == 1, message="接续曲应入队")

    env.player.errorOccurred.emit("解码失败")
    wait_for(
        lambda: any(
            "播放出错" in text and level == "warn"
            for text, level in env.recorder.notices
        ),
        message=f"期望播放出错 warn 提示，实际通知: {env.recorder.notices}",
    )
    assert any("播放错误: 解码失败" in line for line in env.recorder.logs)
    wait_playing(env, "歌曲接续曲", timeout=3.5)


def test_over_limit_skip_switches_once(env):
    env.store.update(over_limit_skip=30)
    play_song(env, "长曲", uid="u1", uname="甲")
    send_order(env, "下一首", uid="u2", uname="乙")
    wait_for(lambda: len(env.service.order_queue) == 1, message="下一首应入队")
    current_id = env.service.current_item.order_id

    env.player.positionChanged.emit(10.0, 120.0)
    wait_until(lambda: False, timeout=0.1)
    assert env.service.current_item.order_id == current_id

    # 模拟 stop() 期间播放器同步回传一次仍超阈值的旧进度：不能重复触发切歌
    env.player.on_stop_position = 35.0
    env.player.positionChanged.emit(35.0, 120.0)

    wait_playing(env, "歌曲下一首")
    assert env.service.current_item.song.name == "歌曲下一首"
    skip_logs = [line for line in env.recorder.logs if "超过限播时长" in line]
    assert len(skip_logs) == 1
    assert "30s" in skip_logs[0]
    assert env.player.is_playing()


def test_pause_resume_permissions(env):
    env.store.update(admin_uids=["boss"])
    play_song(env, "晴天", uid="owner", uname="点歌人")

    # 非点歌人非管理员不能暂停
    env.service.handle_danmaku_message(
        DanmakuMessage(uid="stranger", uname="路人", msg="暂停")
    )
    assert not env.player.is_paused()
    assert env.player.is_playing()
    wait_for(
        lambda: len(env.recorder.notices_with("warn", "无权限")) == 1,
        message=f"期望无权限 warn 提示，实际通知: {env.recorder.notices}",
    )

    # 点歌本人可以暂停
    env.service.handle_danmaku_message(
        DanmakuMessage(uid="owner", uname="点歌人", msg="暂停")
    )
    assert env.player.is_paused()
    assert not env.player.is_playing()
    wait_for(
        lambda: any("已暂停" in text and level == "info" for text, level in env.recorder.notices),
        message="期望暂停成功提示",
    )

    # 非点歌人不能继续播放
    env.service.handle_danmaku_message(
        DanmakuMessage(uid="stranger", uname="路人", msg="播放")
    )
    assert env.player.is_paused()
    wait_for(
        lambda: len(env.recorder.notices_with("warn", "无权限")) == 2,
        message="期望第二条无权限 warn 提示",
    )

    # 点歌本人可以继续播放
    env.service.handle_danmaku_message(
        DanmakuMessage(uid="owner", uname="点歌人", msg="播放")
    )
    assert env.player.is_playing()
    assert not env.player.is_paused()
    wait_for(
        lambda: any("继续播放" in text for text, _ in env.recorder.notices),
        message="期望继续播放提示",
    )

    # 管理员可以暂停/继续他人点的歌
    env.service.handle_danmaku_message(
        DanmakuMessage(uid="boss", uname="管理", msg="暂停")
    )
    assert env.player.is_paused()
    env.service.handle_danmaku_message(
        DanmakuMessage(uid="boss", uname="管理", msg="播放")
    )
    assert env.player.is_playing()
    assert not env.player.is_paused()


def test_clear_queue_keeps_current_and_empties_waiting(env):
    play_song(env, "正在播", uid="u1", uname="甲")
    send_order(env, "排队一", uid="u2", uname="乙")
    wait_for(lambda: len(env.service.order_queue) == 1, message="排队一应入队")
    send_order(env, "排队二", uid="u3", uname="丙")
    wait_for(lambda: len(env.service.order_queue) == 2, message="排队二应入队")

    env.service.clear_queue()

    assert len(env.service.order_queue) == 0
    assert env.service.current_item.song.name == "歌曲正在播"
    assert env.player.is_playing()
    wait_for(
        lambda: any(
            "已清空点歌队列" in text and level == "info"
            for text, level in env.recorder.notices
        ),
        message=f"期望清空队列提示，实际通知: {env.recorder.notices}",
    )
    assert env.recorder.queue_events and env.recorder.queue_events[-1] == []

    env.player.finished.emit()
    wait_for(lambda: env.service.current_item is None, message="清空后播完应无待播项")


def test_remove_queue_item_pending_and_current(env):
    play_song(env, "正在播", uid="u1", uname="甲")
    send_order(env, "排队一", uid="u2", uname="乙")
    wait_for(lambda: len(env.service.order_queue) == 1, message="排队一应入队")
    send_order(env, "排队二", uid="u3", uname="丙")
    wait_for(lambda: len(env.service.order_queue) == 2, message="排队二应入队")

    pending_one = env.service.order_queue.peek()
    assert pending_one.song.name == "歌曲排队一"
    env.service.remove_queue_item(pending_one.order_id)
    assert [it.song.name for it in env.service.order_queue.snapshot()] == ["歌曲排队二"]
    assert env.service.current_item.song.name == "歌曲正在播"
    wait_for(
        lambda: any("移除点歌" in line and "排队一" in line for line in env.recorder.logs),
        message="期望移除队列日志",
    )

    # 移除当前正在播放的项应切到下一首
    current_id = env.service.current_item.order_id
    env.service.remove_queue_item(current_id)
    wait_playing(env, "歌曲排队二")
    assert env.service.current_item.order_id != current_id
    assert len(env.service.order_queue) == 0

    # 不存在的 order_id 不产生副作用
    env.service.remove_queue_item("not-exist")
    assert env.service.current_item.song.name == "歌曲排队二"


def test_history_records_and_increments(env, tmp_path):
    play_song(env, "晴天", uid="u1", uname="小明")

    users, songs = env.service.get_history()
    assert len(users) == 1
    assert users[0]["uid"] == "u1"
    assert users[0]["uname"] == "小明"
    assert users[0]["count"] == 1
    assert users[0]["last_ts"] > 0
    assert len(songs) == 1
    assert songs[0]["sid"] == "sid_晴天"
    assert songs[0]["sname"] == "歌曲晴天"
    assert songs[0]["sartist"] == "歌手"
    assert songs[0]["count"] == 1

    env.player.finished.emit()
    wait_for(lambda: env.service.current_item is None, message="播完应清空当前项")
    send_order(env, "晴天", uid="u1", uname="小明")
    wait_playing(env, "歌曲晴天")

    users2, songs2 = env.service.get_history()
    assert users2[0]["count"] == 2
    assert songs2[0]["count"] == 2
    assert (tmp_path / "history_users.json").exists()
    assert (tmp_path / "history_songs.json").exists()
    assert env.store.read_json("history_users.json")[0]["uid"] == "u1"


def test_blacklist_add_remove_writes_config(env, tmp_path):
    service = env.service

    service.add_user_blacklist("bad1", "坏人一")
    service.add_user_blacklist("bad1", "重复添加")
    service.add_user_blacklist("   ")
    assert env.store.config.user_blacklist == [{"uid": "bad1", "uname": "坏人一"}]
    assert ConfigStore(tmp_path).config.user_blacklist == [{"uid": "bad1", "uname": "坏人一"}]

    send_order(env, "晴天", uid="bad1", uname="坏人一")
    wait_for(
        lambda: any(
            "黑名单" in text and level == "warn"
            for text, level in env.recorder.notices
        ),
        message=f"期望黑名单拦截提示，实际通知: {env.recorder.notices}",
    )
    assert len(service.order_queue) == 0

    service.remove_user_blacklist("bad1")
    assert env.store.config.user_blacklist == []
    assert ConfigStore(tmp_path).config.user_blacklist == []

    service.add_song_blacklist("sid_禁曲", "歌曲禁曲")
    service.add_song_blacklist("sid_禁曲", "重复添加")
    service.add_song_blacklist("  ")
    assert env.store.config.song_blacklist == [{"sid": "sid_禁曲", "sname": "歌曲禁曲"}]
    assert ConfigStore(tmp_path).config.song_blacklist == [
        {"sid": "sid_禁曲", "sname": "歌曲禁曲"}
    ]

    service.remove_song_blacklist("sid_禁曲")
    assert env.store.config.song_blacklist == []
    assert ConfigStore(tmp_path).config.song_blacklist == []


def test_custom_command_order_prefix(env):
    env.store.update(command_order="点")
    env.service.handle_danmaku_message(
        DanmakuMessage(uid="u1", uname="小明", msg="点青花瓷")
    )
    wait_playing(env, "歌曲青花瓷")
    assert env.service.current_item.uname == "小明"
    assert "青花瓷" in env.netease.search_calls

    # 只发送前缀时提示格式，不应入队
    env.service.handle_danmaku_message(
        DanmakuMessage(uid="u2", uname="小红", msg="点")
    )
    wait_for(
        lambda: any("请发送" in text and level == "info" for text, level in env.recorder.notices),
        message=f"期望格式提示，实际通知: {env.recorder.notices}",
    )
    assert len(env.service.order_queue) == 0


def test_obs_receives_overlay_state_and_notices(env):
    assert env.obs, "start() 应通过 obs_factory 创建 FakeObs"
    obs = env.obs[0]
    assert obs.is_running()

    play_song(env, "晴天", uid="u1", uname="小明")
    wait_for(
        lambda: any(
            "点歌《歌曲晴天》成功" in text and level == "success"
            for text, level in obs.notices
        ),
        message=f"FakeObs 未收到成功通知: {obs.notices}",
    )
    wait_for(
        lambda: any(
            state.get("current")
            and state["current"]["name"] == "歌曲晴天"
            and state.get("playing") is True
            for state in obs.states
        ),
        message="FakeObs 未收到正在播放状态",
    )
    assert obs.overlay_url() in env.service.overlay_url()
    assert env.service.overlay_url().startswith("http://")

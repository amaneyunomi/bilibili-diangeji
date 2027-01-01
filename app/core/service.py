from __future__ import annotations

import re
import os
import random
import threading
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from PySide6.QtCore import QObject, QTimer, Signal

from app.config import AppConfig, ConfigStore
from app.core.player import AudioPlayer
from app.core.queue import OrderQueue
from app.models import DanmakuMessage, OrderItem, SongInfo


class OrderSongService(QObject):
    queueChanged = Signal(list)
    nowPlayingChanged = Signal(object)
    danmakuStatusChanged = Signal(str, str)
    danmakuMessageReceived = Signal(object)
    danmakuFeedReceived = Signal(object)
    loginStatusChanged = Signal(dict)
    biliLoginStatusChanged = Signal(dict)
    volumeChanged = Signal(int)
    noticeEmitted = Signal(str, str)
    logAppended = Signal(str)

    _streamResolved = Signal(str, object)
    _biliStatusInternal = Signal(str, str)
    _queueDirtyInternal = Signal()
    _noticeInternal = Signal(str, str)
    _loginInternal = Signal(dict)
    _biliLoginInternal = Signal(dict)
    _idleReadyInternal = Signal()
    _advanceInternal = Signal()

    def __init__(
        self,
        store: ConfigStore | None = None,
        netease: Any | None = None,
        danmaku_factory: Callable[..., Any] | None = None,
        obs_factory: Callable[..., Any] | None = None,
        player: AudioPlayer | None = None,
        bili_login: Any | None = None,
        bili_video: Any | None = None,
        web_danmaku_factory: Callable[..., Any] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store or ConfigStore()
        self.order_queue = OrderQueue(lambda: self.store.config)

        if netease is None:
            from app.netease.client import NeteaseClient

            netease = NeteaseClient(store=self.store)
        self.netease = netease

        if danmaku_factory is None:
            from app.bilibili.danmaku import BilibiliDanmakuClient

            danmaku_factory = BilibiliDanmakuClient
        self._danmaku_factory = danmaku_factory
        if bili_login is None:
            from app.bilibili.web_client import BiliWebLoginClient

            bili_login = BiliWebLoginClient(store=self.store)
        self.bili_login = bili_login
        if bili_video is None:
            from app.bilibili.video import BiliVideoClient

            bili_video = BiliVideoClient(bili_login=bili_login)
        self.bili_video = bili_video
        self._bili_video_raw_args: dict[str, str] = {}
        self._web_danmaku_factory = web_danmaku_factory
        self._bili_account: dict | None = None

        if obs_factory is None:
            from app.obs.server import ObsOverlayServer

            obs_factory = ObsOverlayServer
        self._obs_factory = obs_factory

        self.player = player or AudioPlayer(self)
        self.player.set_volume(self.store.config.volume)

        self._danmaku: Any | None = None
        self._danmaku_state = "disconnected"
        self._danmaku_detail = "未连接"
        self._obs: Any | None = None

        self._current_item: OrderItem | None = None
        self._idle_tracks: list[SongInfo] = []
        self._idle_index = 0
        self._idle_shuffle_pool: list[int] = []
        self._idle_last_song_id: str = ""
        self._lyric_lines: list[tuple[float, str]] = []
        self.lyric_line = ""
        self._consecutive_failures = 0
        self._advancing = False
        self._skip_triggered_for = ""
        self._loading_order_id: str | None = None
        self._skip_lock = threading.Lock()
        self._user_last_skip: dict[str, float] = {}
        self._pause_requested: bool = False
        self._last_advance_ts: float = 0.0
        self._advance_seq: int = 0
        self._closing = False
        self._executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="ordersong")
        self._account: dict | None = None
        self._notices: list[dict[str, Any]] = []
        self._notices_lock = threading.Lock()
        self._history_lock = threading.Lock()
        self._scrobble_state: dict[str, Any] | None = None

        self._state_timer = QTimer(self)
        self._state_timer.setInterval(1000)
        self._state_timer.timeout.connect(self._push_overlay_state)

        self._streamResolved.connect(self._on_stream_resolved)
        self._biliStatusInternal.connect(self._set_danmaku_state)
        self._queueDirtyInternal.connect(self._emit_queue_changed)
        self._noticeInternal.connect(self.emit_notice)
        self._loginInternal.connect(self._apply_login_payload)
        self._biliLoginInternal.connect(self._apply_bili_login_payload)
        self._idleReadyInternal.connect(self._ensure_playback)
        self._advanceInternal.connect(self._advance_queue)
        self.player.finished.connect(self._on_player_finished)
        self.player.errorOccurred.connect(self._on_player_error)
        self.player.positionChanged.connect(self._on_position_changed)

    # ------------------------------------------------------------------
    # 属性与只读状态
    # ------------------------------------------------------------------
    @property
    def config(self) -> AppConfig:
        return self.store.config

    @staticmethod
    def _safe_signal(sig: Any, *args: Any) -> None:
        try:
            sig.emit(*args)
        except RuntimeError:
            pass

    @property
    def current_item(self) -> OrderItem | None:
        return self._current_item

    def danmaku_state(self) -> tuple[str, str]:
        return self._danmaku_state, self._danmaku_detail

    def danmaku_connected(self) -> bool:
        return self._danmaku_state == "connected"

    def is_logged_in(self) -> bool:
        try:
            return bool(self.netease.is_logged_in())
        except Exception:
            return bool(self._account)

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> None:
        self._closing = False
        self._log("点歌服务启动")
        self._load_idle_playlist_async()
        self._check_login_async(silent=True)

        if self.config.obs_enabled:
            self.restart_obs()

        self._state_timer.start()
        self._push_overlay_state()
        self._check_bili_login_async(silent=True)

        cfg = self.config
        if cfg.danmaku_mode == "open":
            if cfg.access_key_id and cfg.access_key_secred and cfg.room_code:
                self.connect_danmaku()
            else:
                self._set_danmaku_state("disconnected", "未配置开放平台密钥（可在设置中切换扫码直连）")
        else:
            if cfg.bili_live_room_id.strip() or self.bili_login.is_logged_in():
                self.connect_danmaku()
            else:
                self._set_danmaku_state("disconnected", "请扫码登录 B 站或填写直播间房间号")

        QTimer.singleShot(800, self._ensure_playback)

    def stop(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._finish_scrobble(ended=False)
        self._state_timer.stop()
        try:
            self.disconnect_danmaku()
        except Exception:
            pass
        try:
            if self._obs is not None:
                self._obs.stop()
                self._obs = None
        except Exception:
            pass
        try:
            self.player.stop()
        except Exception:
            pass
        try:
            if hasattr(self.player, "close") and callable(self.player.close):
                self.player.close()
        except Exception:
            pass
        try:
            self.store.save()
        except Exception as exc:
            self._log(f"保存配置失败: {exc}")
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
        self._log("点歌服务已停止")

    # ------------------------------------------------------------------
    # 弹幕连接
    # ------------------------------------------------------------------
    def connect_danmaku(self) -> None:
        self.store.save()
        cfg = self.config
        self.disconnect_danmaku()
        if getattr(cfg, "danmaku_mode", "web") != "open":
            self._connect_web_danmaku(cfg)
            return

        if not (cfg.access_key_id and cfg.access_key_secred and cfg.room_code):
            self._set_danmaku_state("error", "请先填写 AccessKeyId、AccessKeySecret 和主播身份码")
            self.emit_notice("请先配置 B 站开放平台密钥与直播间身份码", "warn")
            return
        client = self._danmaku_factory(
            cfg.access_key_id,
            cfg.access_key_secred,
            int(cfg.app_id),
            cfg.room_code,
            list(cfg.admin_uids),
        )
        if hasattr(client, "set_callbacks"):
            client.set_callbacks(
                on_message=self._on_bili_message,
                on_status=self._on_bili_status,
                on_log=self._log,
            )
        self._danmaku = client
        self._set_danmaku_state("connecting", "正在连接弹幕服务器...")
        try:
            client.start()
        except Exception as exc:
            self._set_danmaku_state("error", f"弹幕启动失败: {exc}")
            self._log(f"弹幕启动异常: {exc}")

    def _connect_web_danmaku(self, cfg: AppConfig) -> None:
        room_id = str(getattr(cfg, "bili_live_room_id", "") or "").strip()
        if not room_id:
            try:
                if self.bili_login.is_logged_in():
                    room_id = str(self.bili_login.get_my_live_room_id() or "").strip()
            except Exception as exc:
                self._log(f"查询 B 站账号直播间号失败: {exc}")
            if room_id:
                self.store.update(bili_live_room_id=room_id)
                self._log(f"已自动获取当前 B 站账号的直播间号：{room_id}")

        if not room_id:
            self._set_danmaku_state("error", "请填写直播间房间号，或先扫码登录 B 站账号")
            self.emit_notice("请扫码登录 B 站或填写直播间房间号", "warn")
            return

        admins = [str(u) for u in cfg.admin_uids]
        bili_uid = self._bili_uid()
        if bili_uid and bili_uid != "0" and bili_uid not in admins:
            admins.append(bili_uid)

        factory = self._web_danmaku_factory
        if factory is None:
            from app.bilibili.web_danmaku import BiliWebDanmakuClient

            factory = BiliWebDanmakuClient

        def cookie_provider() -> dict[str, str]:
            try:
                return self.bili_login.get_cookies()
            except Exception:
                return {}

        def buvid_provider() -> str:
            try:
                return self.bili_login.get_buvid3()
            except Exception:
                return ""

        client = factory(
            room_id=room_id,
            cookie_provider=cookie_provider,
            buvid_provider=buvid_provider,
            uid_provider=self._bili_uid,
            admin_uids=admins,
        )
        if hasattr(client, "set_callbacks"):
            client.set_callbacks(
                on_message=self._on_bili_message,
                on_status=self._on_bili_status,
                on_log=self._log,
            )
        self._danmaku = client
        self._set_danmaku_state("connecting", f"正在连接直播间 {room_id} 弹幕...")
        try:
            client.start()
        except Exception as exc:
            self._set_danmaku_state("error", f"弹幕启动失败: {exc}")
            self._log(f"弹幕启动异常: {exc}")

    def _bili_uid(self) -> str:
        if isinstance(self._bili_account, dict) and self._bili_account.get("user_id"):
            return str(self._bili_account["user_id"])
        try:
            uid = self.bili_login.get_cookies().get("DedeUserID", "")
            return str(uid or "")
        except Exception:
            return ""

    def disconnect_danmaku(self) -> None:
        client, self._danmaku = self._danmaku, None
        if client is not None:
            try:
                client.stop()
            except Exception as exc:
                self._log(f"停止弹幕客户端异常: {exc}")
        if self._danmaku_state != "disconnected":
            self._set_danmaku_state("disconnected", "已断开连接")

    def _on_bili_status(self, state: str, detail: str = "") -> None:
        self._biliStatusInternal.emit(state, detail)

    def _set_danmaku_state(self, state: str, detail: str = "") -> None:
        self._danmaku_state = state
        self._danmaku_detail = detail
        self.danmakuStatusChanged.emit(state, detail)
        self._push_overlay_state()

    def _on_bili_message(self, msg: DanmakuMessage) -> None:
        kind = str(getattr(msg, "kind", "danmaku") or "danmaku")
        # 弹幕姬显示流：所有消息（含礼物/SC/上舰/进场）都推送展示
        self._emit_danmaku_feed(msg)
        # 非普通弹幕消息只进弹幕姬展示，不参与点歌指令匹配
        if kind != "danmaku":
            return
        self.handle_danmaku_message(msg)

    def _emit_danmaku_feed(self, msg: DanmakuMessage) -> None:
        try:
            self.danmakuFeedReceived.emit(msg)
        except Exception:
            pass
        try:
            self._push_obs_danmaku(msg)
        except Exception:
            pass

    def _push_obs_danmaku(self, msg: DanmakuMessage) -> None:
        obs = self._obs
        if obs is not None and hasattr(obs, "broadcast_danmaku"):
            obs.broadcast_danmaku(msg)

    # ------------------------------------------------------------------
    # 弹幕指令与手动点歌
    # ------------------------------------------------------------------
    def handle_danmaku_message(self, msg: DanmakuMessage) -> None:
        if self._closing:
            return
        cfg = self.config
        bili_uid = self._bili_uid()
        msg.is_admin = bool(
            msg.is_admin
            or str(msg.uid) in [str(u) for u in cfg.admin_uids]
            or (bili_uid and bili_uid != "0" and str(msg.uid) == bili_uid)
        )
        try:
            self.danmakuMessageReceived.emit(msg)
        except Exception:
            pass

        text = (msg.msg or "").strip()
        if not text:
            return

        order_cmd = cfg.command_order.strip()
        video_cmd = str(getattr(cfg, "command_bili_video", "点播") or "点播").strip()
        if video_cmd and text.startswith(video_cmd):
            arg = text[len(video_cmd):].strip()
            if not arg:
                self.emit_notice(f"「{msg.uname}」请发送：{video_cmd} BV号（如 {video_cmd} BV17x411w7KC）", "info")
                return
            self.submit_bili_video_order(arg, msg.uid, msg.uname, is_admin=msg.is_admin)
            return

        if order_cmd and text.startswith(order_cmd):
            keyword = text[len(order_cmd):].strip()
            keyword = self._strip_platform_prefix(keyword)
            if not keyword:
                self.emit_notice(f"「{msg.uname}」请发送：{order_cmd} 歌名", "info")
                return
            self.submit_order(keyword, msg.uid, msg.uname, is_admin=msg.is_admin)
            return

        if text == cfg.command_skip.strip():
            self._handle_user_skip(msg)
            return

        if text == cfg.command_pause.strip():
            self._handle_user_pause(msg, pause=True)
            return

        if text == cfg.command_resume.strip():
            self._handle_user_pause(msg, pause=False)
            return

    @staticmethod
    def _strip_platform_prefix(keyword: str) -> str:
        lowered = keyword.lower()
        for prefix in ("wy", "网易云音乐", "网易云", "网易", "云音乐"):
            if lowered.startswith(prefix):
                keyword = keyword[len(prefix):].strip()
                lowered = keyword.lower()
                break
        if lowered.startswith("qq"):
            rest = keyword[2:].strip()
            return rest
        return keyword.strip()

    @staticmethod
    def extract_song_id(text: str) -> str | None:
        """从纯数字 ID、网易云歌曲链接（music.163.com/song?id=... 或 /song/123）或 id=数字 中提取 song id。"""
        raw = str(text or "").strip()
        if not raw:
            return None
        if re.fullmatch(r"\d{4,20}", raw):
            return raw
        m = re.search(r"[?&#]id=(\d{4,20})(?:\D|$)", raw)
        if m and re.search(r"(?:music\.163\.com/(?:#/|m/)?song(?:[/?#&]|$)|(?:^|\s)id\s*=)", raw.lower()):
            return m.group(1)
        m = re.search(r"music\.163\.com/(?:#/)?song/(\d{4,20})", raw, re.IGNORECASE)
        if m:
            return m.group(1)
        m = re.search(r"(?:^|\s)(?:id|歌曲id|songid)[:=：]\s*(\d{4,20})(?:\s|$)", raw, re.IGNORECASE)
        if m:
            return m.group(1)
        return None

    def _handle_user_skip(self, msg: DanmakuMessage) -> None:
        cur = self._current_item
        allowed = msg.is_admin
        if not allowed and cur is not None and not cur.is_idle and str(cur.uid) == str(msg.uid):
            allowed = True
        if not allowed and (cur is None or cur.is_idle):
            allowed = True
        if allowed:
            now = time.monotonic()
            if not msg.is_admin:
                last = self._user_last_skip.get(str(msg.uid), 0.0)
                if now - last < 4.0:
                    return
                self._user_last_skip[str(msg.uid)] = now
            who = "管理员" if msg.is_admin else msg.uname
            self.emit_notice(f"「{who}」发送切歌，切换下一首", "info")
            self.skip_current()
        else:
            self.emit_notice(f"「{msg.uname}」只能切自己点的歌，或联系主播/房管切歌", "warn")

    def _handle_user_pause(self, msg: DanmakuMessage, pause: bool) -> None:
        cur = self._current_item
        allowed = msg.is_admin or (
            cur is not None and not cur.is_idle and str(cur.uid) == str(msg.uid)
        )
        if not allowed:
            self.emit_notice(f"「{msg.uname}」无权限暂停/播放他人点歌", "warn")
            return
        if pause:
            self._pause_requested = True
            self.player.pause()
            self.emit_notice("当前歌曲已暂停", "info")
        else:
            self._pause_requested = False
            self.player.resume()
            self.emit_notice("当前歌曲继续播放", "info")
        self._push_overlay_state()

    def manual_order(self, keyword: str, uid: str = "manual", uname: str = "主播手动点歌") -> None:
        text = (keyword or "").strip()
        if not text:
            return
        cfg = self.config
        video_cmd = str(getattr(cfg, "command_bili_video", "点播") or "点播").strip()
        order_cmd = cfg.command_order.strip() or "点歌"
        if video_cmd and text.startswith(video_cmd):
            arg = text[len(video_cmd):].strip()
            if arg:
                self.submit_bili_video_order(arg, uid, uname, is_admin=True)
            else:
                self.emit_notice(f"请发送：{video_cmd} BV号（如 {video_cmd} BV17x411w7KC）", "info")
            return
        if text.startswith(order_cmd):
            keyword_part = self._strip_platform_prefix(text[len(order_cmd):].strip())
            if keyword_part:
                self.submit_order(keyword_part, uid, uname, is_admin=True)
            else:
                self.emit_notice(f"请发送：{order_cmd} 歌名 / 歌曲ID / 歌曲链接", "info")
            return
        self.emit_notice(
            f"点歌请求必须带前缀：网易云请发「{order_cmd} 歌名/ID/链接」，B站视频音频请发「{video_cmd} BV号」",
            "info",
        )

    def _check_manual_queue_add(self, song: SongInfo) -> tuple[bool, str]:
        if self.order_queue.is_song_blacklisted(song):
            return False, f"《{song.name}》在歌曲黑名单中"
        if self.config.global_max_order > 0 and len(self.order_queue) >= self.config.global_max_order:
            return False, "点歌队列已满"
        cur_sid = self._current_item.song.sid if self._current_item else None
        if any(it.song.sid == song.sid for it in self.order_queue.snapshot()) or cur_sid == song.sid:
            return False, f"《{song.name}》已在队列中"
        if self.config.order_max_duration > 0 and song.duration > self.config.order_max_duration:
            return False, "时长超出限制"
        return True, ""

    def submit_bili_video_order(self, raw_arg: str, uid: str, uname: str, is_admin: bool = False) -> None:
        raw_arg = (raw_arg or "").strip()
        if not raw_arg:
            return

        def worker() -> None:
            try:
                info = self.bili_video.resolve(raw_arg)
            except Exception as exc:
                msg = str(exc).strip() or "解析失败"
                self._safe_signal(self._noticeInternal, f"「{uname}」B站视频点播失败：{msg}", "warn")
                return

            bvid = str(info.get("bvid") or "").strip()
            if not bvid:
                self._safe_signal(self._noticeInternal, f"「{uname}」未能识别 B 站视频 BV 号", "warn")
                return
            p = int(info.get("p") or 1)
            cid = info.get("cid")
            sid = bvid if p <= 1 else f"{bvid}_p{p}"
            title = str(info.get("title") or bvid).strip()
            name = title if p <= 1 else f"{title} [P{p}]"
            owner = str(info.get("artist") or info.get("owner_name") or "B站UP主").strip()
            song = SongInfo(
                sid=sid,
                name=name,
                artist=owner,
                duration=float(info.get("duration") or 0),
                album=f"B站视频 {bvid}" + (f" P{p}" if p > 1 else ""),
                cover_url=str(info.get("cover_url") or ""),
                platform="bili",
            )
            self._bili_video_raw_args[sid] = raw_arg

            effective_uid = "manual" if str(uid) == "manual" else str(uid)
            if str(uid) == "manual":
                ok, reason = self._check_manual_queue_add(song)
            else:
                ok, reason = self.order_queue.check_add(song, effective_uid, uname, is_idle=False)
            if not ok:
                self._safe_signal(self._noticeInternal, f"「{uname}」{reason or '无法加入点播队列'}", "warn")
                return

            item, reason = self.order_queue.add(song, effective_uid, uname, is_idle=False)
            if item is None:
                self._safe_signal(self._noticeInternal, f"「{uname}」{reason}", "warn")
                return

            self._record_history(item)
            self._consecutive_failures = 0
            self._safe_signal(self._noticeInternal, f"「{uname}」点播视频《{name}》（UP: {owner}）成功", "success")
            self._safe_signal(self._queueDirtyInternal)
            if self._current_item is None or self._current_item.is_idle:
                self._advanceInternal.emit()

        self._executor.submit(worker)

    def submit_order(self, keyword: str, uid: str, uname: str, is_admin: bool = False) -> None:
        def worker() -> None:
            target_sid = self.extract_song_id(keyword)
            songs: list[SongInfo] = []
            by_id = False
            if target_sid:
                by_id = True
                try:
                    detail = self.netease.get_song_detail([target_sid])
                    songs = [s for s in (detail or []) if s is not None]
                except Exception as exc:
                    self._log(f"通过 song id={target_sid} 获取歌曲详情异常，尝试搜索回退: {exc}")
                    songs = []

            if not songs:
                try:
                    songs = self.netease.search_song(keyword, limit=10)
                except Exception as exc:
                    self._safe_signal(self._noticeInternal, f"「{uname}」搜索失败: {exc}", "error")
                    return
            if not songs:
                label = f"ID {target_sid}" if by_id else f"「{keyword}」"
                self._safe_signal(self._noticeInternal, f"「{uname}」未找到歌曲 {label}", "warn")
                return

            ranked = songs if by_id else self._rank_candidates(keyword, songs)
            effective_uid = "manual" if str(uid) == "manual" else str(uid)
            chosen: SongInfo | None = None
            last_reason = "点歌失败"
            for song in ranked[:3]:
                if str(uid) == "manual":
                    ok, reason = True, ""
                    if self.order_queue.is_song_blacklisted(song):
                        ok, reason = False, f"《{song.name}》在歌曲黑名单中"
                    elif self.config.global_max_order > 0 and len(self.order_queue) >= self.config.global_max_order:
                        ok, reason = False, "点歌队列已满"
                    elif any(it.song.sid == song.sid for it in self.order_queue.snapshot()) or (self._current_item and self._current_item.song.sid == song.sid):
                        ok, reason = False, f"《{song.name}》已在队列中"
                    elif self.config.order_max_duration > 0 and song.duration > self.config.order_max_duration:
                        ok, reason = False, f"《{song.name}》时长超出限制"
                else:
                    ok, reason = self.order_queue.check_add(song, effective_uid, uname, is_idle=False)
                if ok:
                    chosen = song
                    break
                last_reason = reason

            if chosen is None:
                self._safe_signal(self._noticeInternal, last_reason or "点歌失败", "warn")
                return

            item, reason = self.order_queue.add(chosen, effective_uid, uname, is_idle=False)
            if item is None:
                self._safe_signal(self._noticeInternal, f"「{uname}」{reason}", "warn")
                return

            self._record_history(item)
            self._consecutive_failures = 0
            self._safe_signal(self._noticeInternal, f"「{uname}」点歌《{chosen.name}》成功", "success")
            self._safe_signal(self._queueDirtyInternal)
            if self._current_item is None or self._current_item.is_idle:
                self._advanceInternal.emit()

        self._executor.submit(worker)

    def _fetch_stream_url(self, song_id: str) -> str | None:
        try:
            return self.netease.get_song_url(song_id, level=self.config.play_quality or "standard")
        except Exception as exc:
            self._log(f"获取播放地址异常 (sid={song_id}): {exc}")
            return None

    # ------------------------------------------------------------------
    # B 站视频音轨（只下载/播放音频流，不渲染视频）
    # ------------------------------------------------------------------
    def _fetch_bili_audio_local(self, song: SongInfo) -> str | None:
        sid_safe = re.sub(r"[^A-Za-z0-9_]", "", str(song.sid)) or "video"
        cache_dir = Path(self.store.data_dir) / "bili_audio_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        target_file = cache_dir / f"{sid_safe}.m4a"
        if target_file.exists() and target_file.stat().st_size > 1024:
            return target_file.as_uri()

        p = 1
        raw_arg = self._bili_video_raw_args.get(song.sid, "")
        if not raw_arg:
            bvid = str(song.sid)
            if "_p" in bvid and bvid.split("_p")[-1].isdigit():
                parts = bvid.rsplit("_p", 1)
                bvid, p_str = parts[0], parts[1]
                raw_arg = f"{bvid} p={p_str}"
            else:
                raw_arg = bvid
        try:
            info = self.bili_video.resolve(raw_arg)
        except Exception as exc:
            self._log(f"解析 B 站视频音频失败 ({song.sid}): {exc}")
            return None

        audio_url = str(info.get("url") or "")
        backup_url = str(info.get("backup_url") or "")
        if not audio_url:
            self._log(f"B 站视频 {song.sid} 未返回音频流地址")
            return None

        cookies: dict[str, str] = {}
        try:
            cookies = self.bili_login.get_cookies() or {}
        except Exception:
            pass
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.bilibili.com/",
        }
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())

        import requests as _requests

        tmp_file = target_file.with_suffix(".m4a.tmp")
        for candidate in (audio_url, backup_url):
            if not candidate:
                continue
            try:
                resp = _requests.get(candidate, headers=headers, stream=True, timeout=(10, 30))
                resp.raise_for_status()
                with open(tmp_file, "wb") as fh:
                    for chunk in resp.iter_content(chunk_size=1024 * 256):
                        if chunk:
                            fh.write(chunk)
                if tmp_file.stat().st_size > 1024:
                    os.replace(tmp_file, target_file)
                    self._trim_bili_audio_cache(cache_dir)
                    return target_file.as_uri()
            except Exception as exc:
                self._log(f"下载 B 站音轨失败（尝试备用源）：{exc}")
            finally:
                try:
                    if tmp_file.exists():
                        tmp_file.unlink()
                except OSError:
                    pass
        return None

    @staticmethod
    def _trim_bili_audio_cache(cache_dir: Path, max_files: int = 20) -> None:
        try:
            files = sorted(
                (p for p in cache_dir.glob("*.m4a") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in files[max_files:]:
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    @staticmethod
    def _rank_candidates(keyword: str, songs: list[SongInfo]) -> list[SongInfo]:
        kw = keyword.strip().lower()
        kw_parts = [p for p in kw.replace("，", " ").split() if p]

        def score(s: SongInfo) -> float:
            name_l = (s.name or "").lower()
            artist_l = (s.artist or "").lower()
            val = 0.0
            if name_l == kw:
                val += 120.0
            elif kw and name_l.startswith(kw):
                val += 70.0
            elif kw and kw in name_l:
                val += 45.0
            if kw_parts and all(p in (name_l + " " + artist_l) for p in kw_parts):
                val += 60.0
            for p in kw_parts:
                if p in artist_l:
                    val += 30.0
                if p in name_l:
                    val += 20.0
            for tag in ("dj", "伴奏", "剪辑", "片段", "remix", "翻唱", "cover", "女声版", "男声版", "铃声", "纯音乐"):
                if tag in kw:
                    continue
                if tag in name_l:
                    val -= 35.0
            if s.duration and s.duration < 60:
                val -= 40.0
            return val

        indexed = list(enumerate(songs))
        indexed.sort(key=lambda pair: (-score(pair[1]), pair[0]))
        return [s for _, s in indexed]

    # ------------------------------------------------------------------
    # 播放控制与队列推进
    # ------------------------------------------------------------------
    def skip_current(self) -> None:
        self._finish_scrobble(ended=False)
        with self._skip_lock:
            # 记录正在加载的曲目并使其过期回调失效
            if self._current_item is not None:
                self._skip_triggered_for = self._current_item.order_id
            self._loading_order_id = None
            self._advancing = False
        self._pause_requested = False
        self.player.stop()
        self._advance_queue()

    def pause(self) -> None:
        self._pause_requested = True
        self.player.pause()
        self._finish_scrobble(ended=False)
        self._push_overlay_state()

    def resume(self) -> None:
        self._pause_requested = False
        self.player.resume()
        self._start_scrobble_for_current()
        self._push_overlay_state()

    def pause_or_resume(self) -> None:
        # 只要用户已请求暂停（哪怕 URL 还在解析、播放器尚未进入 PausedState），再次点击都视为继续播放
        if self._pause_requested or self.player.is_paused():
            self.resume()
        else:
            self.pause()

    # ------------------------------------------------------------------
    # 音量调节
    # ------------------------------------------------------------------
    def get_volume(self) -> int:
        try:
            return max(0, min(100, int(self.store.config.volume)))
        except Exception:
            return 80

    def set_volume(self, volume: int | float) -> int:
        try:
            value = max(0, min(100, int(round(float(volume)))))
        except (TypeError, ValueError):
            value = self.get_volume()
        try:
            self.player.set_volume(value)
        except Exception as exc:
            self._log(f"设置播放器音量失败: {exc}")
        try:
            self.store.update(volume=value)
        except Exception as exc:
            self.store.config.volume = value
            self._log(f"保存音量配置失败: {exc}")
        self.volumeChanged.emit(value)
        self._push_overlay_state()
        return value

    def remove_queue_item(self, order_id: str) -> None:
        if self._current_item and self._current_item.order_id == order_id:
            self.skip_current()
            return
        removed = self.order_queue.remove_order(order_id)
        if removed is not None:
            self._log(f"移除点歌：《{removed.song.name}》（{removed.uname}）")
            self._emit_queue_changed()
            self._push_overlay_state()

    def clear_queue(self) -> None:
        self.order_queue.clear()
        self._emit_queue_changed()
        self._push_overlay_state()
        self.emit_notice("已清空点歌队列", "info")

    def _ensure_playback(self) -> None:
        if self._closing:
            return
        if self._pause_requested:
            return
        if self._loading_order_id and self._current_item and self._loading_order_id == self._current_item.order_id:
            # 当前曲目音轨仍在解析/下载中，不视为停止播放
            return
        if self._current_item is None and len(self.order_queue) == 0:
            if time.monotonic() - self._last_advance_ts < 3.0 and self._current_item is None and self._loading_order_id is not None:
                return
            self._advance_queue()
        elif self._current_item is not None and not self.player.is_playing() and not self.player.is_paused():
            # 刚发起切歌的 6 秒内不做“未播放”兜底切歌，给音频流缓冲留出时间
            if time.monotonic() - self._last_advance_ts < 6.0:
                return
            self._advance_queue()

    def _on_player_finished(self) -> None:
        if self._closing:
            return
        # 如果当前曲目仍在加载中，旧媒体的迟到播完事件不应切走新曲目
        if self._loading_order_id:
            return
        self._finish_scrobble(ended=True)
        self._loading_order_id = None
        self._advance_queue()

    def _on_player_error(self, message: str) -> None:
        if self._closing:
            return
        # 当前曲目仍在后台下载/解析时忽略旧媒体延迟抛出的错误
        if self._loading_order_id:
            return
        self._finish_scrobble(ended=False)
        self._log(f"播放错误: {message}")
        cur = self._current_item
        name = cur.song.name if cur else "当前歌曲"
        target_id = cur.order_id if cur else ""
        self._error_target_id = target_id
        self.emit_notice(f"《{name}》播放出错，切换下一首", "warn")
        QTimer.singleShot(1500, self._safe_advance_after_error)

    def _safe_advance_after_error(self) -> None:
        if self._closing:
            return
        target_id = getattr(self, "_error_target_id", "")
        if self._loading_order_id and self._loading_order_id != target_id:
            return
        if self._current_item is not None and target_id and self._current_item.order_id != target_id:
            return
        self.player.stop()
        self._advance_queue()

    def _advance_queue(self) -> None:
        if self._closing or self._advancing:
            return
        self._finish_scrobble(ended=False)
        self._advancing = True
        try:
            self._last_advance_ts = time.monotonic()
            # 推进新曲目之前先停掉旧音源，杜绝任何残留音频与新歌叠加
            try:
                self.player.stop()
            except Exception:
                pass

            item = self.order_queue.pop_next()
            if item is None:
                item = self._next_idle_item()

            self._current_item = item
            self._lyric_lines = []
            self.lyric_line = ""
            self._loading_order_id = item.order_id if item else None
            self._advance_seq += 1
            adv_seq = self._advance_seq
            self.nowPlayingChanged.emit(item)
            self._emit_queue_changed()

            if item is None:
                self._loading_order_id = None
                self._push_overlay_state()
                return

            self._push_overlay_state()
            if item.song.platform != "bili":
                self._load_lyric_async(item.song.sid)

            def fetch_url(target: OrderItem = item) -> None:
                if target.song.platform == "bili":
                    url = self._fetch_bili_audio_local(target.song)
                else:
                    url = self._fetch_stream_url(str(target.song.sid))
                self._safe_signal(self._streamResolved, f"{target.order_id}|{adv_seq}", url)

            self._executor.submit(fetch_url)
        finally:
            self._advancing = False

    def _on_stream_resolved(self, order_id: str, url: object) -> None:
        if self._closing:
            return
        seq_str = ""
        if "|" in str(order_id):
            order_id, seq_str = str(order_id).rsplit("|", 1)
            try:
                if int(seq_str) != self._advance_seq:
                    return
            except ValueError:
                pass
        if not (self._current_item and self._current_item.order_id == order_id):
            return
        self._loading_order_id = None
        if isinstance(url, str) and url:
            self._consecutive_failures = 0
            self._skip_triggered_for = ""
            self.player.set_volume(self.config.volume)
            if self._pause_requested:
                # 用户在音轨解析期间点了暂停：先设置音源并立即保持暂停，绝不自动出声
                self.player.play_url(url, self._current_item.song.duration)
                self.player.pause()
                self._log(f"已加载（保持暂停）：《{self._current_item.song.name}》 - {self._current_item.song.artist}")
            else:
                self.player.play_url(url, self._current_item.song.duration)
                self._log(f"正在播放：《{self._current_item.song.name}》 - {self._current_item.song.artist}")
                self._start_scrobble_for_current()
            self._push_overlay_state()
        else:
            self._consecutive_failures += 1
            name = self._current_item.song.name
            label = "音频获取失败" if self._current_item.song.platform == "bili" else "暂无可用版权或需会员"
            self.emit_notice(f"《{name}》{label}，自动跳过", "warn")
            delay = 300
            if self._consecutive_failures >= 5:
                delay = 5000
                self._consecutive_failures = 0
            QTimer.singleShot(delay, lambda oid=order_id: self._advance_failed_order(oid))

    def _advance_failed_order(self, expected_order_id: str) -> None:
        if self._closing:
            return
        if self._current_item is None or self._current_item.order_id != expected_order_id:
            return
        self._advance_queue()

    def _on_position_changed(self, position_sec: float, duration_sec: float) -> None:
        if self._closing:
            return
        if self._lyric_lines:
            current = ""
            for ts, text in self._lyric_lines:
                if ts <= position_sec + 0.15:
                    current = text
                else:
                    break
            if current != self.lyric_line:
                self.lyric_line = current
        skip_limit = self.config.over_limit_skip
        cur = self._current_item
        if (
            skip_limit > 0
            and cur is not None
            and not cur.is_idle
            and position_sec >= skip_limit
            and self._skip_triggered_for != cur.order_id
        ):
            self._skip_triggered_for = cur.order_id
            self._log(f"《{cur.song.name}》超过限播时长 {skip_limit}s，自动切歌")
            self.skip_current()

    def _next_idle_item(self) -> OrderItem | None:
        if not self._idle_tracks:
            return None
        if bool(getattr(self.config, "idle_play_random", False)):
            song = self._pick_random_idle_song()
        else:
            song = self._idle_tracks[self._idle_index % len(self._idle_tracks)]
            self._idle_index = (self._idle_index + 1) % len(self._idle_tracks)
        return OrderItem(song=song, uid="0", uname="空闲歌单")

    def _pick_random_idle_song(self) -> SongInfo:
        total = len(self._idle_tracks)
        valid_pool = [idx for idx in self._idle_shuffle_pool if 0 <= idx < total]
        self._idle_shuffle_pool = valid_pool
        if not self._idle_shuffle_pool:
            self._idle_shuffle_pool = list(range(total))
            random.shuffle(self._idle_shuffle_pool)
            if total > 1 and str(self._idle_tracks[self._idle_shuffle_pool[-1]].sid) == self._idle_last_song_id:
                swap_pos = random.randint(0, total - 2)
                self._idle_shuffle_pool[-1], self._idle_shuffle_pool[swap_pos] = (
                    self._idle_shuffle_pool[swap_pos],
                    self._idle_shuffle_pool[-1],
                )
        idx = self._idle_shuffle_pool.pop()
        self._idle_index = idx
        song = self._idle_tracks[idx]
        self._idle_last_song_id = str(song.sid)
        return song

    def refresh_idle_playlist(self) -> None:
        self._load_idle_playlist_async()

    def _load_idle_playlist_async(self) -> None:
        playlist_id = str(self.config.idle_playlist_id or "").strip()
        if not playlist_id:
            self._idle_tracks = []
            self._idle_shuffle_pool = []
            self._idle_index = 0
            self._idle_last_song_id = ""
            return

        def worker() -> None:
            try:
                tracks = self.netease.get_playlist_tracks(playlist_id, limit=200)
                self._idle_tracks = list(tracks or [])
                self._idle_index = 0
                self._idle_shuffle_pool = []
                self._idle_last_song_id = ""
                mode_text = "随机播放" if bool(getattr(self.config, "idle_play_random", False)) else "顺序循环"
                self._log(f"空闲歌单加载成功，共 {len(self._idle_tracks)} 首（{mode_text}）")
            except Exception as exc:
                self._log(f"空闲歌单加载失败: {exc}")
            if self._current_item is None:
                self._safe_signal(self._idleReadyInternal, )
        self._executor.submit(worker)

    def reload_idle_if_idle_playing(self) -> None:
        """切换随机/顺序播放模式时重置播放顺序，若当前未播放或正在播放空闲歌单则立即按新模式切换。"""
        self._idle_shuffle_pool = []
        self._idle_last_song_id = str(self._current_item.song.sid) if (self._current_item and self._current_item.is_idle) else ""
        self._idle_index = 0
        if self._current_item is None or self._current_item.is_idle:
            self.skip_current()

    def _scrobble_enabled(self) -> bool:
        try:
            return bool(getattr(self.config, "netease_scrobble", False))
        except Exception:
            return False

    def _start_scrobble_for_current(self) -> None:
        self._scrobble_state = None
        item = self._current_item
        if not self._scrobble_enabled() or item is None or item.song.platform != "wy":
            return
        state = {
            "sid": str(item.song.sid),
            "duration_ms": float(item.song.duration or 0) * 1000.0,
            "started_mono": time.monotonic(),
            "sent_start": False,
        }
        self._scrobble_state = state

        def send_start(st=state) -> None:
            try:
                if self.netease.report_play(st["sid"], st["duration_ms"], None, False):
                    st["sent_start"] = True
            except Exception:
                pass

        self._executor.submit(send_start)

    def _finish_scrobble(self, ended: bool = False) -> None:
        state = self._scrobble_state
        self._scrobble_state = None
        if not state or not self._scrobble_enabled():
            return
        played_sec = int(max(0.0, time.monotonic() - float(state["started_mono"])))
        total_sec = int((state["duration_ms"] or 0) / 1000)
        if ended and total_sec > 0:
            played_sec = total_sec
        if played_sec < 1 and not ended:
            return

        def send_end(st=state, sec=played_sec, fin=ended) -> None:
            try:
                self.netease.report_play(st["sid"], st["duration_ms"], sec, fin)
            except Exception:
                pass

        self._executor.submit(send_end)

    def _load_lyric_async(self, song_id: str) -> None:
        if not hasattr(self.netease, "get_lyric"):
            return
        target_order = self._current_item.order_id if self._current_item else ""

        def worker() -> None:
            try:
                lrc = self.netease.get_lyric(song_id)
                lines = self._parse_lrc(lrc or "")
            except Exception:
                lines = []
            if self._current_item and self._current_item.order_id == target_order:
                self._lyric_lines = lines

        self._executor.submit(worker)

    @staticmethod
    def _parse_lrc(text: str) -> list[tuple[float, str]]:
        result: list[tuple[float, str]] = []
        for raw in text.splitlines():
            for match in re.finditer(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)", raw):
                mm, ss, content = match.groups()
                content = content.strip()
                if content:
                    result.append((int(mm) * 60 + float(ss), content))
        result.sort(key=lambda x: x[0])
        return result

    # ------------------------------------------------------------------
    # 网易云登录态（供 GUI 调用）
    # ------------------------------------------------------------------
    def check_login_now(self) -> dict | None:
        account = None
        try:
            account = self.netease.get_account()
        except Exception:
            account = None
        self._account = account
        payload = dict(account) if account else {"logged_in": False}
        if account:
            payload["logged_in"] = True
        self.loginStatusChanged.emit(payload)
        self._push_overlay_state()
        return account

    def _apply_login_payload(self, payload: dict) -> None:
        self._account = payload if payload.get("user_id") else None
        self.loginStatusChanged.emit(payload)
        self._push_overlay_state()

    def _check_login_async(self, silent: bool = False) -> None:
        def worker() -> None:
            account = None
            try:
                account = self.netease.get_account()
            except Exception as exc:
                if not silent:
                    self._log(f"检查网易云登录态失败: {exc}")
            self._account = account

            payload = dict(account) if account else {"logged_in": False}
            if account:
                payload["logged_in"] = True
            self._safe_signal(self._loginInternal, payload)
        self._executor.submit(worker)

    # ------------------------------------------------------------------
    # B 站登录态（供 GUI 调用）
    # ------------------------------------------------------------------
    def bili_is_logged_in(self) -> bool:
        try:
            return bool(self.bili_login.is_logged_in())
        except Exception:
            return bool(self._bili_account)

    def check_bili_login_now(self) -> dict | None:
        account = None
        try:
            account = self.bili_login.get_account()
        except Exception:
            account = None
        self._bili_account = account
        payload = dict(account) if account else {"logged_in": False}
        if account:
            payload["logged_in"] = True
        self.biliLoginStatusChanged.emit(payload)
        return account

    def _apply_bili_login_payload(self, payload: dict) -> None:
        self._bili_account = payload if payload.get("user_id") else None
        self.biliLoginStatusChanged.emit(payload)

    def _check_bili_login_async(self, silent: bool = False) -> None:
        def worker() -> None:
            account = None
            try:
                account = self.bili_login.get_account()
            except Exception as exc:
                if not silent:
                    self._log(f"检查 B 站登录态失败: {exc}")
            self._bili_account = account
            payload = dict(account) if account else {"logged_in": False}
            if account:
                payload["logged_in"] = True
            self._safe_signal(self._biliLoginInternal, payload)

        self._executor.submit(worker)

    def notify_bili_login_changed(self, user: dict | None = None) -> None:
        self._bili_account = dict(user) if user and user.get("user_id") else None
        payload = dict(self._bili_account) if self._bili_account else {"logged_in": False}
        if self._bili_account:
            payload["logged_in"] = True
        self.biliLoginStatusChanged.emit(payload)

    # ------------------------------------------------------------------
    # OBS 叠加层
    # ------------------------------------------------------------------
    def overlay_url(self) -> str:
        url = self.obs_overlay_url()
        self._push_overlay_state()
        return url

    def obs_overlay_url(self) -> str:
        if self._obs is None or not self._obs.is_running():
            self.restart_obs()
        if self._obs is not None:
            return self._obs.overlay_url()
        return f"http://{self.config.obs_host}:{self.config.obs_port}/overlay"

    def restart_obs(self) -> None:
        try:
            if self._obs is not None:
                self._obs.stop()
            self._obs = self._obs_factory(
                host=self.config.obs_host,
                port=int(self.config.obs_port),
                state_provider=self.overlay_state,
            )
            url = self._obs.start()
            self._push_overlay_state()
            self._log(f"OBS 叠加层已启动: {url}")
        except Exception as exc:
            self._log(f"OBS 叠加层启动失败: {exc}")
            self.emit_notice(f"OBS 服务启动失败: {exc}", "error")

    def overlay_state(self) -> dict[str, Any]:
        cur = self._current_item
        cfg = self.config
        with self._notices_lock:
            notices = list(self._notices[-6:])
        account = self._account or {}
        return {
            "type": "state",
            "playing": self.player.is_playing(),
            "paused": self.player.is_paused(),
            "position_sec": round(self.player.position_sec(), 2),
            "duration_sec": round(self.player.duration_sec() or (cur.song.duration if cur else 0), 2),
            "current": cur.song.to_dict() | {"uname": cur.uname, "is_idle": cur.is_idle} if cur else None,
            "queue": self.order_queue.to_list(),
            "notices": notices,
            "lyric_line": self.lyric_line,
            "login": {
                "logged_in": bool(account.get("user_id") or self.is_logged_in()),
                "nickname": account.get("nickname", ""),
            },
            "danmaku": {
                "connected": self.danmaku_connected(),
                "detail": self._danmaku_detail,
            },
            "settings": {
                "theme_color": "#ec4141",
                "title": "弹幕点歌台",
                "max_items": int(cfg.overlay_max_items or 8),
                "show_login": False,
            },
        }

    def _push_overlay_state(self) -> None:
        if self._closing or self._obs is None:
            return
        try:
            self._obs.broadcast_state(self.overlay_state())
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 历史记录与黑名单
    # ------------------------------------------------------------------
    def _record_history(self, item: OrderItem) -> None:
        with self._history_lock:
            self._record_history_locked(item)

    def _record_history_locked(self, item: OrderItem) -> None:
        users = self.store.read_json("history_users.json", []) or []
        songs = self.store.read_json("history_songs.json", []) or []
        now = time.time()

        found_u = next((u for u in users if str(u.get("uid")) == str(item.uid)), None)
        if found_u:
            found_u["uname"] = item.uname
            found_u["count"] = int(found_u.get("count", 0)) + 1
            found_u["last_ts"] = now
        else:
            users.insert(0, {"uid": str(item.uid), "uname": item.uname, "count": 1, "last_ts": now})

        found_s = next((s for s in songs if str(s.get("sid")) == str(item.song.sid)), None)
        if found_s:
            found_s["count"] = int(found_s.get("count", 0)) + 1
            found_s["last_ts"] = now
        else:
            songs.insert(0, {
                "sid": str(item.song.sid),
                "sname": item.song.name,
                "sartist": item.song.artist,
                "count": 1,
                "last_ts": now,
            })
        users.sort(key=lambda x: x.get("last_ts", 0), reverse=True)
        songs.sort(key=lambda x: x.get("last_ts", 0), reverse=True)
        self.store.write_json("history_users.json", users[:500])
        self.store.write_json("history_songs.json", songs[:500])

    def get_history(self) -> tuple[list[dict], list[dict]]:
        return (
            list(self.store.read_json("history_users.json", []) or []),
            list(self.store.read_json("history_songs.json", []) or []),
        )

    def add_user_blacklist(self, uid: str, uname: str = "") -> None:
        uid = str(uid).strip()
        if not uid:
            return
        lst = list(self.config.user_blacklist)
        if not any(str(b.get("uid")) == uid for b in lst):
            lst.append({"uid": uid, "uname": uname or uid})
            self.store.update(user_blacklist=lst)

    def remove_user_blacklist(self, uid: str) -> None:
        lst = [b for b in self.config.user_blacklist if str(b.get("uid")) != str(uid)]
        self.store.update(user_blacklist=lst)

    def add_song_blacklist(self, sid: str, sname: str = "") -> None:
        sid = str(sid).strip()
        if not sid:
            return
        lst = list(self.config.song_blacklist)
        if not any(str(b.get("sid")) == sid for b in lst):
            lst.append({"sid": sid, "sname": sname or sid})
            self.store.update(song_blacklist=lst)

    def remove_song_blacklist(self, sid: str) -> None:
        lst = [b for b in self.config.song_blacklist if str(b.get("sid")) != str(sid)]
        self.store.update(song_blacklist=lst)

    # ------------------------------------------------------------------
    # 工具方法
    # ------------------------------------------------------------------
    def emit_notice(self, text: str, level: str = "info") -> None:
        entry = {"text": text, "level": level, "ts": time.time()}
        with self._notices_lock:
            self._notices.append(entry)
            self._notices = self._notices[-20:]
        try:
            self.noticeEmitted.emit(text, level)
        except Exception:
            pass
        if self._obs is not None and not self._closing:
            try:
                self._obs.broadcast_notice(text, level)
            except Exception:
                pass

    def _emit_queue_changed(self) -> None:
        self.queueChanged.emit(self.order_queue.snapshot())

    def _log(self, text: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {text}"
        try:
            self.logAppended.emit(line)
        except Exception:
            pass

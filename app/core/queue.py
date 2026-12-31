from __future__ import annotations

import threading
from typing import Any, Callable

from app.config import AppConfig
from app.models import OrderItem, SongInfo


class OrderQueue:
    """Thread-safe song queue and rule checker (pure Python, no Qt dependency)."""

    def __init__(self, config_provider: Callable[[], AppConfig]) -> None:
        self._config_provider = config_provider
        self._lock = threading.RLock()
        self._items: list[OrderItem] = []

    @property
    def config(self) -> AppConfig:
        return self._config_provider()

    def snapshot(self) -> list[OrderItem]:
        with self._lock:
            return list(self._items)

    def to_list(self) -> list[dict[str, Any]]:
        return [item.to_dict() for item in self.snapshot()]

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def peek(self) -> OrderItem | None:
        with self._lock:
            return self._items[0] if self._items else None

    def user_waiting_count(self, uid: str, exclude_order_id: str = "") -> int:
        uid = str(uid)
        with self._lock:
            return sum(
                1
                for it in self._items
                if str(it.uid) == uid and not it.is_idle and it.order_id != exclude_order_id
            )

    def is_user_blacklisted(self, uid: str) -> bool:
        uid = str(uid)
        return any(str(b.get("uid", "")) == uid for b in self.config.user_blacklist)

    def is_song_blacklisted(self, song: SongInfo) -> bool:
        for entry in self.config.song_blacklist:
            sid = str(entry.get("sid") or "").strip()
            name = str(entry.get("sname") or "").strip()
            if sid and sid == str(song.sid):
                return True
            if name and name in song.name:
                return True
        return False

    def check_add(self, song: SongInfo, uid: str, uname: str, is_idle: bool = False) -> tuple[bool, str]:
        uid = "0" if is_idle else str(uid)
        cfg = self.config
        with self._lock:
            if not is_idle:
                if self.is_user_blacklisted(uid):
                    return False, "你已被加入黑名单，无法点歌"
                if cfg.user_max_order > 0 and self.user_waiting_count(uid) >= cfg.user_max_order:
                    return False, f"你已点了 {self.user_waiting_count(uid)} 首歌啦，先歇歇吧 (上限 {cfg.user_max_order})"
            if cfg.global_max_order > 0 and len(self._items) >= cfg.global_max_order:
                return False, f"点歌队列已满 (上限 {cfg.global_max_order})，请稍后再点"
            if not is_idle and self.is_song_blacklisted(song):
                return False, f"《{song.name}》在歌曲黑名单中，无法点播"
            if any(it.song.sid == song.sid and not it.is_idle for it in self._items):
                return False, f"《{song.name}》已经在点歌列表里啦"
            if not is_idle and cfg.order_max_duration > 0 and song.duration > cfg.order_max_duration:
                limit_min = cfg.order_max_duration / 60.0
                return False, f"《{song.name}》时长超限 ({song.duration:.0f}s > {cfg.order_max_duration}s，上限约 {limit_min:.1f} 分钟)"
            return True, ""

    def add(
        self, song: SongInfo, uid: str, uname: str, is_idle: bool = False
    ) -> tuple[OrderItem | None, str]:
        ok, reason = self.check_add(song, uid, uname, is_idle=is_idle)
        if not ok:
            return None, reason
        item = OrderItem(song=song, uid="0" if is_idle else str(uid), uname=uname)
        with self._lock:
            self._items.append(item)
        return item, ""

    def add_front(self, song: SongInfo, uid: str, uname: str) -> OrderItem:
        item = OrderItem(song=song, uid=str(uid), uname=uname)
        with self._lock:
            self._items.insert(0, item)
        return item

    def pop_next(self) -> OrderItem | None:
        with self._lock:
            if self._items:
                return self._items.pop(0)
            return None

    def remove_order(self, order_id: str) -> OrderItem | None:
        with self._lock:
            for idx, it in enumerate(self._items):
                if it.order_id == order_id:
                    return self._items.pop(idx)
        return None

    def remove_user_song(self, uid: str, keyword: str = "") -> OrderItem | None:
        uid = str(uid)
        with self._lock:
            for idx, it in enumerate(self._items):
                if str(it.uid) == uid and not it.is_idle:
                    if not keyword or keyword.lower() in it.song.name.lower():
                        return self._items.pop(idx)
        return None

    def clear(self) -> list[OrderItem]:
        with self._lock:
            removed = list(self._items)
            self._items.clear()
            return removed

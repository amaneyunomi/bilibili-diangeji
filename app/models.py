from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _coerce_int(value: Any, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _coerce_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError):
        return default


@dataclass
class SongInfo:
    sid: str
    name: str
    artist: str
    duration: float
    album: str = ""
    cover_url: str = ""
    platform: str = "wy"

    def to_dict(self) -> dict[str, Any]:
        return {
            "sid": str(self.sid),
            "name": self.name,
            "artist": self.artist,
            "duration": float(self.duration or 0),
            "album": self.album,
            "cover_url": self.cover_url,
            "platform": self.platform,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SongInfo":
        return cls(
            sid=str(data.get("sid", "")),
            name=str(data.get("name", "")),
            artist=str(data.get("artist", "")),
            duration=float(data.get("duration", 0) or 0),
            album=str(data.get("album", "") or ""),
            cover_url=str(data.get("cover_url", "") or ""),
            platform=str(data.get("platform", "wy") or "wy"),
        )


@dataclass
class OrderItem:
    song: SongInfo
    uid: str
    uname: str
    order_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: float = field(default_factory=time.time)

    @property
    def is_idle(self) -> bool:
        return str(self.uid) == "0"

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "uid": str(self.uid),
            "uname": self.uname,
            "is_idle": self.is_idle,
            "created_at": self.created_at,
            "song": self.song.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OrderItem":
        item = cls(
            song=SongInfo.from_dict(data.get("song") or {}),
            uid=str(data.get("uid", "0")),
            uname=str(data.get("uname", "")),
            order_id=str(data.get("order_id") or uuid.uuid4().hex[:12]),
            created_at=float(data.get("created_at") or time.time()),
        )
        return item


@dataclass
class DanmakuMessage:
    uid: str
    uname: str
    msg: str
    is_admin: bool = False
    timestamp: float = field(default_factory=time.time)
    kind: str = "danmaku"
    price: float = 0.0
    gift_num: int = 0
    gift_name: str = ""
    guard_level: int = 0
    medal_name: str = ""
    medal_level: int = 0
    medal_color: str = ""
    user_level: int = 0
    is_vip: bool = False
    is_room_admin: bool = False
    color: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": str(self.uid),
            "uname": self.uname,
            "msg": self.msg,
            "is_admin": bool(self.is_admin),
            "timestamp": float(self.timestamp),
            "kind": self.kind,
            "price": float(self.price),
            "gift_num": int(self.gift_num),
            "gift_name": self.gift_name,
            "guard_level": int(self.guard_level),
            "medal_name": self.medal_name,
            "medal_level": int(self.medal_level),
            "medal_color": self.medal_color,
            "user_level": int(self.user_level),
            "is_vip": bool(self.is_vip),
            "is_room_admin": bool(self.is_room_admin),
            "color": self.color,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DanmakuMessage":
        if not isinstance(data, dict):
            data = {}
        raw_timestamp = data.get("timestamp")
        timestamp = _coerce_float(raw_timestamp, 0.0)
        if timestamp <= 0:
            timestamp = time.time()
        kind = str(data.get("kind") or "danmaku").strip() or "danmaku"
        return cls(
            uid=str(data.get("uid", "") if data.get("uid") is not None else ""),
            uname=str(data.get("uname") or ""),
            msg=str(data.get("msg") or ""),
            is_admin=_coerce_bool(data.get("is_admin", False)),
            timestamp=timestamp,
            kind=kind,
            price=_coerce_float(data.get("price"), 0.0),
            gift_num=_coerce_int(data.get("gift_num"), 0),
            gift_name=str(data.get("gift_name") or ""),
            guard_level=_coerce_int(data.get("guard_level"), 0),
            medal_name=str(data.get("medal_name") or ""),
            medal_level=_coerce_int(data.get("medal_level"), 0),
            medal_color=str(data.get("medal_color") or ""),
            user_level=_coerce_int(data.get("user_level"), 0),
            is_vip=_coerce_bool(data.get("is_vip", False)),
            is_room_admin=_coerce_bool(data.get("is_room_admin", False)),
            color=str(data.get("color") or ""),
        )

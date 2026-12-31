from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any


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

    def to_dict(self) -> dict[str, Any]:
        return {
            "uid": str(self.uid),
            "uname": self.uname,
            "msg": self.msg,
            "is_admin": self.is_admin,
            "timestamp": self.timestamp,
        }

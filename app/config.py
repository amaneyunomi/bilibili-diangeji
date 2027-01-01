from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any


def default_data_dir() -> Path:
    override = os.environ.get("BILI_ORDER_DATA_DIR")
    if override:
        path = Path(override)
    elif getattr(sys, "frozen", False):
        if sys.platform.startswith("win"):
            base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
            path = base / "BiliOrderSong"
        else:
            path = Path.home() / ".config" / "bili-order-song"
    else:
        path = Path(__file__).resolve().parent.parent / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class AppConfig:
    danmaku_mode: str = "web"
    bili_live_room_id: str = ""
    access_key_id: str = ""
    access_key_secred: str = ""
    app_id: int = 1711708120386
    room_code: str = ""
    admin_uids: list[str] = field(default_factory=list)
    user_max_order: int = 3
    global_max_order: int = 20
    order_max_duration: int = 600
    over_limit_skip: int = 0
    command_order: str = "点歌"
    command_bili_video: str = "点播"
    command_skip: str = "切歌"
    command_pause: str = "暂停"
    command_resume: str = "播放"
    idle_playlist_id: str = ""
    idle_play_random: bool = False
    play_quality: str = "standard"
    netease_scrobble: bool = False
    auto_check_update: bool = True
    update_mirror: str = "自动选择"
    volume: int = 80
    user_blacklist: list[dict[str, str]] = field(default_factory=list)
    song_blacklist: list[dict[str, str]] = field(default_factory=list)
    obs_host: str = "127.0.0.1"
    obs_port: int = 8000
    obs_enabled: bool = True
    overlay_max_items: int = 8
    dm_style: str = "classic"
    dm_font_size: int = 16
    dm_name_color: str = "#ffe600"
    dm_text_color: str = "#ffffff"
    dm_bg_color: str = "#555555"
    dm_bg_opacity: int = 55
    dm_stroke: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        valid = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in (data or {}).items() if k in valid}
        cfg = cls(**filtered)
        cfg.danmaku_mode = "open" if str(cfg.danmaku_mode).strip().lower() == "open" else "web"
        cfg.bili_live_room_id = str(cfg.bili_live_room_id or "").strip()
        cfg.user_max_order = max(1, int(cfg.user_max_order or 1))
        cfg.global_max_order = max(1, int(cfg.global_max_order or 1))
        cfg.order_max_duration = max(0, int(cfg.order_max_duration or 0))
        cfg.over_limit_skip = max(0, int(cfg.over_limit_skip or 0))
        cfg.volume = max(0, min(100, int(cfg.volume or 0)))
        cfg.obs_port = int(cfg.obs_port or 8000)
        from app.dm_style import normalize_dm_style
        cfg.dm_style = normalize_dm_style(cfg.dm_style)
        cfg.dm_font_size = max(10, min(36, int(cfg.dm_font_size or 16)))
        cfg.dm_bg_opacity = max(0, min(100, int(cfg.dm_bg_opacity if cfg.dm_bg_opacity is not None else 55)))
        cfg.dm_stroke = bool(cfg.dm_stroke)
        cfg.app_id = int(cfg.app_id or 0)
        admin_raw = cfg.admin_uids
        if isinstance(admin_raw, str):
            admin_raw = [part for part in admin_raw.replace("，", ",").replace(" ", ",").split(",") if part.strip()]
        elif not isinstance(admin_raw, (list, tuple)):
            admin_raw = []
        cfg.admin_uids = [str(x).strip() for x in admin_raw if x is not None and str(x).strip()]

        def norm_blocklist(value: Any) -> list[dict[str, str]]:
            if not isinstance(value, (list, tuple)):
                return []
            return [b for b in value if isinstance(b, dict)]

        cfg.user_blacklist = norm_blocklist(cfg.user_blacklist)
        cfg.song_blacklist = norm_blocklist(cfg.song_blacklist)
        return cfg


class ConfigStore:
    def __init__(self, data_dir: Path | str | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.data_dir / "config.json"
        self._lock = threading.RLock()
        self.config = self.load()

    def load(self) -> AppConfig:
        with self._lock:
            raw: dict[str, Any] = {}
            if self.config_path.exists():
                try:
                    raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    raw = {}
            self.config = AppConfig.from_dict(raw)
            return self.config

    def save(self, cfg: AppConfig | None = None) -> AppConfig:
        with self._lock:
            if cfg is not None:
                self.config = AppConfig.from_dict(cfg.to_dict())
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(self.config.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, self.config_path)
            return self.config

    def update(self, **changes: Any) -> AppConfig:
        with self._lock:
            data = self.config.to_dict()
            data.update(changes)
            return self.save(AppConfig.from_dict(data))

    def read_json(self, filename: str, default: Any = None) -> Any:
        path = self.data_dir / filename
        try:
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
        return default

    def write_json(self, filename: str, obj: Any) -> None:
        path = self.data_dir / filename
        with self._lock:
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)

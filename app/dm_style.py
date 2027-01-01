from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode

DANMAKU_STYLE_CHOICES: tuple[tuple[str, str], ...] = (
    ("modern", "现代气泡卡片"),
    ("classic", "经典弹幕姬（黄字灰底）"),
    ("minimal", "极简透明文字"),
    ("fly", "横飞弹幕（黑边描边）"),
)

DEFAULT_DANMAKU_STYLE = "classic"

STYLE_PRESETS: dict[str, dict[str, Any]] = {
    "modern": {
        "font_size": 15,
        "name_color": "#ffe27a",
        "text_color": "#ffffff",
        "bg_color": "#303030",
        "bg_opacity": 68,
        "stroke": False,
    },
    "classic": {
        "font_size": 16,
        "name_color": "#ffe600",
        "text_color": "#ffffff",
        "bg_color": "#555555",
        "bg_opacity": 55,
        "stroke": True,
    },
    "minimal": {
        "font_size": 16,
        "name_color": "#ffe600",
        "text_color": "#ffffff",
        "bg_color": "#000000",
        "bg_opacity": 0,
        "stroke": True,
    },
    "fly": {
        "font_size": 20,
        "name_color": "#ffe600",
        "text_color": "#ffffff",
        "bg_color": "#000000",
        "bg_opacity": 0,
        "stroke": True,
    },
}

_HEX_RE = re.compile(r"^#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def normalize_dm_style(value: Any) -> str:
    key = str(value or "").strip().lower()
    return key if key in STYLE_PRESETS else DEFAULT_DANMAKU_STYLE


def normalize_hex_color(value: Any, fallback: str = "#ffffff") -> str:
    text = str(value or "").strip()
    if _HEX_RE.match(text):
        return ("#" + text.lstrip("#")).lower()
    fb = str(fallback or "#ffffff").strip()
    return ("#" + fb.lstrip("#")).lower() if _HEX_RE.match(fb) else "#ffffff"


def style_preset(style: Any) -> dict[str, Any]:
    return dict(STYLE_PRESETS[normalize_dm_style(style)])


def config_style_values(cfg: Any) -> dict[str, Any]:
    style = normalize_dm_style(getattr(cfg, "dm_style", DEFAULT_DANMAKU_STYLE))
    preset = style_preset(style)
    return {
        "style": style,
        "font_size": max(10, min(36, int(getattr(cfg, "dm_font_size", preset["font_size"]) or preset["font_size"]))),
        "name_color": normalize_hex_color(getattr(cfg, "dm_name_color", ""), preset["name_color"]),
        "text_color": normalize_hex_color(getattr(cfg, "dm_text_color", ""), preset["text_color"]),
        "bg_color": normalize_hex_color(getattr(cfg, "dm_bg_color", ""), preset["bg_color"]),
        "bg_opacity": max(0, min(100, int(getattr(cfg, "dm_bg_opacity", preset["bg_opacity"])))),
        "stroke": bool(getattr(cfg, "dm_stroke", preset["stroke"])),
    }


def widget_style_config(cfg: Any) -> dict[str, Any]:
    values = config_style_values(cfg)
    result = dict(values)
    result["bg_opacity"] = round(values["bg_opacity"] / 100.0, 3)
    return result


def build_danmaku_obs_url(base_overlay_url: str, cfg: Any) -> str:
    base = str(base_overlay_url or "").strip()
    if not base:
        return ""
    base = base.split("?", 1)[0]
    if base.endswith("/overlay"):
        url = base[: -len("/overlay")] + "/danmaku"
    elif base.endswith("/danmaku"):
        url = base
    else:
        url = base.rstrip("/") + "/danmaku"
    values = config_style_values(cfg)
    params = {
        "style": values["style"],
        "font": values["font_size"] * 4 // 3,
        "namecolor": values["name_color"].lstrip("#"),
        "textcolor": values["text_color"].lstrip("#"),
        "bgcolor": values["bg_color"].lstrip("#"),
        "bgalpha": f"{values['bg_opacity'] / 100.0:.2f}".rstrip("0").rstrip("."),
        "stroke": "1" if values["stroke"] else "0",
    }
    return url + "?" + urlencode(params)

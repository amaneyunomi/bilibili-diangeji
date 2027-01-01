from __future__ import annotations

import html
import re
import time
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from PySide6.QtCore import QPoint, QPointF, QRectF, QSignalBlocker, QSize, Qt, QTimer, QEvent, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


DEFAULT_DANMAKU_COLOR = "#ffffff"
DEFAULT_USERNAME_COLOR = "#ffe066"
DEFAULT_MEDAL_COLOR = "#ff69b4"
DEFAULT_FONT_SIZE = 15

DANMAKU_STYLES: tuple[tuple[str, str], ...] = (
    ("modern", "现代气泡卡片"),
    ("classic", "经典弹幕姬（黄字灰底）"),
    ("minimal", "极简透明文字"),
    ("fly", "横飞弹幕（黑边描边）"),
)
DANMAKU_STYLE_KEYS = frozenset(key for key, _label in DANMAKU_STYLES)

DEFAULT_STYLE_PRESETS: dict[str, dict[str, Any]] = {
    "modern": {
        "style": "modern",
        "font_size": DEFAULT_FONT_SIZE,
        "name_color": DEFAULT_USERNAME_COLOR,
        "text_color": DEFAULT_DANMAKU_COLOR,
        "bg_color": "#303030",
        "bg_opacity": 0.69,
        "stroke": False,
    },
    "classic": {
        "style": "classic",
        "font_size": 14,
        "name_color": "#ffe600",
        "text_color": "#ffffff",
        "bg_color": "#555555",
        "bg_opacity": 0.55,
        "stroke": True,
    },
    "minimal": {
        "style": "minimal",
        "font_size": 15,
        "name_color": "#ffe600",
        "text_color": "#ffffff",
        "bg_color": "#222222",
        "bg_opacity": 0.0,
        "stroke": True,
    },
    "fly": {
        "style": "fly",
        "font_size": 16,
        "name_color": "#ffffff",
        "text_color": "#ffffff",
        "bg_color": "#000000",
        "bg_opacity": 0.0,
        "stroke": True,
    },
}


def normalize_danmaku_style(value: Any) -> str:
    key = str(value or "").strip().lower()
    return key if key in DANMAKU_STYLE_KEYS else "modern"


def _clamp_opacity(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(1.0, number))


def _merge_style_config(current: dict[str, Any] | None, incoming: Mapping[str, Any] | None) -> dict[str, Any]:
    incoming = dict(incoming or {})
    style = normalize_danmaku_style(incoming.get("style", (current or {}).get("style", "modern")))
    if current is None or (incoming.get("style") is not None and current.get("style") != style):
        merged = dict(DEFAULT_STYLE_PRESETS[style])
    else:
        merged = dict(current)
        merged.update({k: v for k, v in DEFAULT_STYLE_PRESETS[style].items() if k not in merged})
    for key in ("font_size", "name_color", "text_color", "bg_color", "bg_opacity", "stroke"):
        if key in incoming and incoming[key] is not None:
            merged[key] = incoming[key]
    merged["style"] = style
    merged["font_size"] = max(10, min(36, _as_int(merged.get("font_size"), DEFAULT_FONT_SIZE)))
    merged["name_color"] = _safe_color(merged.get("name_color"), "#ffe600")
    merged["text_color"] = _safe_color(merged.get("text_color"), "#ffffff")
    merged["bg_color"] = _safe_color(merged.get("bg_color"), "#555555")
    merged["bg_opacity"] = _clamp_opacity(merged.get("bg_opacity"), 0.55)
    merged["stroke"] = bool(merged.get("stroke", False))
    return merged

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGB_COLOR_RE = re.compile(
    r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*(?:0(?:\.\d+)?|1(?:\.0+)?))?\s*\)$",
    re.IGNORECASE,
)


def _get(message: Any, key: str, default: Any = None) -> Any:
    if isinstance(message, Mapping):
        return message.get(key, default)
    return getattr(message, key, default)


def _safe_color(value: Any, default: str) -> str:
    """将外部弹幕颜色规范为可安全写入 Qt 富文本的十六进制颜色。"""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        if 0 <= value <= 0xFFFFFF:
            return f"#{value:06x}"
        return default

    text = str(value).strip()
    if not text:
        return default
    if text.isdigit():
        number = int(text)
        if 0 <= number <= 0xFFFFFF:
            return f"#{number:06x}"
        return default
    if _HEX_COLOR_RE.fullmatch(text):
        return text
    rgb_match = _RGB_COLOR_RE.fullmatch(text)
    if rgb_match:
        red, green, blue = (min(255, int(part)) for part in rgb_match.groups())
        return f"#{red:02x}{green:02x}{blue:02x}"
    return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _message_kind(message: Any) -> str:
    raw = str(_get(message, "kind", "danmaku") or "danmaku").strip().lower()
    aliases = {
        "chat": "danmaku",
        "comment": "danmaku",
        "superchat": "super_chat",
        "sc": "super_chat",
        "member": "guard",
        "enter_room": "enter",
        "welcome": "enter",
        "new_follower": "follow",
    }
    return aliases.get(raw, raw)


def guard_label(level: int) -> str:
    """返回 B 站大航海等级对应的中文名称。"""
    normalized = _as_int(level, 0)
    return {1: "总督", 2: "提督", 3: "舰长"}.get(normalized, "")


def format_danmaku_segments(message: Any) -> list[tuple[str, str, bool]]:
    """将任意弹幕/事件消息转换为可安全渲染的富文本片段。

    每个片段为 ``(文本, 颜色, 是否加粗)``。函数只读取消息对象上的属性，
    因此同时兼容旧版 ``DanmakuMessage`` 与新增礼物、醒目留言、大航海等字段。
    """
    kind = _message_kind(message)
    uname = str(_get(message, "uname", "") or "").strip() or "匿名用户"
    body = str(_get(message, "msg", "") or "")
    price = max(0.0, _as_float(_get(message, "price", 0), 0.0))

    if kind == "gift":
        gift_name = str(_get(message, "gift_name", "") or "").strip() or "礼物"
        gift_num = max(1, _as_int(_get(message, "gift_num", 1), 1))
        segments: list[tuple[str, str, bool]] = [
            (uname, DEFAULT_USERNAME_COLOR, True),
            (" 投喂了 ", "#d9e2f2", False),
            (gift_name, "#5ad1ff", True),
            (f" x{gift_num}", "#d9e2f2", False),
        ]
        if price > 0:
            segments.append((f"（¥{price:.2f}）", "#ffd166", False))
        return segments

    if kind == "super_chat":
        price_text = f"¥{price:.0f}" if price > 0 else "醒目留言"
        return [
            (f"【醒目留言 {price_text}】", "#ff6b35", True),
            (uname, "#ffe7b0", True),
            (" : ", "#ffd9b8", False),
            (body, "#fff8ef", True),
        ]

    if kind == "guard":
        level = _as_int(_get(message, "guard_level", 0), 0)
        title = guard_label(level) or str(_get(message, "gift_name", "") or "").strip() or "大航海"
        gift_num = max(1, _as_int(_get(message, "gift_num", 1), 1))
        segments = [
            ("恭喜 ", "#fff0c2", False),
            (uname, "#ffd700", True),
            (" 开通/续费 ", "#fff0c2", False),
            (title, "#ffd700", True),
            (f" x{gift_num}", "#fff0c2", False),
        ]
        if price > 0:
            segments.append((f"（¥{price:.2f}）", "#ffd166", False))
        return segments

    if kind == "enter":
        return [(f"欢迎 {uname} 来到直播间", "#9aa1b5", False)]

    if kind == "follow":
        return [(f"{uname} 关注了直播间", "#9aa1b5", False)]

    if kind == "system":
        return [(body or "系统消息", "#ff6b6b", False)]

    segments = []
    is_room_admin = bool(_get(message, "is_room_admin", False) or _get(message, "is_admin", False))
    if is_room_admin:
        segments.append(("[房管] ", "#ff9f43", True))

    guard_level = _as_int(_get(message, "guard_level", 0), 0)
    guard_title = guard_label(guard_level)
    if guard_title:
        guard_colors = {1: "#ff5a5f", 2: "#c06cff", 3: "#4c9aff"}
        segments.append((f"[{guard_title}] ", guard_colors[guard_level], True))

    medal_name = str(_get(message, "medal_name", "") or "").strip()
    medal_level = _as_int(_get(message, "medal_level", 0), 0)
    if medal_name or medal_level > 0:
        medal_color = _safe_color(_get(message, "medal_color"), DEFAULT_MEDAL_COLOR)
        medal_text = f"「{medal_name or '粉丝勋章'}"
        if medal_level > 0:
            medal_text += f" Lv{medal_level}"
        medal_text += "」 "
        segments.append((medal_text, medal_color, True))

    is_vip = bool(_get(message, "is_vip", False) or _get(message, "vip", False))
    username_color = "#9be7ff" if is_vip else DEFAULT_USERNAME_COLOR
    segments.append((uname, username_color, True))
    segments.append((": ", "#ffffff", False))
    body_color = _safe_color(_get(message, "color"), DEFAULT_DANMAKU_COLOR)
    segments.append((body, body_color, False))
    return segments


def segments_to_html(segments: Sequence[tuple[str, str, bool]], font_size: int = DEFAULT_FONT_SIZE) -> str:
    """将片段列表渲染为经过 HTML 转义的 Qt 富文本。"""
    size = max(6, _as_int(font_size, DEFAULT_FONT_SIZE))
    rendered: list[str] = []
    for text, color, bold in segments:
        safe_text = html.escape(str(text), quote=False).replace("\n", "<br/>")
        safe_color = _safe_color(color, DEFAULT_DANMAKU_COLOR)
        weight = "700" if bold else "400"
        rendered.append(
            f'<span style="color:{safe_color}; font-size:{size}pt; font-weight:{weight};">'
            f"{safe_text}</span>"
        )
    return "".join(rendered)


def segments_to_plain(segments: Sequence[tuple[str, str, bool]]) -> str:
    """返回不带样式信息的纯文本表示。"""
    return "".join(str(text) for text, _color, _bold in segments)


def format_styled_segments(message: Any, style_config: Mapping[str, Any] | None = None) -> list[tuple[str, str, bool]]:
    """按样式配置生成片段；classic/minimal/fly 使用经典 黄昵称: 白正文 排版。"""
    cfg = style_config or {}
    style = normalize_danmaku_style(cfg.get("style", "modern"))
    if style == "modern":
        return format_danmaku_segments(message)

    name_color = _safe_color(cfg.get("name_color"), "#ffe600")
    text_color = _safe_color(cfg.get("text_color"), "#ffffff")
    kind = _message_kind(message)
    uname = str(_get(message, "uname", "") or "").strip() or "匿名用户"
    body = str(_get(message, "msg", "") or "")
    price = max(0.0, _as_float(_get(message, "price", 0), 0.0))

    if kind == "gift":
        gift_name = str(_get(message, "gift_name", "") or "").strip() or "礼物"
        gift_num = max(1, _as_int(_get(message, "gift_num", 1), 1))
        return [
            ("【礼物】", text_color, True),
            (uname, name_color, True),
            (f" 送出 {gift_name} x{gift_num}", text_color, False),
        ]
    if kind == "super_chat":
        price_text = f"¥{price:.0f}" if price > 0 else "醒目留言"
        return [
            (f"【SC {price_text}】", "#ff9f5a", True),
            (uname, name_color, True),
            (": " + body, text_color, False),
        ]
    if kind == "guard":
        level = _as_int(_get(message, "guard_level", 0), 0)
        title = guard_label(level) or "大航海"
        return [
            (f"【{title}】", "#ffd166", True),
            (uname, name_color, True),
            (" 开通/续费大航海", text_color, False),
        ]
    if kind == "enter":
        return [(uname, name_color, True), (" 进入直播间", text_color, False)]
    if kind == "follow":
        return [(uname, name_color, True), (" 关注了直播间", text_color, False)]
    if kind == "system":
        return [(body or str(_get(message, "msg", "") or ""), text_color, False)]

    raw_body_color = _get(message, "color", None)
    body_color = _safe_color(raw_body_color, text_color) if raw_body_color else text_color
    return [(uname, name_color, True), (": ", text_color, False), (body, body_color, False)]


class StyledTextLabel(QLabel):
    """支持多色片段与黑色描边的标签；QLabel 子类以保持现有调用兼容。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._segments: list[tuple[str, str, bool]] = []
        self._font_size = DEFAULT_FONT_SIZE
        self._stroke = False
        self._lines: list[list[tuple[str, str, bool, float]]] = []
        self._line_height = 22.0

    def set_segments(
        self,
        segments: Sequence[tuple[str, str, bool]],
        font_size: int,
        stroke: bool = False,
    ) -> None:
        self._segments = list(segments)
        self._font_size = max(8, _as_int(font_size, DEFAULT_FONT_SIZE))
        self._stroke = bool(stroke)
        self._rebuild_layout()
        self.updateGeometry()
        self.update()

    def set_font_size(self, font_size: int) -> None:
        self.set_segments(self._segments, font_size, self._stroke)

    def _font_for(self, bold: bool) -> QFont:
        font = QFont("Microsoft YaHei UI")
        font.setPointSizeF(float(self._font_size))
        font.setWeight(QFont.Weight.Bold if bold else QFont.Weight.Normal)
        return font

    def _rebuild_layout(self) -> None:
        max_width = max(80.0, float(self.width()) - 2.0)
        line_height = 0.0
        fonts: dict[bool, tuple[QFont, QFontMetricsF]] = {}
        for bold in (False, True):
            font = self._font_for(bold)
            metrics = QFontMetricsF(font)
            fonts[bold] = (font, metrics)
            line_height = max(line_height, metrics.height() * 1.22)
        self._line_height = max(14.0, line_height)

        lines: list[list[tuple[str, str, bool, float]]] = [[]]
        x = 0.0
        for text, color, bold in self._segments:
            metrics = fonts[bool(bold)][1]
            safe_color = _safe_color(color, DEFAULT_DANMAKU_COLOR)
            for char in str(text):
                if char == "\n":
                    lines.append([])
                    x = 0.0
                    continue
                width = metrics.horizontalAdvance(char)
                if x + width > max_width and lines[-1]:
                    lines.append([])
                    x = 0.0
                lines[-1].append((char, safe_color, bool(bold), width))
                x += width
        self._lines = [line for line in lines if line] or [[]]
        if self._stroke:
            self.setFixedHeight(int(len(self._lines) * self._line_height + 4))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._rebuild_layout()

    def sizeHint(self) -> QSize:
        width = 0.0
        for line in self._lines:
            width = max(width, sum(item[3] for item in line))
        return QSize(int(min(max(width, 120.0), 400.0)), int(len(self._lines) * self._line_height + 4))

    def heightForWidth(self, width: int) -> int:
        if width <= 0:
            return self.sizeHint().height()
        max_w = max(60.0, float(width) - 2.0)
        line_count = 1
        x = 0.0
        for text, _color, bold in self._segments:
            metrics = QFontMetricsF(self._font_for(bool(bold)))
            for char in str(text):
                if char == "\n":
                    line_count += 1
                    x = 0.0
                    continue
                cw = metrics.horizontalAdvance(char)
                if x + cw > max_w and x > 0:
                    line_count += 1
                    x = 0.0
                x += cw
        return int(line_count * self._line_height + 4)

    def paintEvent(self, event) -> None:
        if not self._stroke:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        pen = QPen(QColor(0, 0, 0, 230), max(2.0, self._font_size * 0.2))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        y_base = self._line_height * 0.82 + 2.0
        for line in self._lines:
            x = 0.0
            for char, color, bold, width in line:
                font = self._font_for(bold)
                path = QPainterPath()
                path.addText(QPointF(x, y_base), font, char)
                painter.strokePath(path, pen)
                painter.fillPath(path, QBrush(QColor(color)))
                x += width
            y_base += self._line_height


def _row_style_for(kind: str, style_cfg: Mapping[str, Any] | None, *, overlay: bool, opacity: float = 1.0) -> tuple[str, tuple[int, int, int, int]]:
    """返回 (QSS 样式, (左, 上, 右, 下) 内边距)。"""
    cfg = style_cfg or {}
    style = normalize_danmaku_style(cfg.get("style", "modern"))
    if style == "fly":
        style = "minimal"

    if style == "modern":
        if overlay:
            palettes = {
                "super_chat": ((202, 78, 34), 218, (255, 145, 86), 220),
                "gift": ((28, 102, 142), 195, (77, 184, 231), 190),
                "guard": ((128, 95, 25), 205, (238, 194, 82), 205),
                "enter": ((45, 49, 63), 155, (95, 103, 132), 130),
                "follow": ((45, 49, 63), 155, (95, 103, 132), 130),
                "system": ((104, 42, 42), 195, (255, 107, 107), 145),
                "danmaku": ((48, 48, 48), 175, (255, 255, 255), 36),
            }
            background, background_alpha, border, border_alpha = palettes.get(kind, palettes["danmaku"])
            bg_alpha = int(background_alpha * opacity)
            bd_alpha = int(border_alpha * opacity)
            red, green, blue = background
            br, bg_g, bb = border
            return (
                "QFrame#overlayMessage {"
                f"background-color: rgba({red}, {green}, {blue}, {bg_alpha});"
                f"border: 1px solid rgba({br}, {bg_g}, {bb}, {bd_alpha});"
                "border-radius: 12px;}"
                "QFrame#overlayMessage QLabel { background: transparent; color: #ffffff; }",
                (12, 8, 12, 8),
            )
        return _feed_row_style(kind), (10, 6, 10, 6)

    bg_color = QColor(_safe_color(cfg.get("bg_color"), "#555555"))
    alpha = _clamp_opacity(cfg.get("bg_opacity"), 0.55) * (opacity if overlay else 1.0)
    alpha_int = int(max(0.0, min(1.0, alpha)) * 255)
    radius = 4 if style == "classic" else 0
    selector = "overlayMessage" if overlay else "danmakuFeedRow"
    qss = (
        f"QFrame#{selector} {{"
        f"background-color: rgba({bg_color.red()}, {bg_color.green()}, {bg_color.blue()}, {alpha_int});"
        "border: none;"
        f"border-radius: {radius}px;}}"
        f"QFrame#{selector} QLabel {{ background: transparent; }}"
    )
    margins = (6, 4, 6, 4) if style == "classic" else (2, 2, 2, 2)
    return qss, margins


def _feed_row_style(kind: str) -> str:
    palettes = {
        "gift": ("rgba(28, 102, 142, 185)", "rgba(75, 178, 224, 175)"),
        "super_chat": ("rgba(196, 76, 34, 205)", "rgba(255, 139, 82, 210)"),
        "guard": ("rgba(128, 95, 25, 200)", "rgba(235, 190, 82, 200)"),
        "enter": ("rgba(48, 52, 68, 140)", "rgba(88, 95, 122, 120)"),
        "follow": ("rgba(48, 52, 68, 140)", "rgba(88, 95, 122, 120)"),
        "system": ("rgba(104, 42, 42, 185)", "rgba(255, 107, 107, 130)"),
        "danmaku": ("rgba(48, 48, 48, 155)", "rgba(255, 255, 255, 22)"),
    }
    background, border = palettes.get(kind, palettes["danmaku"])
    return (
        "QFrame#danmakuFeedRow {"
        f"background-color: {background};"
        f"border: 1px solid {border};"
        "border-radius: 10px;"
        "}"
        "QFrame#danmakuFeedRow QLabel {"
        "background-color: transparent;"
        "color: #ffffff;"
        "}"
    )


class _DanmakuFeedRow(QFrame):
    def __init__(
        self,
        message: Any,
        font_size: int,
        parent: QWidget | None = None,
        style_config: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self.message = message
        self.kind = _message_kind(message)
        self.font_size = font_size
        self.style_config = dict(style_config or {})
        self.style_config["font_size"] = font_size
        self.style_config.setdefault("style", "modern")
        self.segments = format_styled_segments(self.message, self.style_config)
        self.use_stroke = normalize_danmaku_style(self.style_config["style"]) != "modern" and bool(
            self.style_config.get("stroke", True)
        )
        self.stroke_enabled = self.use_stroke

        self.setObjectName("danmakuFeedRow")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._apply_box_style()

        self.row_layout = QHBoxLayout(self)
        self._margins = (10, 6, 10, 6)
        self.row_layout.setContentsMargins(*self._margins)
        self.row_layout.setSpacing(0)
        self.label = StyledTextLabel(self)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.row_layout.addWidget(self.label)
        self.refresh()

    def _apply_box_style(self) -> None:
        qss, self._margins = _row_style_for(self.kind, self.style_config, overlay=False)
        self.setStyleSheet(qss)
        if hasattr(self, "row_layout") and self.row_layout is not None:
            self.row_layout.setContentsMargins(*self._margins)

    def apply_style_config(self, style_config: Mapping[str, Any] | None) -> None:
        self.style_config = dict(style_config or {"style": "modern", "font_size": self.font_size})
        self.font_size = max(8, _as_int(self.style_config.get("font_size"), self.font_size))
        self._apply_box_style()
        self.refresh()

    def refresh(self) -> None:
        self.segments = format_styled_segments(self.message, self.style_config)
        self.label._stroke = bool(normalize_danmaku_style(self.style_config.get("style")) != "modern" and self.style_config.get("stroke", True))
        self.label.set_segments(self.segments, self.font_size, self.label._stroke)
        if not self.label._stroke:
            self.label.setText(segments_to_html(self.segments, self.font_size))

    def set_font_size(self, font_size: int) -> None:
        self.font_size = font_size
        self.style_config["font_size"] = font_size
        self.refresh()

    def height_for_width(self, width: int) -> int:
        label_width = max(60, width - self._margins[0] - self._margins[2] - 2)
        if self.label._stroke:
            label_height = self.label.heightForWidth(label_width)
        else:
            label_height = self.label.heightForWidth(label_width)
            if label_height <= 0:
                label_height = self.label.sizeHint().height()
        return max(28, label_height + self._margins[1] + self._margins[3] + 4)


class DanmakuFeedWidget(QWidget):
    """嵌入式实时弹幕流，供主界面的弹幕页面使用。"""

    styleChanged = Signal(dict)

    MAX_ITEMS = 500
    MIN_FONT_SIZE = 10
    MAX_FONT_SIZE = 30

    FILTERS: tuple[tuple[str, str], ...] = (
        ("全部", "all"),
        ("仅弹幕", "danmaku"),
        ("礼物与醒目留言", "gifts"),
        ("大航海", "guard"),
        ("进场与关注", "enter"),
    )

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        max_items: int = MAX_ITEMS,
        font_size: int = DEFAULT_FONT_SIZE,
        style_config: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self.max_items = max(1, _as_int(max_items, self.MAX_ITEMS))
        self.style_config = _merge_style_config(None, {"font_size": font_size, **dict(style_config or {})})
        self.font_size = int(self.style_config["font_size"])
        self.messages: list[Any] = []
        self._received: list[Any] = []
        self._show_gifts = True
        self._show_enters = True
        self._resizing = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)

        style_label = QLabel("样式", self)
        self.style_combo = QComboBox(self)
        for key, label in DANMAKU_STYLES:
            self.style_combo.addItem(label, key)
        idx = self.style_combo.findData(self.style_config["style"])
        if idx >= 0:
            self.style_combo.setCurrentIndex(idx)
        self.style_combo.currentIndexChanged.connect(self._on_style_combo_changed)

        filter_label = QLabel("显示", self)
        self.filter_combo = QComboBox(self)
        self.filter_combo.setMinimumWidth(124)
        for label, key in self.FILTERS:
            self.filter_combo.addItem(label, key)
        self.filter_combo.currentIndexChanged.connect(self._rebuild_feed)

        font_label = QLabel("字号", self)
        self.font_size_spin = QSpinBox(self)
        self.font_size_spin.setRange(self.MIN_FONT_SIZE, self.MAX_FONT_SIZE)
        self.font_size_spin.setValue(self.font_size)
        self.font_size_spin.setSuffix(" pt")
        self.font_size_spin.setFixedWidth(76)
        self.font_size_spin.valueChanged.connect(self.set_font_size)

        self.auto_scroll_check = QCheckBox("自动滚动", self)
        self.auto_scroll_check.setChecked(True)

        toolbar.addWidget(style_label)
        toolbar.addWidget(self.style_combo)
        toolbar.addSpacing(6)
        toolbar.addWidget(filter_label)
        toolbar.addWidget(self.filter_combo)
        toolbar.addSpacing(4)
        toolbar.addWidget(font_label)
        toolbar.addWidget(self.font_size_spin)
        toolbar.addStretch(1)
        toolbar.addWidget(self.auto_scroll_check)
        root.addLayout(toolbar)

        self.list_widget = QListWidget(self)
        self.list_widget.setObjectName("danmakuFeedList")
        self.list_widget.setWordWrap(True)
        self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_widget.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setSpacing(2)
        self.list_widget.setStyleSheet(
            "QListWidget#danmakuFeedList {"
            "background-color: #1a1c28;"
            "border: 1px solid #2d3142;"
            "border-radius: 8px;"
            "padding: 6px;"
            "outline: 0;"
            "}"
            "QListWidget#danmakuFeedList::item {"
            "background: transparent;"
            "border: none;"
            "padding: 0;"
            "margin: 0;"
            "}"
        )
        root.addWidget(self.list_widget, 1)

        # 兼容旧代码中可能使用的命名。
        self.danmaku_list = self.list_widget

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._resize_rows()
        QTimer.singleShot(0, self._resize_rows)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._resize_rows()
        QTimer.singleShot(0, self._resize_rows)

    def _row_width(self) -> int:
        viewport_width = self.list_widget.viewport().width()
        if viewport_width <= 80:
            viewport_width = max(240, self.width() - 16)
        return max(200, viewport_width - 12)

    def _update_row_geometry(self, item: QListWidgetItem, row: _DanmakuFeedRow) -> None:
        width = self._row_width()
        height = row.height_for_width(width)
        row.setFixedSize(width, height)
        item.setSizeHint(QSize(width, height))

    def _resize_rows(self) -> None:
        if self._resizing:
            return
        self._resizing = True
        try:
            for index in range(self.list_widget.count()):
                item = self.list_widget.item(index)
                if item is None:
                    continue
                row = self.list_widget.itemWidget(item)
                if isinstance(row, _DanmakuFeedRow):
                    self._update_row_geometry(item, row)
        finally:
            self._resizing = False

    def _accept_message(self, message: Any) -> bool:
        kind = _message_kind(message)
        if kind in {"gift", "super_chat"} and not self._show_gifts:
            return False
        if kind in {"enter", "follow"} and not self._show_enters:
            return False

        filter_key = str(self.filter_combo.currentData() or "all")
        if filter_key == "all":
            return True
        if filter_key == "danmaku":
            return kind == "danmaku"
        if filter_key == "gifts":
            return kind in {"gift", "super_chat"}
        if filter_key == "guard":
            return kind == "guard"
        if filter_key == "enter":
            return kind in {"enter", "follow"}
        return True

    def _append_visible(self, message: Any) -> None:
        row = _DanmakuFeedRow(message, self.font_size, self.list_widget.viewport(), self.style_config)
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, message)
        self.list_widget.addItem(item)
        self.list_widget.setItemWidget(item, row)
        self._update_row_geometry(item, row)
        self.messages.append(message)
        self._trim_visible()

    def _trim_visible(self) -> None:
        while len(self.messages) > self.max_items:
            self.messages.pop(0)
            self._remove_row(0)

    def _remove_row(self, index: int) -> None:
        if index < 0 or index >= self.list_widget.count():
            return
        item = self.list_widget.takeItem(index)
        if item is None:
            return
        widget = self.list_widget.itemWidget(item)
        if widget is not None:
            self.list_widget.removeItemWidget(item)
            widget.deleteLater()
        del item

    def _scroll_to_bottom(self) -> None:
        if self.auto_scroll_check.isChecked():
            self.list_widget.scrollToBottom()

    def append_message(self, message: Any) -> None:
        """向弹幕流追加消息；应在 GUI 线程调用。"""
        if message is None:
            return
        self._received.append(message)
        while len(self._received) > self.max_items:
            self._received.pop(0)

        if self._accept_message(message):
            self._append_visible(message)
            if self.auto_scroll_check.isChecked():
                self._scroll_to_bottom()
                QTimer.singleShot(0, self._scroll_to_bottom)

    def _rebuild_feed(self, *_args: Any) -> None:
        self.messages.clear()
        self.list_widget.clear()
        for message in self._received:
            if self._accept_message(message):
                self._append_visible(message)
        if self.auto_scroll_check.isChecked():
            QTimer.singleShot(0, self._scroll_to_bottom)

    def set_filter(self, key: str) -> None:
        index = self.filter_combo.findData(str(key))
        if index >= 0:
            self.filter_combo.setCurrentIndex(index)

    def set_font_size(self, font_size: int) -> None:
        size = max(self.MIN_FONT_SIZE, min(self.MAX_FONT_SIZE, _as_int(font_size, self.font_size)))
        self.font_size = size
        self.style_config["font_size"] = size
        if self.font_size_spin.value() != size:
            with QSignalBlocker(self.font_size_spin):
                self.font_size_spin.setValue(size)
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            if item is None:
                continue
            row = self.list_widget.itemWidget(item)
            if isinstance(row, _DanmakuFeedRow):
                row.set_font_size(size)
                self._update_row_geometry(item, row)

    def clear_feed(self) -> None:
        self.messages.clear()
        self._received.clear()
        self.list_widget.clear()

    def set_show_gifts(self, show: bool) -> None:
        show = bool(show)
        if self._show_gifts == show:
            return
        self._show_gifts = show
        self._rebuild_feed()

    def set_show_enters(self, show: bool) -> None:
        show = bool(show)
        if self._show_enters == show:
            return
        self._show_enters = show
        self._rebuild_feed()

    def _on_style_combo_changed(self, index: int) -> None:
        key = str(self.style_combo.itemData(index) or "modern")
        incoming = {key: value for key, value in self.style_config.items() if key != "font_size"}
        incoming["style"] = key
        incoming["font_size"] = self.font_size if key == "modern" else DEFAULT_STYLE_PRESETS[key]["font_size"]
        self.style_config = _merge_style_config(self.style_config, incoming)
        self.font_size = int(self.style_config["font_size"])
        if self.font_size_spin.value() != self.font_size:
            with QSignalBlocker(self.font_size_spin):
                self.font_size_spin.setValue(self.font_size)
        self._reapply_rows()
        self.styleChanged.emit(dict(self.style_config))

    def set_style_config(self, cfg: Mapping[str, Any] | None) -> None:
        self.style_config = _merge_style_config(self.style_config, dict(cfg or {}))
        self.font_size = int(self.style_config["font_size"])
        idx = self.style_combo.findData(self.style_config["style"])
        if idx >= 0 and idx != self.style_combo.currentIndex():
            with QSignalBlocker(self.style_combo):
                self.style_combo.setCurrentIndex(idx)
        if self.font_size_spin.value() != self.font_size:
            with QSignalBlocker(self.font_size_spin):
                self.font_size_spin.setValue(self.font_size)
        self._reapply_rows()

    def get_style_config(self) -> dict[str, Any]:
        return dict(self.style_config)

    def _reapply_rows(self) -> None:
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            if item is None:
                continue
            row = self.list_widget.itemWidget(item)
            if isinstance(row, _DanmakuFeedRow):
                row.apply_style_config(self.style_config)
                self._update_row_geometry(item, row)
        self.list_widget.viewport().update()
        self.list_widget.doItemsLayout()
        QTimer.singleShot(0, self._resize_rows)



@dataclass
class _OverlayEntry:
    message: Any
    kind: str
    frame: QFrame
    label: QLabel
    segments: list[tuple[str, str, bool]]
    created_at: float


class DanmakuOverlayWindow(QWidget):
    """仿 bililive_dm 的桌面悬浮弹幕窗口，支持气泡/经典弹幕姬/极简/横飞四种样式。"""

    messageReceived = Signal(object)
    styleChanged = Signal(dict)
    closed = Signal()

    MIN_FONT_SIZE = 10
    MAX_FONT_SIZE = 30

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        max_visible: int = 15,
        keep_seconds: float = 25.0,
        font_size: int = DEFAULT_FONT_SIZE,
        opacity: float = 0.88,
        click_through: bool = False,
        style_config: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self.max_visible = max(1, _as_int(max_visible, 15))
        self.keep_seconds = max(0.0, _as_float(keep_seconds, 25.0))
        base_cfg: dict[str, Any] = {"font_size": font_size}
        if style_config:
            base_cfg.update(dict(style_config))
        self.style_config = _merge_style_config(None, base_cfg)
        self.font_size = int(self.style_config["font_size"])
        self._opacity_value = max(0.0, min(1.0, _as_float(opacity, 0.88)))
        self._click_through = False
        self._locked = False
        self._drag_offset: QPoint | None = None
        self._closed = False
        self._entries: list[_OverlayEntry] = []
        self.messages: list[Any] = []
        self.fly_items: list[dict[str, Any]] = []
        self._fly_queue: deque[Any] = deque(maxlen=80)
        self._fly_tracks: list[float] = []
        self._fly_last_x: dict[int, float] = {}
        self._fly_elapsed = 0.0

        self.setWindowTitle("弹幕姬")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)
        self.resize(380, 460)
        self.setMinimumSize(300, 240)

        self.fly_layer = QWidget(self)
        self.fly_layer.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.fly_layer.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.fly_layer.setStyleSheet("background: transparent;")
        self.fly_layer.hide()

        self._build_ui()
        self.messageReceived.connect(self._on_message_received)
        self._place_initially()

        self._fly_timer = QTimer(self)
        self._fly_timer.setInterval(30)
        self._fly_timer.timeout.connect(self._tick_fly)
        self._last_fly_tick = 0.0
        if self.style_config["style"] == "fly":
            self._activate_fly_mode(replay=False)

        self._expiry_timer = QTimer(self)
        self._expiry_timer.setInterval(500)
        self._expiry_timer.timeout.connect(self._prune_expired)
        if self.keep_seconds > 0:
            self._expiry_timer.start()

        if click_through:
            self.set_click_through(True)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)

        self.header = QFrame(self)
        self.header.setObjectName("overlayHeader")
        header_layout = QHBoxLayout(self.header)
        header_layout.setContentsMargins(10, 6, 6, 6)
        header_layout.setSpacing(4)

        self.title_label = QLabel("弹幕姬", self.header)
        self.title_label.setObjectName("overlayTitle")
        self.title_label.setStyleSheet(
            "QLabel#overlayTitle { color: #ffffff; font-size: 13px; font-weight: 700; background: transparent; }"
        )
        header_layout.addWidget(self.title_label)
        header_layout.addStretch(1)

        self.style_combo = QComboBox(self.header)
        for key, label in DANMAKU_STYLES:
            self.style_combo.addItem(label, key)
        idx = self.style_combo.findData(self.style_config["style"])
        if idx >= 0:
            self.style_combo.setCurrentIndex(idx)
        self.style_combo.setMinimumHeight(26)
        self.style_combo.setMaximumWidth(168)
        self.style_combo.setToolTip("切换弹幕显示样式")
        self.style_combo.setStyleSheet(
            "QComboBox { background-color: rgba(255, 255, 255, 22); color: #eef0f8;"
            " border: 1px solid rgba(255, 255, 255, 40); border-radius: 6px; padding: 2px 6px; font-size: 12px; }"
            "QComboBox QAbstractItemView { background: #222430; color: #eef0f8; }"
        )
        self.style_combo.currentIndexChanged.connect(self._on_style_combo_changed)

        self.font_down_btn = self._make_header_button("A-", "减小弹幕字号")
        self.font_up_btn = self._make_header_button("A+", "增大弹幕字号")
        self.click_through_btn = self._make_header_button("穿透", "开启后鼠标可穿过窗口；请从主程序关闭", checkable=True)
        self.pin_btn = self._make_header_button("置顶", "切换窗口置顶", checkable=True)
        self.lock_btn = self._make_header_button("锁定", "锁定后禁止拖动窗口", checkable=True)
        self.close_btn = self._make_header_button("×", "关闭弹幕姬")
        self.pin_btn.setChecked(True)

        header_layout.addWidget(self.style_combo)
        for button in (
            self.font_down_btn,
            self.font_up_btn,
            self.click_through_btn,
            self.pin_btn,
            self.lock_btn,
            self.close_btn,
        ):
            header_layout.addWidget(button)

        self.font_down_btn.clicked.connect(lambda: self.set_font_size(self.font_size - 1))
        self.font_up_btn.clicked.connect(lambda: self.set_font_size(self.font_size + 1))
        self.click_through_btn.toggled.connect(self.set_click_through)
        self.pin_btn.toggled.connect(self.set_stay_on_top)
        self.lock_btn.toggled.connect(self.set_locked)
        self.close_btn.clicked.connect(self.close)

        root.addWidget(self.header)
        self._refresh_header_style()

        self.scroll_area = QScrollArea(self)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
            "QScrollBar:vertical { width: 0px; height: 0px; background: transparent; }"
        )
        self.scroll_area.viewport().setStyleSheet("background: transparent; border: none;")

        self.message_content = QWidget(self.scroll_area)
        self.message_content.setStyleSheet("background: transparent;")
        self.message_layout = QVBoxLayout(self.message_content)
        self.message_layout.setContentsMargins(0, 0, 0, 0)
        self.message_layout.setSpacing(6)
        self._apply_list_spacing()
        self.message_layout.addStretch(1)
        self.scroll_area.setWidget(self.message_content)
        self.content_area = QWidget(self)
        self.content_area.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        content_layout = QVBoxLayout(self.content_area)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(self.scroll_area)
        self.fly_layer.setParent(self.content_area)
        root.addWidget(self.content_area, 1)

        for widget in (
            self.header,
            self.title_label,
            self.content_area,
            self.scroll_area,
            self.scroll_area.viewport(),
            self.message_content,
        ):
            widget.installEventFilter(self)

    def _make_header_button(self, text: str, tooltip: str, *, checkable: bool = False) -> QPushButton:
        button = QPushButton(text, self.header)
        button.setCheckable(checkable)
        button.setToolTip(tooltip)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFixedHeight(26)
        button.setMinimumWidth(26 if len(text) <= 1 else 34)
        button.setStyleSheet(
            "QPushButton {"
            "background-color: rgba(255, 255, 255, 18);"
            "color: #eef0f8;"
            "border: 1px solid rgba(255, 255, 255, 35);"
            "border-radius: 6px;"
            "padding: 2px 6px;"
            "font-size: 12px;"
            "font-weight: 500;"
            "}"
            "QPushButton:hover { background-color: rgba(255, 255, 255, 40); }"
            "QPushButton:pressed { background-color: rgba(255, 255, 255, 65); }"
            "QPushButton:checked { background-color: #ec4141; border-color: #ec4141; color: #ffffff; }"
        )
        return button

    def _place_initially(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            self.move(40, 40)
            return
        geometry = screen.availableGeometry()
        x = geometry.x() + geometry.width() - self.width() - 24
        y = geometry.y() + geometry.height() - self.height() - 72
        self.move(max(geometry.x(), x), max(geometry.y(), y))

    @property
    def opacity_value(self) -> float:
        return self._opacity_value

    @property
    def click_through(self) -> bool:
        return self._click_through

    @property
    def locked(self) -> bool:
        return self._locked

    def _apply_list_spacing(self) -> None:
        if not hasattr(self, "message_layout"):
            return
        style = self.style_config.get("style")
        self.message_layout.setSpacing(2 if style == "classic" else (3 if style == "minimal" else 6))

    def _refresh_header_style(self) -> None:
        alpha = int(225 * self._opacity_value)
        border_alpha = int(75 * self._opacity_value)
        self.header.setStyleSheet(
            "QFrame#overlayHeader {"
            f"background-color: rgba(22, 24, 34, {alpha});"
            f"border: 1px solid rgba(255, 255, 255, {border_alpha});"
            "border-radius: 10px;"
            "}"
        )

    def _entry_style(self, kind: str) -> str:
        qss, _margins = _row_style_for(kind, self.style_config, overlay=True, opacity=self._opacity_value)
        return qss

    def _install_drag_filter(self, widget: QWidget) -> None:
        if not widget.property("overlayDragFilterInstalled"):
            widget.installEventFilter(self)
            widget.setProperty("overlayDragFilterInstalled", True)

    def _make_list_entry(self, message: Any) -> None:
        kind = _message_kind(message)
        style = self.style_config["style"]
        segments = format_styled_segments(message, self.style_config)
        use_stroke = style != "modern" and bool(self.style_config.get("stroke", True))

        frame = QFrame(self.message_content)
        frame.setObjectName("overlayMessage")
        frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        frame.setStyleSheet(self._entry_style(kind))
        qss, margins = _row_style_for(kind, self.style_config, overlay=True, opacity=self._opacity_value)
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(*margins)
        layout.setSpacing(0)
        label = StyledTextLabel(frame)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        label.set_segments(segments, self.font_size, use_stroke)
        if not use_stroke:
            label.setText(segments_to_html(segments, self.font_size))
        layout.addWidget(label)

        entry = _OverlayEntry(
            message=message,
            kind=kind,
            frame=frame,
            label=label,
            segments=segments,
            created_at=time.monotonic(),
        )
        self._entries.append(entry)
        self.message_layout.insertWidget(max(0, self.message_layout.count() - 1), frame)
        self._install_drag_filter(frame)
        self._install_drag_filter(label)
        self._enforce_visible_limit()
        self._scroll_to_bottom()
        QTimer.singleShot(0, self._scroll_to_bottom)

    def _on_message_received(self, message: Any) -> None:
        if message is None:
            return
        self.messages.append(message)
        while len(self.messages) > self.max_visible * 4:
            self.messages.pop(0)
        if self.style_config["style"] == "fly":
            self._enqueue_fly(message)
        else:
            self._make_list_entry(message)

    def append_message(self, message: Any) -> None:
        """可从任意线程调用；实际渲染通过队列信号回到 GUI 线程。"""
        self.messageReceived.emit(message)

    add_message = append_message

    # ------------------------------------------------------------------
    # 样式配置
    # ------------------------------------------------------------------
    def _on_style_combo_changed(self, index: int) -> None:
        key = str(self.style_combo.itemData(index) or "modern")
        font_size = DEFAULT_STYLE_PRESETS[key]["font_size"]
        self.set_style_config({"style": key, "font_size": font_size}, emit_signal=True)

    def set_style_config(self, cfg: Mapping[str, Any] | None, emit_signal: bool = False) -> None:
        cfg = dict(cfg or {})
        explicit_font = "font_size" in cfg and cfg["font_size"] is not None
        self.style_config = _merge_style_config(self.style_config, cfg)
        self.font_size = int(self.style_config["font_size"])
        idx = self.style_combo.findData(self.style_config["style"])
        if idx >= 0 and idx != self.style_combo.currentIndex():
            with QSignalBlocker(self.style_combo):
                self.style_combo.setCurrentIndex(idx)
        if not explicit_font and "style" in cfg:
            preset_font = int(DEFAULT_STYLE_PRESETS[self.style_config["style"]]["font_size"])
            self.font_size = preset_font
            self.style_config["font_size"] = preset_font
        self._apply_current_mode()
        if emit_signal:
            self.styleChanged.emit(self.get_style_config())

    def get_style_config(self) -> dict[str, Any]:
        return dict(self.style_config)

    def _clear_visual_entries(self) -> None:
        for entry in self._entries:
            self.message_layout.removeWidget(entry.frame)
            entry.frame.hide()
            entry.frame.deleteLater()
        self._entries.clear()

    def _clear_fly_items(self) -> None:
        for item in list(self.fly_items):
            widget = item["widget"]
            widget.hide()
            widget.deleteLater()
        self.fly_items.clear()
        self._fly_queue.clear()

    def _activate_fly_mode(self, replay: bool = False) -> None:
        self._clear_visual_entries()
        self.scroll_area.hide()
        self.fly_layer.show()
        self.fly_layer.raise_()
        self._layout_fly_layer()
        self._fly_timer.start()
        self._last_fly_tick = time.monotonic()
        if replay:
            for message in list(self.messages[-8:]):
                self._enqueue_fly(message)

    def _deactivate_fly_mode(self) -> None:
        self._fly_timer.stop()
        self._clear_fly_items()
        self.fly_layer.hide()
        self.scroll_area.show()
        self.scroll_area.raise_()

    def _apply_current_mode(self) -> None:
        self._refresh_header_style()
        self._apply_list_spacing()
        if self.style_config["style"] == "fly":
            self._activate_fly_mode(replay=False)
        else:
            self._deactivate_fly_mode()
            self._clear_visual_entries()
            for message in list(self.messages[-self.max_visible * 2:]):
                self._make_list_entry(message)

    # ------------------------------------------------------------------
    # 横飞轨道实现
    # ------------------------------------------------------------------
    def _layout_fly_layer(self) -> None:
        if not hasattr(self, "fly_layer"):
            return
        self.fly_layer.setGeometry(0, 0, max(1, self.content_area.width()), max(1, self.content_area.height()))
        track_height = max(30, int(self.font_size * 2.2))
        usable_h = max(track_height, self.fly_layer.height() - 4)
        count = max(1, min(12, usable_h // track_height))
        self._fly_tracks = [4 + i * track_height for i in range(count)]

    def active_fly_widgets(self) -> list[QWidget]:
        return [item["widget"] for item in self.fly_items]

    def _fly_segments_and_width(self, message: Any) -> tuple[list[tuple[str, str, bool]], float]:
        segments = format_styled_segments(message, self.style_config)
        plain_width = 0.0
        for text, _color, bold in segments:
            metrics = QFontMetricsF(self._font_for_fly(bold))
            plain_width += metrics.horizontalAdvance(str(text))
        return segments, max(60.0, plain_width + 16.0)

    def _font_for_fly(self, bold: bool) -> QFont:
        font = QFont("Microsoft YaHei UI")
        font.setPointSizeF(float(self.font_size))
        font.setWeight(QFont.Weight.Bold if bold else QFont.Weight.Normal)
        return font

    def _enqueue_fly(self, message: Any) -> None:
        self._layout_fly_layer()
        self._fly_queue.append(message)
        self._drain_fly_queue()

    def _drain_fly_queue(self) -> None:
        if not self._fly_tracks or not self._fly_queue:
            return
        width = max(1, self.fly_layer.width())
        track_h = max(30, int(self.font_size * 2.2))
        start_index = 0
        while self._fly_queue:
            # 找一个当前足够空的轨道
            best_track = -1
            for i in range(len(self._fly_tracks)):
                last_end = self._fly_last_x.get(i, 0.0)
                if last_end < width + 40:
                    best_track = i
                    break
            if best_track < 0:
                break
            message = self._fly_queue.popleft()
            segments, item_w = self._fly_segments_and_width(message)
            label = StyledTextLabel(self.fly_layer)
            label.set_segments(segments, self.font_size, True)
            label.setFixedSize(int(item_w) + 8, track_h)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            x_pos = float(width + 6)
            y_pos = float(self._fly_tracks[best_track])
            label.move(int(x_pos), int(y_pos))
            label.show()
            self.fly_items.append({
                "widget": label,
                "x": x_pos,
                "width": float(label.width()),
                "track": best_track,
                "y": y_pos,
                "born": time.monotonic(),
            })
            self._fly_last_x[best_track] = x_pos + float(label.width())

    def _tick_fly(self) -> None:
        if self.style_config["style"] != "fly" or self._closed:
            return
        now = time.monotonic()
        dt = max(0.0, min(0.2, now - (self._last_fly_tick or now)))
        self._last_fly_tick = now
        width = max(1, self.fly_layer.width())
        speed = max(160.0, min(420.0, width * 0.55))
        survivors: list[dict[str, Any]] = []
        track_max_end: dict[int, float] = {}
        for item in self.fly_items:
            item["x"] -= speed * dt
            widget = item["widget"]
            widget.move(int(item["x"]), int(item["y"]))
            right_edge = item["x"] + item["width"]
            if right_edge > -20:
                survivors.append(item)
                track_max_end[item["track"]] = max(track_max_end.get(item["track"], 0.0), right_edge)
            else:
                widget.hide()
                widget.deleteLater()
        self.fly_items = survivors
        self._fly_last_x = {t: end for t, end in track_max_end.items() if end > width * 0.55}
        self._drain_fly_queue()

    def _scroll_to_bottom(self) -> None:
        if self._closed or self.style_config.get("style") == "fly":
            return
        self.message_content.adjustSize()
        scrollbar = self.scroll_area.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def _enforce_visible_limit(self) -> None:
        while len(self._entries) > self.max_visible:
            self._remove_entry(0)

    def _remove_entry(self, index: int) -> None:
        if index < 0 or index >= len(self._entries):
            return
        entry = self._entries.pop(index)
        self.message_layout.removeWidget(entry.frame)
        entry.frame.hide()
        entry.frame.deleteLater()

    def _prune_expired(self) -> None:
        if self._closed or self.keep_seconds <= 0 or self.style_config.get("style") == "fly":
            return
        cutoff = time.monotonic() - self.keep_seconds
        for index in reversed(range(len(self._entries))):
            if self._entries[index].created_at <= cutoff:
                self._remove_entry(index)

    def set_font_size(self, font_size: int) -> None:
        size = max(self.MIN_FONT_SIZE, min(self.MAX_FONT_SIZE, _as_int(font_size, self.font_size)))
        self.font_size = size
        self.style_config["font_size"] = size
        for entry in self._entries:
            entry.segments = format_styled_segments(entry.message, self.style_config)
            style = self.style_config["style"]
            use_stroke = style != "modern" and bool(self.style_config.get("stroke", True))
            entry.label.set_segments(entry.segments, size, use_stroke)
            if not use_stroke:
                entry.label.setText(segments_to_html(entry.segments, size))
        self.message_content.adjustSize()
        self._layout_fly_layer()
        QTimer.singleShot(0, self._scroll_to_bottom)

    def set_opacity_value(self, alpha: float) -> None:
        self._opacity_value = max(0.0, min(1.0, _as_float(alpha, self._opacity_value)))
        self._refresh_header_style()
        for entry in self._entries:
            entry.frame.setStyleSheet(self._entry_style(entry.kind))

    def set_click_through(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self._click_through == enabled:
            if self.click_through_btn.isChecked() != enabled:
                with QSignalBlocker(self.click_through_btn):
                    self.click_through_btn.setChecked(enabled)
            return
        self._click_through = enabled
        with QSignalBlocker(self.click_through_btn):
            self.click_through_btn.setChecked(enabled)
        self.click_through_btn.setText("穿透中" if enabled else "穿透")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, enabled)
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, enabled)
        if was_visible:
            self.show()

    def set_stay_on_top(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if self.pin_btn.isChecked() != enabled:
            with QSignalBlocker(self.pin_btn):
                self.pin_btn.setChecked(enabled)
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            self.show()

    def set_locked(self, enabled: bool) -> None:
        self._locked = bool(enabled)
        if self.lock_btn.isChecked() != self._locked:
            with QSignalBlocker(self.lock_btn):
                self.lock_btn.setChecked(self._locked)
        if self._locked:
            self._drag_offset = None

    def clear_messages(self) -> None:
        self.messages.clear()
        self._clear_visual_entries()
        self._clear_fly_items()

    def add_test_messages(self) -> int:
        """向窗口添加 5 条示例消息，便于未连接直播间时预览效果。"""
        now = time.time()
        samples = [
            SimpleNamespace(
                uid="preview-1",
                uname="路过的听众",
                msg="晚上好，今天也来听歌啦",
                is_admin=False,
                timestamp=now,
                kind="danmaku",
                color="#ffffff",
            ),
            SimpleNamespace(
                uid="preview-2",
                uname="点歌小能手",
                msg="点歌 晴天 周杰伦",
                is_admin=False,
                timestamp=now + 0.1,
                kind="danmaku",
                medal_name="点歌台",
                medal_level=18,
                medal_color="#ff69b4",
                is_vip=True,
                user_level=26,
                color="#9be7ff",
            ),
            SimpleNamespace(
                uid="preview-3",
                uname="直播间房管",
                msg="点歌请带前缀，感谢配合",
                is_admin=True,
                is_room_admin=True,
                timestamp=now + 0.2,
                kind="danmaku",
                color="#ffffff",
            ),
            SimpleNamespace(
                uid="preview-4",
                uname="热情观众",
                msg="这个点歌台太方便了！",
                is_admin=False,
                timestamp=now + 0.3,
                kind="super_chat",
                price=30.0,
            ),
            SimpleNamespace(
                uid="preview-5",
                uname="支持一下",
                msg="",
                is_admin=False,
                timestamp=now + 0.4,
                kind="gift",
                gift_name="粉丝团灯牌",
                gift_num=2,
                price=2.0,
            ),
        ]
        for sample in samples:
            self.append_message(sample)
        return len(samples)

    def eventFilter(self, watched, event) -> bool:
        if self._click_through:
            return super().eventFilter(watched, event)
        event_type = event.type()
        if (
            event_type == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            return True
        if (
            event_type == QEvent.Type.MouseMove
            and isinstance(event, QMouseEvent)
            and self._drag_offset is not None
            and bool(event.buttons() & Qt.MouseButton.LeftButton)
        ):
            if not self._locked:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
            return True
        if (
            event_type == QEvent.Type.MouseButtonRelease
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._drag_offset = None
            return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
            not self._click_through
            and event.button() == Qt.MouseButton.LeftButton
            and not self._locked
        ):
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if (
            not self._click_through
            and not self._locked
            and self._drag_offset is not None
            and bool(event.buttons() & Qt.MouseButton.LeftButton)
        ):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "content_area"):
            self._layout_fly_layer()

    def closeEvent(self, event) -> None:
        self._closed = True
        self._expiry_timer.stop()
        if hasattr(self, "_fly_timer"):
            self._fly_timer.stop()
        self.closed.emit()
        super().closeEvent(event)

    def showEvent(self, event) -> None:
        self._closed = False
        if self.keep_seconds > 0 and not self._expiry_timer.isActive():
            self._expiry_timer.start()
        super().showEvent(event)


__all__ = [
    "DanmakuFeedWidget",
    "DanmakuOverlayWindow",
    "format_danmaku_segments",
    "guard_label",
    "segments_to_html",
    "segments_to_plain",
]

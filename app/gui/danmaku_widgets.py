from __future__ import annotations

import html
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QMouseEvent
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
    def __init__(self, message: Any, font_size: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.message = message
        self.kind = _message_kind(message)
        self.font_size = font_size
        self.segments = format_danmaku_segments(message)

        self.setObjectName("danmakuFeedRow")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setStyleSheet(_feed_row_style(self.kind))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(0)
        self.label = QLabel(self)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setWordWrap(True)
        self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.label)
        self.refresh()

    def refresh(self) -> None:
        self.segments = format_danmaku_segments(self.message)
        self.label.setText(segments_to_html(self.segments, self.font_size))

    def set_font_size(self, font_size: int) -> None:
        self.font_size = font_size
        self.refresh()

    def height_for_width(self, width: int) -> int:
        label_width = max(60, width - 22)
        label_height = self.label.heightForWidth(label_width)
        if label_height <= 0:
            label_height = self.label.sizeHint().height()
        return max(32, label_height + 14)


class DanmakuFeedWidget(QWidget):
    """嵌入式实时弹幕流，供主界面的弹幕日志页面使用。"""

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
    ) -> None:
        super().__init__(parent)
        self.max_items = max(1, _as_int(max_items, self.MAX_ITEMS))
        self.font_size = max(self.MIN_FONT_SIZE, min(self.MAX_FONT_SIZE, _as_int(font_size, DEFAULT_FONT_SIZE)))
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

    def _row_width(self) -> int:
        viewport_width = self.list_widget.viewport().width()
        if viewport_width <= 1:
            viewport_width = max(240, self.width() - 12)
        return max(160, viewport_width - 10)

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
        row = _DanmakuFeedRow(message, self.font_size, self.list_widget.viewport())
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


@dataclass
class _OverlayEntry:
    message: Any
    kind: str
    frame: QFrame
    label: QLabel
    segments: list[tuple[str, str, bool]]
    created_at: float


class DanmakuOverlayWindow(QWidget):
    """仿 bililive_dm 的桌面悬浮弹幕窗口。"""

    messageReceived = Signal(object)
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
    ) -> None:
        super().__init__(parent)
        self.max_visible = max(1, _as_int(max_visible, 15))
        self.keep_seconds = max(0.0, _as_float(keep_seconds, 25.0))
        self.font_size = max(self.MIN_FONT_SIZE, min(self.MAX_FONT_SIZE, _as_int(font_size, DEFAULT_FONT_SIZE)))
        self._opacity_value = max(0.0, min(1.0, _as_float(opacity, 0.88)))
        self._click_through = False
        self._locked = False
        self._drag_offset: QPoint | None = None
        self._closed = False
        self._entries: list[_OverlayEntry] = []
        self.messages: list[Any] = []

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

        self._build_ui()
        self.messageReceived.connect(self._on_message_received)
        self._place_initially()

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

        self.font_down_btn = self._make_header_button("A-", "减小弹幕字号")
        self.font_up_btn = self._make_header_button("A+", "增大弹幕字号")
        self.click_through_btn = self._make_header_button("穿透", "开启后鼠标可穿过窗口；请从主程序关闭", checkable=True)
        self.pin_btn = self._make_header_button("置顶", "切换窗口置顶", checkable=True)
        self.lock_btn = self._make_header_button("锁定", "锁定后禁止拖动窗口", checkable=True)
        self.close_btn = self._make_header_button("×", "关闭弹幕姬")
        self.pin_btn.setChecked(True)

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
        self.message_layout.addStretch(1)
        self.scroll_area.setWidget(self.message_content)
        root.addWidget(self.scroll_area, 1)

        for widget in (
            self.header,
            self.title_label,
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
        bg_alpha = int(background_alpha * self._opacity_value)
        bd_alpha = int(border_alpha * self._opacity_value)
        red, green, blue = background
        border_red, border_green, border_blue = border
        return (
            "QFrame#overlayMessage {"
            f"background-color: rgba({red}, {green}, {blue}, {bg_alpha});"
            f"border: 1px solid rgba({border_red}, {border_green}, {border_blue}, {bd_alpha});"
            "border-radius: 12px;"
            "}"
            "QFrame#overlayMessage QLabel { background: transparent; color: #ffffff; }"
        )

    def _install_drag_filter(self, widget: QWidget) -> None:
        if not widget.property("overlayDragFilterInstalled"):
            widget.installEventFilter(self)
            widget.setProperty("overlayDragFilterInstalled", True)

    def _on_message_received(self, message: Any) -> None:
        if message is None:
            return
        kind = _message_kind(message)
        segments = format_danmaku_segments(message)

        frame = QFrame(self.message_content)
        frame.setObjectName("overlayMessage")
        frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        frame.setStyleSheet(self._entry_style(kind))
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(0)
        label = QLabel(frame)
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        label.setText(segments_to_html(segments, self.font_size))
        label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(label)

        entry = _OverlayEntry(
            message=message,
            kind=kind,
            frame=frame,
            label=label,
            segments=segments,
            created_at=time.monotonic(),
        )
        self.messages.append(message)
        self._entries.append(entry)
        self.message_layout.addWidget(frame)
        self._install_drag_filter(frame)
        self._install_drag_filter(label)
        self._enforce_visible_limit()
        self._scroll_to_bottom()
        QTimer.singleShot(0, self._scroll_to_bottom)

    def append_message(self, message: Any) -> None:
        """可从任意线程调用；实际渲染通过队列信号回到 GUI 线程。"""
        self.messageReceived.emit(message)

    add_message = append_message

    def _scroll_to_bottom(self) -> None:
        if self._closed:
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
        if 0 <= index < len(self.messages):
            self.messages.pop(index)
        self.message_layout.removeWidget(entry.frame)
        entry.frame.hide()
        entry.frame.deleteLater()

    def _prune_expired(self) -> None:
        if self._closed or self.keep_seconds <= 0:
            return
        cutoff = time.monotonic() - self.keep_seconds
        while self._entries and self._entries[0].created_at <= cutoff:
            self._remove_entry(0)

    def set_font_size(self, font_size: int) -> None:
        size = max(self.MIN_FONT_SIZE, min(self.MAX_FONT_SIZE, _as_int(font_size, self.font_size)))
        self.font_size = size
        for entry in self._entries:
            entry.segments = format_danmaku_segments(entry.message)
            entry.label.setText(segments_to_html(entry.segments, size))
        self.message_content.adjustSize()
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
        for entry in self._entries:
            self.message_layout.removeWidget(entry.frame)
            entry.frame.hide()
            entry.frame.deleteLater()
        self._entries.clear()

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

    def closeEvent(self, event) -> None:
        self._closed = True
        self._expiry_timer.stop()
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

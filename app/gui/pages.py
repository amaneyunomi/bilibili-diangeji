from __future__ import annotations

import re
from typing import Any, Callable

from PySide6.QtCore import QRegularExpression, Qt, QUrl, Signal
from PySide6.QtGui import (
    QDesktopServices,
    QRegularExpressionValidator,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import AppConfig
from app.gui.styles import make_card


_BILIBILI_OPEN_MANAGE_URL = "https://open-live.bilibili.com/open-manage"


def _mark_primary(button: QPushButton) -> QPushButton:
    button.setProperty("primary", True)
    return button


def _mark_danger(button: QPushButton) -> QPushButton:
    button.setProperty("danger", True)
    return button


def _make_table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(34)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setFocusPolicy(Qt.StrongFocus)
    header = table.horizontalHeader()
    header.setHighlightSections(False)
    header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    header.setStretchLastSection(True)
    return table


def _item(text: Any, align: Qt.AlignmentFlag | None = None) -> QTableWidgetItem:
    cell = QTableWidgetItem("" if text is None else str(text))
    cell.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
    if align is not None:
        cell.setTextAlignment(align)
    return cell


class MusicSettingsPage(QWidget):
    loginRequested = Signal()
    logoutRequested = Signal()
    settingsSaved = Signal()
    idleRandomChanged = Signal(bool)

    QUALITY_OPTIONS: tuple[tuple[str, str], ...] = (
        ("标准音质", "standard"),
        ("较高音质", "higher"),
        ("极高音质", "exhigh"),
        ("无损音质", "lossless"),
    )
    DEFAULT_LOGGED_OUT_TEXT = (
        "未登录（未登录也可搜索部分免费歌曲，扫码登录可解锁会员曲库）"
    )

    def __init__(self, store: Any, netease_client: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.store = store
        self.netease_client = netease_client
        self.setObjectName("musicSettingsPage")
        self.setProperty("page", True)

        self._build_ui()
        self._connect_signals()
        self.set_account(None)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # 账号卡片
        account_card, account_layout = make_card("网易云音乐账号")
        self.login_status_label = QLabel(self.DEFAULT_LOGGED_OUT_TEXT)
        self.login_status_label.setObjectName("accountStatusLabel")
        self.login_status_label.setWordWrap(True)
        self.login_status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        account_layout.addWidget(self.login_status_label)

        account_buttons = QHBoxLayout()
        account_buttons.setSpacing(10)
        self.login_btn = _mark_primary(QPushButton("网易云扫码登录"))
        self.login_btn.setToolTip("使用网易云音乐 App 扫码登录")
        self.logout_btn = QPushButton("退出登录")
        self.logout_btn.setEnabled(False)
        account_buttons.addWidget(self.login_btn)
        account_buttons.addWidget(self.logout_btn)
        account_buttons.addStretch(1)
        account_layout.addLayout(account_buttons)

        root.addWidget(account_card)

        # 播放与空闲歌单卡片
        playback_card, playback_layout = make_card("播放与空闲歌单")
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        self.quality_combo = QComboBox()
        self.quality_combo.setToolTip("实际可播放音质取决于当前账号权限")
        for text, value in self.QUALITY_OPTIONS:
            self.quality_combo.addItem(text, value)
        form.addRow("播放音质", self.quality_combo)

        from PySide6.QtWidgets import QCheckBox

        self.scrobble_checkbox = QCheckBox("将播放记录上传到网易云（计入最近播放与听歌时长）")
        self.scrobble_checkbox.setToolTip(
            "默认不勾选：点歌与空闲歌单只拉取音频播放，不向网易云上报听歌记录，不计入「最近播放」和听歌量（与 cloudy 默认行为一致）。"
        )
        form.addRow("播放记录", self.scrobble_checkbox)

        idle_row = QWidget()
        idle_row_layout = QHBoxLayout(idle_row)
        idle_row_layout.setContentsMargins(0, 0, 0, 0)
        idle_row_layout.setSpacing(8)
        self.idle_input = QLineEdit()
        self.idle_input.setPlaceholderText(
            "歌单 ID 或链接，如 https://music.163.com/playlist?id=3778678"
        )
        self.idle_input.setToolTip("无人点歌时自动循环播放；支持歌单链接或数字 ID")
        self.idle_input.setClearButtonEnabled(True)
        self.idle_save_btn = _mark_primary(QPushButton("保存并加载歌单"))
        idle_row_layout.addWidget(self.idle_input, 1)
        idle_row_layout.addWidget(self.idle_save_btn)
        form.addRow("空闲歌单", idle_row)
        self.idle_random_checkbox = QCheckBox("空闲歌单随机播放")
        self.idle_random_checkbox.setToolTip("开启后空闲歌单随机抽歌播放（一轮内不重复，播完一轮后重新洗牌），关闭则按歌单顺序循环")
        form.addRow("播放模式", self.idle_random_checkbox)
        playback_layout.addLayout(form)

        self.idle_status_label = QLabel("")
        self.idle_status_label.setObjectName("statusLabel")
        self.idle_status_label.setWordWrap(True)
        playback_layout.addWidget(self.idle_status_label)

        root.addWidget(playback_card)
        root.addStretch(1)

    def _connect_signals(self) -> None:
        self.login_btn.clicked.connect(lambda: self.loginRequested.emit())
        self.logout_btn.clicked.connect(lambda: self.logoutRequested.emit())
        self.idle_save_btn.clicked.connect(self._on_save_idle_playlist)
        self.idle_input.returnPressed.connect(self._on_save_idle_playlist)
        self.quality_combo.currentIndexChanged.connect(self._on_quality_changed)
        self.scrobble_checkbox.stateChanged.connect(self._on_scrobble_changed)
        self.idle_random_checkbox.toggled.connect(self._on_idle_random_toggled)

    def _on_idle_random_toggled(self, checked: bool) -> None:
        self.store.update(idle_play_random=bool(checked))
        self.idleRandomChanged.emit(bool(checked))

    def _on_scrobble_changed(self, _state: int) -> None:
        self.store.update(netease_scrobble=self.scrobble_checkbox.isChecked())
        self.settingsSaved.emit()

    # ------------------------------------------------------------------
    # 业务槽函数
    # ------------------------------------------------------------------
    @staticmethod
    def extract_playlist_id(text: str) -> str | None:
        raw = str(text or "").strip()
        if not raw:
            return ""
        if raw.isdigit():
            return raw
        match = re.search(r"id=(\d+)", raw)
        if match:
            return match.group(1)
        match = re.search(r"/playlist/(\d+)", raw)
        if match:
            return match.group(1)
        return None

    def _on_save_idle_playlist(self) -> None:
        raw = self.idle_input.text().strip()
        pid = self.extract_playlist_id(raw)
        if pid is None:
            self.idle_status_label.setText(
                "未识别到歌单 ID，请粘贴包含 id=数字 的网易云歌单链接或纯数字 ID。"
            )
            return
        self.store.update(idle_playlist_id=pid)
        self.idle_input.setText(pid)
        if pid:
            self.idle_status_label.setText(f"已保存空闲歌单 ID：{pid}")
        else:
            self.idle_status_label.setText("已清空空闲歌单设置。")
        self.settingsSaved.emit()

    def _on_quality_changed(self, _index: int) -> None:
        quality = self.quality_combo.currentData()
        if not quality:
            return
        self.store.update(play_quality=str(quality))
        self.settingsSaved.emit()

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------
    def load_from_config(self, cfg: AppConfig) -> None:
        quality = str(getattr(cfg, "play_quality", "standard") or "standard")
        index = self.quality_combo.findData(quality)
        if index < 0:
            index = 0
        self.quality_combo.blockSignals(True)
        self.quality_combo.setCurrentIndex(index)
        self.quality_combo.blockSignals(False)

        self.idle_input.setText(str(getattr(cfg, "idle_playlist_id", "") or ""))
        self.idle_status_label.setText("")
        self.scrobble_checkbox.blockSignals(True)
        self.scrobble_checkbox.setChecked(bool(getattr(cfg, "netease_scrobble", False)))
        self.scrobble_checkbox.blockSignals(False)
        self.idle_random_checkbox.blockSignals(True)
        self.idle_random_checkbox.setChecked(bool(getattr(cfg, "idle_play_random", False)))
        self.idle_random_checkbox.blockSignals(False)

    def set_account(self, user: dict | None) -> None:
        nickname = ""
        uid = ""
        if isinstance(user, dict):
            nickname = str(user.get("nickname") or "").strip()
            raw_uid = user.get("user_id")
            if raw_uid in (None, ""):
                raw_uid = user.get("uid")
            if raw_uid not in (None, ""):
                uid = str(raw_uid).strip()

        if nickname or uid:
            display_name = nickname or "网易云用户"
            if uid:
                self.login_status_label.setText(f"已登录：{display_name} (UID: {uid})")
            else:
                self.login_status_label.setText(f"已登录：{display_name}")
            self.login_btn.setText("重新扫码登录")
            self.logout_btn.setEnabled(True)
        else:
            self.login_status_label.setText(self.DEFAULT_LOGGED_OUT_TEXT)
            self.login_btn.setText("网易云扫码登录")
            self.logout_btn.setEnabled(False)


class DanmakuRulesPage(QWidget):
    connectRequested = Signal()
    disconnectRequested = Signal()
    settingsSaved = Signal()
    biliLoginRequested = Signal()
    biliLogoutRequested = Signal()

    def __init__(self, store: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.store = store
        self.setObjectName("danmakuRulesPage")
        self.setProperty("page", True)

        self._build_ui()
        self._connect_signals()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        scroll = QScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        content = QWidget()
        content.setObjectName("pageContent")
        inner = QVBoxLayout(content)
        inner.setContentsMargins(16, 16, 16, 16)
        inner.setSpacing(12)

        inner.addWidget(self._build_bilibili_card())
        inner.addWidget(self._build_rules_card())
        inner.addWidget(self._build_commands_card())
        inner.addStretch(1)

        scroll.setWidget(content)
        root.addWidget(scroll)

    def _build_bilibili_card(self) -> QGroupBox:
        card, layout = make_card("B 站弹幕连接与扫码登录")

        mode_row = QHBoxLayout()
        mode_row.setSpacing(10)
        mode_row.addWidget(QLabel("弹幕接入方式"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("扫码账号直连（默认，无需密钥）", "web")
        self.mode_combo.addItem("B站开放平台密钥（备选）", "open")
        mode_row.addWidget(self.mode_combo, 1)
        layout.addLayout(mode_row)

        self.web_box = QWidget()
        web_layout = QVBoxLayout(self.web_box)
        web_layout.setContentsMargins(0, 0, 0, 0)
        web_layout.setSpacing(10)

        self.bili_account_label = QLabel("B 站账号：未登录（扫码后可自动连自己的直播间）")
        self.bili_account_label.setObjectName("accountStatusLabel")
        self.bili_account_label.setWordWrap(True)
        web_layout.addWidget(self.bili_account_label)

        login_row = QHBoxLayout()
        login_row.setSpacing(8)
        self.bili_login_btn = _mark_primary(QPushButton("B站扫码登录"))
        self.bili_login_btn.setToolTip("使用哔哩哔哩 App 扫码登录并连接直播间弹幕")
        self.bili_logout_btn = QPushButton("退出B站登录")
        self.bili_logout_btn.setEnabled(False)
        login_row.addWidget(self.bili_login_btn)
        login_row.addWidget(self.bili_logout_btn)
        login_row.addStretch(1)
        web_layout.addLayout(login_row)

        room_row = QHBoxLayout()
        room_row.setSpacing(10)
        room_row.addWidget(QLabel("直播间房间号"))
        self.room_id_edit = QLineEdit()
        self.room_id_edit.setPlaceholderText("直播间房间号或短号；留空则扫码后自动连自己的直播间")
        self.room_id_edit.setToolTip("留空则自动连接当前登录账号的直播间")
        self.room_id_edit.setClearButtonEnabled(True)
        room_row.addWidget(self.room_id_edit, 1)
        web_layout.addLayout(room_row)
        layout.addWidget(self.web_box)

        self.open_box = QGroupBox("B 站开放平台密钥（备选）")
        open_outer = QVBoxLayout(self.open_box)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        self.ak_id_edit = QLineEdit()
        self.ak_id_edit.setPlaceholderText("项目密钥 ID（access_key_id）")

        self.ak_secret_edit = QLineEdit()
        self.ak_secret_edit.setPlaceholderText("项目密钥 Secret（access_key_secred）")
        self.ak_secret_edit.setEchoMode(QLineEdit.Password)
        self.show_secret_check = QCheckBox("显示密钥")

        secret_row = QWidget()
        secret_row_layout = QHBoxLayout(secret_row)
        secret_row_layout.setContentsMargins(0, 0, 0, 0)
        secret_row_layout.setSpacing(6)
        secret_row_layout.addWidget(self.ak_secret_edit, 1)
        secret_row_layout.addWidget(self.show_secret_check)

        self.app_id_edit = QLineEdit()
        self.app_id_edit.setPlaceholderText("默认 1711708120386，纯数字")
        self.app_id_edit.setValidator(
            QRegularExpressionValidator(QRegularExpression(r"\d{1,20}"), self)
        )

        self.room_code_edit = QLineEdit()
        self.room_code_edit.setPlaceholderText("主播身份码，开播设置页可复制")

        self.admin_uids_edit = QLineEdit()
        self.admin_uids_edit.setPlaceholderText("管理员 UID 列表，用逗号或空格分隔")
        self.admin_uids_edit.setClearButtonEnabled(True)

        grid.addWidget(QLabel("项目密钥 ID"), 0, 0)
        grid.addWidget(self.ak_id_edit, 0, 1)
        grid.addWidget(QLabel("项目密钥 Secret"), 0, 2)
        grid.addWidget(secret_row, 0, 3)

        grid.addWidget(QLabel("应用 ID"), 1, 0)
        grid.addWidget(self.app_id_edit, 1, 1)
        grid.addWidget(QLabel("主播身份码"), 1, 2)
        grid.addWidget(self.room_code_edit, 1, 3)

        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        self.open_manage_btn = QPushButton("打开密钥管理网页")
        self.open_manage_btn.setToolTip("前往 B 站直播创作者服务中心管理项目密钥")
        button_row.addStretch(1)
        button_row.addWidget(self.open_manage_btn)
        grid.addLayout(button_row, 3, 0, 1, 4)

        open_outer.addLayout(grid)
        layout.addWidget(self.open_box)

        common_grid = QGridLayout()
        common_grid.setColumnStretch(1, 1)
        common_grid.addWidget(QLabel("管理员 UID"), 0, 0)
        common_grid.addWidget(self.admin_uids_edit, 0, 1)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.connect_btn = _mark_primary(QPushButton("保存并连接弹幕"))
        self.disconnect_btn = QPushButton("断开弹幕连接")
        action_row.addWidget(self.connect_btn)
        action_row.addWidget(self.disconnect_btn)
        action_row.addStretch(1)
        common_grid.addLayout(action_row, 1, 0, 1, 2)
        self.status_label = QLabel("弹幕状态：未连接")
        self.status_label.setObjectName("statusLabel")
        self.status_label.setWordWrap(True)
        common_grid.addWidget(self.status_label, 2, 0, 1, 2)
        layout.addLayout(common_grid)

        self._apply_mode_visibility(str(self.mode_combo.currentData() or "web"))
        return card

    def _build_rules_card(self) -> QGroupBox:
        card, layout = make_card("点歌规则")
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        self.user_max_spin = QSpinBox()
        self.user_max_spin.setRange(1, 100)
        self.user_max_spin.setToolTip("每位观众同时最多可点歌曲数量（1-100）")

        self.global_max_spin = QSpinBox()
        self.global_max_spin.setRange(1, 500)
        self.global_max_spin.setToolTip("全局等待队列最大歌曲数量（1-500）")

        self.max_duration_spin = QSpinBox()
        self.max_duration_spin.setRange(0, 7200)
        self.max_duration_spin.setSingleStep(30)
        self.max_duration_spin.setSuffix(" 秒")
        self.max_duration_spin.setToolTip("歌曲时长超过该秒数则无法点歌，0 表示不限")

        self.over_limit_spin = QSpinBox()
        self.over_limit_spin.setRange(0, 7200)
        self.over_limit_spin.setSingleStep(10)
        self.over_limit_spin.setSuffix(" 秒")
        self.over_limit_spin.setToolTip(
            "允许播放到该秒数后强制切下一首（限播），0 表示不限制；"
            "若需超时长限播请同时将上面时长上限设为 0"
        )

        grid.addWidget(QLabel("单人最多点歌数"), 0, 0)
        grid.addWidget(self.user_max_spin, 0, 1)
        grid.addWidget(QLabel("全局最大队列数"), 0, 2)
        grid.addWidget(self.global_max_spin, 0, 3)

        grid.addWidget(QLabel("歌曲时长上限"), 1, 0)
        grid.addWidget(self.max_duration_spin, 1, 1)
        grid.addWidget(QLabel("超时限播秒数"), 1, 2)
        grid.addWidget(self.over_limit_spin, 1, 3)

        layout.addLayout(grid)
        return card

    def _build_commands_card(self) -> QGroupBox:
        card, layout = make_card("自定义指令")
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        self.cmd_order_edit = QLineEdit("点歌")
        self.cmd_order_edit.setPlaceholderText("默认：点歌")
        self.cmd_skip_edit = QLineEdit("切歌")
        self.cmd_skip_edit.setPlaceholderText("默认：切歌")
        self.cmd_pause_edit = QLineEdit("暂停")
        self.cmd_pause_edit.setPlaceholderText("默认：暂停")
        self.cmd_resume_edit = QLineEdit("播放")
        self.cmd_resume_edit.setPlaceholderText("默认：播放")
        self.cmd_bili_video_edit = QLineEdit("点播")
        self.cmd_bili_video_edit.setPlaceholderText("默认：点播")

        grid.addWidget(QLabel("点歌指令"), 0, 0)
        grid.addWidget(self.cmd_order_edit, 0, 1)
        grid.addWidget(QLabel("切歌指令"), 0, 2)
        grid.addWidget(self.cmd_skip_edit, 0, 3)

        grid.addWidget(QLabel("暂停指令"), 1, 0)
        grid.addWidget(self.cmd_pause_edit, 1, 1)
        grid.addWidget(QLabel("继续/播放指令"), 1, 2)
        grid.addWidget(self.cmd_resume_edit, 1, 3)
        grid.addWidget(QLabel("B站视频点播指令"), 2, 0)
        grid.addWidget(self.cmd_bili_video_edit, 2, 1)

        save_row = QHBoxLayout()
        save_row.setSpacing(8)
        self.save_rules_btn = _mark_primary(QPushButton("保存设置"))
        save_row.addWidget(self.save_rules_btn)
        save_row.addStretch(1)
        grid.addLayout(save_row, 2, 2, 1, 2)

        layout.addLayout(grid)
        return card

    # ------------------------------------------------------------------
    # 信号
    # ------------------------------------------------------------------
    def _connect_signals(self) -> None:
        self.show_secret_check.toggled.connect(self._on_toggle_secret)
        self.connect_btn.clicked.connect(self._on_connect_clicked)
        self.disconnect_btn.clicked.connect(lambda: self.disconnectRequested.emit())
        self.save_rules_btn.clicked.connect(self._on_save_rules_clicked)
        self.open_manage_btn.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(_BILIBILI_OPEN_MANAGE_URL))
        )
        self.bili_login_btn.clicked.connect(lambda: self.biliLoginRequested.emit())
        self.bili_logout_btn.clicked.connect(lambda: self.biliLogoutRequested.emit())
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self.room_id_edit.editingFinished.connect(self._on_room_id_edited)

    def _on_mode_changed(self, _index: int) -> None:
        mode = str(self.mode_combo.currentData() or "web")
        self._apply_mode_visibility(mode)
        if mode != self.store.config.danmaku_mode:
            self.store.update(danmaku_mode=mode)
            self.settingsSaved.emit()

    def _on_room_id_edited(self) -> None:
        text = self.room_id_edit.text().strip()
        if text != self.store.config.bili_live_room_id:
            self.store.update(bili_live_room_id=text)

    def _apply_mode_visibility(self, mode: str) -> None:
        is_open = mode == "open"
        self.web_box.setVisible(not is_open)
        self.open_box.setVisible(is_open)

    def _on_toggle_secret(self, checked: bool) -> None:
        self.ak_secret_edit.setEchoMode(
            QLineEdit.Normal if checked else QLineEdit.Password
        )

    def _on_connect_clicked(self) -> None:
        self.save_to_store()
        self.connectRequested.emit()

    def _on_save_rules_clicked(self) -> None:
        self.save_to_store()
        self.settingsSaved.emit()

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------
    def load_from_config(self, cfg: AppConfig) -> None:
        mode = getattr(cfg, "danmaku_mode", "web") or "web"
        mode_index = self.mode_combo.findData(mode)
        if mode_index < 0:
            mode_index = self.mode_combo.findData("web")
        self.mode_combo.blockSignals(True)
        self.mode_combo.setCurrentIndex(mode_index)
        self.mode_combo.blockSignals(False)
        self._apply_mode_visibility(str(self.mode_combo.currentData()))
        self.room_id_edit.setText(str(getattr(cfg, "bili_live_room_id", "") or ""))

        self.ak_id_edit.setText(str(getattr(cfg, "access_key_id", "") or ""))
        self.ak_secret_edit.setText(str(getattr(cfg, "access_key_secred", "") or ""))
        app_id = getattr(cfg, "app_id", "")
        self.app_id_edit.setText("" if app_id is None else str(app_id))
        self.room_code_edit.setText(str(getattr(cfg, "room_code", "") or ""))
        admin_uids = getattr(cfg, "admin_uids", []) or []
        self.admin_uids_edit.setText(", ".join(str(uid) for uid in admin_uids))

        self.user_max_spin.setValue(int(getattr(cfg, "user_max_order", 1) or 1))
        self.global_max_spin.setValue(int(getattr(cfg, "global_max_order", 1) or 1))
        self.max_duration_spin.setValue(
            int(getattr(cfg, "order_max_duration", 0) or 0)
        )
        self.over_limit_spin.setValue(int(getattr(cfg, "over_limit_skip", 0) or 0))

        for edit, attr_name, default in (
            (self.cmd_order_edit, "command_order", "点歌"),
            (self.cmd_bili_video_edit, "command_bili_video", "点播"),
            (self.cmd_skip_edit, "command_skip", "切歌"),
            (self.cmd_pause_edit, "command_pause", "暂停"),
            (self.cmd_resume_edit, "command_resume", "播放"),
        ):
            value = getattr(cfg, attr_name, default)
            edit.setText("" if value is None else str(value))

        self.show_secret_check.setChecked(False)
        self.ak_secret_edit.setEchoMode(QLineEdit.Password)

    def set_bili_account(self, user: dict | None) -> None:
        if isinstance(user, dict) and (user.get("user_id") or user.get("logged_in")):
            nickname = str(user.get("nickname") or "B站用户")
            uid = str(user.get("user_id") or "")
            suffix = f" (UID: {uid})" if uid else ""
            self.bili_account_label.setText(f"B 站账号：已登录 {nickname}{suffix}")
            self.bili_login_btn.setText("重新扫码登录")
            self.bili_logout_btn.setEnabled(True)
        else:
            self.bili_account_label.setText("B 站账号：未登录（扫码后可自动连自己的直播间）")
            self.bili_login_btn.setText("B站扫码登录")
            self.bili_logout_btn.setEnabled(False)

    def collect_values(self) -> dict[str, Any]:
        admin_raw = self.admin_uids_edit.text().strip()
        admin_uids = [
            part
            for part in re.split(r"[,，;；\s]+", admin_raw)
            if part.strip()
        ]

        app_id_raw = self.app_id_edit.text().strip()
        try:
            app_id = int(app_id_raw) if app_id_raw else 0
        except ValueError:
            app_id = 0

        return {
            "danmaku_mode": str(self.mode_combo.currentData() or "web"),
            "bili_live_room_id": self.room_id_edit.text().strip(),
            "access_key_id": self.ak_id_edit.text().strip(),
            "access_key_secred": self.ak_secret_edit.text().strip(),
            "app_id": app_id,
            "room_code": self.room_code_edit.text().strip(),
            "admin_uids": admin_uids,
            "user_max_order": self.user_max_spin.value(),
            "global_max_order": self.global_max_spin.value(),
            "order_max_duration": self.max_duration_spin.value(),
            "over_limit_skip": self.over_limit_spin.value(),
            "command_order": self.cmd_order_edit.text().strip(),
            "command_bili_video": self.cmd_bili_video_edit.text().strip() or "点播",
            "command_skip": self.cmd_skip_edit.text().strip(),
            "command_pause": self.cmd_pause_edit.text().strip(),
            "command_resume": self.cmd_resume_edit.text().strip(),
        }

    def save_to_store(self) -> dict[str, Any]:
        values = self.collect_values()
        self.store.update(**values)
        return values


class BlacklistHistoryPage(QWidget):
    blacklistChanged = Signal()

    USER_BLACK_COLS = ["UID", "昵称"]
    SONG_BLACK_COLS = ["歌曲ID", "歌名"]
    HISTORY_USER_COLS = ["UID", "昵称", "次数"]
    HISTORY_SONG_COLS = ["歌曲ID", "歌名", "歌手", "次数"]

    def __init__(self, service: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.user_black_cols = list(self.USER_BLACK_COLS)
        self.song_black_cols = list(self.SONG_BLACK_COLS)
        self.history_user_cols = list(self.HISTORY_USER_COLS)
        self.history_song_cols = list(self.HISTORY_SONG_COLS)
        self.setObjectName("blacklistHistoryPage")
        self.setProperty("page", True)

        self._build_ui()
        self._connect_signals()
        self.refresh_all()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        header = QHBoxLayout()
        header.setSpacing(8)
        title = QLabel("黑名单与历史点歌记录")
        title.setObjectName("pageTitle")
        self.refresh_history_btn = QPushButton("刷新历史")
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.refresh_history_btn)
        root.addLayout(header)

        columns = QHBoxLayout()
        columns.setSpacing(12)
        left_col = QVBoxLayout()
        left_col.setSpacing(12)
        right_col = QVBoxLayout()
        right_col.setSpacing(12)
        columns.addLayout(left_col, 1)
        columns.addLayout(right_col, 1)
        root.addLayout(columns, 1)

        # ---- 用户黑名单 ----
        user_black_card, user_black_layout = make_card("用户黑名单")
        self.user_black_table = _make_table(self.user_black_cols)
        self._configure_header(self.user_black_table, [QHeaderView.ResizeToContents, QHeaderView.Stretch])
        self.user_black_table.setMinimumHeight(130)
        user_black_layout.addWidget(self.user_black_table, 1)

        u_row = QHBoxLayout()
        u_row.setSpacing(6)
        self.u_black_uid_edit = QLineEdit()
        self.u_black_uid_edit.setPlaceholderText("UID")
        self.u_black_uid_edit.setClearButtonEnabled(True)
        self.u_black_name_edit = QLineEdit()
        self.u_black_name_edit.setPlaceholderText("昵称（可选）")
        self.u_black_name_edit.setClearButtonEnabled(True)
        self.u_black_add_btn = QPushButton("添加")
        self.u_black_remove_btn = _mark_danger(QPushButton("移除选中"))
        u_row.addWidget(self.u_black_uid_edit, 1)
        u_row.addWidget(self.u_black_name_edit, 2)
        u_row.addWidget(self.u_black_add_btn)
        u_row.addWidget(self.u_black_remove_btn)
        user_black_layout.addLayout(u_row)

        # ---- 历史点歌用户 ----
        history_user_card, history_user_layout = make_card("历史点歌用户")
        self.history_user_table = _make_table(self.history_user_cols)
        self._configure_header(
            self.history_user_table,
            [QHeaderView.ResizeToContents, QHeaderView.Stretch, QHeaderView.ResizeToContents],
        )
        self.history_user_table.setMinimumHeight(130)
        history_user_layout.addWidget(self.history_user_table, 1)

        hu_row = QHBoxLayout()
        hu_row.setSpacing(8)
        self.add_selected_user_btn = QPushButton("将选中用户加入黑名单")
        hu_row.addWidget(self.add_selected_user_btn)
        hu_row.addStretch(1)
        history_user_layout.addLayout(hu_row)

        # ---- 歌曲黑名单 ----
        song_black_card, song_black_layout = make_card("歌曲黑名单")
        self.song_black_table = _make_table(self.song_black_cols)
        self._configure_header(self.song_black_table, [QHeaderView.ResizeToContents, QHeaderView.Stretch])
        self.song_black_table.setMinimumHeight(130)
        song_black_layout.addWidget(self.song_black_table, 1)

        s_row = QHBoxLayout()
        s_row.setSpacing(6)
        self.s_black_sid_edit = QLineEdit()
        self.s_black_sid_edit.setPlaceholderText("歌曲ID")
        self.s_black_sid_edit.setClearButtonEnabled(True)
        self.s_black_name_edit = QLineEdit()
        self.s_black_name_edit.setPlaceholderText("歌名（可选）")
        self.s_black_name_edit.setClearButtonEnabled(True)
        self.s_black_add_btn = QPushButton("添加")
        self.s_black_remove_btn = _mark_danger(QPushButton("移除选中"))
        s_row.addWidget(self.s_black_sid_edit, 1)
        s_row.addWidget(self.s_black_name_edit, 2)
        s_row.addWidget(self.s_black_add_btn)
        s_row.addWidget(self.s_black_remove_btn)
        song_black_layout.addLayout(s_row)

        # ---- 历史点歌歌曲 ----
        history_song_card, history_song_layout = make_card("历史点歌歌曲")
        self.history_song_table = _make_table(self.history_song_cols)
        self._configure_header(
            self.history_song_table,
            [
                QHeaderView.ResizeToContents,
                QHeaderView.Stretch,
                QHeaderView.ResizeToContents,
                QHeaderView.ResizeToContents,
            ],
        )
        self.history_song_table.setMinimumHeight(130)
        history_song_layout.addWidget(self.history_song_table, 1)

        hs_row = QHBoxLayout()
        hs_row.setSpacing(8)
        self.add_selected_song_btn = QPushButton("将选中歌曲加入黑名单")
        hs_row.addWidget(self.add_selected_song_btn)
        hs_row.addStretch(1)
        history_song_layout.addLayout(hs_row)

        left_col.addWidget(user_black_card, 1)
        left_col.addWidget(history_user_card, 1)
        right_col.addWidget(song_black_card, 1)
        right_col.addWidget(history_song_card, 1)

    @staticmethod
    def _configure_header(table: QTableWidget, modes: list[QHeaderView.ResizeMode]) -> None:
        header = table.horizontalHeader()
        header.setStretchLastSection(False)
        for column, mode in enumerate(modes):
            if column < table.columnCount():
                header.setSectionResizeMode(column, mode)

    def _connect_signals(self) -> None:
        self.refresh_history_btn.clicked.connect(self.refresh_all)
        self.u_black_add_btn.clicked.connect(self._on_add_user_black)
        self.u_black_remove_btn.clicked.connect(self._on_remove_user_black)
        self.u_black_uid_edit.returnPressed.connect(self._on_add_user_black)
        self.u_black_name_edit.returnPressed.connect(self._on_add_user_black)
        self.s_black_add_btn.clicked.connect(self._on_add_song_black)
        self.s_black_remove_btn.clicked.connect(self._on_remove_song_black)
        self.s_black_sid_edit.returnPressed.connect(self._on_add_song_black)
        self.s_black_name_edit.returnPressed.connect(self._on_add_song_black)
        self.add_selected_user_btn.clicked.connect(self._on_add_selected_user)
        self.add_selected_song_btn.clicked.connect(self._on_add_selected_song)

    # ------------------------------------------------------------------
    # 表格填充
    # ------------------------------------------------------------------
    @staticmethod
    def _current_key(table: QTableWidget) -> str:
        row = table.currentRow()
        if row < 0:
            return ""
        cell = table.item(row, 0)
        return cell.text().strip() if cell is not None else ""

    @staticmethod
    def _select_key(table: QTableWidget, key: str) -> None:
        if not key:
            return
        for row in range(table.rowCount()):
            cell = table.item(row, 0)
            if cell is not None and cell.text().strip() == key:
                table.selectRow(row)
                return

    @staticmethod
    def _set_cell(table: QTableWidget, row: int, column: int, value: Any, center: bool = False) -> None:
        align = Qt.AlignCenter if center else (Qt.AlignLeft | Qt.AlignVCenter)
        table.setItem(row, column, _item(value, align))

    def refresh_all(self) -> None:
        scroll_positions = {
            table: table.verticalScrollBar().value()
            for table in (
                self.user_black_table,
                self.song_black_table,
                self.history_user_table,
                self.history_song_table,
            )
        }
        selected_keys = {
            table: self._current_key(table)
            for table in (
                self.user_black_table,
                self.song_black_table,
                self.history_user_table,
                self.history_song_table,
            )
        }

        config = getattr(self.service, "config", None)
        user_blacklist = getattr(config, "user_blacklist", []) or []
        song_blacklist = getattr(config, "song_blacklist", []) or []

        try:
            history = self.service.get_history()
            if isinstance(history, tuple) and len(history) == 2:
                history_users, history_songs = history
            else:
                history_users, history_songs = [], []
        except Exception:
            history_users, history_songs = [], []

        user_black_entries = [entry for entry in user_blacklist if isinstance(entry, dict)]
        song_black_entries = [entry for entry in song_blacklist if isinstance(entry, dict)]
        history_user_entries = [entry for entry in (history_users or []) if isinstance(entry, dict)]
        history_song_entries = [entry for entry in (history_songs or []) if isinstance(entry, dict)]

        self._fill_user_blacklist(user_black_entries)
        self._fill_song_blacklist(song_black_entries)
        self._fill_history_users(history_user_entries)
        self._fill_history_songs(history_song_entries)

        for table, key in selected_keys.items():
            self._select_key(table, key)
        for table, position in scroll_positions.items():
            table.verticalScrollBar().setValue(position)

    def _fill_user_blacklist(self, entries: list[dict]) -> None:
        table = self.user_black_table
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(entries))
            for row, entry in enumerate(entries):
                self._set_cell(table, row, 0, entry.get("uid", ""))
                self._set_cell(table, row, 1, entry.get("uname", ""))
        finally:
            table.setUpdatesEnabled(True)

    def _fill_song_blacklist(self, entries: list[dict]) -> None:
        table = self.song_black_table
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(entries))
            for row, entry in enumerate(entries):
                self._set_cell(table, row, 0, entry.get("sid", ""))
                self._set_cell(table, row, 1, entry.get("sname", ""))
        finally:
            table.setUpdatesEnabled(True)

    def _fill_history_users(self, entries: list[dict]) -> None:
        table = self.history_user_table
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(entries))
            for row, entry in enumerate(entries):
                self._set_cell(table, row, 0, entry.get("uid", ""))
                self._set_cell(
                    table,
                    row,
                    1,
                    entry.get("uname") or entry.get("name") or "",
                )
                self._set_cell(table, row, 2, entry.get("count", 0), center=True)
        finally:
            table.setUpdatesEnabled(True)

    def _fill_history_songs(self, entries: list[dict]) -> None:
        table = self.history_song_table
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(entries))
            for row, entry in enumerate(entries):
                self._set_cell(table, row, 0, entry.get("sid", ""))
                self._set_cell(
                    table,
                    row,
                    1,
                    entry.get("sname") or entry.get("name") or "",
                )
                self._set_cell(
                    table,
                    row,
                    2,
                    entry.get("sartist") or entry.get("artist") or "",
                )
                self._set_cell(table, row, 3, entry.get("count", 0), center=True)
        finally:
            table.setUpdatesEnabled(True)

    # ------------------------------------------------------------------
    # 黑名单操作
    # ------------------------------------------------------------------
    def _on_add_user_black(self) -> None:
        uid = self.u_black_uid_edit.text().strip()
        if not uid:
            self.u_black_uid_edit.setFocus()
            return
        uname = self.u_black_name_edit.text().strip() or uid
        self.service.add_user_blacklist(uid, uname)
        self.u_black_uid_edit.clear()
        self.u_black_name_edit.clear()
        self.refresh_all()
        self.blacklistChanged.emit()

    def _on_remove_user_black(self) -> None:
        row = self.user_black_table.currentRow()
        if row < 0:
            return
        cell = self.user_black_table.item(row, 0)
        uid = cell.text().strip() if cell is not None else ""
        if not uid:
            return
        self.service.remove_user_blacklist(uid)
        self.refresh_all()
        self.blacklistChanged.emit()

    def _on_add_song_black(self) -> None:
        sid = self.s_black_sid_edit.text().strip()
        if not sid:
            self.s_black_sid_edit.setFocus()
            return
        sname = self.s_black_name_edit.text().strip() or sid
        self.service.add_song_blacklist(sid, sname)
        self.s_black_sid_edit.clear()
        self.s_black_name_edit.clear()
        self.refresh_all()
        self.blacklistChanged.emit()

    def _on_remove_song_black(self) -> None:
        row = self.song_black_table.currentRow()
        if row < 0:
            return
        cell = self.song_black_table.item(row, 0)
        sid = cell.text().strip() if cell is not None else ""
        if not sid:
            return
        self.service.remove_song_blacklist(sid)
        self.refresh_all()
        self.blacklistChanged.emit()

    def _on_add_selected_user(self) -> None:
        row = self.history_user_table.currentRow()
        if row < 0:
            return
        uid_cell = self.history_user_table.item(row, 0)
        name_cell = self.history_user_table.item(row, 1)
        uid = uid_cell.text().strip() if uid_cell is not None else ""
        if not uid:
            return
        uname = name_cell.text().strip() if name_cell is not None else ""
        self.service.add_user_blacklist(uid, uname)
        self.refresh_all()
        self.blacklistChanged.emit()

    def _on_add_selected_song(self) -> None:
        row = self.history_song_table.currentRow()
        if row < 0:
            return
        sid_cell = self.history_song_table.item(row, 0)
        name_cell = self.history_song_table.item(row, 1)
        sid = sid_cell.text().strip() if sid_cell is not None else ""
        if not sid:
            return
        sname = name_cell.text().strip() if name_cell is not None else ""
        self.service.add_song_blacklist(sid, sname)
        self.refresh_all()
        self.blacklistChanged.emit()


class ObsOverlayPage(QWidget):
    obsRestartRequested = Signal()

    def __init__(
        self,
        service: Any,
        url_provider: Callable[[], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.store = getattr(service, "store", None)
        self._url_provider = url_provider if callable(url_provider) else None
        self.setObjectName("obsOverlayPage")
        self.setProperty("page", True)

        self._build_ui()
        self._connect_signals()
        self._refresh_initial_url()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        card, layout = make_card("OBS 浏览器源叠加层")

        self.enabled_check = QCheckBox("启用 OBS 浏览器源叠加层服务")
        self.enabled_check.setChecked(True)
        layout.addWidget(self.enabled_check)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        self.port_spin = QSpinBox()
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setGroupSeparatorShown(False)
        self.port_spin.setValue(8000)
        self.port_spin.setToolTip("OBS 叠加层服务监听端口（1024-65535）")

        self.max_items_spin = QSpinBox()
        self.max_items_spin.setRange(1, 20)
        self.max_items_spin.setValue(8)
        self.max_items_spin.setToolTip("叠加层最多显示的等待队列条数（1-20）")

        self.url_edit = QLineEdit()
        self.url_edit.setReadOnly(True)
        self.url_edit.setPlaceholderText("http://127.0.0.1:8000/overlay")

        self.danmaku_url_edit = QLineEdit()
        self.danmaku_url_edit.setReadOnly(True)
        self.danmaku_url_edit.setPlaceholderText("http://127.0.0.1:8000/danmaku")
        self.danmaku_copy_btn = QPushButton("复制弹幕源地址")
        self.danmaku_preview_btn = QPushButton("预览弹幕源")

        grid.addWidget(QLabel("监听端口"), 0, 0)
        grid.addWidget(self.port_spin, 0, 1)
        grid.addWidget(QLabel("最大显示条数"), 0, 2)
        grid.addWidget(self.max_items_spin, 0, 3)
        grid.addWidget(QLabel("叠加层地址"), 1, 0)
        grid.addWidget(self.url_edit, 1, 1, 1, 3)
        grid.addWidget(QLabel("弹幕姬网页源"), 2, 0)
        grid.addWidget(self.danmaku_url_edit, 2, 1)
        dm_btn_row = QHBoxLayout()
        dm_btn_row.addWidget(self.danmaku_copy_btn)
        dm_btn_row.addWidget(self.danmaku_preview_btn)
        grid.addLayout(dm_btn_row, 2, 2, 1, 2)

        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        self.copy_btn = QPushButton("复制地址")
        self.preview_btn = QPushButton("在浏览器中预览")
        self.apply_btn = _mark_primary(QPushButton("应用并重启服务"))
        self.restart_btn = self.apply_btn
        button_row.addWidget(self.copy_btn)
        button_row.addWidget(self.preview_btn)
        button_row.addStretch(1)
        button_row.addWidget(self.apply_btn)
        grid.addLayout(button_row, 3, 0, 1, 4)

        layout.addLayout(grid)

        self.save_status_label = QLabel("")
        self.save_status_label.setObjectName("statusLabel")
        self.save_status_label.setWordWrap(True)
        layout.addWidget(self.save_status_label)

        root.addWidget(card)
        root.addStretch(1)

    def _connect_signals(self) -> None:
        self.copy_btn.clicked.connect(self._on_copy_url)
        self.preview_btn.clicked.connect(self._on_preview_url)
        self.apply_btn.clicked.connect(self.save_settings)
        self.danmaku_copy_btn.clicked.connect(self._on_copy_danmaku_url)
        self.danmaku_preview_btn.clicked.connect(self._on_preview_danmaku_url)

    def _danmaku_url_from_overlay(self) -> str:
        base = self.url_edit.text().strip()
        if base.endswith("/overlay"):
            return base[: -len("/overlay")] + "/danmaku"
        return base.rstrip("/") + "/danmaku"

    def _on_copy_danmaku_url(self) -> None:
        url = self.danmaku_url_edit.text().strip() or self._danmaku_url_from_overlay()
        QApplication.clipboard().setText(url)
        self.save_status_label.setText("已复制弹幕姬网页源地址。")

    def _on_preview_danmaku_url(self) -> None:
        url = self.danmaku_url_edit.text().strip() or self._danmaku_url_from_overlay()
        if url:
            QDesktopServices.openUrl(QUrl(url))

    # ------------------------------------------------------------------
    # 业务槽函数
    # ------------------------------------------------------------------
    def _on_copy_url(self) -> None:
        url = self.url_edit.text().strip()
        QApplication.clipboard().setText(url)
        self.save_status_label.setText("已复制叠加层地址到剪贴板。")

    def _on_preview_url(self) -> None:
        url = self.url_edit.text().strip()
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _refresh_initial_url(self) -> None:
        url = ""
        if self._url_provider is not None:
            try:
                url = str(self._url_provider() or "")
            except Exception:
                url = ""
        if not url:
            for method_name in ("obs_overlay_url", "overlay_url"):
                getter = getattr(self.service, method_name, None)
                if callable(getter):
                    try:
                        url = str(getter() or "")
                    except Exception:
                        url = ""
                    if url:
                        break
        if not url:
            config = getattr(self.service, "config", None)
            host = str(getattr(config, "obs_host", "127.0.0.1") or "127.0.0.1")
            port = int(getattr(config, "obs_port", 8000) or 8000)
            url = f"http://{host}:{port}/overlay"
        self.set_url(url)

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------
    def load_from_config(self, cfg: AppConfig) -> None:
        self.enabled_check.setChecked(bool(getattr(cfg, "obs_enabled", True)))
        self.port_spin.setValue(int(getattr(cfg, "obs_port", 8000) or 8000))
        self.max_items_spin.setValue(
            int(getattr(cfg, "overlay_max_items", 8) or 8)
        )

    def set_url(self, url: str) -> None:
        self.url_edit.setText(str(url or "").strip())
        self.url_edit.setCursorPosition(0)
        self.danmaku_url_edit.setText(self._danmaku_url_from_overlay())

    def save_settings(self) -> None:
        enabled = self.enabled_check.isChecked()
        port = self.port_spin.value()
        max_items = self.max_items_spin.value()
        if self.store is not None:
            self.store.update(
                obs_enabled=enabled,
                obs_port=port,
                overlay_max_items=max_items,
            )
        self.save_status_label.setText("设置已保存，正在请求重启叠加层服务…")
        self.obsRestartRequested.emit()

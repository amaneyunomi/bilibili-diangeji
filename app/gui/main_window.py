from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import QObject, Qt, QThreadPool, QRunnable, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QSlider,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QCheckBox,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.config import ConfigStore
from app.core.service import OrderSongService
from app.models import DanmakuMessage, OrderItem


class _TaskSignals(QObject):
    finished = Signal(object, object)


class _WorkerTask(QRunnable):
    def __init__(self, fn, *args, **kwargs) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.signals = _TaskSignals()

    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
            self.signals.finished.emit(result, None)
        except Exception as exc:
            self.signals.finished.emit(None, exc)


def fmt_time(seconds: float) -> str:
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class MainWindow(QMainWindow):
    def __init__(self, store: ConfigStore | None = None, service: OrderSongService | None = None) -> None:
        super().__init__()
        self._closing = False
        self._service_started = False
        self._cover_cache: dict[str, QPixmap] = {}
        self._cover_loading: set[str] = set()
        self._queue_signature = ""
        self._pool = QThreadPool.globalInstance()
        self._dm_overlay = None

        self.store = store or ConfigStore()
        self.service = service or OrderSongService(store=self.store, parent=self)

        self.setWindowTitle("B站弹幕点歌助手 - 网易云音乐版")
        self.resize(1180, 780)
        self.setMinimumSize(980, 660)

        from app.gui.styles import APP_STYLE

        self.setStyleSheet(APP_STYLE)
        self._build_ui()
        self._connect_signals()
        self._reload_settings_pages()
        self._refresh_login_ui()
        self._refresh_bili_login_ui()

        self._ui_timer = QTimer(self)
        self._ui_timer.setInterval(500)
        self._ui_timer.timeout.connect(self._tick_progress)
        self._ui_timer.start()

        QTimer.singleShot(0, self._start_service_once)
        if bool(getattr(self.store.config, "auto_check_update", True)):
            QTimer.singleShot(3500, self._auto_check_updates)

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # 顶部状态栏
        self.topbar = QFrame()
        self.topbar.setObjectName("topBar")
        top_layout = QHBoxLayout(self.topbar)
        top_layout.setContentsMargins(16, 10, 16, 10)
        top_layout.setSpacing(12)

        self.title_label = QLabel("♪ B站弹幕点歌台")
        self.title_label.setObjectName("appTitle")
        top_layout.addWidget(self.title_label)

        self.danmaku_badge = QLabel("弹幕：未连接")
        self.danmaku_badge.setObjectName("statusBadge")
        self.danmaku_badge.setProperty("state", "off")
        top_layout.addWidget(self.danmaku_badge)

        self.login_badge = QLabel("网易云：未登录")
        self.login_badge.setObjectName("statusBadge")
        self.login_badge.setProperty("state", "warn")
        top_layout.addWidget(self.login_badge)

        self.bili_login_badge = QLabel("B站：未登录")
        self.bili_login_badge.setObjectName("statusBadge")
        self.bili_login_badge.setProperty("state", "warn")
        top_layout.addWidget(self.bili_login_badge)

        top_layout.addStretch(1)

        root_layout.addWidget(self.topbar)

        # 主体：左侧导航 + 右侧页面栈
        body_splitter = QSplitter(Qt.Orientation.Horizontal)
        body_splitter.setChildrenCollapsible(False)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("navList")
        self.nav_list.setFixedWidth(176)
        self.nav_items: list[QListWidgetItem] = []
        for text in ["点歌台", "设置", "弹幕", "关于软件"]:
            item = QListWidgetItem(text)
            self.nav_list.addItem(item)
            self.nav_items.append(item)
        self.nav_list.setCurrentRow(0)
        body_splitter.addWidget(self.nav_list)

        self.stack = QStackedWidget()
        body_splitter.addWidget(self.stack)
        body_splitter.setStretchFactor(1, 1)
        root_layout.addWidget(body_splitter, 1)

        # 0. 点歌台
        self.playback_page = self._build_playback_page()
        self.stack.addWidget(self.playback_page)

        # 1. 设置（聚合 弹幕与规则 / 网易云音乐 / OBS 叠加层 / 黑名单与历史）
        from app.gui.pages import (
            BlacklistHistoryPage,
            DanmakuRulesPage,
            MusicSettingsPage,
            ObsOverlayPage,
        )

        self.music_page = MusicSettingsPage(self.store, self.service.netease, self)
        self.rules_page = DanmakuRulesPage(self.store, self)
        self.blacklist_page = BlacklistHistoryPage(self.service, self)
        self.obs_page = ObsOverlayPage(self.service, self.service.obs_overlay_url, self)

        self.settings_page = QWidget()
        settings_layout = QVBoxLayout(self.settings_page)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        self.settings_tabs = QTabWidget()
        self.settings_tabs.setDocumentMode(True)
        self.settings_tabs.addTab(self.rules_page, "弹幕与规则")
        self.settings_tabs.addTab(self.music_page, "网易云音乐")
        self.settings_tabs.addTab(self.obs_page, "OBS 叠加层")
        self.settings_tabs.addTab(self.blacklist_page, "黑名单与历史")
        settings_layout.addWidget(self.settings_tabs)
        self.stack.addWidget(self.settings_page)

        # 2. 弹幕与日志
        self.logs_page = self._build_logs_page()
        self.stack.addWidget(self.logs_page)

        # 3. 关于软件
        from app.gui.about_page import AboutPage

        self.about_page = AboutPage(self.store, self.service, self)
        self.about_page.updateStarted.connect(self.service.stop)
        self.stack.addWidget(self.about_page)

        self.statusBar().showMessage("就绪")

    def _build_playback_page(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        # 左列：当前播放 + 手动点歌 + 模拟弹幕
        left_col = QVBoxLayout()
        left_col.setSpacing(12)

        now_box = QGroupBox("正在播放")
        now_layout = QVBoxLayout(now_box)
        now_layout.setSpacing(10)

        now_top = QHBoxLayout()
        now_top.setSpacing(14)
        self.cover_label = QLabel("♪")
        self.cover_label.setFixedSize(120, 120)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setObjectName("coverArt")
        now_top.addWidget(self.cover_label)

        info_col = QVBoxLayout()
        info_col.setSpacing(6)
        self.now_name_label = QLabel("暂无播放")
        self.now_name_label.setObjectName("nowPlayingTitle")
        self.now_name_label.setMinimumHeight(28)
        self.now_name_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.now_name_label.setWordWrap(True)
        self.now_artist_label = QLabel("等待弹幕点歌或设置空闲歌单")
        self.now_artist_label.setMinimumHeight(22)
        self.now_artist_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.now_artist_label.setWordWrap(True)
        self.now_orderer_label = QLabel("")
        self.now_orderer_label.setMinimumHeight(20)
        self.now_orderer_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.now_orderer_label.setObjectName("ordererLabel")
        info_col.addWidget(self.now_name_label)
        info_col.addWidget(self.now_artist_label)
        info_col.addWidget(self.now_orderer_label)
        info_col.addStretch(1)
        now_top.addLayout(info_col, 1)
        now_layout.addLayout(now_top)

        prog_row = QHBoxLayout()
        self.pos_label = QLabel("00:00")
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.dur_label = QLabel("00:00")
        prog_row.addWidget(self.pos_label)
        prog_row.addWidget(self.progress_bar, 1)
        prog_row.addWidget(self.dur_label)
        now_layout.addLayout(prog_row)

        btn_row = QHBoxLayout()
        self.pause_btn = QPushButton("暂停")
        self.pause_btn.setObjectName("primaryButton")
        self.pause_btn.clicked.connect(self.service.pause_or_resume)
        self.skip_btn = QPushButton("切下一首")
        self.skip_btn.clicked.connect(self.service.skip_current)
        refresh_idle_btn = QPushButton("重载空闲歌单")
        refresh_idle_btn.clicked.connect(self.service.refresh_idle_playlist)
        btn_row.addWidget(self.pause_btn)
        btn_row.addWidget(self.skip_btn)
        btn_row.addWidget(refresh_idle_btn)
        now_layout.addLayout(btn_row)

        idle_mode_row = QHBoxLayout()
        idle_mode_row.addWidget(QLabel("空闲歌单"))
        self.idle_mode_combo = QComboBox()
        self.idle_mode_combo.addItem("顺序播放", False)
        self.idle_mode_combo.addItem("随机播放", True)
        self.idle_mode_combo.setCurrentIndex(1 if bool(self.store.config.idle_play_random) else 0)
        self.idle_mode_combo.currentIndexChanged.connect(self._on_idle_mode_combo_changed)
        idle_mode_row.addWidget(self.idle_mode_combo, 1)
        now_layout.addLayout(idle_mode_row)

        vol_row = QHBoxLayout()
        vol_row.setSpacing(8)
        self.mute_btn = QPushButton("静音")
        self.mute_btn.setToolTip("点击静音，再次点击恢复之前音量")
        self.mute_btn.clicked.connect(self._on_toggle_mute)
        vol_label = QLabel("音量")
        self.volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.volume_slider.setObjectName("volumeSlider")
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setSingleStep(2)
        self.volume_slider.setPageStep(10)
        self.volume_slider.setValue(int(self.store.config.volume))
        self.volume_slider.setToolTip("拖动调节播放音量（0-100），自动保存，切歌后保持")
        self.volume_value_label = QLabel(f"{self.volume_slider.value()}%")
        self.volume_value_label.setMinimumWidth(42)
        self.volume_value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.volume_value_label.setStyleSheet("font-weight: 600; color: #ec4141;")
        vol_row.addWidget(self.mute_btn)
        vol_row.addWidget(vol_label)
        vol_row.addWidget(self.volume_slider, 1)
        vol_row.addWidget(self.volume_value_label)
        now_layout.addLayout(vol_row)

        left_col.addWidget(now_box)

        # 手动点歌卡片
        manual_box = QGroupBox("主播手动点歌 / 点播B站视频")
        m_layout = QHBoxLayout(manual_box)
        self.manual_input = QLineEdit()
        self.manual_input.setPlaceholderText("必须带前缀：点歌 歌名/ID/链接，或 点播 BV号")
        self.manual_input.returnPressed.connect(self._on_manual_order)
        manual_btn = QPushButton("点歌/点播")
        manual_btn.setObjectName("primaryButton")
        manual_btn.clicked.connect(self._on_manual_order)
        m_layout.addWidget(self.manual_input, 1)
        m_layout.addWidget(manual_btn)
        left_col.addWidget(manual_box)

        # 弹幕测试卡片
        test_box = QGroupBox("模拟弹幕测试")
        t_layout = QVBoxLayout(test_box)
        t_row = QHBoxLayout()
        self.test_name_edit = QLineEdit("测试观众")
        self.test_name_edit.setMaximumWidth(110)
        self.test_msg_edit = QLineEdit("点歌 晴天 周杰伦")
        self.test_msg_edit.setPlaceholderText("例如：点歌起风了 / 点播 BV17x411w7KC / 切歌 / 暂停")
        self.test_msg_edit.setToolTip("例如：点歌起风了 / 点播 BV17x411w7KC / 切歌 / 暂停")
        self.test_msg_edit.returnPressed.connect(self._on_test_danmaku)
        send_test_btn = QPushButton("发送测试弹幕")
        send_test_btn.setObjectName("primaryButton")
        send_test_btn.clicked.connect(self._on_test_danmaku)
        t_row.addWidget(self.test_name_edit)
        t_row.addWidget(self.test_msg_edit, 1)
        t_row.addWidget(send_test_btn)
        t_layout.addLayout(t_row)

        quick_row = QHBoxLayout()
        for cmd in ["点歌 七里香", "点播 BV17x411w7KC", "切歌", "暂停"]:
            qb = QPushButton(cmd)
            qb.clicked.connect(lambda _=False, c=cmd: self._quick_command(c))
            quick_row.addWidget(qb)
        t_layout.addLayout(quick_row)
        left_col.addWidget(test_box)
        left_col.addStretch(1)

        left_container = QWidget()
        left_container.setLayout(left_col)
        left_container.setMinimumWidth(380)
        left_container.setMaximumWidth(470)
        layout.addWidget(left_container)

        # 右列：点歌队列
        queue_box = QGroupBox("点歌等待队列")
        q_layout = QVBoxLayout(queue_box)
        q_top = QHBoxLayout()
        self.queue_count_label = QLabel("共 0 首")
        self.queue_count_label.setStyleSheet("color: #9aa1b5;")
        q_top.addWidget(self.queue_count_label)
        q_top.addStretch(1)
        remove_sel_btn = QPushButton("移除选中")
        remove_sel_btn.clicked.connect(self._remove_selected_queue_item)
        clear_btn = QPushButton("清空队列")
        clear_btn.setObjectName("dangerButton")
        clear_btn.clicked.connect(self.service.clear_queue)
        q_top.addWidget(remove_sel_btn)
        q_top.addWidget(clear_btn)
        q_layout.addLayout(q_top)

        self.queue_table = QTableWidget(0, 4)
        self.queue_table.setHorizontalHeaderLabels(["序号", "歌曲名", "歌手", "点歌人"])
        self.queue_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.queue_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.queue_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.queue_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.queue_table.verticalHeader().setVisible(False)
        self.queue_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.queue_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.queue_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.queue_table.customContextMenuRequested.connect(self._on_queue_context_menu)
        q_layout.addWidget(self.queue_table)
        layout.addWidget(queue_box, 1)
        return page

    def _build_logs_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        btn_row = QHBoxLayout()
        self.connect_danmaku_btn = QPushButton("连接弹幕")
        self.connect_danmaku_btn.setObjectName("primaryButton")
        self.connect_danmaku_btn.clicked.connect(self.service.connect_danmaku)
        self.disconnect_danmaku_btn = QPushButton("断开弹幕")
        self.disconnect_danmaku_btn.clicked.connect(self.service.disconnect_danmaku)
        self.danmaku_detail_label = QLabel("弹幕状态：未连接")
        btn_row.addWidget(self.connect_danmaku_btn)
        btn_row.addWidget(self.disconnect_danmaku_btn)
        btn_row.addWidget(self.danmaku_detail_label, 1)
        self.dm_overlay_test_btn = QPushButton("弹幕预览")
        self.dm_overlay_test_btn.setToolTip("向弹幕姬注入几条示例弹幕（含 SC、礼物、舰长）")
        self.dm_overlay_test_btn.clicked.connect(self._on_dm_demo_clicked)
        self.toggle_dm_overlay_btn = QPushButton("打开桌面弹幕姬")
        self.toggle_dm_overlay_btn.clicked.connect(self._toggle_dm_overlay)
        self.copy_dm_overlay_url_btn = QPushButton("复制弹幕网页源")
        self.copy_dm_overlay_url_btn.clicked.connect(self._copy_danmaku_overlay_url)
        clear_log_btn = QPushButton("清空显示")
        clear_log_btn.clicked.connect(self._clear_danmaku_and_logs)
        btn_row.addWidget(self.dm_overlay_test_btn)
        btn_row.addWidget(self.toggle_dm_overlay_btn)
        btn_row.addWidget(self.copy_dm_overlay_url_btn)
        btn_row.addWidget(clear_log_btn)
        layout.addLayout(btn_row)

        from PySide6.QtWidgets import QColorDialog
        from app.dm_style import DANMAKU_STYLE_CHOICES, config_style_values, style_preset, widget_style_config

        self._dm_style_values = config_style_values(self.store.config)
        style_card = QGroupBox("弹幕样式")
        style_outer = QVBoxLayout(style_card)
        style_row = QHBoxLayout()
        style_row.addWidget(QLabel("样式"))
        self.dm_style_combo = QComboBox()
        for key, label in DANMAKU_STYLE_CHOICES:
            self.dm_style_combo.addItem(label, key)
        idx = self.dm_style_combo.findData(self._dm_style_values["style"])
        self.dm_style_combo.setCurrentIndex(max(0, idx))
        self.dm_style_combo.currentIndexChanged.connect(self._on_dm_style_preset_changed)
        style_row.addWidget(self.dm_style_combo)

        style_row.addWidget(QLabel("字号"))
        self.dm_style_font_spin = QSpinBox()
        self.dm_style_font_spin.setRange(10, 36)
        self.dm_style_font_spin.setValue(self._dm_style_values["font_size"])
        self.dm_style_font_spin.valueChanged.connect(self._apply_dm_style_controls)
        style_row.addWidget(self.dm_style_font_spin)

        self.dm_bg_opacity_label = QLabel("背景浓度")
        style_row.addWidget(self.dm_bg_opacity_label)
        self.dm_bg_opacity_slider = QSlider(Qt.Orientation.Horizontal)
        self.dm_bg_opacity_slider.setRange(0, 100)
        self.dm_bg_opacity_slider.setValue(self._dm_style_values["bg_opacity"])
        self.dm_bg_opacity_slider.setMaximumWidth(110)
        self.dm_bg_opacity_slider.valueChanged.connect(self._apply_dm_style_controls)
        style_row.addWidget(self.dm_bg_opacity_slider)

        self.dm_stroke_check = QCheckBox("黑边描边")
        self.dm_stroke_check.setChecked(self._dm_style_values["stroke"])
        self.dm_stroke_check.toggled.connect(self._apply_dm_style_controls)
        style_row.addWidget(self.dm_stroke_check)
        style_row.addStretch(1)
        style_outer.addLayout(style_row)

        color_row = QHBoxLayout()
        self.dm_name_color_btn = QPushButton()
        self.dm_text_color_btn = QPushButton()
        self.dm_bg_color_btn = QPushButton()
        for btn, key in (
            (self.dm_name_color_btn, "name_color"),
            (self.dm_text_color_btn, "text_color"),
            (self.dm_bg_color_btn, "bg_color"),
        ):
            btn.clicked.connect(lambda _=False, k=key: self._pick_dm_color(k))
            color_row.addWidget(btn)
        self._refresh_dm_color_buttons()
        color_row.addStretch(1)
        style_outer.addLayout(color_row)
        layout.addWidget(style_card)

        splitter = QSplitter(Qt.Orientation.Vertical)
        dm_box = QGroupBox("实时弹幕姬")
        dm_layout = QVBoxLayout(dm_box)
        from app.gui.danmaku_widgets import DanmakuFeedWidget

        self.danmaku_feed = DanmakuFeedWidget(self)
        self.danmaku_feed.set_style_config(widget_style_config(self.store.config))
        if hasattr(self.danmaku_feed, "styleChanged"):
            self.danmaku_feed.styleChanged.connect(self._sync_dm_style_from_external)
        dm_layout.addWidget(self.danmaku_feed)
        splitter.addWidget(dm_box)

        log_box = QGroupBox("运行与点歌通知日志")
        log_layout = QVBoxLayout(log_box)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(1500)
        log_layout.addWidget(self.log_view)
        splitter.addWidget(log_box)
        splitter.setSizes([360, 240])
        layout.addWidget(splitter, 1)
        return page

    # ------------------------------------------------------------------
    # 信号连接
    # ------------------------------------------------------------------
    def _connect_signals(self) -> None:
        self.nav_list.currentRowChanged.connect(self._on_nav_changed)
        self.settings_tabs.currentChanged.connect(self._on_settings_tab_changed)

        svc = self.service
        svc.queueChanged.connect(self._on_queue_changed)
        svc.nowPlayingChanged.connect(self._on_now_playing)
        svc.danmakuStatusChanged.connect(self._on_danmaku_status)
        svc.danmakuFeedReceived.connect(self._on_danmaku_message)
        svc.loginStatusChanged.connect(self._on_login_status)
        svc.biliLoginStatusChanged.connect(self._on_bili_login_status)
        svc.volumeChanged.connect(self._on_volume_changed)
        svc.noticeEmitted.connect(self._on_notice)
        svc.logAppended.connect(self._on_log)
        svc.player.stateChanged.connect(self._on_player_state)

        self.music_page.loginRequested.connect(self.open_qr_login)
        self.music_page.logoutRequested.connect(self.logout_netease)
        self.music_page.settingsSaved.connect(self._on_music_settings_saved)
        self.volume_slider.valueChanged.connect(self._on_volume_slider_changed)

        self.rules_page.connectRequested.connect(self.service.connect_danmaku)
        self.rules_page.disconnectRequested.connect(self.service.disconnect_danmaku)
        self.rules_page.settingsSaved.connect(self._on_rules_saved)
        self.rules_page.biliLoginRequested.connect(self.open_bili_qr_login)
        self.rules_page.biliLogoutRequested.connect(self.logout_bili)

        self.blacklist_page.blacklistChanged.connect(self._on_blacklist_changed)
        self.obs_page.obsRestartRequested.connect(self._on_obs_restart)

    def _on_nav_changed(self, row: int) -> None:
        if 0 <= row < self.stack.count():
            self.stack.setCurrentIndex(row)
        if row == 1:
            self._on_settings_tab_changed(self.settings_tabs.currentIndex())

    def _on_settings_tab_changed(self, index: int) -> None:
        widget = self.settings_tabs.widget(index)
        if widget is self.blacklist_page:
            try:
                self.blacklist_page.refresh_all()
            except Exception:
                pass
        elif widget is self.obs_page:
            self._update_obs_url_display()

    def _auto_check_updates(self) -> None:
        if self._closing:
            return
        self.about_page.check_for_updates(manual=False)

    def _start_service_once(self) -> None:
        if self._service_started or self._closing:
            return
        self._service_started = True
        try:
            self.service.start()
        except Exception as exc:
            self._append_log_line(f"[错误] 启动服务失败: {exc}")
        try:
            self.volume_slider.blockSignals(True)
            self.volume_slider.setValue(int(self.store.config.volume))
            self.volume_slider.blockSignals(False)
            self._update_mute_button_text(self.volume_slider.value())
        except Exception:
            pass
        self._update_obs_url_display()
        QTimer.singleShot(1500, self._update_obs_url_display)
        QTimer.singleShot(3500, self._update_obs_url_display)

    # ------------------------------------------------------------------
    # 回调更新
    # ------------------------------------------------------------------
    def _reload_settings_pages(self) -> None:
        cfg = self.store.config
        self.music_page.load_from_config(cfg)
        self.rules_page.load_from_config(cfg)
        self.obs_page.load_from_config(cfg)
        if hasattr(self, "idle_mode_combo"):
            self.idle_mode_combo.blockSignals(True)
            self.idle_mode_combo.setCurrentIndex(1 if bool(cfg.idle_play_random) else 0)
            self.idle_mode_combo.blockSignals(False)
        self.obs_page.set_url(self.service.obs_overlay_url() if self.service._obs else "")

    def _update_obs_url_display(self) -> None:
        if self._closing:
            return
        try:
            url = self.service.obs_overlay_url() if self.service._obs is not None else ""
            if url:
                self.obs_page.set_url(url)
        except Exception:
            pass

    def copy_obs_url(self) -> None:
        self._update_obs_url_display()
        url = self.obs_page.url_edit.text().strip() or self.service.obs_overlay_url()
        QGuiApplication.clipboard().setText(url)
        self.statusBar().showMessage(f"已复制 OBS 浏览器源地址：{url}", 5000)
        self._append_log_line(f"已复制 OBS 叠加层地址: {url}")

    def open_overlay_in_browser(self) -> None:
        self._update_obs_url_display()
        url = self.obs_page.url_edit.text().strip() or self.service.obs_overlay_url()
        if not url:
            self.service.restart_obs()
            self._update_obs_url_display()
            url = self.obs_page.url_edit.text().strip() or self.service.obs_overlay_url()
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _on_queue_changed(self, items: list[OrderItem]) -> None:
        self.queue_count_label.setText(f"共 {len(items)} 首待播")
        sig = [(it.order_id, it.song.sid, it.uname) for it in items]
        if sig == self._queue_signature:
            return
        self._queue_signature = sig
        scroll_val = self.queue_table.verticalScrollBar().value()
        self.queue_table.setRowCount(len(items))
        for row, it in enumerate(items):
            no_item = QTableWidgetItem(str(row + 1))
            no_item.setData(Qt.ItemDataRole.UserRole, it.order_id)
            no_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            tag = "[B站视频] " if it.song.platform == "bili" else ("♫ " if it.is_idle else "")
            name_item = QTableWidgetItem(tag + it.song.name)
            artist_item = QTableWidgetItem(it.song.artist)
            user_item = QTableWidgetItem("空闲歌单" if it.is_idle else it.uname)
            self.queue_table.setItem(row, 0, no_item)
            self.queue_table.setItem(row, 1, name_item)
            self.queue_table.setItem(row, 2, artist_item)
            self.queue_table.setItem(row, 3, user_item)
        self.queue_table.verticalScrollBar().setValue(scroll_val)

    def _on_now_playing(self, item: OrderItem | None) -> None:
        if item is None:
            self.now_name_label.setText("暂无播放")
            self.now_artist_label.setText("等待弹幕点歌或设置空闲歌单")
            self.now_orderer_label.setText("")
            self.cover_label.setText("♪")
            self.cover_label.setPixmap(QPixmap())
            self.progress_bar.setValue(0)
            self.pos_label.setText("00:00")
            self.dur_label.setText("00:00")
            self.pause_btn.setText("暂停")
            return

        self.now_name_label.setText(item.song.name)
        self.now_artist_label.setText(f"{item.song.artist}" + (f"  ·  {item.song.album}" if item.song.album else ""))
        self.now_orderer_label.setText("来自空闲歌单自动播放" if item.is_idle else f"点歌人：{item.uname}")
        self.dur_label.setText(fmt_time(item.song.duration))
        self.pause_btn.setText("继续" if self.service.player.is_paused() else "暂停")
        self._load_cover(item.song.cover_url)

    def _load_cover(self, url: str) -> None:
        if not url:
            self.cover_label.setPixmap(QPixmap())
            self.cover_label.setText("♪")
            return
        cached = self._cover_cache.get(url)
        if cached is not None and not cached.isNull():
            self.cover_label.setText("")
            self.cover_label.setPixmap(cached.scaled(116, 116, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            return
        if url in self._cover_loading:
            return
        self._cover_loading.add(url)

        import requests

        def fetch() -> bytes | None:
            try:
                r = requests.get(url, timeout=8, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"})
                if r.status_code == 200:
                    return r.content
            except Exception:
                pass
            return None

        task = _WorkerTask(fetch)

        def done(result: object, error: object) -> None:
            self._cover_loading.discard(url)
            if self._closing or not isinstance(result, (bytes, bytearray)):
                return
            pm = QPixmap()
            pm.loadFromData(bytes(result))
            if not pm.isNull():
                self._cover_cache[url] = pm
                try:
                    self.cover_label.setText("")
                    self.cover_label.setPixmap(pm.scaled(116, 116, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                except RuntimeError:
                    pass

        task.signals.finished.connect(done)
        self._cover_task_refs = getattr(self, "_cover_task_refs", [])
        self._cover_task_refs.append(task)
        task.signals.finished.connect(lambda *_: self._cleanup_task(task))
        self._pool.start(task)

    def _cleanup_task(self, task) -> None:
        for attr in ("_cover_task_refs", "_logout_tasks"):
            lst = getattr(self, attr, None)
            if lst and task in lst:
                try:
                    lst.remove(task)
                except ValueError:
                    pass

    def _tick_progress(self) -> None:
        if self._closing:
            return
        player = self.service.player
        pos = player.position_sec()
        dur = player.duration_sec() or (self.service.current_item.song.duration if self.service.current_item else 0)
        self.pos_label.setText(fmt_time(pos))
        self.dur_label.setText(fmt_time(dur))
        if dur > 0:
            self.progress_bar.setValue(max(0, min(1000, int(pos / dur * 1000))))
        else:
            self.progress_bar.setValue(0)

    def _on_player_state(self, playing: bool, paused: bool) -> None:
        self.pause_btn.setText("继续" if paused else "暂停")

    def _on_danmaku_status(self, state: str, detail: str) -> None:
        mapping = {
            "connected": ("弹幕：已连接", "on", "#2bd576"),
            "connecting": ("弹幕：连接中", "warn", "#f5a623"),
            "reconnecting": ("弹幕：重连中", "warn", "#f5a623"),
            "disconnected": ("弹幕：未连接", "off", "#9aa1b5"),
            "error": ("弹幕：异常", "off", "#ff5a5f"),
        }
        label, prop, color = mapping.get(state, (f"弹幕：{state}", "off", "#9aa1b5"))
        self.danmaku_badge.setText(label)
        self.danmaku_badge.setProperty("state", prop)
        self.danmaku_badge.style().unpolish(self.danmaku_badge)
        self.danmaku_badge.style().polish(self.danmaku_badge)
        self.danmaku_detail_label.setText(f"弹幕状态：{label} — {detail}")
        if hasattr(self.rules_page, "status_label"):
            self.rules_page.status_label.setText(f"当前状态：{label} ({detail})")
        self.statusBar().showMessage(detail or label, 4000)

    def _on_danmaku_message(self, msg: DanmakuMessage) -> None:
        if hasattr(self, "danmaku_feed"):
            self.danmaku_feed.append_message(msg)
        if self._dm_overlay is not None and self._dm_overlay.isVisible():
            self._dm_overlay.append_message(msg)

    def _clear_danmaku_and_logs(self) -> None:
        if hasattr(self, "danmaku_feed"):
            self.danmaku_feed.clear_feed()
        self.log_view.clear()
        if self._dm_overlay is not None:
            self._dm_overlay.clear_messages()

    def _dm_demo_messages(self) -> list[DanmakuMessage]:
        m1 = DanmakuMessage(uid="1001", uname="初音未来粉丝", msg="点歌 ヘルプミー", medal_name="未来", medal_level=21)
        m2 = DanmakuMessage(uid="1002", uname="船长阿伟", msg="主播晚上好！", is_admin=True, is_room_admin=True, guard_level=3)
        m3 = DanmakuMessage(uid="1003", uname="老板大气", msg="点首《フィクションブルー》", kind="super_chat", price=50.0, guard_level=2)
        m4 = DanmakuMessage(uid="1004", uname="打call小分队", msg="", kind="gift", gift_name="打CALL", gift_num=12, price=1.2)
        m5 = DanmakuMessage(uid="1005", uname="新朋友", msg="进入直播间", kind="enter")
        return [m1, m2, m3, m4, m5]

    def _pick_dm_color(self, key: str) -> None:
        from PySide6.QtWidgets import QColorDialog
        from PySide6.QtGui import QColor
        initial = QColor(self._dm_style_values[key])
        chosen = QColorDialog.getColor(initial, self, "选择颜色")
        if chosen.isValid():
            self._dm_style_values[key] = chosen.name().lower()
            self._refresh_dm_color_buttons()
            self._save_dm_style()

    def _refresh_dm_color_buttons(self) -> None:
        for btn, label, key in (
            (self.dm_name_color_btn, "昵称颜色", "name_color"),
            (self.dm_text_color_btn, "文字颜色", "text_color"),
            (self.dm_bg_color_btn, "背景颜色", "bg_color"),
        ):
            color = self._dm_style_values.get(key, "#ffffff")
            btn.setText(f"{label} ({color})")
            btn.setStyleSheet(f"border-left: 16px solid {color};")

    def _on_dm_style_preset_changed(self, index: int) -> None:
        from app.dm_style import style_preset
        key = self.dm_style_combo.itemData(index)
        preset = style_preset(key)
        self._dm_style_values.update(preset)
        self.dm_style_font_spin.blockSignals(True)
        self.dm_bg_opacity_slider.blockSignals(True)
        self.dm_stroke_check.blockSignals(True)
        self.dm_style_font_spin.setValue(self._dm_style_values["font_size"])
        self.dm_bg_opacity_slider.setValue(self._dm_style_values["bg_opacity"])
        self.dm_stroke_check.setChecked(bool(self._dm_style_values["stroke"]))
        self.dm_style_font_spin.blockSignals(False)
        self.dm_bg_opacity_slider.blockSignals(False)
        self.dm_stroke_check.blockSignals(False)
        self._refresh_dm_color_buttons()
        self._save_dm_style()

    def _apply_dm_style_controls(self, *_args) -> None:
        style_key = self.dm_style_combo.currentData() or "classic"
        self._dm_style_values.update(
            style=style_key,
            font_size=int(self.dm_style_font_spin.value()),
            bg_opacity=int(self.dm_bg_opacity_slider.value()),
            stroke=bool(self.dm_stroke_check.isChecked()),
        )
        self._save_dm_style()

    def _sync_dm_style_from_external(self, values: dict) -> None:
        if not isinstance(values, dict):
            return
        style_key = str(values.get("style") or self.dm_style_combo.currentData() or "classic")
        font_size = int(values.get("font_size", self.dm_style_font_spin.value()))
        stroke = bool(values.get("stroke", self.dm_stroke_check.isChecked()))
        raw_bg = values.get("bg_opacity", self.dm_bg_opacity_slider.value())
        bg_opacity = int(float(raw_bg) * 100) if isinstance(raw_bg, float) and raw_bg <= 1.0 else int(raw_bg)
        idx = self.dm_style_combo.findData(style_key)
        for widget in (self.dm_style_combo, self.dm_style_font_spin, self.dm_bg_opacity_slider, self.dm_stroke_check):
            widget.blockSignals(True)
        if idx >= 0:
            self.dm_style_combo.setCurrentIndex(idx)
        self.dm_style_font_spin.setValue(font_size)
        self.dm_bg_opacity_slider.setValue(max(0, min(100, bg_opacity)))
        self.dm_stroke_check.setChecked(stroke)
        for widget in (self.dm_style_combo, self.dm_style_font_spin, self.dm_bg_opacity_slider, self.dm_stroke_check):
            widget.blockSignals(False)
        self._dm_style_values.update(style=style_key, font_size=font_size, bg_opacity=max(0, min(100, bg_opacity)), stroke=stroke)
        self._save_dm_style()

    def _save_dm_style(self) -> None:
        from app.dm_style import widget_style_config
        v = self._dm_style_values
        self.store.update(
            dm_style=v["style"],
            dm_font_size=int(v["font_size"]),
            dm_name_color=v["name_color"],
            dm_text_color=v["text_color"],
            dm_bg_color=v["bg_color"],
            dm_bg_opacity=int(v["bg_opacity"]),
            dm_stroke=bool(v["stroke"]),
        )
        wcfg = widget_style_config(self.store.config)
        if hasattr(self, "danmaku_feed"):
            self.danmaku_feed.set_style_config(wcfg)
        if self._dm_overlay is not None:
            self._dm_overlay.set_style_config(wcfg)
        if hasattr(self, "obs_page"):
            from app.dm_style import build_danmaku_obs_url
            base = self.service.obs_overlay_url() if self.service._obs else self.obs_page.url_edit.text().strip()
            self.obs_page.danmaku_url_edit.setText(build_danmaku_obs_url(base, self.store.config))
        self.statusBar().showMessage("弹幕样式已应用（OBS 弹幕网页源请使用最新复制地址并刷新）", 4000)

    def _on_dm_demo_clicked(self) -> None:
        for msg in self._dm_demo_messages():
            self.service.danmakuFeedReceived.emit(msg)

    def _toggle_dm_overlay(self) -> None:
        from app.gui.danmaku_widgets import DanmakuOverlayWindow

        from app.dm_style import widget_style_config
        if self._dm_overlay is None:
            self._dm_overlay = DanmakuOverlayWindow(None)
            self._dm_overlay.closed.connect(self._on_dm_overlay_closed)
            if hasattr(self._dm_overlay, "styleChanged"):
                self._dm_overlay.styleChanged.connect(self._sync_dm_style_from_external)
        self._dm_overlay.set_style_config(widget_style_config(self.store.config))
        if self._dm_overlay.isVisible():
            self._dm_overlay.hide()
            self.toggle_dm_overlay_btn.setText("打开桌面弹幕姬")
        else:
            self._dm_overlay.set_click_through(False)
            self._dm_overlay.show()
            self._dm_overlay.raise_()
            self.toggle_dm_overlay_btn.setText("关闭桌面弹幕姬")
            self._dm_overlay.add_test_messages()

    def _on_dm_overlay_closed(self) -> None:
        if hasattr(self, "toggle_dm_overlay_btn"):
            self.toggle_dm_overlay_btn.setText("打开桌面弹幕姬")

    def _copy_danmaku_overlay_url(self) -> None:
        try:
            base = self.service.obs_overlay_url()
        except Exception:
            base = ""
        if not base:
            base = f"http://{self.store.config.obs_host}:{self.store.config.obs_port}/overlay"
        from app.dm_style import build_danmaku_obs_url
        url = build_danmaku_obs_url(base, self.store.config)
        QGuiApplication.clipboard().setText(url)
        self.statusBar().showMessage(f"已复制弹幕姬网页源地址：{url}", 5000)

    def _on_login_status(self, payload: dict) -> None:
        self._refresh_login_ui(payload)

    def _refresh_login_ui(self, payload: dict | None = None) -> None:
        if payload is None:
            payload = {"logged_in": False}
        logged = bool(payload.get("user_id") or payload.get("logged_in"))
        nick = payload.get("nickname") or ""
        user_data = payload if payload.get("user_id") else (self._account_dict() if logged else None)
        if logged and user_data:
            self.login_badge.setText(f"网易云：{user_data.get('nickname', nick) or '已登录'}")
            self.login_badge.setProperty("state", "on")
            self.music_page.set_account(user_data)
        else:
            self.login_badge.setText("网易云：未登录")
            self.login_badge.setProperty("state", "warn")
            self.music_page.set_account(None)
        for w in (self.login_badge,):
            w.style().unpolish(w)
            w.style().polish(w)

    def _account_dict(self) -> dict | None:
        acc = getattr(self.service, "_account", None)
        if isinstance(acc, dict) and acc.get("nickname"):
            return acc
        return {"user_id": self.service.netease_account_id(), "nickname": "网易云用户"} if hasattr(self.service.netease, "netease_account_id") else ({"user_id": "1", "nickname": "已登录用户"} if self.service.is_logged_in() else None)

    def _on_notice(self, text: str, level: str) -> None:
        self._append_log_line(f"[{level.upper()}] {text}")
        self.statusBar().showMessage(text, 6000)

    def _on_log(self, line: str) -> None:
        self._append_log_line(line)

    def _append_log_line(self, line: str) -> None:
        if hasattr(self, "log_view") and self.log_view is not None:
            self.log_view.appendPlainText(line)

    # ------------------------------------------------------------------
    # 交互动作
    # ------------------------------------------------------------------
    def _on_manual_order(self) -> None:
        text = self.manual_input.text().strip()
        if text:
            self.service.manual_order(text)
            self.manual_input.clear()
            self.statusBar().showMessage(f"正在处理点歌/点播请求：{text}", 4000)

    def _on_volume_slider_changed(self, value: int) -> None:
        self._volume_before_mute = value if value > 0 else getattr(self, "_volume_before_mute", 80)
        applied = self.service.set_volume(value)
        if self.volume_slider.value() != applied:
            self.volume_slider.blockSignals(True)
            self.volume_slider.setValue(applied)
            self.volume_slider.blockSignals(False)
        self.volume_value_label.setText(f"{applied}%")
        self._update_mute_button_text(applied)

    def _on_volume_changed(self, value: int) -> None:
        if self.volume_slider.value() != value:
            self.volume_slider.blockSignals(True)
            self.volume_slider.setValue(value)
            self.volume_slider.blockSignals(False)
        self.volume_value_label.setText(f"{value}%")
        self._update_mute_button_text(value)

    def _on_toggle_mute(self) -> None:
        current = self.volume_slider.value()
        if current > 0:
            self._volume_before_mute = current
            self.service.set_volume(0)
        else:
            restore = getattr(self, "_volume_before_mute", 80) or 80
            self.service.set_volume(max(1, min(100, int(restore))))
        self._update_mute_button_text(self.service.get_volume())

    def _update_mute_button_text(self, value: int) -> None:
        if not hasattr(self, "mute_btn"):
            return
        self.mute_btn.setText("取消静音" if value <= 0 else "静音")

    def _on_test_danmaku(self) -> None:
        msg_text = self.test_msg_edit.text().strip()
        if not msg_text:
            return
        uname = self.test_name_edit.text().strip() or "测试观众"
        uid = "test_" + str(abs(hash(uname)) % 100000)
        msg = DanmakuMessage(uid=uid, uname=uname, msg=msg_text)
        self.service._on_bili_message(msg)

    def _quick_command(self, command: str) -> None:
        self.test_msg_edit.setText(command)
        self._on_test_danmaku()

    def _remove_selected_queue_item(self) -> None:
        row = self.queue_table.currentRow()
        if row < 0:
            return
        item = self.queue_table.item(row, 0)
        if item is not None:
            order_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if order_id:
                self.service.remove_queue_item(order_id)

    def _on_queue_context_menu(self, pos) -> None:
        row = self.queue_table.rowAt(pos.y())
        if row < 0:
            return
        item = self.queue_table.item(row, 0)
        if item is None:
            return
        order_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
        target: OrderItem | None = next(
            (it for it in self.service.order_queue.snapshot() if it.order_id == order_id), None
        )
        if target is None:
            return
        menu = QMenu(self)
        act_remove = menu.addAction("移除这首歌")
        act_black_user = menu.addAction(f"将「{target.uname}」加入用户黑名单") if not target.is_idle else None
        act_black_song = menu.addAction(f"将《{target.song.name}》加入歌曲黑名单")
        chosen = menu.exec(self.queue_table.viewport().mapToGlobal(pos))
        if chosen == act_remove:
            self.service.remove_queue_item(order_id)
        elif act_black_user is not None and chosen == act_black_user:
            self.service.add_user_blacklist(target.uid, target.uname)
            self.blacklist_page.refresh_all()
            self.statusBar().showMessage(f"已将 {target.uname} 加入黑名单", 4000)
        elif chosen == act_black_song:
            self.service.add_song_blacklist(target.song.sid, target.song.name)
            self.blacklist_page.refresh_all()
            self.statusBar().showMessage(f"已将《{target.song.name}》加入黑名单", 4000)

    def _on_music_settings_saved(self) -> None:
        self.service.refresh_idle_playlist()
        self.statusBar().showMessage("网易云设置已保存", 4000)

    def _on_idle_mode_combo_changed(self, index: int) -> None:
        enabled = bool(self.idle_mode_combo.itemData(index))
        if bool(self.store.config.idle_play_random) != enabled:
            self.store.update(idle_play_random=enabled)
        self._on_idle_random_changed(enabled)

    def _on_idle_random_changed(self, enabled: bool) -> None:
        mode_text = "随机播放" if enabled else "顺序播放"
        self.statusBar().showMessage(f"空闲歌单已切换为{mode_text}", 4000)
        reload_fn = getattr(self.service, "reload_idle_if_idle_playing", None)
        if callable(reload_fn):
            reload_fn()

    def _on_rules_saved(self) -> None:
        self._reload_settings_pages()
        cfg = self.store.config
        self.test_msg_edit.setToolTip(
            f"指令：{cfg.command_order} 歌名/ID/链接｜"
            f"{getattr(cfg, 'command_bili_video', '点播')} BV号｜"
            f"{cfg.command_skip}｜{cfg.command_pause}/{cfg.command_resume}"
        )
        self.statusBar().showMessage("弹幕与点歌规则已保存", 4000)

    def _on_bili_login_status(self, payload: dict) -> None:
        self._refresh_bili_login_ui(payload)

    def _refresh_bili_login_ui(self, payload: dict | None = None) -> None:
        if payload is None:
            account = getattr(self.service, "_bili_account", None)
            if isinstance(account, dict) and account.get("user_id"):
                payload = account
            else:
                payload = {"logged_in": False}
        logged = bool(payload.get("user_id") or payload.get("logged_in"))
        if logged:
            nick = payload.get("nickname") or "已登录"
            self.bili_login_badge.setText(f"B站：{nick}")
            self.bili_login_badge.setProperty("state", "on")
            self.rules_page.set_bili_account(payload)
        else:
            self.bili_login_badge.setText("B站：未登录")
            self.bili_login_badge.setProperty("state", "warn")
            self.rules_page.set_bili_account(None)
        self.bili_login_badge.style().unpolish(self.bili_login_badge)
        self.bili_login_badge.style().polish(self.bili_login_badge)

    def _on_blacklist_changed(self) -> None:
        self.statusBar().showMessage("黑名单已更新", 3000)

    def _on_obs_restart(self) -> None:
        self.service.restart_obs()
        self._update_obs_url_display()
        self.statusBar().showMessage("OBS 服务已按新配置重启", 4000)

    # ------------------------------------------------------------------
    # 扫码登录与退出
    # ------------------------------------------------------------------
    def open_qr_login(self) -> None:
        from app.gui.qr_dialog import QrLoginDialog

        dlg = QrLoginDialog(self.service.netease, self)
        dlg.loginSucceeded.connect(self._on_qr_success)
        dlg.exec()

    def _on_qr_success(self, user: dict) -> None:
        self._on_login_status(user or {"logged_in": True})
        self.service._check_login_async()
        self.service.refresh_idle_playlist()
        self.statusBar().showMessage("网易云扫码登录成功！", 6000)

    def open_bili_qr_login(self) -> None:
        from app.gui.bili_qr_dialog import BiliQrLoginDialog

        dlg = BiliQrLoginDialog(self.service.bili_login, self)
        dlg.loginSucceeded.connect(self._on_bili_qr_success)
        dlg.exec()

    def _on_bili_qr_success(self, user: dict) -> None:
        self._on_bili_login_status(user or {"logged_in": True})
        self.service.notify_bili_login_changed(user)
        self.statusBar().showMessage("B站扫码登录成功！", 6000)
        if self.store.config.danmaku_mode != "open" and not self.service.danmaku_connected():
            self.rules_page.save_to_store()
            self.service.connect_danmaku()
            QTimer.singleShot(3000, self._sync_auto_room_id)

    def _sync_auto_room_id(self) -> None:
        room = str(self.store.config.bili_live_room_id or "")
        edit = self.rules_page.room_id_edit
        if room and not edit.hasFocus() and not edit.text().strip():
            edit.setText(room)

    def logout_bili(self) -> None:
        reply = QMessageBox.question(
            self,
            "退出B站登录",
            "确定要退出当前 B 站账号吗？退出后将无法使用扫码登录态接收弹幕。",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        def worker() -> None:
            try:
                self.service.bili_login.logout()
            except Exception:
                pass

        task = _WorkerTask(worker)
        task.signals.finished.connect(
            lambda *_: QTimer.singleShot(0, lambda: self.service.notify_bili_login_changed(None))
        )
        if not hasattr(self, "_logout_tasks"):
            self._logout_tasks = []
        self._logout_tasks.append(task)
        self._pool.start(task)
        self.bili_login_badge.setText("B站：退出中...")

    def logout_netease(self) -> None:
        reply = QMessageBox.question(
            self,
            "退出网易云登录",
            "确定要退出当前网易云账号吗？退出后部分 VIP 或高音质歌曲可能无法播放。",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        def worker() -> None:
            try:
                self.service.netease.logout()
            except Exception:
                pass

        task = _WorkerTask(worker)
        task.signals.finished.connect(lambda *_: QTimer.singleShot(0, lambda: self.service._check_login_async()))
        if not hasattr(self, "_logout_tasks"):
            self._logout_tasks = []
        self._logout_tasks.append(task)
        self._pool.start(task)
        self.login_badge.setText("网易云：退出中...")

    # ------------------------------------------------------------------
    # 关闭清理
    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:
        if self._closing:
            event.accept()
            return
        self._closing = True
        try:
            self._ui_timer.stop()
        except Exception:
            pass
        try:
            self.about_page.shutdown()
        except Exception:
            pass
        try:
            if self._dm_overlay is not None:
                self._dm_overlay.close()
                self._dm_overlay = None
        except Exception:
            pass
        try:
            self.service.stop()
        except Exception:
            pass
        event.accept()

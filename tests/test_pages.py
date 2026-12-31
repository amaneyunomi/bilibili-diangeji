from __future__ import annotations

from types import SimpleNamespace

from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from app.config import AppConfig, ConfigStore
from app.gui.pages import (
    BlacklistHistoryPage,
    DanmakuRulesPage,
    MusicSettingsPage,
    ObsOverlayPage,
)
from app.gui.styles import APP_STYLE, make_card


class FakeHistoryService:
    def __init__(self, store: ConfigStore) -> None:
        self.store = store
        self._users = [
            {"uid": "u1", "uname": "小明", "count": 3},
            {"uid": "u2", "uname": "小红", "count": 1},
        ]
        self._songs = [
            {"sid": "s1", "sname": "晴天", "sartist": "周杰伦", "count": 2},
        ]

    @property
    def config(self) -> AppConfig:
        return self.store.config

    def get_history(self):
        return ([dict(item) for item in self._users], [dict(item) for item in self._songs])

    def add_user_blacklist(self, uid: str, uname: str = "") -> None:
        uid = str(uid).strip()
        if not uid:
            return
        items = list(self.config.user_blacklist)
        if not any(str(entry.get("uid")) == uid for entry in items):
            items.append({"uid": uid, "uname": uname or uid})
            self.store.update(user_blacklist=items)

    def remove_user_blacklist(self, uid: str) -> None:
        items = [
            entry
            for entry in self.config.user_blacklist
            if str(entry.get("uid")) != str(uid)
        ]
        self.store.update(user_blacklist=items)

    def add_song_blacklist(self, sid: str, sname: str = "") -> None:
        sid = str(sid).strip()
        if not sid:
            return
        items = list(self.config.song_blacklist)
        if not any(str(entry.get("sid")) == sid for entry in items):
            items.append({"sid": sid, "sname": sname or sid})
            self.store.update(song_blacklist=items)

    def remove_song_blacklist(self, sid: str) -> None:
        items = [
            entry
            for entry in self.config.song_blacklist
            if str(entry.get("sid")) != str(sid)
        ]
        self.store.update(song_blacklist=items)


def _select_row_by_first_cell(table, value: str) -> None:
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        if item is not None and item.text() == value:
            table.selectRow(row)
            return
    raise AssertionError(f"未找到首列为 {value!r} 的行")


def test_app_style_and_make_card(qapp):
    assert isinstance(APP_STYLE, str)
    assert "#161822" in APP_STYLE
    assert "#1f2230" in APP_STYLE
    assert "#ec4141" in APP_STYLE
    assert "QListWidget#navList" in APP_STYLE
    assert 'QPushButton[primary="true"]' in APP_STYLE

    box, layout = make_card("卡片标题", "卡片副标题")
    assert box.title() == "卡片标题"
    assert layout.parent() is box
    assert layout.count() == 1
    box.deleteLater()
    qapp.processEvents()


def test_music_settings_page_load_account_and_idle_playlist(qapp, store, tmp_path):
    store.update(play_quality="exhigh", idle_playlist_id="3778678")
    page = MusicSettingsPage(store, SimpleNamespace())
    page.load_from_config(store.config)

    assert page.quality_combo.currentData() == "exhigh"
    assert [
        (page.quality_combo.itemText(i), page.quality_combo.itemData(i))
        for i in range(page.quality_combo.count())
    ] == [
        ("标准音质", "standard"),
        ("较高音质", "higher"),
        ("极高音质", "exhigh"),
        ("无损音质", "lossless"),
    ]
    assert page.login_btn.text() == "网易云扫码登录"
    assert page.logout_btn.text() == "退出登录"
    assert page.idle_save_btn.text() == "保存并加载歌单"
    assert "3778678" in page.idle_input.placeholderText()
    assert page.idle_input.text() == "3778678"
    assert page.login_status_label.text().startswith("未登录")
    assert page.login_btn.text() == "网易云扫码登录"
    assert not page.logout_btn.isEnabled()

    login_requests: list[bool] = []
    logout_requests: list[bool] = []
    saved_events: list[bool] = []
    page.loginRequested.connect(lambda: login_requests.append(True))
    page.logoutRequested.connect(lambda: logout_requests.append(True))
    page.settingsSaved.connect(lambda: saved_events.append(True))

    page.login_btn.click()
    assert login_requests == [True]

    page.set_account({"user_id": 10086, "nickname": "测试观众"})
    assert page.login_status_label.text() == "已登录：测试观众 (UID: 10086)"
    assert page.login_btn.text() == "重新扫码登录"
    assert page.logout_btn.isEnabled()

    page.logout_btn.click()
    assert logout_requests == [True]

    page.set_account(None)
    assert page.login_status_label.text() == page.DEFAULT_LOGGED_OUT_TEXT
    assert page.login_btn.text() == "网易云扫码登录"
    assert not page.logout_btn.isEnabled()

    # 修改音质立即保存并发射 settingsSaved
    saved_events.clear()
    page.quality_combo.setCurrentIndex(page.quality_combo.findData("lossless"))
    assert store.config.play_quality == "lossless"
    assert saved_events == [True]

    # 支持粘贴完整歌单链接并提取数字 ID
    saved_events.clear()
    page.idle_input.setText("https://music.163.com/playlist?id=12345")
    page.idle_save_btn.click()
    assert store.config.idle_playlist_id == "12345"
    assert page.idle_input.text() == "12345"
    assert saved_events == [True]

    # 支持 #/playlist?id= 链接与纯数字
    page.idle_input.setText("https://music.163.com/#/playlist?id=54321")
    page.idle_save_btn.click()
    assert store.config.idle_playlist_id == "54321"

    page.idle_input.setText("999")
    page.idle_save_btn.click()
    assert store.config.idle_playlist_id == "999"

    reloaded = ConfigStore(data_dir=tmp_path)
    assert reloaded.config.idle_playlist_id == "999"
    assert reloaded.config.play_quality == "lossless"

    page.deleteLater()
    qapp.processEvents()


def test_danmaku_rules_page_load_collect_save_and_signals(qapp, store, tmp_path):
    page = DanmakuRulesPage(store)
    page.load_from_config(store.config)

    assert page.app_id_edit.text() == "1711708120386"
    assert page.app_id_edit.validator() is not None
    assert page.ak_secret_edit.echoMode() == QLineEdit.Password
    assert page.show_secret_check.text() == "显示密钥"
    assert page.user_max_spin.value() == 3
    assert page.global_max_spin.value() == 20
    assert page.max_duration_spin.value() == 600
    assert page.over_limit_spin.value() == 0
    assert page.max_duration_spin.suffix() == " 秒"
    assert page.over_limit_spin.suffix() == " 秒"
    assert "0 表示不限" in page.max_duration_spin.toolTip()
    assert "同时将上面时长上限设为 0" in page.over_limit_spin.toolTip()
    assert page.connect_btn.text() == "保存并连接弹幕"
    assert page.disconnect_btn.text() == "断开弹幕连接"
    assert page.save_rules_btn.text() == "保存设置"
    assert page.open_manage_btn.text() == "打开密钥管理网页"

    page.show_secret_check.setChecked(True)
    assert page.ak_secret_edit.echoMode() == QLineEdit.Normal
    page.show_secret_check.setChecked(False)
    assert page.ak_secret_edit.echoMode() == QLineEdit.Password

    page.ak_id_edit.setText("ak-test-id")
    page.ak_secret_edit.setText("ak-test-secret")
    page.app_id_edit.setText("1234567890123")
    page.room_code_edit.setText("room-888")
    page.admin_uids_edit.setText("1001, 1002  1003，1004")
    page.user_max_spin.setValue(5)
    page.global_max_spin.setValue(88)
    page.max_duration_spin.setValue(900)
    page.over_limit_spin.setValue(45)
    page.cmd_order_edit.setText("来一首")
    page.cmd_skip_edit.setText("下一首")
    page.cmd_pause_edit.setText("停")
    page.cmd_resume_edit.setText("继续")

    values = page.save_to_store()
    assert values["app_id"] == 1234567890123
    assert isinstance(values["app_id"], int)
    assert values["admin_uids"] == ["1001", "1002", "1003", "1004"]
    assert values["access_key_id"] == "ak-test-id"
    assert values["access_key_secred"] == "ak-test-secret"
    assert values["room_code"] == "room-888"
    assert values["user_max_order"] == 5
    assert values["global_max_order"] == 88
    assert values["order_max_duration"] == 900
    assert values["over_limit_skip"] == 45
    assert values["command_order"] == "来一首"
    assert values["command_skip"] == "下一首"
    assert values["command_pause"] == "停"
    assert values["command_resume"] == "继续"

    cfg = store.config
    assert cfg.app_id == 1234567890123
    assert cfg.admin_uids == ["1001", "1002", "1003", "1004"]
    assert cfg.command_order == "来一首"
    assert cfg.order_max_duration == 900
    assert cfg.over_limit_skip == 45

    reloaded = ConfigStore(data_dir=tmp_path)
    assert reloaded.config.app_id == 1234567890123
    assert reloaded.config.room_code == "room-888"

    connect_events: list[bool] = []
    disconnect_events: list[bool] = []
    saved_events: list[bool] = []
    page.connectRequested.connect(lambda: connect_events.append(True))
    page.disconnectRequested.connect(lambda: disconnect_events.append(True))
    page.settingsSaved.connect(lambda: saved_events.append(True))

    page.cmd_order_edit.setText("点歌2")
    page.connect_btn.click()
    assert connect_events == [True]
    assert store.config.command_order == "点歌2"

    page.disconnect_btn.click()
    assert disconnect_events == [True]

    page.cmd_skip_edit.setText("切歌2")
    page.save_rules_btn.click()
    assert saved_events == [True]
    assert store.config.command_skip == "切歌2"

    page.deleteLater()
    qapp.processEvents()


def test_blacklist_history_page_add_remove_and_refresh(qapp, store):
    store.update(
        user_blacklist=[{"uid": "u9", "uname": "坏用户"}],
        song_blacklist=[{"sid": "s9", "sname": "禁曲"}],
    )
    service = FakeHistoryService(store)
    page = BlacklistHistoryPage(service)

    assert page.user_black_table.columnCount() == 2
    assert page.song_black_table.columnCount() == 2
    assert page.history_user_table.columnCount() == 3
    assert page.history_song_table.columnCount() == 4

    # 初始数据来自 config 与 history
    assert page.user_black_table.rowCount() == 1
    assert page.user_black_table.item(0, 0).text() == "u9"
    assert page.user_black_table.item(0, 1).text() == "坏用户"
    assert page.song_black_table.rowCount() == 1
    assert page.song_black_table.item(0, 0).text() == "s9"
    assert page.song_black_table.item(0, 1).text() == "禁曲"

    assert page.history_user_table.rowCount() == 2
    assert page.history_user_table.item(0, 0).text() == "u1"
    assert page.history_user_table.item(0, 1).text() == "小明"
    assert page.history_user_table.item(0, 2).text() == "3"
    assert page.history_song_table.rowCount() == 1
    assert page.history_song_table.item(0, 0).text() == "s1"
    assert page.history_song_table.item(0, 1).text() == "晴天"
    assert page.history_song_table.item(0, 2).text() == "周杰伦"
    assert page.history_song_table.item(0, 3).text() == "2"

    changed_events: list[bool] = []
    page.blacklistChanged.connect(lambda: changed_events.append(True))

    # 手动添加/移除用户黑名单
    page.u_black_uid_edit.setText("u3")
    page.u_black_name_edit.setText("新坏用户")
    page.u_black_add_btn.click()
    assert [entry["uid"] for entry in store.config.user_blacklist] == ["u9", "u3"]
    assert page.user_black_table.rowCount() == 2
    assert page.u_black_uid_edit.text() == ""
    assert page.u_black_name_edit.text() == ""
    assert len(changed_events) == 1

    _select_row_by_first_cell(page.user_black_table, "u3")
    page.u_black_remove_btn.click()
    assert [entry["uid"] for entry in store.config.user_blacklist] == ["u9"]
    assert page.user_black_table.rowCount() == 1
    assert len(changed_events) == 2

    # 手动添加/移除歌曲黑名单
    page.s_black_sid_edit.setText("s3")
    page.s_black_name_edit.setText("禁歌")
    page.s_black_add_btn.click()
    assert [entry["sid"] for entry in store.config.song_blacklist] == ["s9", "s3"]
    assert page.song_black_table.rowCount() == 2
    assert len(changed_events) == 3

    _select_row_by_first_cell(page.song_black_table, "s3")
    page.s_black_remove_btn.click()
    assert [entry["sid"] for entry in store.config.song_blacklist] == ["s9"]
    assert page.song_black_table.rowCount() == 1
    assert len(changed_events) == 4

    # 历史用户加入黑名单
    page.history_user_table.selectRow(0)
    page.add_selected_user_btn.click()
    assert any(entry["uid"] == "u1" and entry["uname"] == "小明" for entry in store.config.user_blacklist)
    assert page.user_black_table.rowCount() == 2
    assert len(changed_events) == 5

    # 历史歌曲加入黑名单
    page.history_song_table.selectRow(0)
    page.add_selected_song_btn.click()
    assert any(entry["sid"] == "s1" and entry["sname"] == "晴天" for entry in store.config.song_blacklist)
    assert page.song_black_table.rowCount() == 2
    assert len(changed_events) == 6

    # 刷新历史并保留选中
    service._users.append({"uid": "u4", "uname": "新观众", "count": 1})
    page.history_user_table.selectRow(0)
    selected_uid = page._current_key(page.history_user_table)
    page.refresh_all()
    assert page.history_user_table.rowCount() == 3
    assert page._current_key(page.history_user_table) == selected_uid

    page.refresh_history_btn.click()
    assert page.history_user_table.rowCount() == 3

    page.deleteLater()
    qapp.processEvents()


def test_obs_overlay_page_load_url_copy_and_restart(qapp, store, tmp_path):
    store.update(obs_enabled=True, obs_port=8123, overlay_max_items=6)
    service = SimpleNamespace(
        store=store,
        config=store.config,
        obs_overlay_url=lambda: f"http://127.0.0.1:{store.config.obs_port}/overlay",
    )
    page = ObsOverlayPage(service, url_provider=service.obs_overlay_url)
    page.load_from_config(store.config)

    assert page.enabled_check.isChecked()
    assert page.port_spin.minimum() == 1024
    assert page.port_spin.maximum() == 65535
    assert page.port_spin.value() == 8123
    assert page.max_items_spin.minimum() == 1
    assert page.max_items_spin.maximum() == 20
    assert page.max_items_spin.value() == 6
    assert page.url_edit.isReadOnly()
    assert page.url_edit.text() == "http://127.0.0.1:8123/overlay"
    assert page.enabled_check.text() == "启用 OBS 浏览器源叠加层服务"
    assert page.copy_btn.text() == "复制地址"
    assert page.preview_btn.text() == "在浏览器中预览"
    assert page.apply_btn.text() == "应用并重启服务"

    page.set_url("http://127.0.0.1:9999/overlay")
    assert page.url_edit.text() == "http://127.0.0.1:9999/overlay"

    page.copy_btn.click()
    assert QApplication.clipboard().text() == "http://127.0.0.1:9999/overlay"

    restart_events: list[bool] = []
    page.obsRestartRequested.connect(lambda: restart_events.append(True))

    page.enabled_check.setChecked(False)
    page.port_spin.setValue(9001)
    page.max_items_spin.setValue(12)
    page.apply_btn.click()

    assert restart_events == [True]
    assert store.config.obs_port == 9001
    assert store.config.obs_enabled is False
    assert store.config.overlay_max_items == 12

    reloaded = ConfigStore(data_dir=tmp_path)
    assert reloaded.config.obs_port == 9001
    assert reloaded.config.obs_enabled is False
    assert reloaded.config.overlay_max_items == 12

    # load_from_config 支持另一个配置对象
    page.load_from_config(
        AppConfig(obs_enabled=True, obs_port=9200, overlay_max_items=4)
    )
    assert page.port_spin.value() == 9200
    assert page.max_items_spin.value() == 4
    assert page.enabled_check.isChecked()

    page.deleteLater()
    qapp.processEvents()


def test_all_pages_can_be_placed_in_qvboxlayout(qapp, store):
    service = FakeHistoryService(store)
    obs_service = SimpleNamespace(
        store=store,
        config=store.config,
        obs_overlay_url=lambda: f"http://127.0.0.1:{store.config.obs_port}/overlay",
    )

    pages = [
        MusicSettingsPage(store, SimpleNamespace()),
        DanmakuRulesPage(store),
        BlacklistHistoryPage(service),
        ObsOverlayPage(obs_service),
    ]
    for page in pages:
        if hasattr(page, "load_from_config"):
            page.load_from_config(store.config)

    container = QWidget()
    layout = QVBoxLayout(container)
    for page in pages:
        layout.addWidget(page)

    container.resize(1000, 900)
    container.show()
    qapp.processEvents()

    assert layout.count() == 4
    for page in pages:
        assert page.parent() is container
        assert not page.isHidden()

    container.close()
    container.deleteLater()
    qapp.processEvents()

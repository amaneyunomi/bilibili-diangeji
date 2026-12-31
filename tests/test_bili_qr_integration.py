from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from PySide6.QtWidgets import QMessageBox

from app.config import AppConfig
from app.core.service import OrderSongService
from app.models import DanmakuMessage


class FakeBiliLogin:
    def __init__(self, logged_in: bool = False, room_id: str = "1024") -> None:
        self.logged_in = logged_in
        self.room_id = room_id
        self.user = {"user_id": "777", "nickname": "测试主播", "avatar_url": "https://example.com/a.png"}
        self.logout_calls = 0

    def is_logged_in(self) -> bool:
        return self.logged_in

    def get_account(self):
        return dict(self.user) if self.logged_in else None

    def get_my_live_room_id(self) -> str:
        return self.room_id if self.logged_in else ""

    def get_cookies(self):
        return {"SESSDATA": "fake", "DedeUserID": "777"} if self.logged_in else {}

    def get_buvid3(self) -> str:
        return "BUVID3-FAKE"

    def logout(self) -> None:
        self.logout_calls += 1
        self.logged_in = False


class DummyPlayer:
    def __init__(self) -> None:
        from PySide6.QtCore import QObject, Signal

        class _Sig(QObject):
            stateChanged = Signal(bool, bool)
            positionChanged = Signal(float, float)
            finished = Signal()
            errorOccurred = Signal(str)

        self._s = _Sig()
        self.stateChanged = self._s.stateChanged
        self.positionChanged = self._s.positionChanged
        self.finished = self._s.finished
        self.errorOccurred = self._s.errorOccurred

    def set_volume(self, v):
        pass

    def pause(self):
        pass

    def resume(self):
        pass

    def pause_or_resume(self):
        pass

    def stop(self):
        pass

    def is_paused(self):
        return False

    def is_playing(self):
        return False

    def position_sec(self):
        return 0.0

    def duration_sec(self):
        return 0.0


class DummyNetease:
    def is_logged_in(self):
        return False

    def get_account(self):
        return None


class FakeDmClient:
    instances: list["FakeDmClient"] = []

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.callbacks = {}
        self.started = False
        self.stopped = False
        type(self).instances.append(self)

    def set_callbacks(self, **kwargs):
        self.callbacks.update(kwargs)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def _make_service(store, bili_login, monkeypatch):
    FakeDmClient.instances.clear()
    svc = OrderSongService(
        store=store,
        netease=DummyNetease(),
        bili_login=bili_login,
        web_danmaku_factory=FakeDmClient,
        danmaku_factory=FakeDmClient,
        player=DummyPlayer(),
        obs_factory=lambda *a, **kw: SimpleNamespace(
            start=lambda: "http://127.0.0.1:1/overlay",
            stop=lambda: None,
            is_running=lambda: False,
            overlay_url=lambda: "http://127.0.0.1:1/overlay",
            broadcast_state=lambda s: None,
            broadcast_notice=lambda t, level="info": None,
        ),
    )
    return svc


def test_config_danmaku_mode_defaults_and_normalization():
    cfg = AppConfig.from_dict({"danmaku_mode": "open", "bili_live_room_id": " 123 "})
    assert cfg.danmaku_mode == "open"
    assert cfg.bili_live_room_id == "123"
    assert AppConfig.from_dict({"danmaku_mode": "invalid"}).danmaku_mode == "web"
    assert AppConfig().danmaku_mode == "web"


def test_rules_page_default_shows_web_and_hides_open(qapp, store):
    from app.gui.pages import DanmakuRulesPage

    page = DanmakuRulesPage(store)
    page.show()
    qapp.processEvents()
    assert page.mode_combo.currentData() == "web"
    assert page.web_box.isHidden() is False
    assert page.open_box.isHidden() is True

    page.mode_combo.setCurrentIndex(page.mode_combo.findData("open"))
    qapp.processEvents()
    assert page.web_box.isHidden() is True
    assert page.open_box.isHidden() is False
    assert store.config.danmaku_mode == "open"


def test_web_mode_is_default_and_uses_auto_room_for_streamer(qapp, store, monkeypatch):
    bili_login = FakeBiliLogin(logged_in=True, room_id="1024")
    svc = _make_service(store, bili_login, monkeypatch)
    svc.connect_danmaku()
    assert len(FakeDmClient.instances) == 1
    client = FakeDmClient.instances[0]
    assert client.started is True
    assert client.kwargs["room_id"] == "1024"
    assert "777" in client.kwargs["admin_uids"]
    assert store.config.bili_live_room_id == "1024"
    assert store.config.danmaku_mode == "web"
    svc.stop()


def test_web_mode_without_login_or_room_shows_error(qapp, store, monkeypatch):
    bili_login = FakeBiliLogin(logged_in=False)
    svc = _make_service(store, bili_login, monkeypatch)
    svc.connect_danmaku()
    assert len(FakeDmClient.instances) == 0
    state, detail = svc.danmaku_state()
    assert state == "error"
    assert "房间号" in detail
    svc.stop()


def test_open_mode_remains_available_as_fallback(qapp, store, monkeypatch):
    store.update(
        danmaku_mode="open",
        access_key_id="ak",
        access_key_secred="secret",
        room_code="code",
        app_id=12345,
    )
    bili_login = FakeBiliLogin(logged_in=False)
    svc = _make_service(store, bili_login, monkeypatch)
    svc.connect_danmaku()
    assert len(FakeDmClient.instances) == 1
    client = FakeDmClient.instances[0]
    assert client.args[:5] == ("ak", "secret", 12345, "code", [])
    svc.stop()


def test_bili_streamer_uid_is_admin_in_danmaku(qapp, store, monkeypatch):
    bili_login = FakeBiliLogin(logged_in=True)
    store.update(bili_live_room_id="1024")
    svc = _make_service(store, bili_login, monkeypatch)
    svc._bili_account = dict(bili_login.user)
    received = []
    svc.danmakuMessageReceived.connect(lambda m: received.append(m))
    msg = DanmakuMessage(uid="777", uname="测试主播", msg="点歌 晴天")
    svc.handle_danmaku_message(msg)
    assert received and received[0].is_admin is True
    svc.stop()


def test_main_window_bili_login_badge_and_dialog(qapp, store, monkeypatch):
    from PySide6.QtCore import Signal
    from PySide6.QtWidgets import QDialog

    from app.gui.main_window import MainWindow

    bili_login = FakeBiliLogin(logged_in=False)
    svc = _make_service(store, bili_login, monkeypatch)
    monkeypatch.setattr(svc, "start", lambda: None)

    class FakeDlg(QDialog):
        loginSucceeded = Signal(dict)

        def __init__(self, client, parent=None):
            super().__init__(parent)
            FakeDlg.last_client = client
            FakeDlg.instance = self

        def exec(self):
            self.loginSucceeded.emit(dict(bili_login.user))
            return 1

    monkeypatch.setattr("app.gui.bili_qr_dialog.BiliQrLoginDialog", FakeDlg)
    win = MainWindow(store=store, service=svc)
    try:
        win.show()
        qapp.processEvents()
        assert "B站：未登录" in win.bili_login_badge.text()
        win.rules_page.bili_login_btn.click()
        qapp.processEvents()
        assert FakeDlg.last_client is svc.bili_login
        assert "B站：测试主播" in win.bili_login_badge.text()
        assert "已登录" in win.rules_page.bili_account_label.text()

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *a, **kw: QMessageBox.StandardButton.Yes,
        )
        win.logout_bili()
        import time

        deadline = time.time() + 2.0
        while time.time() < deadline and bili_login.logout_calls == 0:
            qapp.processEvents()
            time.sleep(0.01)
        assert bili_login.logout_calls == 1
    finally:
        win.close()
        qapp.processEvents()

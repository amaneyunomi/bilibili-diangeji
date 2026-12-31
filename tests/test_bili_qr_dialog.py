from __future__ import annotations

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QDialog

from app.gui.bili_qr_dialog import BiliQrLoginDialog
from app.gui.qr_dialog import _build_qr_matrix


class FakeBiliClient:
    def __init__(
        self,
        qr_responses: list[dict | Exception] | None = None,
        poll_responses: list[dict | Exception] | None = None,
        poll_gate: threading.Event | None = None,
    ) -> None:
        self.qr_responses = list(
            qr_responses
            or [{"auth_code": "auth-1", "url": "https://example.test/bili-qr"}]
        )
        self.poll_responses = list(poll_responses or [])
        self.poll_gate = poll_gate
        self.get_qr_calls = 0
        self.poll_calls = 0
        self.polled_auth_codes: list[str] = []
        self.poll_started = threading.Event()
        self.poll_finished = threading.Event()
        self._lock = threading.Lock()

    def get_qr(self) -> dict:
        with self._lock:
            self.get_qr_calls += 1
            if len(self.qr_responses) > 1:
                item = self.qr_responses.pop(0)
            elif self.qr_responses:
                item = self.qr_responses[0]
            else:
                item = {"auth_code": "auth-1", "url": "https://example.test/bili-qr"}
        if isinstance(item, Exception):
            raise item
        return dict(item)

    def poll_qr(self, auth_code: str) -> dict:
        with self._lock:
            self.poll_calls += 1
            self.polled_auth_codes.append(auth_code)
            if len(self.poll_responses) > 1:
                item = self.poll_responses.pop(0)
            elif self.poll_responses:
                item = self.poll_responses[0]
            else:
                item = {"status": "waiting"}
        self.poll_started.set()
        try:
            if self.poll_gate is not None:
                self.poll_gate.wait(2.0)
            if isinstance(item, Exception):
                raise item
            return dict(item)
        finally:
            self.poll_finished.set()


def wait_until(predicate, timeout: float = 1.5) -> bool:
    app = QApplication.instance()
    assert app is not None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    app.processEvents()
    return bool(predicate())


def drain_events(ms: int = 40) -> None:
    app = QApplication.instance()
    assert app is not None
    deadline = time.monotonic() + ms / 1000.0
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)


@pytest.fixture()
def make_dialog(qapp):
    dialogs: list[BiliQrLoginDialog] = []

    def factory(client, **kwargs) -> BiliQrLoginDialog:
        dlg = BiliQrLoginDialog(client, **kwargs)
        dialogs.append(dlg)
        return dlg

    yield factory

    for dlg in dialogs:
        dlg.close()
    qapp.processEvents()


def prepare_ready_dialog(make_dialog, client, **kwargs) -> BiliQrLoginDialog:
    kwargs.setdefault("auto_close_ms", 0)
    kwargs.setdefault("poll_interval_ms", 60_000)
    dlg = make_dialog(client, **kwargs)
    dlg.show()
    dlg.refresh_qr()

    def qr_ready() -> bool:
        pm = dlg.qr_label.pixmap()
        return bool(dlg._auth_code) and not dlg._loading_key and pm is not None and not pm.isNull()

    assert wait_until(qr_ready)
    return dlg


def test_initialization_and_widget_attributes(make_dialog):
    client = FakeBiliClient()
    dlg = make_dialog(client, auto_close_ms=0, timeout_sec=180, poll_interval_ms=1000)

    assert dlg.windowTitle() == "哔哩哔哩扫码登录"
    assert dlg.isModal() is True
    assert dlg.minimumWidth() == 360
    assert dlg.minimumHeight() == 480
    assert dlg.title_label.text() == "哔哩哔哩扫码登录"
    assert dlg.subtitle_label.text() == "请打开「哔哩哔哩」手机 App 扫一扫"
    assert dlg.qr_label.width() == 232
    assert dlg.qr_label.height() == 232
    assert dlg.qr_label.objectName() == "qrFrame"
    assert dlg.refresh_btn.text() == "刷新二维码"
    assert dlg.cancel_btn.text() == "取消"
    assert dlg._poll_timer.interval() == 1000
    assert "ec4141" in dlg.styleSheet()
    assert "qrFrame" in dlg.styleSheet()


def test_refresh_qr_renders_non_empty_pixmap(make_dialog):
    client = FakeBiliClient(
        qr_responses=[{"auth_code": "auth-42", "url": "https://example.test/qr-42"}]
    )
    dlg = make_dialog(client, auto_close_ms=0, poll_interval_ms=60_000)
    dlg.show()
    dlg.refresh_qr()

    assert wait_until(
        lambda: dlg._auth_code == "auth-42" and not dlg.qr_label.pixmap().isNull()
    )
    pm = dlg.qr_label.pixmap()
    assert not pm.isNull()
    assert pm.width() == 218
    assert pm.height() == 218
    assert dlg.status_label.text() == "等待扫码"
    assert "二维码剩余有效时间" in dlg.detail_label.text()
    assert dlg._poll_timer.isActive() is True
    assert client.get_qr_calls == 1


def test_waiting_and_scanned_states(make_dialog):
    client = FakeBiliClient()
    dlg = prepare_ready_dialog(make_dialog, client)
    gen = dlg._gen

    dlg._on_poll_result(gen, {"status": "waiting", "left_sec": 123}, None)
    assert dlg.status_label.text() == "等待扫码"
    assert dlg.detail_label.text() == "二维码剩余有效时间：123 秒（请使用哔哩哔哩 App 扫码）"
    assert dlg._poll_timer.isActive() is True

    dlg._on_poll_result(gen, {"status": "scanned", "message": "请确认登录"}, None)
    assert dlg.status_label.text() == "已扫码，请在手机上确认"
    assert "#f5a623" in dlg.status_label.styleSheet()
    assert dlg.detail_label.text() == "请确认登录"
    assert dlg._poll_timer.isActive() is True


def test_error_status_only_updates_detail_and_keeps_polling(make_dialog):
    client = FakeBiliClient()
    dlg = prepare_ready_dialog(make_dialog, client)
    previous_status = dlg.status_label.text()

    dlg._on_poll_result(
        dlg._gen,
        {"status": "error", "message": "服务繁忙，请稍后重试"},
        None,
    )

    assert dlg.status_label.text() == previous_status
    assert dlg.detail_label.text() == "服务繁忙，请稍后重试"
    assert dlg._poll_timer.isActive() is True
    assert dlg._done is False


def test_poll_timer_processes_scripted_states(make_dialog):
    client = FakeBiliClient(
        poll_responses=[
            RuntimeError("临时网络错误"),
            {"status": "waiting", "left_sec": 179},
            {"status": "scanned"},
            {"status": "error", "message": "状态查询失败"},
            {
                "status": "success",
                "user": {
                    "user_id": "1001",
                    "nickname": "轮询用户",
                    "avatar_url": "https://example.test/avatar.png",
                },
            },
        ]
    )
    dlg = make_dialog(client, auto_close_ms=0, poll_interval_ms=15)
    got: list[dict] = []
    dlg.loginSucceeded.connect(lambda user: got.append(user))
    dlg.show()
    dlg.refresh_qr()

    assert wait_until(lambda: bool(got), timeout=1.5)
    assert got[0]["nickname"] == "轮询用户"
    assert client.poll_calls >= 5
    assert client.polled_auth_codes
    assert all(code == "auth-1" for code in client.polled_auth_codes)
    assert dlg.status_label.text() == "登录成功，欢迎 轮询用户！"
    assert dlg._poll_timer.isActive() is False


def test_success_emits_user_stops_timer_and_auto_closes(make_dialog):
    client = FakeBiliClient()
    dlg = prepare_ready_dialog(make_dialog, client, auto_close_ms=25)
    got: list[dict] = []
    dlg.loginSucceeded.connect(lambda user: got.append(user))
    user = {
        "user_id": "7",
        "nickname": "测试UP主",
        "avatar_url": "https://example.test/avatar.png",
    }

    dlg._on_poll_result(dlg._gen, {"status": "success", "user": user}, None)

    assert got == [user]
    assert dlg.status_label.text() == "登录成功，欢迎 测试UP主！"
    assert "#2bd576" in dlg.status_label.styleSheet()
    assert dlg._poll_timer.isActive() is False
    assert dlg._done is True
    assert wait_until(lambda: dlg._closed and dlg.result() == QDialog.DialogCode.Accepted)


def test_expired_stops_timer(make_dialog):
    client = FakeBiliClient()
    dlg = prepare_ready_dialog(make_dialog, client)
    assert dlg._poll_timer.isActive() is True

    dlg._on_poll_result(
        dlg._gen,
        {"status": "expired", "message": "二维码已过期"},
        None,
    )

    assert dlg.status_label.text() == "二维码已过期，点击「刷新二维码」重新获取"
    assert dlg._poll_timer.isActive() is False
    assert dlg.refresh_btn.isEnabled() is True
    assert dlg._done is True


def test_timeout_stops_timer_and_enables_refresh(make_dialog):
    client = FakeBiliClient()
    dlg = prepare_ready_dialog(make_dialog, client, timeout_sec=5)
    dlg._started_at = time.monotonic() - 6

    dlg._tick_poll()

    assert dlg.status_label.text() == "二维码已过期，点击「刷新二维码」重新获取"
    assert dlg._poll_timer.isActive() is False
    assert dlg.refresh_btn.isEnabled() is True
    assert dlg._done is True
    assert client.poll_calls == 0


def test_tick_poll_avoids_overlapping_request(make_dialog):
    client = FakeBiliClient()
    dlg = prepare_ready_dialog(make_dialog, client)
    dlg._poll_in_flight = True

    dlg._tick_poll()

    assert client.poll_calls == 0


def test_get_qr_error_enables_refresh(make_dialog):
    client = FakeBiliClient(qr_responses=[RuntimeError("网络断开")])
    dlg = make_dialog(client, auto_close_ms=0, poll_interval_ms=1000)
    dlg.show()
    dlg.refresh_qr()

    assert wait_until(lambda: "获取二维码失败" in dlg.status_label.text())
    assert "网络断开" in dlg.status_label.text()
    assert dlg.refresh_btn.isEnabled() is True
    assert dlg._poll_timer.isActive() is False


def test_closed_dialog_ignores_late_callbacks(make_dialog):
    gate = threading.Event()
    client = FakeBiliClient(
        poll_responses=[
            {
                "status": "success",
                "user": {"user_id": "9", "nickname": "迟到用户"},
            }
        ],
        poll_gate=gate,
    )
    dlg = make_dialog(client, auto_close_ms=0, poll_interval_ms=15)
    got: list[dict] = []
    dlg.loginSucceeded.connect(lambda user: got.append(user))
    dlg.show()
    dlg.refresh_qr()

    assert wait_until(client.poll_started.is_set)
    dlg.close()
    gate.set()
    assert wait_until(client.poll_finished.is_set)
    drain_events(40)

    gen = dlg._gen
    dlg._on_key_ready(gen, ("late", _build_qr_matrix("https://example.test/late")), None)
    dlg._on_poll_result(
        gen,
        {"status": "success", "user": {"user_id": "9", "nickname": "迟到用户"}},
        None,
    )
    drain_events(20)

    assert got == []
    assert dlg._closed is True

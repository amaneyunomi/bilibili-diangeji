from __future__ import annotations

import time

from PySide6.QtWidgets import QApplication

from app.gui.qr_dialog import QrLoginDialog, render_qr_pixmap


class FakeQrNetease:
    def __init__(self, script=None, delay: float = 0.0) -> None:
        self.script = list(script or [{"status": "waiting"}, {"status": "success", "user": {"user_id": "7", "nickname": "云友"}}])
        self.delay = delay
        self.keys_called = 0
        self.check_calls = 0

    def get_qr_key(self) -> str:
        self.keys_called += 1
        return f"unikey-{self.keys_called}"

    def get_qr_url(self, key: str) -> str:
        return f"https://music.163.com/login?codekey={key}"

    def check_qr_login(self, key: str) -> dict:
        self.check_calls += 1
        if self.delay:
            time.sleep(self.delay)
        if not self.script:
            return {"status": "waiting"}
        return self.script.pop(0)


def pump(ms: int) -> None:
    app = QApplication.instance()
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def test_render_qr_pixmap_valid(qapp):
    pm = render_qr_pixmap("https://music.163.com/login?codekey=test")
    assert not pm.isNull()
    assert pm.width() >= 200


def test_qr_login_success_flow(qapp):
    client = FakeQrNetease(script=[
        {"status": "waiting"},
        {"status": "scanned", "nickname": "测试人", "avatar": ""},
        {"status": "success", "user": {"user_id": "7", "nickname": "云友"}},
    ])
    dlg = QrLoginDialog(client, auto_close_ms=0, poll_interval_ms=80)
    dlg.show()
    got = []
    dlg.loginSucceeded.connect(lambda u: got.append(u))
    pump(800)
    assert got and got[0]["nickname"] == "云友"
    assert "登录成功" in dlg.status_label.text()
    assert dlg._poll_timer.isActive() is False
    dlg.close()


def test_qr_expired_stops_polling(qapp):
    client = FakeQrNetease(script=[{"status": "expired"}])
    dlg = QrLoginDialog(client, auto_close_ms=0, poll_interval_ms=50)
    dlg.show()
    pump(350)
    assert "过期" in dlg.status_label.text()
    assert dlg._poll_timer.isActive() is False
    dlg.close()


def test_closed_dialog_ignores_late_callback(qapp):
    client = FakeQrNetease(script=[{"status": "success", "user": {"user_id": "9", "nickname": "迟到"}}], delay=0.3)
    dlg = QrLoginDialog(client, auto_close_ms=0, poll_interval_ms=40)
    dlg.show()
    pump(120)
    got = []
    dlg.loginSucceeded.connect(lambda u: got.append(u))
    dlg.close()
    pump(450)
    assert got == []

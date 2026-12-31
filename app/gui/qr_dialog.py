from __future__ import annotations

import threading
import time
from typing import Any

import qrcode
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def _build_qr_matrix(text: str) -> list[list[bool]]:
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=3,
    )
    qr.add_data(text)
    qr.make(fit=True)
    return qr.get_matrix()


def _matrix_to_pixmap(matrix: list[list[bool]], box_px: int = 8) -> QPixmap:
    from PySide6.QtWidgets import QApplication

    if QApplication.instance() is None:
        raise RuntimeError("QPixmap 需要在 QApplication 创建后于主线程使用")
    n = len(matrix)
    size = n * box_px
    img = QImage(size, size, QImage.Format.Format_RGB32)
    img.fill(QColor("#ffffff"))
    painter = QPainter(img)
    painter.setBrush(QColor("#000000"))
    painter.setPen(Qt.PenStyle.NoPen)
    for r in range(n):
        row = matrix[r]
        for c in range(n):
            if row[c]:
                painter.drawRect(c * box_px, r * box_px, box_px, box_px)
    painter.end()
    return QPixmap.fromImage(img)


def render_qr_pixmap(text: str, box_px: int = 8, border: int = 3) -> QPixmap:
    matrix = _build_qr_matrix(text)
    return _matrix_to_pixmap(matrix, box_px=box_px)


class QrLoginDialog(QDialog):
    loginSucceeded = Signal(dict)
    _keyReady = Signal(int, object, object)
    _pollResult = Signal(int, object, object)

    def __init__(
        self,
        netease_client: Any,
        parent: QWidget | None = None,
        auto_close_ms: int = 1200,
        timeout_sec: int = 240,
        poll_interval_ms: int = 2000,
    ) -> None:
        super().__init__(parent)
        self.client = netease_client
        self.auto_close_ms = auto_close_ms
        self.timeout_sec = timeout_sec
        self.poll_interval_ms = poll_interval_ms

        self._gen = 0
        self._qr_key = ""
        self._closed = False
        self._loading_key = False
        self._poll_in_flight = False
        self._started_at = time.monotonic()
        self._done = False

        self.setWindowTitle("网易云音乐扫码登录")
        self.setModal(True)
        self.setMinimumSize(360, 480)
        self.setStyleSheet(
            """
            QDialog { background-color: #161822; color: #eef0f8; font-family: "Microsoft YaHei UI"; }
            QLabel { color: #eef0f8; background: transparent; }
            QLabel#qrFrame { background: #ffffff; border-radius: 12px; border: 1px solid #3a3f52; }
            QLabel#statusText { font-size: 14px; font-weight: 600; color: #dfe3f0; }
            QPushButton { background: #2b3042; color: #eef0f8; border: 1px solid #3a4057; border-radius: 6px; padding: 8px 16px; min-width: 96px; }
            QPushButton:hover { background: #363c52; }
            QPushButton#primaryBtn { background: #ec4141; border-color: #ec4141; color: white; font-weight: 600; }
            QPushButton#primaryBtn:hover { background: #d63838; }
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        self.title_label = QLabel("网易云音乐扫码登录")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title_label.setStyleSheet("font-size: 17px; font-weight: 700; color: #ffffff;")
        layout.addWidget(self.title_label)

        self.subtitle_label = QLabel("请打开「网易云音乐」手机 App 扫一扫")
        self.subtitle_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.subtitle_label.setStyleSheet("color: #9aa1b5; font-size: 12px;")
        layout.addWidget(self.subtitle_label)

        qr_wrap = QHBoxLayout()
        qr_wrap.addStretch(1)
        self.qr_label = QLabel()
        self.qr_label.setFixedSize(232, 232)
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setObjectName("qrFrame")
        self.qr_label.setText("加载中...")
        qr_wrap.addWidget(self.qr_label)
        qr_wrap.addStretch(1)
        layout.addLayout(qr_wrap)

        self.status_label = QLabel("正在获取二维码...")
        self.status_label.setObjectName("statusText")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.detail_label = QLabel("扫码后请在手机上点击「确认登录」")
        self.detail_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.detail_label.setStyleSheet("color: #8e96ab; font-size: 12px;")
        self.detail_label.setWordWrap(True)
        layout.addWidget(self.detail_label)

        layout.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.refresh_btn = QPushButton("刷新二维码")
        self.refresh_btn.setObjectName("primaryBtn")
        self.refresh_btn.clicked.connect(self.refresh_qr)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.refresh_btn)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self.poll_interval_ms)
        self._poll_timer.timeout.connect(self._tick_poll)

        self._keyReady.connect(self._on_key_ready)
        self._pollResult.connect(self._on_poll_result)

        QTimer.singleShot(0, self.refresh_qr)

    def showEvent(self, event) -> None:
        super().showEvent(event)

    def _set_status(self, text: str, color: str = "#dfe3f0") -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"font-size: 14px; font-weight: 600; color: {color};")

    def _run_async(self, fn, signal: Signal, gen: int) -> None:
        def target() -> None:
            try:
                val = fn()
                err = None
            except Exception as exc:
                val, err = None, exc
            if self._closed:
                return
            try:
                signal.emit(gen, val, err)
            except RuntimeError:
                pass

        threading.Thread(target=target, daemon=True, name="QrLoginWorker").start()

    def refresh_qr(self) -> None:
        if self._closed or self._loading_key:
            return
        self._gen += 1
        self._poll_timer.stop()
        self._loading_key = True
        self._poll_in_flight = False
        self._done = False
        self._qr_key = ""
        self._started_at = time.monotonic()
        self.qr_label.setPixmap(QPixmap())
        self.qr_label.setText("加载中...")
        self._set_status("正在获取二维码...", "#dfe3f0")
        self.detail_label.setText("请稍候...")
        self.refresh_btn.setEnabled(False)

        gen = self._gen

        def work():
            key = self.client.get_qr_key()
            url = self.client.get_qr_url(key)
            matrix = _build_qr_matrix(url)
            return key, matrix

        self._run_async(work, self._keyReady, gen)

    def _on_key_ready(self, gen: int, payload: object, error: object) -> None:
        if self._closed or gen != self._gen:
            return
        self._loading_key = False
        self.refresh_btn.setEnabled(True)
        if error is not None or not isinstance(payload, tuple):
            msg = str(error) if error else "二维码图片生成失败"
            self._set_status(f"获取二维码失败：{msg}", "#ff6b6b")
            self.detail_label.setText("请检查网络后点击「刷新二维码」重试")
            return
        key, matrix = payload
        pm = _matrix_to_pixmap(matrix)
        self._qr_key = str(key)
        self.qr_label.setPixmap(pm.scaled(218, 218, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        self._set_status("等待扫码", "#ec4141")
        self.detail_label.setText("请使用网易云音乐 App 扫描二维码")
        self._poll_timer.start()

    def _tick_poll(self) -> None:
        if self._closed or self._done or self._poll_in_flight or not self._qr_key:
            return
        if time.monotonic() - self._started_at > self.timeout_sec:
            self._poll_timer.stop()
            self._done = True
            self._set_status("二维码已超时，请刷新后重试", "#f5a623")
            self.refresh_btn.setEnabled(True)
            return
        self._poll_in_flight = True
        gen = self._gen
        key = self._qr_key

        def work():
            return self.client.check_qr_login(key)

        self._run_async(work, self._pollResult, gen)

    def _on_poll_result(self, gen: int, payload: object, error: object) -> None:
        if gen != self._gen:
            return
        self._poll_in_flight = False
        if self._closed or self._done:
            return
        if error is not None or not isinstance(payload, dict):
            self.detail_label.setText("网络请求波动，正在自动重试...")
            return
        status = payload.get("status")
        if status == "waiting":
            self._set_status("等待扫码", "#ec4141")
            self.detail_label.setText("请使用网易云音乐 App 扫描二维码")
        elif status == "scanned":
            nick = payload.get("nickname") or ""
            self._set_status(f"已扫码 {nick}，请在手机上确认".strip(), "#f5a623")
            self.detail_label.setText("请在手机网易云音乐 App 上点击「确认登录」")
        elif status == "expired":
            self._poll_timer.stop()
            self._set_status("二维码已过期，点击「刷新二维码」重新获取", "#ff6b6b")
            self.detail_label.setText("二维码有效期为 2 分钟，过期后请重新生成")
        elif status == "success":
            self._done = True
            self._poll_timer.stop()
            user = payload.get("user") or {}
            nick = user.get("nickname") or "云音乐用户"
            self._set_status(f"登录成功，欢迎 {nick}！", "#2bd576")
            self.detail_label.setText("账号登录状态已保存，下次启动将自动登录")
            self.loginSucceeded.emit(user if isinstance(user, dict) else {})
            if self.auto_close_ms and self.auto_close_ms > 0:
                QTimer.singleShot(self.auto_close_ms, self._safe_accept)

    def _safe_accept(self) -> None:
        if not self._closed:
            self.accept()

    def _cleanup(self) -> None:
        self._closed = True
        self._gen += 1
        try:
            self._poll_timer.stop()
        except Exception:
            pass

    def reject(self) -> None:
        self._cleanup()
        super().reject()

    def accept(self) -> None:
        self._cleanup()
        super().accept()

    def closeEvent(self, event) -> None:
        self._cleanup()
        super().closeEvent(event)

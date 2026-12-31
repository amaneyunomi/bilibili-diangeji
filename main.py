from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

if __package__ is None or __package__ == "":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from PySide6.QtCore import QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication

_SINGLE_INSTANCE_KEY = "BiliOrderSong_SingleInstance_9F2A7C41"


def _try_forward_to_existing_instance(key: str, message: str = "show") -> bool:
    from PySide6.QtNetwork import QLocalSocket

    sock = QLocalSocket()
    try:
        sock.connectToServer(key)
        if sock.waitForConnected(500):
            sock.write(message.encode("utf-8"))
            sock.waitForBytesWritten(500)
            sock.disconnectFromServer()
            return True
    except Exception:
        pass
    finally:
        try:
            sock.abort()
        except Exception:
            pass
    return False


def _setup_single_instance_server(app: QApplication, window, key: str):
    from PySide6.QtNetwork import QLocalServer

    server = QLocalServer(app)
    try:
        QLocalServer.removeServer(key)
        server.listen(key)
    except Exception:
        return server

    def on_new_connection() -> None:
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            if conn is None:
                continue
            try:
                conn.waitForReadyRead(100)
            except Exception:
                pass

            def activate(_conn=conn) -> None:
                try:
                    if window.isMinimized():
                        window.showNormal()
                    else:
                        window.show()
                    window.raise_()
                    window.activateWindow()
                except Exception:
                    pass
                try:
                    _conn.disconnectFromServer()
                except Exception:
                    pass

            try:
                conn.readyRead.connect(activate)
                QTimer.singleShot(300, activate)
            except Exception:
                activate(conn)

    server.newConnection.connect(on_new_connection)
    return server


def resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="B站弹幕网易云点歌助手")
    parser.add_argument("--offscreen-test", action="store_true", help="离屏自检模式：启动后2秒自动退出")
    args, qt_args = parser.parse_known_args(argv)

    if args.offscreen_test:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if sys.platform.startswith("win"):
        os.environ.setdefault("QT_MEDIA_BACKEND", "windows")

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("BiliOrderSong")
    app.setOrganizationName("BiliOrderSong")

    single_key = _SINGLE_INSTANCE_KEY + ("_offscreen_test" if args.offscreen_test else "")
    if _try_forward_to_existing_instance(single_key, "show"):
        return 0

    font = QFont("Microsoft YaHei UI", 9)
    font.setStyleHint(QFont.StyleHint.SansSerif)
    app.setFont(font)

    icon_candidates = [
        resource_root() / "assets" / "icon.png",
        resource_root() / "assets" / "icon.ico",
    ]
    for icon_path in icon_candidates:
        if icon_path.exists():
            app.setWindowIcon(QIcon(str(icon_path)))
            break

    from app.gui.main_window import MainWindow

    window = MainWindow()
    window.show()
    _instance_server = _setup_single_instance_server(app, window, single_key)

    if args.offscreen_test:
        QTimer.singleShot(2000, app.quit)

    code = app.exec()
    return int(code or 0)


if __name__ == "__main__":
    raise SystemExit(main())

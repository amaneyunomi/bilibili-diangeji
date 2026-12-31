from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core import updater
from app.gui.styles import make_card
from app.version import APP_VERSION, REPO_URL, RELEASES_URL, VERSION_CODE


def _primary(button: QPushButton) -> QPushButton:
    button.setObjectName("primaryButton")
    button.setProperty("primary", True)
    return button


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Task(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn
        self.signals = _Signals()

    def run(self) -> None:
        try:
            self.signals.done.emit(self.fn())
        except Exception as exc:
            self.signals.failed.emit(str(exc) or exc.__class__.__name__)


class AboutPage(QWidget):
    updateStarted = Signal()

    def __init__(self, store: Any, service: Any = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.store = store
        self.service = service
        self._pool = QThreadPool.globalInstance()
        self._busy = False
        self._cancel = False
        self._latest: Any = None
        self._tasks: set[_Task] = set()
        self._last_check_manual: bool = True
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        card, lay = make_card("关于软件", "B 站直播弹幕点歌工具（桌面原生 GUI + OBS 透明叠加层）")
        name_row = QHBoxLayout()
        title = QLabel("B 站直播弹幕点歌助手")
        title.setStyleSheet("font-size: 20px; font-weight: bold;")
        ver = QLabel(f"版本 v{APP_VERSION}（版本代码 {VERSION_CODE}）")
        ver.setStyleSheet("font-size: 14px; color: #4b9fff;")
        name_row.addWidget(title)
        name_row.addWidget(ver)
        name_row.addStretch(1)
        lay.addLayout(name_row)

        repo_lbl = QLabel(f'开源仓库：<a href="{REPO_URL}" style="color:#4c9aff;">{REPO_URL}</a>')
        repo_lbl.setTextInteractionFlags(Qt.TextBrowserInteraction)
        repo_lbl.setOpenExternalLinks(True)
        lay.addWidget(repo_lbl)

        intro = QLabel(
            "本软件开源免费。支持网易云与 B 站扫码登录、网易云歌曲（歌名 / Song ID / 链接）点歌、"
            "B 站视频音频点播、空闲歌单自动循环与 OBS 透明叠加层显示。默认不向网易云上传听歌记录。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color: #a8b0c2;")
        lay.addWidget(intro)

        link_row = QHBoxLayout()
        repo_btn = QPushButton("打开开源仓库")
        repo_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(REPO_URL)))
        rel_btn = QPushButton("查看 Releases 页面")
        rel_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(RELEASES_URL)))
        link_row.addWidget(repo_btn)
        link_row.addWidget(rel_btn)
        link_row.addStretch(1)
        lay.addLayout(link_row)
        root.addWidget(card)

        u_card, u_lay = make_card("自动更新", "从 GitHub Releases 检查并下载最新版本")
        self.auto_check_box = QCheckBox("启动时自动检查更新（仅提示，不自动下载）")
        self.auto_check_box.setChecked(bool(getattr(self.store.config, "auto_check_update", True)))
        self.auto_check_box.toggled.connect(self._save_auto_check)
        u_lay.addWidget(self.auto_check_box)

        mirror_row = QHBoxLayout()
        mirror_row.addWidget(QLabel("更新源："))
        self.mirror_combo = QComboBox()
        self.mirror_combo.setMinimumWidth(330)
        current_mirror = updater.normalize_mirror_choice(getattr(self.store.config, "update_mirror", updater.DEFAULT_MIRROR_CHOICE))
        for opt in updater.MIRROR_OPTIONS:
            self.mirror_combo.addItem(opt["label"], opt["key"])
        index = self.mirror_combo.findData(current_mirror)
        if index < 0:
            self.mirror_combo.addItem(current_mirror, current_mirror)
            index = self.mirror_combo.count() - 1
        self.mirror_combo.setCurrentIndex(max(0, index))
        self.mirror_combo.currentIndexChanged.connect(self._on_mirror_changed)
        mirror_row.addWidget(self.mirror_combo)
        mirror_row.addStretch(1)
        u_lay.addLayout(mirror_row)
        mirror_tip = QLabel("默认「自动选择」：直连优先，连接失败时自动切换可用镜像源。下载加速源仅代理安装包下载，Release 信息查询会自动使用支持接口的源。")
        mirror_tip.setWordWrap(True)
        mirror_tip.setStyleSheet("color: #a8b0c2;")
        u_lay.addWidget(mirror_tip)

        self.status_label = QLabel(f"当前版本 v{APP_VERSION}（代码号 {VERSION_CODE}）。点击「检查更新」查询最新版本。")
        self.status_label.setWordWrap(True)
        u_lay.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.hide()
        u_lay.addWidget(self.progress_bar)

        self.notes_edit = QTextEdit()
        self.notes_edit.setReadOnly(True)
        self.notes_edit.setPlaceholderText("最新版本的更新说明会显示在这里。")
        u_lay.addWidget(self.notes_edit)

        btn_row = QHBoxLayout()
        self.check_btn = _primary(QPushButton("检查更新"))
        self.check_btn.clicked.connect(lambda: self.check_for_updates(manual=True))
        self.download_btn = _primary(QPushButton("下载并安装更新"))
        self.download_btn.setEnabled(False)
        self.download_btn.clicked.connect(self._on_download_clicked)
        self.cancel_btn = QPushButton("取消下载")
        self.cancel_btn.hide()
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)
        btn_row.addWidget(self.check_btn)
        btn_row.addWidget(self.download_btn)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addStretch(1)
        u_lay.addLayout(btn_row)
        root.addWidget(u_card)
        root.addStretch(1)

    def _save_auto_check(self, checked: bool) -> None:
        self.store.update(auto_check_update=bool(checked))

    def _selected_mirror(self) -> str:
        data = self.mirror_combo.currentData()
        return str(data or updater.DEFAULT_MIRROR_CHOICE)

    def _on_mirror_changed(self, _index: int) -> None:
        mirror = self._selected_mirror()
        self.store.update(update_mirror=mirror)
        if self._busy:
            return
        self._latest = None
        self._set_busy(False)
        self.status_label.setText(f"已切换更新源为：{updater.describe_mirror_choice(mirror)}。点击「检查更新」查询最新版本。")

    def current_version(self) -> str:
        return APP_VERSION

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.check_btn.setEnabled(not busy)
        self.download_btn.setEnabled((not busy) and self._latest is not None)

    def _start_task(self, fn, on_done, on_err) -> None:
        task = _Task(fn)
        self._tasks.add(task)

        def ok(res):
            self._tasks.discard(task)
            on_done(res)

        def err(msg):
            self._tasks.discard(task)
            on_err(msg)

        task.signals.done.connect(ok)
        task.signals.failed.connect(err)
        self._pool.start(task)

    def check_for_updates(self, manual: bool = True) -> None:
        if self._busy:
            return
        self._busy = True
        self._last_check_manual = manual
        self.check_btn.setEnabled(False)
        self.download_btn.setEnabled(False)
        mirror = self._selected_mirror()
        self.status_label.setText(f"正在检查更新（更新源：{updater.describe_mirror_choice(mirror)}）...")

        def work():
            release = updater.fetch_latest_release(mirror=mirror)
            if release is not None:
                # 检查阶段就解析 versionCode，避免 UI 线程请求 version.json 卡住
                updater.is_update_available(release, VERSION_CODE, self.current_version(), mirror=mirror)
            return release, manual

        self._start_task(work, self._on_check_result, self._on_check_error)

    def _on_check_result(self, payload: Any) -> None:
        release, manual = payload
        self._latest = release
        self._set_busy(False)
        if release is None:
            self._latest = None
            self.status_label.setText("GitHub 上暂未发布任何 Release 版本。")
            if manual:
                QMessageBox.information(self, "检查更新", "GitHub 上暂未发布任何 Release 版本。")
            return

        self._latest = release
        clean_notes = updater.clean_release_notes(release.notes)
        self.notes_edit.setPlainText(f"{release.tag}  {release.name}\n\n{clean_notes or '（无更新说明）'}")
        remote_code_text = f"，代码号 {release.version_code}" if release.version_code is not None else ""
        if updater.is_update_available(release, VERSION_CODE, self.current_version()):
            self.status_label.setText(
                f"发现新版本 {release.tag}{remote_code_text}（当前版本 v{self.current_version()}，代码号 {VERSION_CODE}）。"
            )
            if manual:
                QMessageBox.information(self, "发现新版本", f"发现新版本 {release.tag}，可点击「下载并安装更新」。")
        else:
            self.status_label.setText(f"当前已是最新版本（v{self.current_version()}，代码号 {VERSION_CODE}）。")
            if manual:
                QMessageBox.information(self, "检查更新", f"当前已是最新版本（v{self.current_version()}）。")

    def _on_check_error(self, msg: str) -> None:
        manual = self._last_check_manual
        self._set_busy(False)
        self.status_label.setText(f"检查更新失败：{msg}")
        if manual:
            QMessageBox.warning(self, "检查更新失败", f"无法连接当前更新源（{updater.describe_mirror_choice(self._selected_mirror())}）：\n{msg}")

    def _is_portable_mode(self) -> bool:
        if not getattr(sys, "frozen", False):
            return True
        exe_dir = Path(sys.executable).resolve().parent
        return not (exe_dir / "_internal").is_dir()

    def _on_download_clicked(self) -> None:
        if self._latest is None or self._busy:
            return
        asset = self._pick_best_asset()
        if asset is None:
            QMessageBox.information(self, "无法自动下载", "未在 Release 中找到可用的 zip/exe 资源，将打开 Releases 页面供手动下载。")
            QDesktopServices.openUrl(QUrl(self._latest.html_url or RELEASES_URL))
            return

        confirm = QMessageBox.question(
            self,
            "确认更新",
            f"即将下载并安装版本 {self._latest.tag}（{asset['name']}）。\n更新期间软件会自动关闭，安装完成后自动重启，是否继续？",
        )
        if confirm != QMessageBox.Yes:
            return

        self._cancel = False
        self._set_busy(True)
        self.download_btn.setEnabled(False)
        self.cancel_btn.show()
        self.progress_bar.setValue(0)
        self.progress_bar.show()
        mirror = self._selected_mirror()
        self.status_label.setText(f"正在下载 {asset['name']}（更新源：{updater.describe_mirror_choice(mirror)}）...")

        dest_dir = Path(tempfile.gettempdir()) / f"bilidgj_update_{uuid.uuid4().hex[:8]}"

        def progress_cb(received: int, total: int) -> None:
            pct = int(received * 100 / total) if total > 0 else 0
            QTimer.singleShot(0, lambda p=pct: self.progress_bar.setValue(max(0, min(100, p))))

        def work():
            return updater.download_asset(
                asset,
                dest_dir,
                progress_cb=progress_cb,
                cancel_check=lambda: self._cancel,
                mirror=mirror,
            )

        self._start_task(work, self._on_download_done, self._on_download_error)

    def _pick_best_asset(self) -> dict[str, Any] | None:
        prefer_zip = not self._is_portable_mode()
        return updater.pick_asset(self._latest.assets, prefer_zip=prefer_zip)

    def _on_cancel_clicked(self) -> None:
        self._cancel = True
        self.status_label.setText("正在取消下载...")

    def _on_download_error(self, msg: str) -> None:
        self.cancel_btn.hide()
        self.progress_bar.hide()
        self._set_busy(False)
        if self._cancel or "取消" in msg:
            self.status_label_set("已取消更新下载。")
        else:
            self.status_label.setText(f"下载更新失败：{msg}")
            QMessageBox.warning(self, "更新失败", f"下载更新包时出错：\n{msg}")

    def status_label_set(self, text: str) -> None:
        self.status_label.setText(text)

    def _on_download_done(self, downloaded: Path) -> None:
        self.cancel_btn.hide()
        self.progress_bar.setValue(100)
        self._set_busy(False)
        if self._cancel:
            self.status_label.setText("已取消更新下载。")
            return

        if not getattr(sys, "frozen", False):
            self.status_label.setText(f"更新包已下载至：{downloaded}（当前为源码运行模式，不自动覆盖）")
            QMessageBox.information(self, "下载完成", f"更新包已下载到：\n{downloaded}\n源码运行模式下请手动解压替换。")
            return

        exe = Path(sys.executable).resolve()
        work_dir = exe.parent / f"_update_{uuid.uuid4().hex[:6]}"
        try:
            script, _ = updater.build_apply_script(os.getpid(), downloaded, exe, work_dir)
        except Exception as exc:
            QMessageBox.critical(self, "更新失败", f"无法创建自动更新脚本：{exc}")
            self.status_label.setText(f"更新脚本生成失败：{exc}")
            return

        self.status_label.setText("正在退出并应用更新...")
        self.updateStarted.emit()
        updater.launch_apply_and_exit(script, on_before_exit=None)
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.closeAllWindows()
            app.quit()

    def shutdown(self) -> None:
        self._cancel = True

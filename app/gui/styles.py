from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGroupBox, QLabel, QVBoxLayout


APP_STYLE: str = """
/* ============================== 全局基础 ============================== */
QWidget {
    font-family: "Microsoft YaHei UI";
    font-size: 13px;
    color: #eef0f8;
}

QMainWindow,
QDialog,
QWidget[page="true"] {
    background-color: #161822;
}

QMainWindow > QWidget#centralwidget,
QMainWindow > QWidget#centralWidget {
    background-color: #161822;
}

QStackedWidget {
    background-color: transparent;
}

QWidget#pageContent,
QWidget#scrollContent {
    background-color: transparent;
}

QLabel {
    color: #eef0f8;
    background-color: transparent;
}

QLabel#pageTitle {
    font-size: 18px;
    font-weight: 700;
    color: #eef0f8;
}

QLabel#sectionTitle {
    font-size: 14px;
    font-weight: 600;
    color: #eef0f8;
}

QLabel#subtitleLabel,
QLabel#hintLabel,
QLabel[role="secondary"] {
    color: #9aa1b5;
    font-size: 12px;
    font-weight: 400;
}

QLabel#statusLabel {
    color: #c6cbdc;
    font-size: 12px;
}

QLabel#accountStatusLabel {
    color: #eef0f8;
    font-weight: 600;
}

/* ============================== 卡片 / 分组 ============================== */
QGroupBox {
    background-color: #1f2230;
    border: 1px solid #2d3142;
    border-radius: 10px;
    margin-top: 14px;
    padding: 14px;
    font-weight: 600;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 14px;
    padding: 0 4px;
    color: #eef0f8;
    background-color: transparent;
    font-weight: 600;
}

QGroupBox[plain="true"] {
    margin-top: 0;
}

QFrame#card {
    background-color: #1f2230;
    border: 1px solid #2d3142;
    border-radius: 10px;
}

QFrame#headerBar {
    background-color: #1a1c28;
    border: 1px solid #2d3142;
    border-radius: 10px;
}

/* ============================== 按钮 ============================== */
QPushButton {
    background-color: #2b3042;
    color: #eef0f8;
    border: 1px solid #383e55;
    border-radius: 6px;
    padding: 7px 14px;
    min-height: 20px;
    font-weight: 500;
}

QPushButton:hover {
    background-color: #383e55;
    border-color: #4a5270;
}

QPushButton:pressed {
    background-color: #242938;
    border-color: #2f3549;
}

QPushButton:disabled {
    background-color: #232634;
    color: #5f667a;
    border-color: #2a2e3e;
}

QPushButton:focus {
    outline: none;
}

QPushButton[primary="true"],
QPushButton[accent="true"],
QPushButton#primaryButton {
    background-color: #ec4141;
    color: #ffffff;
    border: 1px solid #ec4141;
    font-weight: 600;
}

QPushButton[primary="true"]:hover,
QPushButton[accent="true"]:hover,
QPushButton#primaryButton:hover {
    background-color: #d63838;
    border-color: #d63838;
}

QPushButton[primary="true"]:pressed,
QPushButton[accent="true"]:pressed,
QPushButton#primaryButton:pressed {
    background-color: #b52f2f;
    border-color: #b52f2f;
}

QPushButton[primary="true"]:disabled,
QPushButton[accent="true"]:disabled,
QPushButton#primaryButton:disabled {
    background-color: #6d3338;
    color: #c9a3a5;
    border-color: #6d3338;
}

QPushButton[danger="true"],
QPushButton#dangerButton {
    background-color: #3a2430;
    color: #ff8a8a;
    border: 1px solid #6a2f39;
}

QPushButton[danger="true"]:hover,
QPushButton#dangerButton:hover {
    background-color: #ec4141;
    color: #ffffff;
    border-color: #ec4141;
}

QPushButton[danger="true"]:pressed,
QPushButton#dangerButton:pressed {
    background-color: #b52f2f;
    color: #ffffff;
    border-color: #b52f2f;
}

QPushButton[danger="true"]:disabled,
QPushButton#dangerButton:disabled {
    background-color: #2b2229;
    color: #6f5a60;
    border-color: #3a2c33;
}

QPushButton[flat="true"] {
    background-color: transparent;
    border: 1px solid transparent;
    color: #9aa1b5;
    padding: 4px 8px;
}

QPushButton[flat="true"]:hover {
    background-color: #2b3042;
    color: #eef0f8;
}

/* ============================== 输入控件 ============================== */
QLineEdit,
QSpinBox,
QDoubleSpinBox,
QComboBox,
QPlainTextEdit,
QTextEdit {
    background-color: #151824;
    color: #eef0f8;
    border: 1px solid #2d3142;
    border-radius: 6px;
    padding: 6px 10px;
    min-height: 20px;
    selection-background-color: #ec4141;
    selection-color: #ffffff;
}

QLineEdit:hover,
QSpinBox:hover,
QDoubleSpinBox:hover,
QComboBox:hover,
QPlainTextEdit:hover,
QTextEdit:hover {
    border-color: #3a4057;
}

QLineEdit:focus,
QSpinBox:focus,
QDoubleSpinBox:focus,
QComboBox:focus,
QPlainTextEdit:focus,
QTextEdit:focus {
    border: 1px solid #ec4141;
}

QLineEdit:disabled,
QSpinBox:disabled,
QDoubleSpinBox:disabled,
QComboBox:disabled,
QPlainTextEdit:disabled,
QTextEdit:disabled {
    background-color: #1b1e2a;
    color: #6b7186;
    border-color: #262a3a;
}

QLineEdit[readOnly="true"] {
    background-color: #1a1d2a;
    color: #c6cbdc;
    border-color: #2d3142;
}

QLineEdit[readOnly="true"]:focus {
    border: 1px solid #3a4057;
}

QSpinBox,
QDoubleSpinBox {
    padding: 6px 24px 6px 10px;
}

QSpinBox::up-button,
QDoubleSpinBox::up-button,
QSpinBox::down-button,
QDoubleSpinBox::down-button {
    background-color: #252a3a;
    border: none;
    width: 18px;
}

QSpinBox::up-button,
QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    border-top-right-radius: 6px;
}

QSpinBox::down-button,
QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    border-bottom-right-radius: 6px;
}

QSpinBox::up-button:hover,
QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover,
QDoubleSpinBox::down-button:hover {
    background-color: #363c52;
}

QComboBox {
    padding-right: 26px;
}

QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 24px;
    border: none;
    background-color: transparent;
}

QComboBox QAbstractItemView {
    background-color: #1f2230;
    color: #eef0f8;
    border: 1px solid #2d3142;
    border-radius: 6px;
    outline: 0;
    padding: 4px;
    selection-background-color: #3a2430;
    selection-color: #ffffff;
}

QComboBox QAbstractItemView::item {
    min-height: 26px;
    padding: 4px 8px;
    border-radius: 4px;
}

QPlainTextEdit,
QTextEdit {
    padding: 8px 10px;
}

/* ============================== 复选框 ============================== */
QCheckBox {
    color: #eef0f8;
    spacing: 8px;
    background-color: transparent;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border: 1px solid #3a4057;
    border-radius: 4px;
    background-color: #151824;
}

QCheckBox::indicator:hover {
    border-color: #ec4141;
}

QCheckBox::indicator:checked {
    background-color: #ec4141;
    border-color: #ec4141;
}

QCheckBox::indicator:disabled {
    background-color: #232634;
    border-color: #2a2e3e;
}

/* ============================== 表格 / 列表 ============================== */
QTableWidget,
QTableView {
    background-color: #1a1c28;
    alternate-background-color: #202332;
    color: #eef0f8;
    border: 1px solid #2d3142;
    border-radius: 8px;
    gridline-color: transparent;
    outline: 0;
    selection-background-color: #3a2430;
    selection-color: #ffffff;
}

QTableWidget::item,
QTableView::item {
    padding: 6px 8px;
    border: none;
}

QTableWidget::item:hover,
QTableView::item:hover {
    background-color: #262a3a;
}

QTableWidget::item:selected,
QTableView::item:selected {
    background-color: #3a2430;
    color: #ffffff;
}

QHeaderView {
    background-color: #242838;
    border: none;
}

QHeaderView::section {
    background-color: #242838;
    color: #9aa1b5;
    border: none;
    border-bottom: 1px solid #2d3142;
    padding: 8px 10px;
    font-weight: 600;
}

QHeaderView::section:hover {
    color: #eef0f8;
}

QTableCornerButton::section {
    background-color: #242838;
    border: none;
}

QListWidget {
    background-color: #1a1c28;
    alternate-background-color: #202332;
    color: #eef0f8;
    border: 1px solid #2d3142;
    border-radius: 8px;
    outline: 0;
    padding: 4px;
}

QListWidget::item {
    padding: 6px 8px;
    border-radius: 6px;
    margin: 2px 0;
}

QListWidget::item:hover {
    background-color: #242838;
}

QListWidget::item:selected {
    background-color: #3a2430;
    color: #ffffff;
}

/* ============================== 左侧导航 ============================== */
QListWidget#navList {
    background-color: #12141d;
    border: none;
    border-right: 1px solid #252938;
    border-radius: 0;
    padding: 12px 8px;
    outline: 0;
    font-size: 14px;
    min-width: 180px;
    max-width: 180px;
}

QListWidget#navList::item {
    height: 44px;
    padding: 0 12px;
    margin: 4px 0;
    border-radius: 8px;
    border-left: 3px solid transparent;
    color: #9aa1b5;
}

QListWidget#navList::item:hover {
    background-color: #1f2230;
    color: #eef0f8;
}

QListWidget#navList::item:selected {
    background-color: #2b1d26;
    color: #ffffff;
    border-left: 3px solid #ec4141;
    font-weight: 600;
}

/* ============================== 进度条 ============================== */
QProgressBar {
    background-color: #262a3a;
    border: none;
    border-radius: 3px;
    min-height: 6px;
    max-height: 6px;
    text-align: center;
    color: transparent;
}

QProgressBar::chunk {
    background-color: #ec4141;
    border-radius: 3px;
}

QSlider#volumeSlider {
    min-height: 22px;
    max-height: 22px;
}

QSlider#volumeSlider::groove:horizontal {
    background: #2b3042;
    height: 6px;
    border-radius: 3px;
}

QSlider#volumeSlider::sub-page:horizontal {
    background: #ec4141;
    height: 6px;
    border-radius: 3px;
}

QSlider#volumeSlider::add-page:horizontal {
    background: #2b3042;
    height: 6px;
    border-radius: 3px;
}

QSlider#volumeSlider::handle:horizontal {
    background: #ffffff;
    border: 2px solid #ec4141;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 8px;
}

QSlider#volumeSlider::handle:horizontal:hover {
    background: #ffe3e3;
}

/* ============================== 标签页 ============================== */
QTabWidget::pane {
    background-color: #1a1c28;
    border: 1px solid #2d3142;
    border-radius: 8px;
    top: -1px;
}

QTabBar::tab {
    background-color: transparent;
    color: #9aa1b5;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 8px 18px;
    font-weight: 500;
}

QTabBar::tab:hover {
    color: #eef0f8;
}

QTabBar::tab:selected {
    color: #eef0f8;
    border-bottom: 2px solid #ec4141;
}

/* ============================== 滚动条 ============================== */
QScrollArea {
    background-color: transparent;
    border: none;
}

QAbstractScrollArea::corner {
    background-color: transparent;
}

QScrollBar:vertical {
    background-color: transparent;
    width: 8px;
    margin: 2px 1px;
}

QScrollBar::handle:vertical {
    background-color: #353b50;
    min-height: 30px;
    border-radius: 3px;
}

QScrollBar::handle:vertical:hover {
    background-color: #4a526e;
}

QScrollBar::handle:vertical:pressed {
    background-color: #ec4141;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
    background: none;
    border: none;
}

QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background-color: transparent;
}

QScrollBar:horizontal {
    background-color: transparent;
    height: 8px;
    margin: 1px 2px;
}

QScrollBar::handle:horizontal {
    background-color: #353b50;
    min-width: 30px;
    border-radius: 3px;
}

QScrollBar::handle:horizontal:hover {
    background-color: #4a526e;
}

QScrollBar::handle:horizontal:pressed {
    background-color: #ec4141;
}

QScrollBar::add-line:horizontal,
QScrollBar::sub-line:horizontal {
    width: 0;
    background: none;
    border: none;
}

QScrollBar::add-page:horizontal,
QScrollBar::sub-page:horizontal {
    background-color: transparent;
}

/* ============================== 菜单 / 提示 / 其他 ============================== */
QMenu {
    background-color: #1f2230;
    color: #eef0f8;
    border: 1px solid #2d3142;
    border-radius: 8px;
    padding: 6px;
}

QMenu::item {
    padding: 6px 24px 6px 12px;
    border-radius: 6px;
    background-color: transparent;
}

QMenu::item:selected {
    background-color: #3a2430;
    color: #ffffff;
}

QMenu::item:disabled {
    color: #5f667a;
}

QMenu::separator {
    height: 1px;
    background-color: #2d3142;
    margin: 6px 4px;
}

QToolTip {
    background-color: #242838;
    color: #eef0f8;
    border: 1px solid #3a4057;
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 12px;
}

QStatusBar {
    background-color: #1a1c28;
    color: #9aa1b5;
    border-top: 1px solid #2d3142;
}

QStatusBar::item {
    border: none;
}

QMenuBar {
    background-color: #161822;
    color: #eef0f8;
    border: none;
}

QMenuBar::item {
    background-color: transparent;
    padding: 6px 10px;
}

QMenuBar::item:selected {
    background-color: #2b3042;
    border-radius: 4px;
}

QSplitter::handle {
    background-color: #2d3142;
}

QSplitter::handle:horizontal {
    width: 4px;
}

QSplitter::handle:vertical {
    height: 4px;
}

QMessageBox {
    background-color: #1f2230;
}

QLabel#nowPlayingTitle { font-size: 20px; font-weight: bold; color: #ffffff; }
QLabel#ordererLabel { font-size: 12px; color: #ec4141; }
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow { image: none; border-left: 4px solid transparent; border-right: 4px solid transparent; border-bottom: 5px solid #aab2c8; width: 0; height: 0; }
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: none; border-left: 4px solid transparent; border-right: 4px solid transparent; border-top: 5px solid #aab2c8; width: 0; height: 0; }
"""


def make_card(title: str = "", subtitle: str = "") -> tuple[QGroupBox, QVBoxLayout]:
    """创建一个带深色卡片样式的 QGroupBox 以及其内部垂直布局。"""
    box = QGroupBox()
    box.setObjectName("card")
    if title:
        box.setTitle(title)
    else:
        box.setProperty("plain", True)

    layout = QVBoxLayout(box)
    layout.setContentsMargins(4, 4, 4, 4)
    layout.setSpacing(10)

    if subtitle:
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName("subtitleLabel")
        subtitle_label.setWordWrap(True)
        subtitle_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(subtitle_label)

    return box, layout

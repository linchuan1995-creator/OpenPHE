"""Modern engineering UI theme (QSS) and programmatic chevron PHE application icon."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPen, QPixmap

APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #f4f7f9;
    color: #0f172a;
}
QWidget {
    font-family: "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 12px;
    color: #1e293b;
}

/* Toolbar */
QToolBar {
    background: #ffffff;
    border-bottom: 1px solid #dbe4ea;
    spacing: 6px;
    padding: 6px 12px;
}
QToolButton {
    background: transparent;
    color: #1e293b;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 12px;
    font-size: 12.5px;
    font-weight: 500;
}
QToolButton:hover {
    background: #e6f4f1;
    color: #0f766e;
    border-color: #b5dfd7;
}
QToolButton:pressed {
    background: #ccebe5;
}
QToolButton#PrimaryRunBtn {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0f766e, stop:1 #14b8a6);
    color: #ffffff;
    font-weight: 700;
    border: none;
    padding: 6px 20px;
    border-radius: 6px;
}
QToolButton#PrimaryRunBtn:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #115e59, stop:1 #0f766e);
}
QToolButton#PrimaryRunBtn:disabled {
    background: #94a3b8;
}

/* Tabs (Clean modern flat top-tab style) */
QTabWidget::pane {
    background: #ffffff;
    border: 1px solid #d5e0e6;
    border-radius: 7px;
    top: -1px;
}
QTabBar::tab {
    background: #eef3f6;
    color: #475569;
    border: 1px solid #d5e0e6;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 7px 14px;
    margin-right: 3px;
    font-weight: 500;
}
QTabBar::tab:hover {
    background: #f8fbfc;
    color: #0f766e;
}
QTabBar::tab:selected {
    background: #ffffff;
    color: #0f766e;
    font-weight: 700;
    border-top: 2.5px solid #0f766e;
}

/* GroupBoxes as elevated cards */
QGroupBox {
    background: #ffffff;
    border: 1px solid #e2e8f0;
    border-radius: 8px;
    margin-top: 12px;
    padding: 12px 10px 10px 10px;
    font-weight: 700;
    color: #0f172a;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 6px;
    color: #0f766e;
    background: #ffffff;
}

/* Inputs */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 5px;
    padding: 4px 8px;
    min-height: 22px;
    selection-background-color: #0f766e;
}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover {
    border-color: #94a3b8;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border: 1.5px solid #0f766e;
    background: #f8fffe;
}
QComboBox::drop-down {
    border: none;
    width: 22px;
}
QComboBox QAbstractItemView {
    background: #ffffff;
    color: #0f172a;
    border: 1px solid #cbd5e1;
    selection-background-color: #0f766e;
    selection-color: #ffffff;
    outline: 0;
    padding: 2px;
}
QComboBox QAbstractItemView::item {
    min-height: 24px;
    padding: 3px 8px;
}
QMenu {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    padding: 4px;
}
QMenu::item {
    padding: 6px 18px;
    border-radius: 4px;
}
QMenu::item:selected {
    background: #0f766e;
    color: #ffffff;
}

/* Buttons */
QPushButton {
    background: #ffffff;
    color: #1e293b;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 5px 12px;
    font-weight: 500;
}
QPushButton:hover {
    background: #f1f5f9;
    border-color: #94a3b8;
}
QPushButton:pressed {
    background: #e2e8f0;
}
QPushButton:disabled {
    background: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}
QPushButton#QuickViewBtn {
    background: #0f766e;
    color: #ffffff;
    border: none;
    border-radius: 6px;
    padding: 6px 10px;
    font-weight: 600;
}
QPushButton#QuickViewBtn:hover {
    background: #115e59;
}
QPushButton#AccentOutlineBtn {
    background: #f0fdfa;
    color: #0f766e;
    border: 1px solid #5eead4;
    border-radius: 6px;
    padding: 5px 12px;
    font-weight: 600;
}
QPushButton#AccentOutlineBtn:hover {
    background: #ccfbf1;
    border-color: #0f766e;
}
QPushButton#CamBtn {
    background: #0f766e;
    color: #ffffff;
    border: none;
    border-radius: 5px;
    padding: 4px 10px;
    font-size: 11.5px;
    font-weight: 600;
}
QPushButton#CamBtn:hover {
    background: #115e59;
}

/* Sliders */
QSlider::groove:horizontal {
    height: 5px;
    background: #d5e0e6;
    border-radius: 3px;
}
QSlider::sub-page:horizontal {
    background: #0f766e;
    border-radius: 3px;
}
QSlider::handle:horizontal {
    background: #0f766e;
    border: 2px solid #ffffff;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 8px;
}

/* Tables (Mint-emerald engineering header) */
QTableWidget {
    background: #ffffff;
    alternate-background-color: #f8fbfa;
    gridline-color: #e2ebe8;
    border: 1px solid #d5e0e6;
    border-radius: 6px;
    selection-background-color: #ccfbf1;
    selection-color: #0f172a;
}
QHeaderView::section {
    background: #e6f4f1;
    color: #0f5f58;
    font-weight: 700;
    border: none;
    border-right: 1px solid #cfe5df;
    border-bottom: 1px solid #b5d8cf;
    padding: 6px 8px;
}

/* ScrollAreas & Splitters */
QScrollArea {
    border: none;
    background: transparent;
}
QSplitter::handle {
    background: #e2e8f0;
    width: 4px;
    height: 4px;
}
QSplitter::handle:hover {
    background: #0f766e;
}

/* StatusBar & Progress */
QStatusBar {
    background: #ffffff;
    border-top: 1px solid #cbd5e1;
    color: #334155;
}
QProgressBar {
    background: #e2e8f0;
    border: none;
    border-radius: 5px;
    text-align: center;
    height: 14px;
    font-size: 10px;
}
QProgressBar::chunk {
    background: #0f766e;
    border-radius: 5px;
}
"""


def make_app_icon() -> QIcon:
    """Create a crisp chevron plate heat exchanger emblem icon programmatically."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    grad = QLinearGradient(0, 0, 64, 64)
    grad.setColorAt(0.0, QColor("#0f766e"))
    grad.setColorAt(1.0, QColor("#115e59"))
    p.setBrush(grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(4, 4, 56, 56, 12, 12)

    # Chevron herringbone ridges
    pen = QPen(QColor("#ccfbf1"), 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    for y in (19, 29, 39, 49):
        p.drawPolyline([QPointF(15, y), QPointF(32, y - 8), QPointF(49, y)])

    # Hot (red) & Cold (cyan) corner ports
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#f87171"))
    p.drawEllipse(12, 10, 8, 8)
    p.setBrush(QColor("#38bdf8"))
    p.drawEllipse(44, 46, 8, 8)

    p.end()
    return QIcon(pm)

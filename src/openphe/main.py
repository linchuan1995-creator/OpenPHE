"""Application entry point for OpenPHE desktop software."""

from __future__ import annotations

import multiprocessing
import sys

import matplotlib
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

# Configure Matplotlib Chinese font cleanly before importing canvases
matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
matplotlib.rcParams["axes.unicode_minus"] = False

from openphe.gui.main_window import MainWindow
from openphe.gui.theme import APP_STYLESHEET, make_app_icon


def main() -> int:
    multiprocessing.freeze_support()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei", 9))
    app.setStyleSheet(APP_STYLESHEET)
    app.setWindowIcon(make_app_icon())

    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

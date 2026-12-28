"""In-app Open Literature, Correlations, Handbooks & Public Datasets reference dialog."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..correlations.references import LITERATURE_CATALOG


class LiteratureDialog(QDialog):
    """Browse built-in and reference PHE heat-transfer literature & copy citations."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("OpenPHE — 权威公开文献、关联式与工程数据源参考库")
        self.resize(1020, 560)
        self._filtered: list[dict[str, str]] = []

        root = QVBoxLayout(self)
        root.setSpacing(8)

        hdr = QLabel(
            "OpenPHE 全部计算引擎严格基于以下国际公开发表的工程传热文献与开源/标准物性库构建，"
            "不含任何商业软件私有数据。您可以随时查看适用范围或复制引用条目写入工程计算书。"
        )
        hdr.setWordWrap(True)
        hdr.setStyleSheet("color: #334155; background: #e2f1ef; padding: 8px 10px; border-radius: 6px;")
        root.addWidget(hdr)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("按类别筛选:"))
        self.cmb_cat = QComboBox()
        self.cmb_cat.addItem("全部类别", "all")
        cats: list[str] = []
        for item in LITERATURE_CATALOG:
            if item["category"] not in cats:
                cats.append(item["category"])
                self.cmb_cat.addItem(item["category"], item["category"])
        self.cmb_cat.currentIndexChanged.connect(self._refresh)
        bar.addWidget(self.cmb_cat)
        bar.addStretch(1)

        btn_copy = QPushButton("复制选中条目引文")
        btn_copy.clicked.connect(self._copy_selected)
        bar.addWidget(btn_copy)
        root.addLayout(bar)

        self.tbl = QTableWidget(0, 5)
        self.tbl.setHorizontalHeaderLabels(["类别", "关联式 / 资源名称", "状态", "适用范围与特点", "完整参考文献引文"])
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setWordWrap(True)
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.tbl.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.tbl, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)

        self._refresh()

    def _refresh(self) -> None:
        cat = str(self.cmb_cat.currentData() or "all")
        self._filtered = [x for x in LITERATURE_CATALOG if cat == "all" or x["category"] == cat]
        self.tbl.setRowCount(len(self._filtered))
        for r, item in enumerate(self._filtered):
            vals = [item["category"], item["name"], item["status"], item["scope"], item["citation"]]
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl.setItem(r, c, it)
        self.tbl.resizeRowsToContents()

    def _copy_selected(self) -> None:
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._filtered):
            QMessageBox.information(self, "提示", "请先选中一条文献记录。")
            return
        item = self._filtered[row]
        txt = f"{item['name']} — {item['citation']}"
        QApplication.clipboard().setText(txt)
        QMessageBox.information(self, "已复制", f"已复制到剪贴板：\n{txt}")

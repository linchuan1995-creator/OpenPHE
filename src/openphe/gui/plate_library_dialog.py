"""Open Plate Library management dialog (search, apply, add/save, delete, CSV import/export)."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..models.plate_library import PlateLibrary, PlateLibraryEntry


class PlateLibraryDialog(QDialog):
    """Interactive dialog to browse, filter, manage, and select open plate templates."""

    def __init__(
        self,
        library: PlateLibrary,
        current_entry: Optional[PlateLibraryEntry] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("OpenPHE 自建开放板片模板库")
        self.resize(980, 560)
        self.library = library
        self._current_entry = current_entry
        self.selected_entry: Optional[PlateLibraryEntry] = None
        self._filtered: list[PlateLibraryEntry] = []

        root = QVBoxLayout(self)
        root.setSpacing(8)

        # Filter bar
        fbar = QHBoxLayout()
        fbar.addWidget(QLabel("筛选类型:"))
        self.cmb_filter = QComboBox()
        self.cmb_filter.addItem("全部板型", "all")
        self.cmb_filter.addItem("钎焊式 (BPHE)", "brazed")
        self.cmb_filter.addItem("可拆卸垫片式 (GPHE)", "gasketed")
        self.cmb_filter.currentIndexChanged.connect(self._refresh_table)
        fbar.addWidget(self.cmb_filter)

        fbar.addWidget(QLabel("关键字:"))
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("按型号、适用工况或备注检索...")
        self.ed_search.textChanged.connect(self._refresh_table)
        fbar.addWidget(self.ed_search, 1)

        btn_imp = QPushButton("导入 CSV 板片库")
        btn_exp = QPushButton("导出 CSV 板片库")
        btn_imp.clicked.connect(self._import_csv)
        btn_exp.clicked.connect(self._export_csv)
        fbar.addWidget(btn_imp)
        fbar.addWidget(btn_exp)
        root.addLayout(fbar)

        # Table
        self.tbl = QTableWidget(0, 12)
        self.tbl.setHorizontalHeaderLabels([
            "板片型号", "类型", "L×W (mm)", "波深/节距", "β (°)",
            "板厚 δ", "角孔 D_p", "单片面积 (m²)", "片数范围", "标定状态", "适用工况", "备注",
        ])
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        self.tbl.cellDoubleClicked.connect(lambda _r, _c: self._apply_selected())
        root.addWidget(self.tbl, 1)

        # Bottom action buttons
        bbar = QHBoxLayout()
        btn_save_cur = QPushButton("将当前编辑板片存入库")
        btn_save_cur.clicked.connect(self._save_current_to_lib)
        btn_clear_cal = QPushButton("清除标定")
        btn_clear_cal.setToolTip("将选中板型恢复为「通用文献」状态（清除已固化的标定倍率或幂律）")
        btn_clear_cal.clicked.connect(self._clear_selected_calibration)
        btn_del = QPushButton("删除选中板型")
        btn_del.clicked.connect(self._delete_selected)
        bbar.addWidget(btn_save_cur)
        bbar.addWidget(btn_clear_cal)
        bbar.addWidget(btn_del)
        bbar.addStretch(1)

        btn_cancel = QPushButton("关闭")
        btn_cancel.clicked.connect(self.reject)
        btn_apply = QPushButton("采用选中板型")
        btn_apply.setStyleSheet("background: #0f766e; color: white; font-weight: bold; padding: 6px 18px;")
        btn_apply.clicked.connect(self._apply_selected)
        bbar.addWidget(btn_cancel)
        bbar.addWidget(btn_apply)
        root.addLayout(bbar)

        self._refresh_table()

    def _refresh_table(self) -> None:
        ftype = str(self.cmb_filter.currentData() or "all")
        kw = self.ed_search.text().strip().lower()
        self._filtered = []
        for e in self.library.entries:
            if ftype != "all" and e.exchanger_type != ftype:
                continue
            hay = f"{e.plate.name} {e.duty_tags} {e.notes} {e.plate.material}".lower()
            if kw and kw not in hay:
                continue
            self._filtered.append(e)

        self.tbl.setRowCount(len(self._filtered))
        for r, e in enumerate(self._filtered):
            p = e.plate
            ch_h = p.hot_channel
            ch_c = p.cold_channel
            type_txt = ("钎焊 BPHE" if e.exchanger_type == "brazed" else "垫片 GPHE") + (" [非对称]" if p.asymmetric else "")
            depth_txt = f"{ch_h.b_press:.2f}/{ch_c.b_press:.2f}" if p.asymmetric else f"{ch_h.b_press:.2f}/{ch_h.pitch:.1f}"
            beta_txt = f"{ch_h.beta:.0f}/{ch_c.beta:.0f}" if p.asymmetric else f"{ch_h.beta:.0f}"
            dp_txt = f"{ch_h.D_port:.0f}/{ch_c.D_port:.0f}" if (p.asymmetric and abs(ch_h.D_port - ch_c.D_port) > 0.5) else f"{ch_h.D_port:.0f}"
            vals = [
                p.name,
                type_txt,
                f"{p.L_p:.0f}×{p.W_p:.0f}",
                depth_txt,
                beta_txt,
                f"{p.delta:.2f}",
                dp_txt,
                f"{p.A_plate_m2:.4f}",
                f"{e.n_min}~{e.n_max}",
                e.calibration_badge,
                e.duty_tags,
                e.notes,
            ]
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if c == 9 and e.is_calibrated:
                    it.setForeground(QColor("#0f766e"))
                self.tbl.setItem(r, c, it)

    def _apply_selected(self) -> None:
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._filtered):
            QMessageBox.information(self, "提示", "请先在列表中选择一种板片型号。")
            return
        self.selected_entry = self._filtered[row]
        self.accept()

    def _save_current_to_lib(self) -> None:
        if self._current_entry is None:
            return
        try:
            saved, preserved = self.library.upsert_from_payload(
                self._current_entry.to_dict(),
                allow_rating_overwrite=False,
            )
            self._refresh_table()
            extra = (
                f"\n（已保留原有额定限值：{saved.n_min}–{saved.n_max} 片，{saved.P_design_MPa:.2f} MPa）"
                if preserved
                else ""
            )
            QMessageBox.information(self, "已存入板片库", f"已将「{saved.plate.name}」保存到开放板片库:\n{self.library.path}{extra}")
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", f"无法写入板片库文件：\n{exc}")

    def _clear_selected_calibration(self) -> None:
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._filtered):
            QMessageBox.information(self, "提示", "请先选择一种板片型号。")
            return
        entry = self._filtered[row]
        if not entry.is_calibrated:
            QMessageBox.information(self, "提示", f"「{entry.plate.name}」当前已是通用文献状态，无需清除标定。")
            return
        ans = QMessageBox.question(
            self, "确认清除标定",
            f"确定清除「{entry.plate.name}」的已固化标定（{entry.calibration_badge}），恢复为通用文献关联式吗？",
        )
        if ans == QMessageBox.StandardButton.Yes:
            try:
                cleared = self.library.clear_calibration_only(
                    entry.plate.name,
                    entry.exchanger_type,
                    expected_geometry_digest=entry.geometry_digest(),
                )
                if (
                    self._current_entry is not None
                    and self._current_entry.plate.name == cleared.plate.name
                    and self._current_entry.exchanger_type == cleared.exchanger_type
                ):
                    self._current_entry.calib_mode = cleared.calib_mode
                    self._current_entry.calibration_stale = cleared.calibration_stale
                    self._current_entry.calib_ht_scale = cleared.calib_ht_scale
                    self._current_entry.calib_dp_scale = cleared.calib_dp_scale
                    self._current_entry.custom_C = cleared.custom_C
                    self._current_entry.custom_m = cleared.custom_m
                    self._current_entry.custom_n = cleared.custom_n
                    self._current_entry.custom_K1 = cleared.custom_K1
                    self._current_entry.custom_n1 = cleared.custom_n1
                    self._current_entry.calib_mape_pct = cleared.calib_mape_pct
                    self._current_entry.calib_note = cleared.calib_note
                    self._current_entry.calib_base_corr_hot = cleared.calib_base_corr_hot
                    self._current_entry.calib_base_corr_cold = cleared.calib_base_corr_cold
                    self._current_entry.P_design_MPa = cleared.P_design_MPa
                    self._current_entry.n_min = cleared.n_min
                    self._current_entry.n_max = cleared.n_max
                self._refresh_table()
            except Exception as exc:
                self._refresh_table()
                QMessageBox.warning(self, "更新失败", f"无法清除板片标定（已刷新最新库记录）：\n{exc}")

    def _delete_selected(self) -> None:
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._filtered):
            return
        entry = self._filtered[row]
        ans = QMessageBox.question(self, "确认删除", f"确定要从本地库中删除「{entry.plate.name}」吗？")
        if ans == QMessageBox.StandardButton.Yes:
            try:
                self.library.delete_by_name(entry.plate.name, entry.exchanger_type)
                self._refresh_table()
            except Exception as exc:
                QMessageBox.warning(self, "删除失败", f"无法更新板片库文件：\n{exc}")

    def _import_csv(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "导入 CSV 板片库", "", "CSV 文件 (*.csv)")
        if not fp:
            return
        try:
            n = self.library.import_csv(fp)
            self._refresh_table()
            warns = getattr(self.library, "last_import_warnings", [])
            msg = f"已导入/更新 {n} 种板片模板（支持 SI / 英制与水平/主流波纹角自动换算）。"
            if warns:
                msg += "\n\n⚠ 几何防呆校验提醒：\n• " + "\n• ".join(warns[:8])
                QMessageBox.warning(self, "导入完成（含校验提醒）", msg)
            else:
                QMessageBox.information(self, "导入成功", msg)
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", str(exc))

    def _export_csv(self) -> None:
        fp, _ = QFileDialog.getSaveFileName(self, "导出开放板片库 CSV", "openphe_plate_library.csv", "CSV 文件 (*.csv)")
        if not fp:
            return
        try:
            out = self.library.export_csv(fp)
            QMessageBox.information(self, "导出成功", f"板片库已导出至:\n{out}")
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

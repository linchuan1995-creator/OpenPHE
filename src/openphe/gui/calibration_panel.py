"""Experimental test-bench calibration panel with CSV/Excel batch import, power-law fitting, and parity plot."""

from __future__ import annotations

from typing import Callable, Optional

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..models.fluid_case import FLOW_UNITS
from ..models.plate_library import PlateLibrary, PlateLibraryEntry
from ..models.project import PHEProject
from ..properties.backend import PropertyEngine
from ..solver.calibration import (
    CalibrationPoint,
    CalibrationResult,
    _normalize_unit,
    export_calibration_report_csv,
    export_calibration_template_csv,
    load_calibration_points_from_file,
    run_calibration,
)


class _CalibrationWorker(QThread):
    finishedOk = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, project: PHEProject, pts: list[CalibrationPoint], eng: PropertyEngine, mode: str) -> None:
        super().__init__()
        self._project = project
        self._pts = pts
        self._eng = eng
        self._mode = mode

    def run(self) -> None:
        try:
            res = run_calibration(
                self._project,
                self._pts,
                self._eng,
                fit_mode=self._mode,
                cancel_check=self.isInterruptionRequested,
            )
            self.finishedOk.emit(res)
        except InterruptedError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class CalibrationPanel(QWidget):
    """Input or batch-import experimental points (CSV/Excel), fit parameters, and visualize parity errors."""

    calibrationApplied = Signal(float, float)
    powerLawApplied = Signal(float, float, float, float)

    def __init__(
        self,
        get_project: Callable[[], PHEProject],
        get_engine: Callable[[], PropertyEngine],
        library: Optional[PlateLibrary] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._get_project = get_project
        self._get_engine = get_engine
        self._library = library
        self._last_fit: Optional[CalibrationResult] = None
        self._worker: Optional[_CalibrationWorker] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        # Top bar: default flow units + fit mode + batch CSV/Excel buttons
        top = QHBoxLayout()
        top.addWidget(QLabel("默认热侧单位:"))
        self.cmb_u_hot = QComboBox()
        self.cmb_u_hot.addItems(list(FLOW_UNITS))
        top.addWidget(self.cmb_u_hot)

        top.addWidget(QLabel("默认冷侧单位:"))
        self.cmb_u_cold = QComboBox()
        self.cmb_u_cold.addItems(list(FLOW_UNITS))
        top.addWidget(self.cmb_u_cold)

        top.addWidget(QLabel("拟合模式:"))
        self.cmb_mode = QComboBox()
        self.cmb_mode.addItem("双倍率修正 (全关联式通用)", "scale")
        self.cmb_mode.addItem("自定义幂律 (C, m, K1, n1)", "power_law")
        top.addWidget(self.cmb_mode)

        top.addStretch(1)

        btn_tpl = QPushButton("下载 CSV 模板")
        btn_imp = QPushButton("导入实测 CSV/Excel")
        btn_imp.setStyleSheet("color: #1d4ed8; font-weight: bold;")
        btn_exp = QPushButton("导出标定报告")
        btn_tpl.clicked.connect(self._download_template)
        btn_imp.clicked.connect(self._import_batch_file)
        btn_exp.clicked.connect(self._export_report)
        top.addWidget(btn_tpl)
        top.addWidget(btn_imp)
        top.addWidget(btn_exp)
        root.addLayout(top)

        # Input table (11 columns: explicit per-row hot_unit & cold_unit so mixed-unit CSV imports stay exact)
        self.tbl_in = QTableWidget(0, 11)
        self.tbl_in.setHorizontalHeaderLabels([
            "测点", "热侧流量", "热侧单位", "冷侧流量", "冷侧单位",
            "热侧 T_in (°C)", "冷侧 T_in (°C)",
            "实测 Q (kW)", "实测 ΔP_热 (kPa)", "实测 ΔP_冷 (kPa)", "备注",
        ])
        self.tbl_in.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_in.horizontalHeader().setStretchLastSection(True)
        self.tbl_in.verticalHeader().setVisible(False)
        self.tbl_in.setAlternatingRowColors(True)
        root.addWidget(self.tbl_in, 2)

        # Action buttons
        btns = QHBoxLayout()
        b_add = QPushButton("添加空测点")
        b_fill = QPushButton("用当前工况填充")
        b_del = QPushButton("删除选中行")
        b_clear = QPushButton("清空测点")
        self.btn_fit = QPushButton("一键批量拟合标定")
        self.btn_fit.setStyleSheet("background: #0f766e; color: white; font-weight: bold; padding: 5px 14px;")
        self.pbar_fit = QProgressBar()
        self.pbar_fit.setMaximumWidth(120)
        self.pbar_fit.setVisible(False)
        self.btn_apply = QPushButton("应用标定参数到当前方案")
        self.btn_apply.setEnabled(False)
        self.btn_save_lib = QPushButton("固化标定至板片库")
        self.btn_save_lib.setEnabled(False)
        self.btn_save_lib.setToolTip("将拟合得到的专属修正系数绑定保存到当前板型模板，后续批量选型自动生效")

        b_add.clicked.connect(self._add_blank_row)
        b_fill.clicked.connect(self._fill_from_current)
        b_del.clicked.connect(self._delete_selected)
        b_clear.clicked.connect(lambda: self.tbl_in.setRowCount(0))
        self.btn_fit.clicked.connect(self._run_fit_async)
        self.btn_apply.clicked.connect(self._apply_fit)
        self.btn_save_lib.clicked.connect(self._save_fit_to_library)

        for b in (b_add, b_fill, b_del, b_clear, self.btn_fit, self.pbar_fit, self.btn_apply, self.btn_save_lib):
            btns.addWidget(b)
        root.addLayout(btns)

        self.lbl_status = QLabel("支持手动输入或批量导入实测 CSV / Excel 试验数据，拟合完成后自动绘制 ±5%/±10% 误差带对比图。")
        self.lbl_status.setStyleSheet("color: #334155; font-size: 12px;")
        root.addWidget(self.lbl_status)

        # Bottom splitter: comparison table + 45-degree Parity Plot
        bot_split = QSplitter()
        self.tbl_out = QTableWidget(0, 7)
        self.tbl_out.setHorizontalHeaderLabels([
            "测点", "实测 Q (kW)", "预测 Q (kW)", "Q 偏差 (%)",
            "热ΔP 实测/预测", "冷ΔP 实测/预测", "压降最大偏差 (%)",
        ])
        self.tbl_out.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_out.verticalHeader().setVisible(False)
        self.tbl_out.setAlternatingRowColors(True)

        self.fig = Figure(figsize=(4.6, 3.0), dpi=96, facecolor="#ffffff")
        self.canvas = FigureCanvasQTAgg(self.fig)
        bot_split.addWidget(self.tbl_out)
        bot_split.addWidget(self.canvas)
        bot_split.setSizes([520, 380])
        root.addWidget(bot_split, 2)

    def _append_point_row(self, pt: CalibrationPoint) -> None:
        r = self.tbl_in.rowCount()
        self.tbl_in.insertRow(r)
        vals = [
            pt.label,
            f"{pt.hot_flow:.4g}",
            pt.hot_unit,
            f"{pt.cold_flow:.4g}",
            pt.cold_unit,
            f"{pt.T_hot_in_C:.2f}",
            f"{pt.T_cold_in_C:.2f}",
            f"{pt.Q_meas_kW:.2f}",
            f"{pt.dP_hot_meas_kPa:.2f}",
            f"{pt.dP_cold_meas_kPa:.2f}",
            pt.notes,
        ]
        for c, val in enumerate(vals):
            self.tbl_in.setItem(r, c, QTableWidgetItem(val))

    def _add_blank_row(self) -> None:
        r = self.tbl_in.rowCount()
        self._append_point_row(CalibrationPoint(
            label=f"P{r+1}",
            hot_flow=10.0,
            hot_unit=self.cmb_u_hot.currentText(),
            cold_flow=10.0,
            cold_unit=self.cmb_u_cold.currentText(),
            T_hot_in_C=35.0,
            T_cold_in_C=5.0,
            Q_meas_kW=150.0,
            dP_hot_meas_kPa=10.0,
            dP_cold_meas_kPa=12.0,
        ))

    def _fill_from_current(self) -> None:
        proj = self._get_project()
        self.cmb_u_hot.setCurrentText(proj.operating.hot.flow_unit)
        self.cmb_u_cold.setCurrentText(proj.operating.cold.flow_unit)
        r = self.tbl_in.rowCount()
        self._append_point_row(CalibrationPoint(
            label=f"P{r+1}",
            hot_flow=proj.operating.hot.flow_value,
            hot_unit=proj.operating.hot.flow_unit,
            cold_flow=proj.operating.cold.flow_value,
            cold_unit=proj.operating.cold.flow_unit,
            T_hot_in_C=proj.operating.hot.T_in_C,
            T_cold_in_C=proj.operating.cold.T_in_C,
            Q_meas_kW=100.0,
            notes="来自当前工况",
        ))

    def _delete_selected(self) -> None:
        row = self.tbl_in.currentRow()
        if row >= 0:
            self.tbl_in.removeRow(row)

    def _download_template(self) -> None:
        fp, _ = QFileDialog.getSaveFileName(self, "保存标准标定 CSV 模板", "openphe_calibration_template.csv", "CSV 文件 (*.csv)")
        if not fp:
            return
        try:
            out = export_calibration_template_csv(fp, self.cmb_u_hot.currentText(), self.cmb_u_cold.currentText())
            QMessageBox.information(self, "模板已生成", f"标准标定模板已保存至：\n{out}")
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))

    def import_points_from_path(self, fp: str) -> int:
        """Programmatic or UI-triggered batch import from CSV/Excel (preserves per-row units)."""
        pts = load_calibration_points_from_file(fp, self.cmb_u_hot.currentText(), self.cmb_u_cold.currentText())
        if not pts:
            return 0
        for pt in pts:
            self._append_point_row(pt)
        self.lbl_status.setText(f"已从文件批量导入 {len(pts)} 组实测标定点（保留逐行流量单位），可直接点击「一键批量拟合标定」。")
        return len(pts)

    def _import_batch_file(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(
            self, "导入实测标定数据", "", "表格文件 (*.csv *.xlsx);;CSV 文件 (*.csv);;Excel (*.xlsx)"
        )
        if not fp:
            return
        try:
            n = self.import_points_from_path(fp)
            if n == 0:
                QMessageBox.warning(self, "未识别到有效测点", "请检查表头是否包含「热侧流量 / 冷侧流量 / 热侧进口温度 / 冷侧进口温度 / 实测换热量」等字段。")
            else:
                QMessageBox.information(self, "批量导入成功", f"已成功导入 {n} 组实测数据！")
        except Exception as exc:
            QMessageBox.warning(self, "导入失败", str(exc))

    def _export_report(self) -> None:
        if self._last_fit is None or not self._last_fit.comparisons:
            QMessageBox.information(self, "提示", "请先运行标定拟合后再导出对比报告。")
            return
        fp, _ = QFileDialog.getSaveFileName(self, "导出标定对比报告 CSV", "openphe_calibration_report.csv", "CSV 文件 (*.csv)")
        if not fp:
            return
        try:
            out = export_calibration_report_csv(self._last_fit, fp)
            QMessageBox.information(self, "导出成功", f"标定对比报告已保存至：\n{out}")
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def _collect_points(self) -> list[CalibrationPoint]:
        def_uh = self.cmb_u_hot.currentText()
        def_uc = self.cmb_u_cold.currentText()
        pts: list[CalibrationPoint] = []
        for r in range(self.tbl_in.rowCount()):
            def _f(col: int, default: float = 0.0) -> float:
                it = self.tbl_in.item(r, col)
                try:
                    return float(it.text()) if it and it.text().strip() else default
                except ValueError:
                    return default

            def _s(col: int, default: str = "") -> str:
                it = self.tbl_in.item(r, col)
                return it.text().strip() if it and it.text().strip() else default

            pts.append(CalibrationPoint(
                label=_s(0, f"P{r+1}"),
                hot_flow=_f(1, 1.0),
                hot_unit=_normalize_unit(_s(2, def_uh), def_uh),
                cold_flow=_f(3, 1.0),
                cold_unit=_normalize_unit(_s(4, def_uc), def_uc),
                T_hot_in_C=_f(5, 50.0),
                T_cold_in_C=_f(6, 15.0),
                Q_meas_kW=_f(7, 0.0),
                dP_hot_meas_kPa=_f(8, 0.0),
                dP_cold_meas_kPa=_f(9, 0.0),
                notes=_s(10, ""),
            ))
        return pts

    def shutdown_worker(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            for sig in (self._worker.finishedOk, self._worker.failed, self._worker.cancelled):
                try:
                    sig.disconnect()
                except Exception:
                    pass
            self._worker.requestInterruption()
            self._worker.wait(5000)

    def _run_fit_async(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        pts = self._collect_points()
        if not pts:
            QMessageBox.information(self, "提示", "请先添加或导入至少 1 个试验测点。")
            return
        mode = str(self.cmb_mode.currentData() or "scale")
        if mode == "power_law" and len(pts) < 2:
            QMessageBox.information(self, "提示", "自定义幂律拟合需要至少 2 组不同流速的实测点，已自动切换为双倍率标定。")
            mode = "scale"
        self.btn_fit.setEnabled(False)
        self.pbar_fit.setRange(0, 0)
        self.pbar_fit.setVisible(True)
        self.lbl_status.setText("正在后台执行非线性最小二乘标定拟合，请稍候...")
        self._worker = _CalibrationWorker(self._get_project(), pts, self._get_engine(), mode)
        self._worker.finishedOk.connect(self._on_fit_done)
        self._worker.failed.connect(self._on_fit_failed)
        self._worker.cancelled.connect(self._on_fit_cancelled)
        self._worker.start()

    def _on_fit_done(self, res: CalibrationResult) -> None:
        self.btn_fit.setEnabled(True)
        self.pbar_fit.setVisible(False)
        self._display_fit_result(res)

    def _on_fit_failed(self, err: str) -> None:
        self.btn_fit.setEnabled(True)
        self.pbar_fit.setVisible(False)
        self.lbl_status.setText("标定拟合失败")
        QMessageBox.warning(self, "标定拟合失败", err)

    def _on_fit_cancelled(self) -> None:
        self.btn_fit.setEnabled(True)
        self.pbar_fit.setVisible(False)
        self.lbl_status.setText("标定拟合已取消")

    def _run_fit(self) -> None:
        """Synchronous calibration fit (used by scripting & automated tests)."""
        pts = self._collect_points()
        if not pts:
            return
        mode = str(self.cmb_mode.currentData() or "scale")
        if mode == "power_law" and len(pts) < 2:
            mode = "scale"
        res = run_calibration(self._get_project(), pts, self._get_engine(), fit_mode=mode)
        self._display_fit_result(res)

    def _display_fit_result(self, res: CalibrationResult) -> None:
        self._last_fit = res
        self.lbl_status.setText(res.message)
        self.btn_apply.setEnabled(res.success)
        self.btn_save_lib.setEnabled(res.success and self._library is not None)

        self.tbl_out.setRowCount(len(res.comparisons))
        for r, c in enumerate(res.comparisons):
            dp_max_e = max(abs(c.dP_hot_err_pct), abs(c.dP_cold_err_pct))
            vals = [
                c.label,
                f"{c.Q_meas_kW:.2f}",
                f"{c.Q_pred_kW:.2f}",
                f"{c.Q_err_pct:+.2f}%",
                f"{c.dP_hot_meas_kPa:.2f} / {c.dP_hot_pred_kPa:.2f}",
                f"{c.dP_cold_meas_kPa:.2f} / {c.dP_cold_pred_kPa:.2f}",
                f"{dp_max_e:.2f}%",
            ]
            for col, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl_out.setItem(r, col, it)

        self._plot_parity(res)

    def _plot_parity(self, res: CalibrationResult) -> None:
        self.fig.clear()
        ax = self.fig.add_subplot(111)
        qm = [c.Q_meas_kW for c in res.comparisons if c.Q_meas_kW > 0]
        qp = [c.Q_pred_kW for c in res.comparisons if c.Q_meas_kW > 0]
        if not qm:
            self.canvas.draw_idle()
            return
        lo = min(min(qm), min(qp)) * 0.85
        hi = max(max(qm), max(qp)) * 1.12
        ax.plot([lo, hi], [lo, hi], color="#0f172a", linewidth=1.2, label="理想 45° 线")
        ax.plot([lo, hi], [lo * 1.05, hi * 1.05], color="#0f766e", linestyle="--", linewidth=0.9, label="±5% 误差带")
        ax.plot([lo, hi], [lo * 0.95, hi * 0.95], color="#0f766e", linestyle="--", linewidth=0.9)
        ax.plot([lo, hi], [lo * 1.10, hi * 1.10], color="#f59e0b", linestyle=":", linewidth=0.9, label="±10% 误差带")
        ax.plot([lo, hi], [lo * 0.90, hi * 0.90], color="#f59e0b", linestyle=":", linewidth=0.9)
        ax.scatter(qm, qp, color="#dc2626", s=45, zorder=5, label="实测 vs 预测 Q")
        ax.set_xlim(lo, hi)
        ax.set_ylim(lo, hi)
        ax.set_xlabel("实测换热量 Q_meas (kW)")
        ax.set_ylabel("模型预测 Q_pred (kW)")
        ax.set_title(f"标定精度 Parity 图 (MAPE={res.Q_mape_pct:.2f}%)", fontsize=9)
        ax.grid(True, alpha=0.25)
        ax.legend(loc="upper left", fontsize=7)
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _save_fit_to_library(self) -> None:
        if not (self._last_fit and self._last_fit.success and self._library is not None):
            return
        proj = self._get_project()
        fit = self._last_fit
        entry = PlateLibraryEntry(
            plate=proj.plate,
            exchanger_type=proj.assembly.exchanger_type,
            duty_tags="实测标定板型",
            n_min=10,
            n_max=max(200, proj.assembly.n_total),
            P_design_MPa=proj.assembly.P_design_MPa,
            notes=f"台架实测标定 ({len(fit.comparisons)} 测点, Q MAPE={fit.Q_mape_pct:.2f}%)",
            is_builtin=False,
            calib_mode=fit.fit_mode,
            calib_ht_scale=fit.calib_ht_scale,
            calib_dp_scale=fit.calib_dp_scale,
            custom_C=fit.custom_C,
            custom_m=fit.custom_m,
            custom_n=fit.custom_n,
            custom_K1=fit.custom_K1,
            custom_n1=fit.custom_n1,
            calib_mape_pct=fit.Q_mape_pct,
            calib_note=fit.message[:60],
            calib_base_corr_hot=(fit.base_corr_hot or proj.solver.sp_corr_hot) if fit.fit_mode == "scale" else "",
            calib_base_corr_cold=(fit.base_corr_cold or proj.solver.sp_corr_cold) if fit.fit_mode == "scale" else "",
        )
        try:
            self._library.upsert(entry)
            QMessageBox.information(
                self,
                "已固化标定至开放板片库",
                f"已将「{entry.plate.name}」的标定系数 ({entry.calibration_badge}) 绑定保存到本地板片库！\n"
                f"后续在板片库采用该型号或执行全库自动选型时，将自动调用该板型专属标定参数。",
            )
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", f"无法写入本地板片库：\n{exc}")

    def _apply_fit(self) -> None:
        if not (self._last_fit and self._last_fit.success):
            return
        if self._last_fit.fit_mode == "power_law":
            self.powerLawApplied.emit(
                self._last_fit.custom_C, self._last_fit.custom_m,
                self._last_fit.custom_K1, self._last_fit.custom_n1,
            )
            QMessageBox.information(
                self, "已应用幂律参数",
                f"已将单相关联式切换为自定义幂律并写入：\n"
                f"C={self._last_fit.custom_C:.4f}, m={self._last_fit.custom_m:.3f}, "
                f"K1={self._last_fit.custom_K1:.3f}, n1={self._last_fit.custom_n1:.3f}",
            )
        else:
            self.calibrationApplied.emit(self._last_fit.calib_ht_scale, self._last_fit.calib_dp_scale)
            QMessageBox.information(
                self, "已应用修正倍率",
                f"已将传热修正倍率 {self._last_fit.calib_ht_scale:.4f} 与压降修正倍率 {self._last_fit.calib_dp_scale:.4f} 写入关联式设置。",
            )

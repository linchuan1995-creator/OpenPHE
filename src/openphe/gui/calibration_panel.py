"""Experimental test-bench calibration panel with CSV/Excel batch import, power-law fitting, and parity plot."""

from __future__ import annotations

import copy
import hashlib
import json
import math
from typing import Any, Callable, Optional

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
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
    _fmt_err_pct,
    _fmt_mape_pct,
    _normalize_unit,
    _parse_strict_float,
    export_calibration_report_csv,
    export_calibration_template_csv,
    load_calibration_points_with_report,
    run_calibration,
)


def _snapshot_fit_context(proj: PHEProject, points: list[CalibrationPoint], mode: str, epoch: int) -> dict[str, Any]:
    """Freeze plate identity, geometry digest, correlation baseline, and point set at fit start (P0-1)."""
    entry = PlateLibraryEntry(plate=copy.deepcopy(proj.plate), exchanger_type=proj.assembly.exchanger_type)
    pts_payload = [
        (
            p.label, p.hot_flow, p.hot_unit, p.cold_flow, p.cold_unit,
            p.T_hot_in_C, p.T_cold_in_C, p.Q_meas_kW, p.dP_hot_meas_kPa, p.dP_cold_meas_kPa,
        )
        for p in points
    ]
    pts_digest = hashlib.sha256(json.dumps(pts_payload, ensure_ascii=False).encode("utf-8")).hexdigest()
    return {
        "epoch": epoch,
        "plate_name": proj.plate.name,
        "exchanger_type": proj.assembly.exchanger_type,
        "geometry_digest": entry.geometry_digest(),
        "sp_corr_hot": proj.solver.sp_corr_hot,
        "sp_corr_cold": proj.solver.sp_corr_cold,
        "fit_mode": mode,
        "points_digest": pts_digest,
    }


def _current_geometry_identity(proj: PHEProject) -> tuple[str, str, str]:
    entry = PlateLibraryEntry(plate=copy.deepcopy(proj.plate), exchanger_type=proj.assembly.exchanger_type)
    return proj.plate.name, proj.assembly.exchanger_type, entry.geometry_digest()


class _CalibrationWorker(QThread):
    finishedOk = Signal(int, object, object)
    failed = Signal(int, str)
    cancelled = Signal(int)

    def __init__(
        self,
        epoch: int,
        fit_ctx: dict[str, Any],
        project: PHEProject,
        pts: list[CalibrationPoint],
        eng: PropertyEngine,
        mode: str,
    ) -> None:
        super().__init__()
        self._epoch = epoch
        self._fit_ctx = fit_ctx
        self._project = copy.deepcopy(project)
        self._pts = copy.deepcopy(pts)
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
            self.finishedOk.emit(self._epoch, self._fit_ctx, res)
        except InterruptedError:
            self.cancelled.emit(self._epoch)
        except Exception as exc:
            self.failed.emit(self._epoch, str(exc))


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
        self._fit_context: Optional[dict[str, Any]] = None
        self._fit_epoch: int = 0
        self._updating_table: bool = False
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
        self.btn_save_lib.setToolTip("仅更新板片库中同板型、同几何记录的标定系数，不改写承压与片数限值")

        b_add.clicked.connect(self._add_blank_row)
        b_fill.clicked.connect(self._fill_from_current)
        b_del.clicked.connect(self._delete_selected)
        b_clear.clicked.connect(self._clear_points)
        self.btn_fit.clicked.connect(self._run_fit_async)
        self.btn_apply.clicked.connect(self._apply_fit)
        self.btn_save_lib.clicked.connect(self._save_fit_to_library)

        # Any modification to points or mode invalidates previous fit results (P0-1)
        self.tbl_in.itemChanged.connect(self._on_table_edited)
        self.cmb_mode.currentIndexChanged.connect(lambda: self.invalidate_fit("拟合模式已变更，请重新拟合标定"))
        self.cmb_u_hot.currentIndexChanged.connect(lambda: self.invalidate_fit())
        self.cmb_u_cold.currentIndexChanged.connect(lambda: self.invalidate_fit())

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

    def invalidate_fit(self, reason: str = "") -> None:
        """Clear bound fit state and bump epoch so late worker results or stale saves are rejected (P0-1)."""
        self._fit_epoch += 1
        had_fit = self._last_fit is not None or self._fit_context is not None
        self._last_fit = None
        self._fit_context = None
        self.btn_apply.setEnabled(False)
        self.btn_save_lib.setEnabled(False)
        if had_fit and reason:
            self.lbl_status.setText(reason)

    def _on_table_edited(self, item: QTableWidgetItem) -> None:
        if not self._updating_table:
            # User explicitly edited the cell text: clear cached exact float so _collect_points re-parses text (F09)
            self._updating_table = True
            try:
                item.setData(Qt.ItemDataRole.UserRole, None)
            finally:
                self._updating_table = False
            self.invalidate_fit("测点数据已修改，请重新运行标定拟合")

    @staticmethod
    def _fmt_num(val: float, dec: int = 2) -> str:
        if val != 0.0 and abs(val) < 10.0 ** (-dec):
            return f"{val:.4g}"
        return f"{val:.{dec}f}"

    def _append_point_row(self, pt: CalibrationPoint) -> None:
        self._updating_table = True
        try:
            r = self.tbl_in.rowCount()
            self.tbl_in.insertRow(r)
            cells: list[tuple[str, Optional[float]]] = [
                (pt.label, None),
                (f"{pt.hot_flow:.6g}", float(pt.hot_flow)),
                (pt.hot_unit, None),
                (f"{pt.cold_flow:.6g}", float(pt.cold_flow)),
                (pt.cold_unit, None),
                (self._fmt_num(pt.T_hot_in_C, 2), float(pt.T_hot_in_C)),
                (self._fmt_num(pt.T_cold_in_C, 2), float(pt.T_cold_in_C)),
                (self._fmt_num(pt.Q_meas_kW, 2), float(pt.Q_meas_kW)),
                (self._fmt_num(pt.dP_hot_meas_kPa, 2), float(pt.dP_hot_meas_kPa)),
                (self._fmt_num(pt.dP_cold_meas_kPa, 2), float(pt.dP_cold_meas_kPa)),
                (pt.notes, None),
            ]
            for c, (txt, raw_num) in enumerate(cells):
                it = QTableWidgetItem(txt)
                if raw_num is not None:
                    it.setData(Qt.ItemDataRole.UserRole, raw_num)
                self.tbl_in.setItem(r, c, it)
        finally:
            self._updating_table = False

    def _add_blank_row(self) -> None:
        self.invalidate_fit("测点列表已变更，请重新拟合标定")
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
        self.invalidate_fit("测点列表已变更，请重新拟合标定")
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
            self.invalidate_fit("已删除测点，请重新拟合标定")

    def _clear_points(self) -> None:
        self.tbl_in.setRowCount(0)
        self.invalidate_fit("已清空测点列表")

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
        """Programmatic or UI-triggered batch import from CSV/Excel with strict error rejection (P1-6)."""
        report = load_calibration_points_with_report(fp, self.cmb_u_hot.currentText(), self.cmb_u_cold.currentText())
        if report.error_rows:
            preview = "\n".join(report.error_rows[:8])
            more = f"\n... 另有 {len(report.error_rows) - 8} 行错误" if len(report.error_rows) > 8 else ""
            raise ValueError(
                f"导入已中止：共检测到 {len(report.error_rows)}/{report.total_rows} 行非法数据或未知单位，"
                f"禁止未确认数据参与拟合：\n{preview}{more}"
            )
        if not report.points:
            return 0
        self.invalidate_fit("已导入新测点，请重新拟合标定")
        for pt in report.points:
            self._append_point_row(pt)
        self.lbl_status.setText(f"已从文件批量导入 {len(report.points)} 组实测标定点（保留逐行流量单位与原始精度），可直接点击「一键批量拟合标定」。")
        return len(report.points)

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
        """Collect and strictly validate table rows, preserving raw UserRole floats until user edits (P1-6, F09)."""
        def_uh = self.cmb_u_hot.currentText()
        def_uc = self.cmb_u_cold.currentText()
        pts: list[CalibrationPoint] = []
        for r in range(self.tbl_in.rowCount()):
            def _raw(col: int) -> str:
                it = self.tbl_in.item(r, col)
                return it.text().strip() if it else ""

            def _num(col: int, field_name: str, *, required: bool, default: float = 0.0) -> float:
                it = self.tbl_in.item(r, col)
                if it is not None:
                    exact = it.data(Qt.ItemDataRole.UserRole)
                    if isinstance(exact, (int, float)) and math.isfinite(float(exact)):
                        return float(exact)
                return _parse_strict_float(_raw(col), field_name, required=required, default=default)

            lbl = _raw(0) or f"P{r+1}"
            row_prefix = f"第 {r+1} 行 ({lbl})"
            try:
                hf = _num(1, "热侧流量", required=True)
                hu = _normalize_unit(_raw(2), def_uh, strict=True)
                cf = _num(3, "冷侧流量", required=True)
                cu = _normalize_unit(_raw(4), def_uc, strict=True)
                th = _num(5, "热侧 T_in", required=True)
                tc = _num(6, "冷侧 T_in", required=True)
                qm = _num(7, "实测 Q", required=False, default=0.0)
                dph = _num(8, "实测 ΔP_热", required=False, default=0.0)
                dpc = _num(9, "实测 ΔP_冷", required=False, default=0.0)
            except ValueError as exc:
                raise ValueError(f"{row_prefix}: {exc}") from exc
            if hf <= 0.0 or cf <= 0.0:
                raise ValueError(f"{row_prefix}: 冷热侧流量必须均大于 0")
            if qm < 0.0 or dph < 0.0 or dpc < 0.0:
                raise ValueError(f"{row_prefix}: 实测 Q / ΔP 不能为负")
            pts.append(CalibrationPoint(
                label=lbl,
                hot_flow=hf,
                hot_unit=hu,
                cold_flow=cf,
                cold_unit=cu,
                T_hot_in_C=th,
                T_cold_in_C=tc,
                Q_meas_kW=qm,
                dP_hot_meas_kPa=dph,
                dP_cold_meas_kPa=dpc,
                notes=_raw(10),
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
        try:
            pts = self._collect_points()
        except ValueError as exc:
            QMessageBox.warning(self, "测点数据校验失败", str(exc))
            return
        if not pts:
            QMessageBox.information(self, "提示", "请先添加或导入至少 1 个试验测点。")
            return
        mode = str(self.cmb_mode.currentData() or "scale")
        self.invalidate_fit()
        epoch = self._fit_epoch
        proj = copy.deepcopy(self._get_project())
        fit_ctx = _snapshot_fit_context(proj, pts, mode, epoch)
        self.btn_fit.setEnabled(False)
        self.pbar_fit.setRange(0, 0)
        self.pbar_fit.setVisible(True)
        self.lbl_status.setText("正在后台执行非线性最小二乘标定拟合，请稍候...")
        self._worker = _CalibrationWorker(epoch, fit_ctx, proj, pts, self._get_engine(), mode)
        self._worker.finishedOk.connect(self._on_fit_done)
        self._worker.failed.connect(self._on_fit_failed)
        self._worker.cancelled.connect(self._on_fit_cancelled)
        self._worker.start()

    def _on_fit_done(self, epoch: int, fit_ctx: dict[str, Any], res: CalibrationResult) -> None:
        self.btn_fit.setEnabled(True)
        self.pbar_fit.setVisible(False)
        if epoch != self._fit_epoch:
            self.lbl_status.setText("标定拟合期间方案或测点已变更，已忽略过期后台结果。")
            return
        cur_id = _current_geometry_identity(self._get_project())
        if cur_id != (fit_ctx["plate_name"], fit_ctx["exchanger_type"], fit_ctx["geometry_digest"]):
            self.invalidate_fit("标定拟合期间板型几何已变更，已丢弃过期拟合结果。")
            return
        self._display_fit_result(res, fit_context=fit_ctx)

    def _on_fit_failed(self, epoch: int, err: str) -> None:
        self.btn_fit.setEnabled(True)
        self.pbar_fit.setVisible(False)
        if epoch != self._fit_epoch:
            return
        self.lbl_status.setText("标定拟合失败")
        QMessageBox.warning(self, "标定拟合失败", err)

    def _on_fit_cancelled(self, epoch: int) -> None:
        self.btn_fit.setEnabled(True)
        self.pbar_fit.setVisible(False)
        if epoch != self._fit_epoch:
            return
        self.lbl_status.setText("标定拟合已取消")

    def _run_fit(self) -> None:
        """Synchronous calibration fit (used by scripting & automated tests)."""
        pts = self._collect_points()
        if not pts:
            return
        mode = str(self.cmb_mode.currentData() or "scale")
        self.invalidate_fit()
        epoch = self._fit_epoch
        proj = copy.deepcopy(self._get_project())
        fit_ctx = _snapshot_fit_context(proj, pts, mode, epoch)
        res = run_calibration(proj, pts, self._get_engine(), fit_mode=mode)
        self._display_fit_result(res, fit_context=fit_ctx)

    def _display_fit_result(
        self,
        res: CalibrationResult,
        fit_context: Optional[dict[str, Any]] = None,
    ) -> None:
        self._last_fit = res
        if fit_context is not None:
            self._fit_context = dict(fit_context)
        else:
            # Bind to current project identity even when caller invokes _display_fit_result directly (P0-1)
            cur = copy.deepcopy(self._get_project())
            self._fit_context = _snapshot_fit_context(cur, [], res.fit_mode, self._fit_epoch)
        self.lbl_status.setText(res.message)
        can_commit = bool(res.success and getattr(res, "identifiable", True))
        self.btn_apply.setEnabled(can_commit)
        self.btn_save_lib.setEnabled(can_commit and self._library is not None)

        self.tbl_out.setRowCount(len(res.comparisons))
        for r, c in enumerate(res.comparisons):
            dp_errs = [abs(v) for v, m in ((c.dP_hot_err_pct, c.dP_hot_measured), (c.dP_cold_err_pct, c.dP_cold_measured)) if m and math.isfinite(v)]
            dp_max_str = f"{max(dp_errs):.2f}%" if dp_errs else "N/A"
            q_meas_str = f"{c.Q_meas_kW:.2f}" if c.Q_measured else "N/A"
            q_err_str = f"{_fmt_err_pct(c.Q_err_pct, c.Q_measured)}%" if c.Q_measured else "N/A"
            dph_str = f"{c.dP_hot_meas_kPa:.2f} / {c.dP_hot_pred_kPa:.2f}" if c.dP_hot_measured else f"N/A / {c.dP_hot_pred_kPa:.2f}"
            dpc_str = f"{c.dP_cold_meas_kPa:.2f} / {c.dP_cold_pred_kPa:.2f}" if c.dP_cold_measured else f"N/A / {c.dP_cold_pred_kPa:.2f}"
            vals = [
                c.label,
                q_meas_str,
                f"{c.Q_pred_kW:.2f}",
                q_err_str,
                dph_str,
                dpc_str,
                dp_max_str,
            ]
            for col, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl_out.setItem(r, col, it)

        self._plot_parity(res)

    def _plot_parity(self, res: CalibrationResult) -> None:
        self.fig.clear()
        ax = self.fig.add_subplot(111)
        qm = [c.Q_meas_kW for c in res.comparisons if c.Q_measured and c.Q_meas_kW > 0]
        qp = [c.Q_pred_kW for c in res.comparisons if c.Q_measured and c.Q_meas_kW > 0]
        if not qm:
            ax.text(0.5, 0.5, "无有效实测换热量 Q（Parity 图不适用）", ha="center", va="center", fontsize=9, color="#64748b")
            ax.set_axis_off()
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
        ax.set_title(f"标定精度 Parity 图 (MAPE={_fmt_mape_pct(res.Q_mape_pct, res.has_Q_obs)})", fontsize=9)
        ax.grid(True, alpha=0.25)
        ax.legend(loc="upper left", fontsize=7)
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _save_fit_to_library(self) -> None:
        if not (
            self._last_fit
            and self._last_fit.success
            and getattr(self._last_fit, "identifiable", True)
            and self._fit_context is not None
            and self._library is not None
        ):
            return
        cur_proj = self._get_project()
        cur_id = _current_geometry_identity(cur_proj)
        ctx = self._fit_context
        if cur_id != (ctx["plate_name"], ctx["exchanger_type"], ctx["geometry_digest"]):
            self.invalidate_fit("当前板型或几何已与标定拟合快照不一致，已拒绝固化至板片库。")
            QMessageBox.warning(
                self,
                "拒绝跨板型固化标定",
                f"当前工程板型「{cur_id[0]}」({cur_id[1]}) 与标定拟合时的「{ctx['plate_name']}」({ctx['exchanger_type']}) "
                f"或几何参数不一致！\n已拦截写入以防污染其他板型或覆盖承压/片数限值，请重新拟合后再固化。",
            )
            return

        fit = self._last_fit
        mape_stored = (
            float(fit.Q_mape_pct)
            if (fit.has_Q_obs and math.isfinite(fit.Q_mape_pct))
            else (float(fit.dP_mape_pct) if (fit.has_dP_obs and math.isfinite(fit.dP_mape_pct)) else 0.0)
        )
        calib_fields = {
            "calib_mode": fit.fit_mode,
            "calib_ht_scale": float(fit.calib_ht_scale),
            "calib_dp_scale": float(fit.calib_dp_scale),
            "custom_C": float(fit.custom_C),
            "custom_m": float(fit.custom_m),
            "custom_n": float(fit.custom_n),
            "custom_K1": float(fit.custom_K1),
            "custom_n1": float(fit.custom_n1),
            "calib_mape_pct": mape_stored,
            "calib_note": fit.message[:60],
            "calib_base_corr_hot": (fit.base_corr_hot or ctx["sp_corr_hot"]) if fit.fit_mode == "scale" else "",
            "calib_base_corr_cold": (fit.base_corr_cold or ctx["sp_corr_cold"]) if fit.fit_mode == "scale" else "",
        }
        try:
            updated = self._library.update_calibration_only(
                plate_name=ctx["plate_name"],
                exchanger_type=ctx["exchanger_type"],
                expected_geometry_digest=ctx["geometry_digest"],
                calib_fields=calib_fields,
            )
            QMessageBox.information(
                self,
                "已固化标定至开放板片库",
                f"已仅更新「{updated.plate.name}」的标定系数 ({updated.calibration_badge})，原有承压上限 "
                f"({updated.P_design_MPa:.2f} MPa) 与片数范围 ({updated.n_min}–{updated.n_max}) 保持不变。",
            )
        except Exception as exc:
            QMessageBox.warning(self, "固化标定被拒绝", f"无法写入本地板片库：\n{exc}")

    def _apply_fit(self) -> None:
        if not (self._last_fit and self._last_fit.success and getattr(self._last_fit, "identifiable", True)):
            return
        if self._fit_context is not None:
            cur_id = _current_geometry_identity(self._get_project())
            ctx = self._fit_context
            if cur_id != (ctx["plate_name"], ctx["exchanger_type"], ctx["geometry_digest"]):
                self.invalidate_fit("当前板型与拟合快照不一致，请重新拟合标定。")
                QMessageBox.warning(self, "拟合已过期", "当前板型或几何已发生变更，请重新运行标定拟合。")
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

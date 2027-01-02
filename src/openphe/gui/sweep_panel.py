"""Parametric sweep & Part-Load IPLV Matrix (25% / 50% / 75% / 100%) panel."""

from __future__ import annotations

import copy
import csv
from typing import Callable, Optional

import numpy as np
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..models.project import PHEProject
from ..properties.backend import PropertyEngine
from ..properties.catalog import build_solution_id, parse_solution_id
from ..solver.partload import PartLoadPoint, export_part_load_csv, prepare_sweep_point, run_part_load_matrix
from ..solver.segmented import solve_project

SWEEP_VARS: tuple[tuple[str, str], ...] = (
    ("n_total", "总板片数 N_total"),
    ("hot_flow", "热侧流量（当前单位）"),
    ("cold_flow", "冷侧流量（当前单位）"),
    ("beta", "波纹角 β (°)"),
    ("T_hot_in", "热侧进口温度 (°C)"),
    ("cold_conc", "冷侧水溶液浓度 (wt%)"),
)


class _SweepWorker(QThread):
    progress = Signal(int, int)
    finishedOk = Signal(list, bool)
    failed = Signal(str)

    def __init__(
        self,
        base: PHEProject,
        eng: PropertyEngine,
        code: str,
        xs: list[float],
        mesh_mode: str = "design",
    ) -> None:
        super().__init__()
        self._base = base
        self._eng = eng
        self._code = code
        self._xs = xs
        self._mesh_mode = mesh_mode

    def run(self) -> None:
        rows: list[tuple] = []
        tot = len(self._xs)
        for idx, val in enumerate(self._xs, start=1):
            if self.isInterruptionRequested():
                self.finishedOk.emit(rows, True)
                return
            self.progress.emit(idx, tot)
            try:
                proj, v_actual = prepare_sweep_point(self._base, self._code, float(val), mesh_mode=self._mesh_mode)
                r = solve_project(proj, self._eng, cancel_check=self.isInterruptionRequested, verify_mesh=False)
                dp_ok = bool(r.dp_limits_ok)
                usable = bool(r.converged and r.design_limits_ok and r.property_domain_valid and dp_ok)
                rows.append((
                    v_actual, r.Q_total_kW, r.U_avg, r.T_hot_out_C, r.T_cold_out_C,
                    r.dp_hot.hydraulic_kPa, r.dp_cold.hydraulic_kPa, r.converged,
                    r.design_limits_ok, r.property_domain_valid, usable, len(r.segments), list(r.warnings), dp_ok,
                ))
            except InterruptedError:
                self.finishedOk.emit(rows, True)
                return
            except Exception as exc:
                self.failed.emit(f"参数值 {float(val):.2f} 计算失败: {exc}")
                return
        self.finishedOk.emit(rows, False)


class _PartLoadWorker(QThread):
    finishedOk = Signal(list)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, base: PHEProject, eng: PropertyEngine, ctrl: str, mesh_mode: str = "design") -> None:
        super().__init__()
        self._base = base
        self._eng = eng
        self._ctrl = ctrl
        self._mesh_mode = mesh_mode

    def run(self) -> None:
        try:
            pts = run_part_load_matrix(
                self._base,
                (25.0, 50.0, 75.0, 100.0),
                control_mode=self._ctrl,
                engine=self._eng,
                cancel_check=self.isInterruptionRequested,
                mesh_mode=self._mesh_mode,
            )
            self.finishedOk.emit(pts)
        except InterruptedError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))


class SweepPanel(QWidget):
    """Combined Single-Parameter Sensitivity Sweep and Part-Load IPLV Matrix panel."""

    def __init__(
        self,
        get_project: Callable[[], PHEProject],
        get_engine: Callable[[], PropertyEngine],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._get_project = get_project
        self._get_engine = get_engine
        self._rows: list[tuple[float, float, float, float, float, float, float, bool]] = []
        self._last_sweep_code: str = "n_total"
        self._last_sweep_label: str = SWEEP_VARS[0][1]
        self._pl_points: list[PartLoadPoint] = []
        self._sweep_worker: Optional[_SweepWorker] = None
        self._pl_worker: Optional[_PartLoadWorker] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        self.subtabs = QTabWidget()
        root.addWidget(self.subtabs, 1)

        self.subtabs.addTab(self._build_sweep_tab(), "单参数敏感性扫描")
        self.subtabs.addTab(self._build_partload_tab(), "四工况部分负荷矩阵 (25% / 50% / 75% / 100% 流量)")

        self._set_default_range()

    # --- Sub-tab 1: Single-Parameter Sweep ---
    def _build_sweep_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("扫描变量:"))
        self.cmb_var = QComboBox()
        for code, lbl in SWEEP_VARS:
            self.cmb_var.addItem(lbl, code)
        self.cmb_var.currentIndexChanged.connect(self._set_default_range)
        bar.addWidget(self.cmb_var)

        bar.addWidget(QLabel("起点:"))
        self.sp_start = QDoubleSpinBox()
        self.sp_start.setRange(-40.0, 5000.0)
        self.sp_start.setDecimals(2)
        bar.addWidget(self.sp_start)

        bar.addWidget(QLabel("终点:"))
        self.sp_end = QDoubleSpinBox()
        self.sp_end.setRange(-40.0, 5000.0)
        self.sp_end.setDecimals(2)
        bar.addWidget(self.sp_end)

        bar.addWidget(QLabel("点数:"))
        self.sp_n = QSpinBox()
        self.sp_n.setRange(3, 25)
        self.sp_n.setValue(7)
        bar.addWidget(self.sp_n)

        bar.addWidget(QLabel("网格:"))
        self.cmb_mesh_mode = QComboBox()
        self.cmb_mesh_mode.addItem("设计网格", "design")
        self.cmb_mesh_mode.addItem("快速网格 (≤24段)", "fast")
        bar.addWidget(self.cmb_mesh_mode)

        self.btn_run_sweep = QPushButton("运行扫描")
        self.btn_run_sweep.setStyleSheet("background: #0f766e; color: white; font-weight: bold; padding: 5px 14px;")
        self.btn_run_sweep.clicked.connect(self._run_sweep_async)
        bar.addWidget(self.btn_run_sweep)

        self.btn_cancel_sweep = QPushButton("取消")
        self.btn_cancel_sweep.setEnabled(False)
        self.btn_cancel_sweep.clicked.connect(self._cancel_sweep)
        bar.addWidget(self.btn_cancel_sweep)

        self.pbar_sweep = QProgressBar()
        self.pbar_sweep.setMaximumWidth(120)
        self.pbar_sweep.setVisible(False)
        bar.addWidget(self.pbar_sweep)

        btn_csv = QPushButton("导出 CSV")
        btn_csv.clicked.connect(self._export_csv)
        bar.addWidget(btn_csv)
        bar.addStretch(1)
        lay.addLayout(bar)

        self.fig = Figure(figsize=(7.5, 3.5), dpi=100, facecolor="#ffffff")
        self.canvas = FigureCanvasQTAgg(self.fig)
        lay.addWidget(self.canvas, 2)

        self.tbl = QTableWidget(0, 8)
        self.tbl.setHorizontalHeaderLabels([
            "扫描参数", "换热量 Q (kW)", "总传热系数 U (W/m²K)",
            "热侧出口 T (°C)", "冷侧出口 T (°C)", "热侧水力ΔP (kPa)", "冷侧水力ΔP (kPa)", "工程状态",
        ])
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setAlternatingRowColors(True)
        lay.addWidget(self.tbl, 1)
        return w

    # --- Sub-tab 2: Part-Load IPLV Matrix ---
    def _build_partload_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("变负荷调节方式:"))
        self.cmb_pl_ctrl = QComboBox()
        self.cmb_pl_ctrl.addItem("双侧同步变频调流 (25% / 50% / 75% / 100%)", "both_variable")
        self.cmb_pl_ctrl.addItem("仅冷侧/冷媒变频（蒸发器定水流量）", "cold_variable")
        self.cmb_pl_ctrl.addItem("仅热侧变频（冷凝器定冷却水流量）", "hot_variable")
        bar.addWidget(self.cmb_pl_ctrl)

        self.btn_pl = QPushButton("运行四工况部分负荷矩阵")
        self.btn_pl.setStyleSheet("background: #0f766e; color: white; font-weight: bold; padding: 5px 14px;")
        self.btn_pl.clicked.connect(self._run_partload_async)
        bar.addWidget(self.btn_pl)

        self.pbar_pl = QProgressBar()
        self.pbar_pl.setMaximumWidth(120)
        self.pbar_pl.setVisible(False)
        bar.addWidget(self.pbar_pl)

        btn_pl_csv = QPushButton("导出矩阵 CSV")
        btn_pl_csv.clicked.connect(self._export_partload_csv)
        bar.addWidget(btn_pl_csv)
        bar.addStretch(1)
        lay.addLayout(bar)

        self.fig_pl = Figure(figsize=(7.5, 3.4), dpi=100, facecolor="#ffffff")
        self.can_pl = FigureCanvasQTAgg(self.fig_pl)
        lay.addWidget(self.can_pl, 2)

        self.tbl_pl = QTableWidget(0, 11)
        self.tbl_pl.setHorizontalHeaderLabels([
            "负荷率", "换热量 Q (kW)", "平均 U", "热侧出口 (°C)", "冷侧出口 (°C)",
            "热侧ΔP (kPa)", "冷侧ΔP (kPa)", "最低壁温 (°C)", "防冻裕度 (K)", "冷侧充注量 (kg)", "工程状态",
        ])
        self.tbl_pl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.tbl_pl.verticalHeader().setVisible(False)
        self.tbl_pl.setAlternatingRowColors(True)
        lay.addWidget(self.tbl_pl, 1)
        return w

    def _set_default_range(self) -> None:
        code = str(self.cmb_var.currentData() or "n_total")
        try:
            proj = self._get_project()
        except Exception:
            proj = None
        if proj is not None and code == "hot_flow":
            v = max(0.01, proj.operating.hot.flow_value)
            lo, hi = round(0.5 * v, 3), round(1.5 * v, 3)
        elif proj is not None and code == "cold_flow":
            v = max(0.01, proj.operating.cold.flow_value)
            lo, hi = round(0.5 * v, 3), round(1.5 * v, 3)
        elif proj is not None and code == "T_hot_in":
            v = proj.operating.hot.T_in_C
            lo, hi = round(v - 10.0, 1), round(v + 15.0, 1)
        else:
            defaults = {
                "n_total": (20.0, 80.0),
                "hot_flow": (6.0, 18.0),
                "cold_flow": (6.0, 18.0),
                "beta": (30.0, 65.0),
                "T_hot_in": (25.0, 55.0),
                "cold_conc": (10.0, 50.0),
            }
            lo, hi = defaults.get(code, (10.0, 50.0))
        self.sp_start.setValue(lo)
        self.sp_end.setValue(hi)

    def shutdown_worker(self) -> None:
        for w in (self._sweep_worker, self._pl_worker):
            if w is not None and w.isRunning():
                for attr in ("progress", "finishedOk", "failed", "cancelled"):
                    sig = getattr(w, attr, None)
                    if sig is not None:
                        try:
                            sig.disconnect()
                        except Exception:
                            pass
                w.requestInterruption()
                w.wait(5000)

    def _cancel_sweep(self) -> None:
        if self._sweep_worker is not None and self._sweep_worker.isRunning():
            self._sweep_worker.requestInterruption()

    def _run_sweep_async(self) -> None:
        if self._sweep_worker is not None and self._sweep_worker.isRunning():
            return
        base = self._get_project()
        eng = self._get_engine()
        code = str(self.cmb_var.currentData() or "n_total")
        mesh_mode = str(self.cmb_mesh_mode.currentData() or "design")
        self._last_sweep_code = code
        self._last_sweep_label = self.cmb_var.currentText()
        s_lo, s_hi = min(self.sp_start.value(), self.sp_end.value()), max(self.sp_start.value(), self.sp_end.value())
        xs_arr = np.linspace(s_lo, s_hi, self.sp_n.value())
        if code == "n_total":
            xs_arr = np.unique(np.round(xs_arr).astype(int)).astype(float)
        xs = [float(v) for v in xs_arr]

        self.btn_run_sweep.setEnabled(False)
        self.btn_cancel_sweep.setEnabled(True)
        self.pbar_sweep.setRange(0, len(xs))
        self.pbar_sweep.setValue(0)
        self.pbar_sweep.setVisible(True)

        self._last_sweep_code = code
        self._last_sweep_label = self.cmb_var.currentText()
        self._sweep_worker = _SweepWorker(base, eng, code, xs, mesh_mode=mesh_mode)
        self._sweep_worker.progress.connect(lambda c, t: self.pbar_sweep.setValue(c))
        self._sweep_worker.finishedOk.connect(self._on_sweep_done)
        self._sweep_worker.failed.connect(self._on_sweep_failed)
        self._sweep_worker.start()

    def _on_sweep_done(self, rows: list, _cancelled: bool) -> None:
        self.btn_run_sweep.setEnabled(True)
        self.btn_cancel_sweep.setEnabled(False)
        self.pbar_sweep.setVisible(False)
        self._rows = list(rows)
        self._render_sweep_rows()

    def _on_sweep_failed(self, err: str) -> None:
        self.btn_run_sweep.setEnabled(True)
        self.btn_cancel_sweep.setEnabled(False)
        self.pbar_sweep.setVisible(False)
        QMessageBox.warning(self, "参数扫描出错", err)

    def _run_sweep(self) -> None:
        """Synchronous sweep (used by automated tests / scripting)."""
        base = self._get_project()
        eng = self._get_engine()
        code = str(self.cmb_var.currentData() or "n_total")
        mesh_mode = str(self.cmb_mesh_mode.currentData() or "design")
        self._last_sweep_code = code
        self._last_sweep_label = self.cmb_var.currentText()
        s_lo, s_hi = min(self.sp_start.value(), self.sp_end.value()), max(self.sp_start.value(), self.sp_end.value())
        xs = np.linspace(s_lo, s_hi, self.sp_n.value())
        if code == "n_total":
            xs = np.unique(np.round(xs).astype(int)).astype(float)
        self._rows.clear()
        for val in xs:
            proj, v_actual = prepare_sweep_point(base, code, float(val), mesh_mode=mesh_mode)
            r = solve_project(proj, eng, verify_mesh=False)
            dp_ok = bool(r.dp_limits_ok)
            usable = bool(r.converged and r.design_limits_ok and r.property_domain_valid and dp_ok)
            self._rows.append((
                v_actual, r.Q_total_kW, r.U_avg, r.T_hot_out_C, r.T_cold_out_C,
                r.dp_hot.hydraulic_kPa, r.dp_cold.hydraulic_kPa, r.converged,
                r.design_limits_ok, r.property_domain_valid, usable, len(r.segments), list(r.warnings), dp_ok,
            ))
        self._render_sweep_rows()

    def _render_sweep_rows(self) -> None:
        self.tbl.setRowCount(len(self._rows))
        for r_i, tup in enumerate(self._rows):
            for c_i in range(7):
                num = tup[c_i]
                fmt = f"{num:.2f}" if c_i != 2 else f"{num:.0f}"
                it = QTableWidgetItem(fmt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl.setItem(r_i, c_i, it)
            conv_ok = bool(tup[7]) if len(tup) > 7 else True
            lim_ok = bool(tup[8]) if len(tup) > 8 else True
            dom_ok = bool(tup[9]) if len(tup) > 9 else True
            dp_ok = bool(tup[13]) if len(tup) > 13 else True
            usable = bool(tup[10]) if len(tup) > 10 else (conv_ok and lim_ok and dom_ok and dp_ok)
            n_seg = int(tup[11]) if len(tup) > 11 else 0
            warns = list(tup[12]) if len(tup) > 12 else []
            if not conv_ok:
                status_txt = "⚠未收敛"
            elif not lim_ok or not dom_ok:
                status_txt = "⚠超限"
            elif not dp_ok:
                status_txt = "⚠压降超限"
            elif not usable:
                status_txt = "⚠不可用"
            else:
                status_txt = "✓"
            it_c = QTableWidgetItem(status_txt)
            tip_parts = [
                f"分段数={n_seg}" if n_seg else "",
                f"设计限值={'通过' if lim_ok else '超限'}",
                f"压降限值={'达标' if dp_ok else '超限'}",
                f"物性域={'正常' if dom_ok else '越界'}",
            ]
            if warns:
                tip_parts.append(" | ".join(warns))
            it_c.setToolTip(" · ".join(p for p in tip_parts if p))
            it_c.setFlags(it_c.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.tbl.setItem(r_i, 7, it_c)

        self.fig.clear()
        if not self._rows:
            self.canvas.draw_idle()
            return
        ax1 = self.fig.add_subplot(111)
        xvals = [t[0] for t in self._rows]
        ax1.plot(xvals, [t[1] for t in self._rows], marker="o", color="#0f766e", linewidth=2.2, label="总换热量 Q (kW)")
        ax1.set_xlabel(self._last_sweep_label)
        ax1.set_ylabel("换热量 Q (kW)", color="#0f766e")
        ax1.grid(True, color="#e2e8f0")

        ax2 = ax1.twinx()
        ax2.plot(xvals, [t[5] for t in self._rows], marker="s", linestyle="--", color="#dc2626", label="热侧水力ΔP (kPa)")
        ax2.plot(xvals, [t[6] for t in self._rows], marker="^", linestyle="--", color="#2563eb", label="冷侧水力ΔP (kPa)")
        ax2.set_ylabel("水力压降 ΔP (kPa)")

        h1, l1 = ax1.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax1.legend(h1 + h2, l1 + l2, loc="best", fontsize=8)
        ax1.set_title(f"参数敏感性扫描: {self._last_sweep_label}")
        self.fig.tight_layout()
        self.canvas.draw_idle()

    def _run_partload_async(self) -> None:
        if self._pl_worker is not None and self._pl_worker.isRunning():
            return
        base = self._get_project()
        eng = self._get_engine()
        ctrl = str(self.cmb_pl_ctrl.currentData() or "both_variable")
        self.btn_pl.setEnabled(False)
        self.pbar_pl.setRange(0, 0)
        self.pbar_pl.setVisible(True)
        self._pl_worker = _PartLoadWorker(base, eng, ctrl, mesh_mode="design")
        self._pl_worker.finishedOk.connect(self._on_partload_done)
        self._pl_worker.failed.connect(self._on_partload_failed)
        self._pl_worker.cancelled.connect(self._on_partload_cancelled)
        self._pl_worker.start()

    def _on_partload_done(self, pts: list[PartLoadPoint]) -> None:
        self.btn_pl.setEnabled(True)
        self.pbar_pl.setVisible(False)
        self._render_partload(pts)

    def _on_partload_failed(self, err: str) -> None:
        self.btn_pl.setEnabled(True)
        self.pbar_pl.setVisible(False)
        QMessageBox.warning(self, "部分负荷计算失败", err)

    def _on_partload_cancelled(self) -> None:
        self.btn_pl.setEnabled(True)
        self.pbar_pl.setVisible(False)

    def _run_partload(self) -> None:
        """Synchronous part-load matrix (used by automated tests / scripting)."""
        base = self._get_project()
        eng = self._get_engine()
        ctrl = str(self.cmb_pl_ctrl.currentData() or "both_variable")
        pts = run_part_load_matrix(base, (25.0, 50.0, 75.0, 100.0), control_mode=ctrl, engine=eng, mesh_mode="design")
        self._render_partload(pts)

    def _render_partload(self, pts: list[PartLoadPoint]) -> None:
        self._pl_points = pts
        self.tbl_pl.setRowCount(len(pts))
        for r, pt in enumerate(pts):
            frz = f"{pt.min_freeze_margin_K:+.1f}" if pt.min_freeze_margin_K is not None else "-"
            status_txt = (
                "⚠未收敛" if not pt.converged
                else ("✓" if pt.usable else ("⚠压降超限" if (pt.design_limits_ok and pt.property_domain_valid and not pt.dp_limits_ok) else "⚠超限"))
            )
            vals = [
                f"{pt.load_pct:.0f}%", f"{pt.Q_kW:.2f}", f"{pt.U_avg:.0f}",
                f"{pt.T_hot_out_C:.2f}", f"{pt.T_cold_out_C:.2f}",
                f"{pt.dP_hot_kPa:.2f}", f"{pt.dP_cold_kPa:.2f}",
                f"{pt.T_wall_min_C:.2f}", frz, f"{pt.charge_cold_kg:.3f}",
                status_txt,
            ]
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                if c == 10:
                    tip = (
                        f"分段数={pt.n_segments} · 设计限值={'通过' if pt.design_limits_ok else '超限'}"
                        f" · 压降限值={'达标' if pt.dp_limits_ok else '超限'}"
                        f" · 物性域={'正常' if pt.property_domain_valid else '越界'}"
                    )
                    if pt.warnings:
                        tip += " · " + " | ".join(pt.warnings)
                    it.setToolTip(tip)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.tbl_pl.setItem(r, c, it)

        self.fig_pl.clear()
        ax1 = self.fig_pl.add_subplot(111)
        loads = [pt.load_pct for pt in pts]
        ax1.plot(loads, [pt.Q_kW for pt in pts], marker="o", color="#0f766e", linewidth=2.3, label="换热量 Q (kW)")
        ax1.set_xlabel("负荷率 (%)")
        ax1.set_ylabel("换热量 Q (kW)", color="#0f766e")
        ax1.set_xticks(loads)
        ax1.grid(True, color="#e2e8f0")

        ax2 = ax1.twinx()
        ax2.plot(loads, [pt.dP_hot_kPa for pt in pts], marker="s", linestyle="--", color="#dc2626", label="热侧ΔP (kPa)")
        ax2.plot(loads, [pt.dP_cold_kPa for pt in pts], marker="^", linestyle="--", color="#2563eb", label="冷侧ΔP (kPa)")
        ax2.set_ylabel("水力压降 ΔP (kPa)")

        h1, l1 = ax1.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax1.legend(h1 + h2, l1 + l2, loc="best", fontsize=8)
        ax1.set_title("部分负荷性能曲线 (25% / 50% / 75% / 100%)")
        self.fig_pl.tight_layout()
        self.can_pl.draw_idle()

    def _export_csv(self) -> None:
        if not self._rows:
            QMessageBox.information(self, "提示", "请先运行参数扫描。")
            return
        fp, _ = QFileDialog.getSaveFileName(self, "导出参数扫描 CSV", "openphe_sweep.csv", "CSV 文件 (*.csv)")
        if not fp:
            return
        with open(fp, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([
                self._last_sweep_label, "Q_kW", "U_Wm2K", "T_hot_out_C", "T_cold_out_C",
                "dP_hot_kPa", "dP_cold_kPa", "converged", "design_limits_ok", "dp_limits_ok",
                "property_domain_valid", "usable", "n_segments", "warnings",
            ])
            for row in self._rows:
                conv_flag = "1" if (len(row) <= 7 or row[7]) else "0"
                lim_flag = "1" if (len(row) <= 8 or row[8]) else "0"
                dp_flag = "1" if (len(row) <= 13 or row[13]) else "0"
                dom_flag = "1" if (len(row) <= 9 or row[9]) else "0"
                use_flag = "1" if (len(row) <= 10 or row[10]) else "0"
                n_seg = str(row[11]) if len(row) > 11 else ""
                warns = " | ".join(row[12]) if len(row) > 12 else ""
                w.writerow([f"{v:.4f}" for v in row[:7]] + [conv_flag, lim_flag, dp_flag, dom_flag, use_flag, n_seg, warns])
        QMessageBox.information(self, "导出成功", f"已保存到:\n{fp}")

    def _export_partload_csv(self) -> None:
        if not self._pl_points:
            QMessageBox.information(self, "提示", "请先运行部分负荷矩阵。")
            return
        fp, _ = QFileDialog.getSaveFileName(self, "导出部分负荷矩阵 CSV", "openphe_partload_matrix.csv", "CSV 文件 (*.csv)")
        if not fp:
            return
        out = export_part_load_csv(self._pl_points, fp)
        QMessageBox.information(self, "导出成功", f"已保存到:\n{out}")

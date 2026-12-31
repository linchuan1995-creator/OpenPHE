"""Design / Sizing (inverse) panel: auto-search plate count or batch-screen the open plate library."""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..models.plate_library import PlateLibrary, PlateLibraryEntry
from ..models.project import PHEProject
from ..properties.backend import PropertyEngine
from ..solver.sizing import SizingCandidate, SizingRequest, screen_plate_library, size_single_plate


class _SizingWorker(QThread):
    progress = Signal(int, int, str)
    finishedOk = Signal(list, bool)     # (candidates, was_cancelled)
    failed = Signal(str)

    def __init__(
        self,
        mode: str,
        project: PHEProject,
        req: SizingRequest,
        engine: PropertyEngine,
        entries: list[PlateLibraryEntry] | None = None,
        type_filter: str = "all",
    ) -> None:
        super().__init__()
        self._mode = mode
        self._project = project
        self._req = req
        self._engine = engine
        self._entries = entries or []
        self._type_filter = type_filter

    def run(self) -> None:
        try:
            if self._mode == "single":
                self.progress.emit(0, 0, "正在对当前板型进行双约束板片数寻优...")
                cand = size_single_plate(
                    self._project,
                    self._req,
                    self._engine,
                    cancel_check=self.isInterruptionRequested,
                )
                self.finishedOk.emit([cand], self.isInterruptionRequested())
            else:
                cands = screen_plate_library(
                    self._project,
                    self._entries,
                    self._req,
                    self._engine,
                    type_filter=self._type_filter,
                    progress_cb=lambda cur, tot, msg: self.progress.emit(cur, tot, msg),
                    cancel_check=self.isInterruptionRequested,
                )
                self.finishedOk.emit(cands, self.isInterruptionRequested())
        except InterruptedError:
            self.finishedOk.emit([], True)
        except Exception as exc:
            self.failed.emit(str(exc))


class SizingPanel(QWidget):
    """Inverse design mode: find optimal plate count N_total for target duty & dP limits."""

    candidateApplied = Signal(object)    # emits SizingCandidate

    def __init__(
        self,
        get_project: Callable[[], PHEProject],
        get_engine: Callable[[], PropertyEngine],
        library: PlateLibrary,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._get_project = get_project
        self._get_engine = get_engine
        self._library = library
        self._candidates: list[SizingCandidate] = []
        self._worker: Optional[_SizingWorker] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(8)

        # Controls group
        grp = QGroupBox("选型反算目标与压降约束（自动搜寻满足条件的最小板片数 N_total）")
        grid = QGridLayout(grp)

        grid.addWidget(QLabel("反算目标:"), 0, 0)
        self.cmb_target = QComboBox()
        self.cmb_target.addItem("给定目标换热量 Q (kW)", "Q_kW")
        self.cmb_target.addItem("给定热侧出口温度 T_hot_out (°C)", "T_hot_out")
        self.cmb_target.addItem("给定冷侧出口温度 T_cold_out (°C)", "T_cold_out")
        self.cmb_target.currentIndexChanged.connect(self._on_target_mode_changed)
        grid.addWidget(self.cmb_target, 0, 1)

        grid.addWidget(QLabel("目标数值:"), 0, 2)
        self.sp_target = QDoubleSpinBox()
        self.sp_target.setRange(-50.0, 50000.0)
        self.sp_target.setDecimals(2)
        self.sp_target.setValue(180.0)
        grid.addWidget(self.sp_target, 0, 3)

        grid.addWidget(QLabel("热力安全余量 (%):"), 0, 4)
        self.sp_margin = QDoubleSpinBox()
        self.sp_margin.setRange(0.0, 50.0)
        self.sp_margin.setDecimals(1)
        self.sp_margin.setValue(10.0)
        grid.addWidget(self.sp_margin, 0, 5)

        grid.addWidget(QLabel("板片数范围:"), 1, 0)
        n_box = QHBoxLayout()
        self.sp_nmin = QSpinBox()
        self.sp_nmin.setRange(6, 400)
        self.sp_nmin.setValue(10)
        self.sp_nmax = QSpinBox()
        self.sp_nmax.setRange(10, 600)
        self.sp_nmax.setValue(200)
        self.sp_nstep = QSpinBox()
        self.sp_nstep.setRange(1, 10)
        self.sp_nstep.setValue(2)
        n_box.addWidget(self.sp_nmin)
        n_box.addWidget(QLabel("~"))
        n_box.addWidget(self.sp_nmax)
        n_box.addWidget(QLabel("步长"))
        n_box.addWidget(self.sp_nstep)
        grid.addLayout(n_box, 1, 1)

        self.chk_dp = QCheckBox("校核本体水力压降上限 (摩擦+角孔, kPa)")
        self.chk_dp.setChecked(True)
        grid.addWidget(self.chk_dp, 1, 2)

        dp_box = QHBoxLayout()
        self.sp_dph = QDoubleSpinBox()
        self.sp_dph.setRange(1.0, 2000.0)
        self.sp_dph.setValue(50.0)
        self.sp_dph.setPrefix("热 ")
        self.sp_dpc = QDoubleSpinBox()
        self.sp_dpc.setRange(1.0, 2000.0)
        self.sp_dpc.setValue(50.0)
        self.sp_dpc.setPrefix("冷 ")
        dp_box.addWidget(self.sp_dph)
        dp_box.addWidget(self.sp_dpc)
        grid.addLayout(dp_box, 1, 3, 1, 3)

        # Action row
        act_row = QHBoxLayout()
        self.chk_strict = QCheckBox("逐片数验算（较慢）")
        act_row.addWidget(self.chk_strict)
        self.btn_single = QPushButton("当前板型反算板片数")
        self.btn_single.setStyleSheet("background: #0f766e; color: white; font-weight: bold; padding: 6px 14px;")
        self.btn_single.clicked.connect(self._run_single_async)

        self.cmb_lib_type = QComboBox()
        self.cmb_lib_type.addItem("筛选: 仅与当前同类型 (BPHE/GPHE)", "same")
        self.cmb_lib_type.addItem("筛选: 开放板片库全部板型", "all")
        self.cmb_lib_type.addItem("筛选: 仅钎焊式 BPHE", "brazed")
        self.cmb_lib_type.addItem("筛选: 仅垫片式 GPHE", "gasketed")

        self.btn_screen = QPushButton("全板片库批量自动选型")
        self.btn_screen.setStyleSheet("background: #1d4ed8; color: white; font-weight: bold; padding: 6px 14px;")
        self.btn_screen.clicked.connect(self._run_screen_async)

        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self.cancel_running)

        self.pbar = QProgressBar()
        self.pbar.setMaximumWidth(150)
        self.pbar.setVisible(False)

        self.btn_apply = QPushButton("采用选中选型方案并校核")
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._apply_selected)

        act_row.addWidget(self.btn_single)
        act_row.addWidget(self.cmb_lib_type)
        act_row.addWidget(self.btn_screen)
        act_row.addWidget(self.btn_cancel)
        act_row.addWidget(self.pbar)
        act_row.addStretch(1)
        act_row.addWidget(self.btn_apply)
        grid.addLayout(act_row, 2, 0, 1, 6)

        root.addWidget(grp)

        self.lbl_summary = QLabel("提示：给定目标换热量（或目标出口温度）与允许压降，自动二分寻优最小板片数，或跨全板片库筛选最紧凑的经济型号。")
        self.lbl_summary.setStyleSheet("color: #334155; font-size: 12px;")
        root.addWidget(self.lbl_summary)

        # Candidate ranking table
        self.tbl = QTableWidget(0, 12)
        self.tbl.setHorizontalHeaderLabels([
            "状态", "板片型号", "类型", "推荐片数 N", "总面积 (m²)",
            "实际 Q (kW)", "余量 (%)", "平均 U",
            "热侧出口 (°C)", "冷侧出口 (°C)", "热侧本体ΔP (kPa)", "冷侧本体ΔP (kPa)",
        ])
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        self.tbl.cellDoubleClicked.connect(lambda _r, _c: self._apply_selected())
        root.addWidget(self.tbl, 1)

    def _on_target_mode_changed(self) -> None:
        mode = str(self.cmb_target.currentData() or "Q_kW")
        if mode == "Q_kW":
            self.sp_target.setValue(180.0)
        elif mode == "T_hot_out":
            self.sp_target.setValue(20.0)
        else:
            self.sp_target.setValue(20.0)

    def _build_request(self) -> SizingRequest:
        return SizingRequest(
            target_mode=str(self.cmb_target.currentData() or "Q_kW"),
            target_value=self.sp_target.value(),
            safety_margin_pct=self.sp_margin.value(),
            n_min=self.sp_nmin.value(),
            n_max=self.sp_nmax.value(),
            n_step=self.sp_nstep.value(),
            enforce_dp_limit=self.chk_dp.isChecked(),
            strict_minimum=self.chk_strict.isChecked(),
            dp_hot_max_kPa=self.sp_dph.value(),
            dp_cold_max_kPa=self.sp_dpc.value(),
        )

    def _set_busy(self, busy: bool) -> None:
        self.btn_single.setEnabled(not busy)
        self.btn_screen.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)
        self.pbar.setVisible(busy)
        if not busy:
            self.pbar.setRange(0, 100)
            self.pbar.setValue(0)

    def cancel_running(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.requestInterruption()
            self.lbl_summary.setText("正在安全中止选型任务，等待当前板型完成...")

    def shutdown_worker(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            for sig in (self._worker.progress, self._worker.finishedOk, self._worker.failed):
                try:
                    sig.disconnect()
                except Exception:
                    pass
            self._worker.requestInterruption()
            self._worker.wait(5000)

    def _start_worker(self, worker: _SizingWorker) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._worker = worker
        self._set_busy(True)
        self.pbar.setRange(0, 0)
        worker.progress.connect(self._on_worker_progress)
        worker.finishedOk.connect(self._on_worker_done)
        worker.failed.connect(self._on_worker_failed)
        worker.start()

    def _on_worker_progress(self, cur: int, tot: int, msg: str) -> None:
        if tot > 0:
            self.pbar.setRange(0, tot)
            self.pbar.setValue(cur)
        else:
            self.pbar.setRange(0, 0)
        self.lbl_summary.setText(msg)

    def _on_worker_done(self, cands: list[SizingCandidate], cancelled: bool) -> None:
        self._set_busy(False)
        self._populate(cands)
        if cancelled:
            self.lbl_summary.setText(f"已手动取消，已保留前 {len(cands)} 种板型的选型结果。")

    def _on_worker_failed(self, err: str) -> None:
        self._set_busy(False)
        self.lbl_summary.setText("选型失败")
        QMessageBox.warning(self, "选型反算失败", err)

    def _run_single_async(self) -> None:
        proj = self._get_project()
        req = self._build_request()
        self.lbl_summary.setText("正在后台执行双约束板片数寻优...")
        self._start_worker(_SizingWorker("single", proj, req, self._get_engine()))

    def _run_screen_async(self) -> None:
        proj = self._get_project()
        req = self._build_request()
        flt = str(self.cmb_lib_type.currentData() or "same")
        if flt == "same":
            flt = proj.assembly.exchanger_type
        self.lbl_summary.setText("正在后台跨开放板片库批量筛选最优型号...")
        self._start_worker(_SizingWorker("screen", proj, req, self._get_engine(), list(self._library.entries), flt))

    def _run_single(self) -> None:
        """Synchronous single-plate sizing (used by scripting & automated tests)."""
        proj = self._get_project()
        req = self._build_request()
        cand = size_single_plate(proj, req, self._get_engine())
        self._populate([cand])

    def _run_screen(self) -> None:
        """Synchronous library screening (used by scripting & automated tests)."""
        proj = self._get_project()
        req = self._build_request()
        flt = str(self.cmb_lib_type.currentData() or "same")
        if flt == "same":
            flt = proj.assembly.exchanger_type
        cands = screen_plate_library(proj, self._library.entries, req, self._get_engine(), type_filter=flt)
        self._populate(cands)

    def _populate(self, cands: list[SizingCandidate]) -> None:
        import math

        self._candidates = cands
        self.tbl.setRowCount(len(cands))
        n_ok = sum(1 for c in cands if c.feasible)
        if cands:
            c0 = cands[0]
            if getattr(c0, "target_valid", True) and math.isfinite(c0.Q_target_kW):
                tgt_txt = f"目标换热量 {c0.Q_target_kW:.2f} kW（含 {self.sp_margin.value():.0f}% 余量）"
            else:
                reason = getattr(c0, "reject_reason", "") or c0.status
                tgt_txt = f"出口目标不可由当前温度单独确定（{reason}）"
            n_dry = sum(1 for c in cands if c.feasible and getattr(c, "dryout_risk", False))
            dry_hint = f"，其中 {n_dry} 种存在干涸待复核风险" if n_dry else ""
            self.lbl_summary.setText(
                f"选型完成：{tgt_txt}，"
                f"共评估 {len(cands)} 种板型，其中 {n_ok} 种满足热力与压降约束{dry_hint}（已按最紧凑换热面积排序）。"
            )
        else:
            self.lbl_summary.setText("未找到匹配的板型，请放宽筛选条件。")

        for r, c in enumerate(cands):
            has_dryout = bool(getattr(c, "dryout_risk", False))
            dry_note = str(getattr(c, "dryout_note", "") or "")
            rej_reason = str(getattr(c, "reject_reason", "") or "")
            mesh_warn = str(getattr(c, "mesh_warning", "") or "")
            warns = list(getattr(c, "warnings", None) or [])
            if c.feasible and has_dryout:
                status_txt = "✅ 满足设计（⚠干涸待复核）"
                status_color = "#b45309"
            elif c.feasible:
                status_txt = f"✅ {c.status}"
                status_color = "#0f766e"
            else:
                status_txt = f"⚠ {c.status}"
                status_color = "#b45309"

            if getattr(c, "target_valid", True) and math.isfinite(c.margin_pct):
                margin_txt = f"{c.margin_pct:+.1f}%"
            else:
                margin_txt = "不可确定"

            tip_parts: list[str] = []
            if has_dryout:
                tip_parts.append(f"干涸风险: {dry_note or '存在两相干涸风险，请复核局部热流密度与分液'}")
            if rej_reason:
                tip_parts.append(f"判定说明: {rej_reason}")
            if mesh_warn:
                tip_parts.append(mesh_warn)
            for w_txt in warns:
                if w_txt and w_txt not in tip_parts:
                    tip_parts.append(w_txt)
            row_tip = "\n".join(tip_parts)

            vals = [
                status_txt,
                c.plate.name,
                "BPHE" if c.exchanger_type == "brazed" else "GPHE",
                str(c.n_total_opt),
                f"{c.A_total_m2:.3f}",
                f"{c.Q_achieved_kW:.2f}",
                margin_txt,
                f"{c.U_avg:.0f}",
                f"{c.T_hot_out_C:.2f}",
                f"{c.T_cold_out_C:.2f}",
                f"{c.dP_hot_kPa:.2f}",
                f"{c.dP_cold_kPa:.2f}",
            ]
            for col, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if row_tip:
                    it.setToolTip(row_tip)
                if col == 0:
                    it.setForeground(QColor(status_color))
                self.tbl.setItem(r, col, it)

        if cands:
            self.tbl.selectRow(0)
            self.btn_apply.setEnabled(bool(n_ok))
        else:
            self.btn_apply.setEnabled(False)

    def _apply_selected(self) -> None:
        row = self.tbl.currentRow()
        if row < 0 or row >= len(self._candidates):
            return
        if self._candidates[row].feasible:
            self.candidateApplied.emit(self._candidates[row])

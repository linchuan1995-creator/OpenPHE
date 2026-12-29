"""OpenPHE Main Application Window (PySide6)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QSplitter,
    QStatusBar,
    QTabWidget,
    QToolBar,
    QToolButton,
)

from .. import __version__
from ..io.export import export_result_excel
from ..models.plate_library import PlateLibrary, PlateLibraryEntry
from ..models.project import PHEProject, make_template_project
from ..properties.backend import PropertyEngine
from ..solver.segmented import SimulationResult, solve_project
from ..solver.sizing import SizingCandidate
from .calibration_panel import CalibrationPanel
from .correlation_panel import CorrelationPanel
from .fluid_panel import FluidPanel
from .literature_dialog import LiteratureDialog
from .plate_preview import PlatePreviewWidget
from .results_panel import ResultsPanel
from .sizing_panel import SizingPanel
from .structure_panel import StructurePanel
from .sweep_panel import SweepPanel
from .theme import APP_STYLESHEET, make_app_icon


class _SolveWorker(QThread):
    finishedOk = Signal(int, object, object)   # (seq, project_snapshot, SimulationResult)
    failed = Signal(int, str)                  # (seq, error_msg)
    cancelled = Signal(int)                    # (seq,)

    def __init__(self, seq: int, project: PHEProject, engine: PropertyEngine) -> None:
        super().__init__()
        self._seq = seq
        self._project = project
        self._engine = engine

    def run(self) -> None:
        try:
            res = solve_project(
                self._project,
                self._engine,
                cancel_check=self.isInterruptionRequested,
            )
            self.finishedOk.emit(self._seq, self._project, res)
        except InterruptedError:
            self.cancelled.emit(self._seq)
        except Exception as exc:
            self.failed.emit(self._seq, str(exc))


class MainWindow(QMainWindow):
    """Main desktop window for OpenPHE."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"OpenPHE v{__version__} — 开源板式换热器设计仿真软件 (NIST REFPROP + CoolProp)")
        self.setWindowIcon(make_app_icon())
        screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = min(1420, max(960, avail.width() - 40))
            h = min(880, max(640, avail.height() - 60))
            self.resize(w, h)
        else:
            self.resize(1420, 880)

        self._engine = PropertyEngine(mode="auto")
        self._library = PlateLibrary()
        self._project: PHEProject = make_template_project("glycol_chiller")
        self._last_snapshot_project: Optional[PHEProject] = None
        self._last_result: Optional[SimulationResult] = None
        self._current_file: Optional[Path] = None
        self._worker: Optional[_SolveWorker] = None
        self._solve_seq: int = 0
        self._library_calib_mode: str = ""  # Tracks calibration auto-loaded from a library plate

        self._build_toolbar()
        self._build_central()
        self._build_statusbar()

        self.load_project(self._project)
        if self._library.load_warning:
            self.lbl_status.setText(f"⚠ {self._library.load_warning}")

    def _get_engine(self) -> PropertyEngine:
        return self._engine

    def _rebuild_engine(self, mode: str, refprop_path: str = "") -> None:
        rp_clean = refprop_path.strip()
        if mode != self._engine.mode or rp_clean != (self._engine.refprop_path or ""):
            self._engine = PropertyEngine(mode=mode, refprop_path=rp_clean or None)
            self.lbl_rp_status.setText(self._engine.status_summary)
            self.fluid_panel.refresh_backend_badge()

    def _on_backend_mode_changed(self, mode: str) -> None:
        self._rebuild_engine(mode, self.corr_panel.get_refprop_path())

    def _on_refprop_path_changed(self, refprop_path: str) -> None:
        self._rebuild_engine(self.fluid_panel.get_backend_mode(), refprop_path)

    def _build_toolbar(self) -> None:
        tb = QToolBar("主工具栏")
        tb.setMovable(False)
        self.addToolBar(tb)

        # Template dropdown button
        btn_tpl = QToolButton()
        btn_tpl.setText("新建模板")
        btn_tpl.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        tpl_menu = QMenu(btn_tpl)
        for label, key in (
            ("水 - 丙二醇 35% 钎焊换热器 (BPHE)", "glycol_chiller"),
            ("R410A - 丙二醇 30% 钎焊蒸发器 (BPHE)", "evaporator"),
            ("R410A - 丙二醇 非对称宽窄通道蒸发器 (AsyBPHE)", "asym_evaporator"),
            ("R410A - 水 钎焊冷凝器 (BPHE)", "condenser"),
            ("水 - 水 可拆卸垫片式板换 (GPHE)", "gasketed_water"),
        ):
            act = QAction(label, self)
            act.triggered.connect(lambda _=False, k=key: self.load_template(k))
            tpl_menu.addAction(act)
        btn_tpl.setMenu(tpl_menu)
        tb.addWidget(btn_tpl)

        act_lib = QAction("开放板片库", self)
        act_lib.triggered.connect(lambda: self.struct_panel._open_plate_library())
        tb.addAction(act_lib)

        act_open = QAction("打开项目", self)
        act_open.triggered.connect(self._open_project_dialog)
        tb.addAction(act_open)

        act_save = QAction("保存项目", self)
        act_save.triggered.connect(self._save_project_dialog)
        tb.addAction(act_save)

        tb.addSeparator()

        self.btn_run = QToolButton()
        self.btn_run.setObjectName("PrimaryRunBtn")
        self.btn_run.setText("▶ 运行校核计算")
        self.btn_run.clicked.connect(self.run_simulation_async)
        tb.addWidget(self.btn_run)

        act_size = QAction("选型反算", self)
        act_size.triggered.connect(lambda: self.right_tabs.setCurrentWidget(self.sizing_panel))
        tb.addAction(act_size)

        tb.addSeparator()

        act_excel = QAction("导出 Excel 计算书", self)
        act_excel.triggered.connect(self._export_excel_dialog)
        tb.addAction(act_excel)

        act_lit = QAction("文献与关联式库", self)
        act_lit.triggered.connect(self._show_literature)
        tb.addAction(act_lit)

        act_about = QAction("关于", self)
        act_about.triggered.connect(self._show_about)
        tb.addAction(act_about)

    def _build_central(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left side: Structure / Operating / Correlations
        self.left_tabs = QTabWidget()
        self.left_tabs.setMinimumWidth(390)
        self.left_tabs.setMaximumWidth(540)

        self.struct_panel = StructurePanel(self._library)
        self.fluid_panel = FluidPanel(self._get_engine)
        self.corr_panel = CorrelationPanel()

        self.left_tabs.addTab(self.struct_panel, "结构与几何")
        self.left_tabs.addTab(self.fluid_panel, "工况与介质")
        self.left_tabs.addTab(self.corr_panel, "关联式与求解")

        self.struct_panel.structureChanged.connect(self._on_structure_changed)
        self.struct_panel.quickViewRequested.connect(self._on_quick_view_requested)
        self.struct_panel.plateCalibrationLoaded.connect(self._on_plate_calibration_loaded)
        self.fluid_panel.backendModeChanged.connect(self._on_backend_mode_changed)
        self.fluid_panel.templateRequested.connect(self.load_template)
        self.corr_panel.refpropPathChanged.connect(self._on_refprop_path_changed)

        # Right side: First-class visual CAD tabs + Engineering Analysis tabs
        self.right_tabs = QTabWidget()
        self.plate_preview = PlatePreviewWidget(default_mode="plate_3d")
        self.preview_panel = PlatePreviewWidget(default_mode="assembly_3d", hide_view_selector=True)
        self.flow_preview = PlatePreviewWidget(default_mode="flow_pass", hide_view_selector=True)
        self.results_panel = ResultsPanel()
        self.sizing_panel = SizingPanel(self.collect_project, self._get_engine, self._library)
        self.calib_panel = CalibrationPanel(self.collect_project, self._get_engine, self._library)
        self.sweep_panel = SweepPanel(self.collect_project, self._get_engine)

        self.sizing_panel.candidateApplied.connect(self._apply_sizing_candidate)
        self.calib_panel.calibrationApplied.connect(self.corr_panel.apply_calibration_scales)
        self.calib_panel.powerLawApplied.connect(self.corr_panel.apply_power_law_params)

        self.right_tabs.addTab(self.plate_preview, "单片 3D / 2D")
        self.right_tabs.addTab(self.preview_panel, "整机 3D")
        self.right_tabs.addTab(self.flow_preview, "流路拓扑")
        self.right_tabs.addTab(self.results_panel, "计算结果")
        self.right_tabs.addTab(self.sizing_panel, "选型反算")
        self.right_tabs.addTab(self.calib_panel, "试验标定")
        self.right_tabs.addTab(self.sweep_panel, "扫描与部分负荷")
        self.right_tabs.setCurrentWidget(self.preview_panel)
        self.right_tabs.currentChanged.connect(self._on_right_tab_changed)

        splitter.addWidget(self.left_tabs)
        splitter.addWidget(self.right_tabs)
        splitter.setSizes([410, 990])
        self.setCentralWidget(splitter)

    def _build_statusbar(self) -> None:
        sb = QStatusBar()
        self.setStatusBar(sb)
        self.lbl_status = QLabel("就绪")
        self.lbl_rp_status = QLabel(self._engine.status_summary)
        self.lbl_rp_status.setStyleSheet("color: #0f766e; font-weight: bold; padding-right: 12px;")
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(180)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        sb.addWidget(self.lbl_status, 1)
        sb.addPermanentWidget(self.lbl_rp_status)
        sb.addPermanentWidget(self.progress)

    def collect_project(self) -> PHEProject:
        mode = self.fluid_panel.get_backend_mode()
        return PHEProject(
            name=self._project.name,
            notes=self._project.notes,
            plate=self.struct_panel.get_plate(),
            assembly=self.struct_panel.get_assembly(),
            passes=self.struct_panel.get_passes(),
            operating=self.fluid_panel.get_operating(),
            solver=self.corr_panel.get_settings(backend_mode=mode),
        )

    def load_project(self, project: PHEProject) -> None:
        self._solve_seq += 1
        self._project = project
        self._library_calib_mode = ""
        self._rebuild_engine(project.solver.property_backend, project.solver.refprop_path)
        self.struct_panel.load_project(project)
        self.fluid_panel.load_project(project)
        self.corr_panel.load_project(project)
        self.sweep_panel._set_default_range()
        self._last_snapshot_project = None
        self._last_result = None
        for pv in (self.plate_preview, self.preview_panel, self.flow_preview):
            pv._project = project
            pv._result = None
        self._refresh_active_preview(project, None)
        self.setWindowTitle(f"OpenPHE v{__version__} — {project.name}")
        self.lbl_status.setText(f"已加载方案: {project.name}")

    def load_template(self, template_key: str) -> None:
        self.load_project(make_template_project(template_key))

    def _refresh_active_preview(self, project: PHEProject, result: Optional[SimulationResult]) -> None:
        """Keep all preview widgets synced on data, but redraw only the currently visible preview tab for snappy UX."""
        cur = self.right_tabs.currentWidget()
        for pv in (self.plate_preview, self.preview_panel, self.flow_preview):
            pv._project = project
            if result is not None:
                pv._result = result
        if isinstance(cur, PlatePreviewWidget):
            cur.redraw()

    def _on_right_tab_changed(self, _idx: int) -> None:
        cur = self.right_tabs.currentWidget()
        if isinstance(cur, PlatePreviewWidget):
            cur.update_view(self.collect_project(), self._last_result)

    def _on_quick_view_requested(self, mode: str) -> None:
        proj = self.collect_project()
        if mode == "plate_3d":
            self.plate_preview.cmb_view.setCurrentIndex(3)
            self.right_tabs.setCurrentWidget(self.plate_preview)
            self.plate_preview.update_view(proj, self._last_result)
        elif mode == "plate_2d":
            self.plate_preview.cmb_view.setCurrentIndex(1)
            self.right_tabs.setCurrentWidget(self.plate_preview)
            self.plate_preview.update_view(proj, self._last_result)
        elif mode == "flow_pass":
            self.right_tabs.setCurrentWidget(self.flow_preview)
            self.flow_preview.update_view(proj, self._last_result)
        else:
            self.preview_panel.cmb_view.setCurrentIndex(0)
            self.right_tabs.setCurrentWidget(self.preview_panel)
            self.preview_panel.update_view(proj, self._last_result)

    def _on_structure_changed(self) -> None:
        proj = self.collect_project()
        self._refresh_active_preview(proj, self._last_result)

    def _on_plate_calibration_loaded(self, entry: PlateLibraryEntry) -> None:
        """Apply stored per-plate calibration parameters onto CorrelationPanel (or clear stale library calibration)."""
        if entry.is_calibrated and entry.calib_mode == "power_law":
            self.corr_panel.apply_power_law_params(
                entry.custom_C, entry.custom_m, entry.custom_K1, entry.custom_n1, n=entry.custom_n,
            )
            self._library_calib_mode = "power_law"
            self.lbl_status.setText(f"已自动载入板型「{entry.plate.name}」的专属幂律标定参数 ({entry.calibration_badge})")
        elif entry.is_calibrated and entry.calib_mode == "scale":
            self.corr_panel.apply_scale_with_base_corr(
                entry.calib_ht_scale,
                entry.calib_dp_scale,
                base_hot=entry.calib_base_corr_hot,
                base_cold=entry.calib_base_corr_cold,
                custom_params=(
                    entry.custom_C, entry.custom_m, entry.custom_n, entry.custom_K1, entry.custom_n1
                ),
            )
            uses_pl = (
                entry.calib_base_corr_hot == "CustomPowerLaw"
                or entry.calib_base_corr_cold == "CustomPowerLaw"
            )
            self._library_calib_mode = "scale_custom_pl" if uses_pl else "scale"
            self.lbl_status.setText(f"已自动载入板型「{entry.plate.name}」的专属标定倍率 ({entry.calibration_badge})")
        elif self._library_calib_mode:
            # Adopting a generic library plate clears stale calibration previously auto-loaded from another plate
            self.corr_panel.reset_plate_library_calibration(
                reset_power_law=(self._library_calib_mode in ("power_law", "scale_custom_pl"))
            )
            self._library_calib_mode = ""
            self.lbl_status.setText(f"已切换至通用板型「{entry.plate.name}」（已复位先前库板型的专属标定）")

    def _apply_sizing_candidate(self, cand: SizingCandidate) -> None:
        """Apply an inverse-sizing candidate and re-verify via rating.

        - Single-plate sizing (``cand.source_entry is None``): preserves the user's active
          solver settings & calibration multipliers untouched.
        - Library screening (``cand.source_entry is not None``): applies the library entry's
          stored calibration if calibrated; otherwise clears only calibration previously
          auto-loaded from another library plate.
        """
        from_library = cand.source_entry is not None
        if from_library:
            entry = copy.deepcopy(cand.source_entry)
            assert entry is not None
            cur_type = str(self.struct_panel.cmb_type.currentData() or "brazed")
            if entry.exchanger_type == cur_type:
                entry.P_design_MPa = min(self.struct_panel.sp_Pdes.value(), entry.P_design_MPa)
            entry.plate = copy.deepcopy(cand.plate)
            entry.exchanger_type = cand.exchanger_type
        else:
            entry = PlateLibraryEntry(
                plate=copy.deepcopy(cand.plate),
                exchanger_type=cand.exchanger_type,
                P_design_MPa=self.struct_panel.sp_Pdes.value(),
            )
        self.struct_panel.apply_library_entry(entry, n_total=cand.n_total_opt, from_library=from_library)
        self._solve_seq += 1
        seq = self._solve_seq
        proj = copy.deepcopy(self.collect_project())
        try:
            res = solve_project(proj, self._engine)
            self._on_solve_finished(seq, proj, res)
        except Exception as exc:
            self._on_solve_failed(seq, str(exc))

    def run_simulation_sync(self) -> SimulationResult:
        """Synchronous solve (used by automated tests or scripting)."""
        self._solve_seq += 1
        seq = self._solve_seq
        proj = copy.deepcopy(self.collect_project())
        try:
            res = solve_project(proj, self._engine)
        except Exception as exc:
            self._on_solve_failed(seq, str(exc))
            raise
        self._on_solve_finished(seq, proj, res)
        return res

    def run_simulation_async(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self._solve_seq += 1
        seq = self._solve_seq
        proj_snap = copy.deepcopy(self.collect_project())
        self.btn_run.setEnabled(False)
        self.progress.setRange(0, 0)
        self.lbl_status.setText("正在运行 1D 分段热力与水力耦合求解...")

        self._worker = _SolveWorker(seq, proj_snap, self._engine)
        self._worker.finishedOk.connect(self._on_solve_finished)
        self._worker.failed.connect(self._on_solve_failed)
        self._worker.cancelled.connect(self._on_solve_cancelled)
        self._worker.start()

    def _on_solve_finished(self, seq: int, project: PHEProject, result: SimulationResult) -> None:
        if seq != self._solve_seq:
            return
        snap = copy.deepcopy(project)
        self._project = snap
        self._last_snapshot_project = snap
        self._last_result = result
        self.btn_run.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.results_panel.show_result(snap, result)
        self._refresh_active_preview(snap, result)
        self.right_tabs.setCurrentWidget(self.results_panel)
        self.lbl_status.setText(
            f"计算完成 | Q = {result.Q_total_kW:.2f} kW | U = {result.U_avg:.0f} W/(m²·K) | "
            f"ΔP_h/c = {result.dp_hot.hydraulic_kPa:.2f} / {result.dp_cold.hydraulic_kPa:.2f} kPa | "
            f"后端: {result.backend_hot} + {result.backend_cold}"
        )

    def _on_solve_failed(self, seq: int, err_msg: str) -> None:
        if seq != self._solve_seq:
            return
        self._last_snapshot_project = None
        self._last_result = None
        self.btn_run.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.lbl_status.setText("计算失败")
        QMessageBox.critical(self, "求解失败", f"计算过程出现异常：\n{err_msg}")

    def _on_solve_cancelled(self, seq: int) -> None:
        if seq != self._solve_seq:
            return
        self.btn_run.setEnabled(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.lbl_status.setText("计算已取消")

    def _open_project_dialog(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "打开 OpenPHE 项目", "", "OpenPHE 项目 (*.ophe *.json)")
        if not fp:
            return
        try:
            proj = PHEProject.load(fp)
            self._current_file = Path(fp)
            self.load_project(proj)
        except Exception as exc:
            QMessageBox.warning(self, "打开失败", str(exc))

    def _save_project_dialog(self) -> None:
        default_name = str(self._current_file) if self._current_file else f"{self._project.name}.ophe"
        fp, _ = QFileDialog.getSaveFileName(self, "保存 OpenPHE 项目", default_name, "OpenPHE 项目 (*.ophe);;JSON (*.json)")
        if not fp:
            return
        try:
            proj = self.collect_project()
            proj.save(fp)
            self._current_file = Path(fp)
            self.lbl_status.setText(f"项目已保存: {fp}")
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))

    def _export_excel_dialog(self) -> None:
        if self._last_result is None:
            QMessageBox.information(self, "提示", "请先点击「▶ 运行计算」生成结果后再导出计算书。")
            return
        snap = self._last_snapshot_project or self._project
        fp, _ = QFileDialog.getSaveFileName(
            self, "导出 Excel 工程计算书", f"{snap.name}_计算书.xlsx", "Excel 工作簿 (*.xlsx)"
        )
        if not fp:
            return
        try:
            out = export_result_excel(snap, self._last_result, fp)
            QMessageBox.information(self, "导出成功", f"工程计算书已导出至:\n{out}")
        except Exception as exc:
            QMessageBox.warning(self, "导出失败", str(exc))

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._solve_seq += 1
        if self._worker is not None and self._worker.isRunning():
            for sig in (self._worker.finishedOk, self._worker.failed, self._worker.cancelled):
                try:
                    sig.disconnect()
                except Exception:
                    pass
            self._worker.requestInterruption()
            self._worker.wait(5000)
        self.sizing_panel.shutdown_worker()
        self.sweep_panel.shutdown_worker()
        self.calib_panel.shutdown_worker()
        workers = (self._worker, self.sizing_panel._worker, self.sweep_panel._sweep_worker,
                   self.sweep_panel._pl_worker, self.calib_panel._worker)
        if any(worker is not None and worker.isRunning() for worker in workers):
            from PySide6.QtCore import QTimer
            event.ignore()
            self.setEnabled(False)
            QTimer.singleShot(250, self.close)
            return
        super().closeEvent(event)

    def _show_literature(self) -> None:
        dlg = LiteratureDialog(self, engine=self._engine)
        dlg.exec()

    def _show_about(self) -> None:
        QMessageBox.information(
            self,
            f"关于 OpenPHE v{__version__}",
            "OpenPHE — 完全独立净室开发的开源板式换热器设计仿真软件 (MIT License)\n\n"
            "【物性引擎说明】\n"
            "• 优先调用用户本机合法安装的 NIST REFPROP 10（纯质流体、制冷剂及 .MIX 混合制冷剂；发行包不含 REFPROP 商业 DLL）\n"
            "• 未检测到 REFPROP 时自动协同开源 CoolProp（含任意自定义浓度乙二醇/丙二醇/盐水载冷剂与导热油）\n\n"
            "【公开文献关联式与实验验证】\n"
            "• 单相传热与压降: Martin (1996) / VDI N6, Dović (2009), Wanniarachchi (1995), Muley & Manglik (1999), Kumar (1984), CW (1992)\n"
            "• 两相蒸发沸腾: Amalfi et al. (2016), Longo et al. (2015), Han, Lee & Kim (2003), Huang (2012)\n"
            "• 两相冷凝: Longo et al. (2015), Han, Lee & Kim (2003), Shah (1979/2016), Yan, Lio & Lin (1999)\n"
            "• 两相压降: Friedel (1979), MSH (1986), Amalfi (2016), Lockhart-Martinelli (C=8), Homogeneous\n"
            "• 内置公开文献 (h, ΔP) 实测基准库，支持在「文献与关联式库」与 Excel 计算书中实时审计 MAPE / Bias / 适用范围\n\n"
            "【工程适用边界】\n"
            "• 适用于热力/水力校核、方案初筛与试验标定；不替代 ASME / GB 150 承压强度机械设计。",
        )

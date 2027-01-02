"""Correlation and numerical solver settings panel."""

from __future__ import annotations

import copy
from typing import Any, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..correlations.single_phase import SINGLE_PHASE_CORRELATIONS
from ..correlations.two_phase import (
    CONDENSATION_CORRELATIONS,
    EVAPORATION_CORRELATIONS,
    TWO_PHASE_DP_CORRELATIONS,
)
from ..models.project import PHEProject, SolverSettings


def _dspin(lo: float, hi: float, dec: int, step: float, val: float) -> QDoubleSpinBox:
    sb = QDoubleSpinBox()
    sb.setRange(lo, hi)
    sb.setDecimals(dec)
    sb.setSingleStep(step)
    sb.setValue(val)
    return sb


class CorrelationPanel(QWidget):
    """Select literature correlations, numerical discretization, and calibration multipliers."""

    settingsChanged = Signal()
    refpropPathChanged = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._loading = False
        self._applying_library_calib = False
        self._calib_source_plate: str = ""
        self._calib_base_snapshot: dict[str, Any] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)

        grp_c = QGroupBox("传热与压降公开文献关联式")
        cf = QFormLayout(grp_c)

        self.cmb_sp_hot = QComboBox()
        self.cmb_sp_cold = QComboBox()
        for code, desc in SINGLE_PHASE_CORRELATIONS:
            self.cmb_sp_hot.addItem(desc, code)
            self.cmb_sp_cold.addItem(desc, code)

        self.cmb_evap = QComboBox()
        for code, desc in EVAPORATION_CORRELATIONS:
            self.cmb_evap.addItem(desc, code)

        self.cmb_cond = QComboBox()
        for code, desc in CONDENSATION_CORRELATIONS:
            self.cmb_cond.addItem(desc, code)

        self.cmb_tp_dp = QComboBox()
        for code, desc in TWO_PHASE_DP_CORRELATIONS:
            self.cmb_tp_dp.addItem(desc, code)

        cf.addRow("热侧单相关联式:", self.cmb_sp_hot)
        cf.addRow("冷侧单相关联式:", self.cmb_sp_cold)
        cf.addRow("蒸发沸腾关联式:", self.cmb_evap)
        cf.addRow("冷凝相变关联式:", self.cmb_cond)
        cf.addRow("两相压降模型:", self.cmb_tp_dp)
        root.addWidget(grp_c)

        grp_n = QGroupBox("分段求解、收敛控制与试验修正")
        nf = QFormLayout(grp_n)
        self.sp_nseg = QSpinBox()
        self.sp_nseg.setRange(10, 120)
        self.sp_nseg.setValue(40)
        self.chk_auto_mesh = QCheckBox("单工况自动加密复核（最多 120 段，计算较慢）")
        self.chk_auto_mesh.toggled.connect(lambda: (not self._loading) and self.settingsChanged.emit())
        self.sp_max_iter = QSpinBox()
        self.sp_max_iter.setRange(10, 500)
        self.sp_max_iter.setValue(80)
        self.sp_tol = _dspin(1e-6, 1e-2, 6, 1e-5, 1e-4)
        self.sp_ht_scale = _dspin(0.30, 3.00, 4, 0.05, 1.0)
        self.sp_dp_scale = _dspin(0.30, 3.00, 4, 0.05, 1.0)
        self.sp_ht_scale_hot = _dspin(0.30, 3.00, 4, 0.05, 1.0)
        self.sp_ht_scale_cold = _dspin(0.30, 3.00, 4, 0.05, 1.0)
        self.sp_dp_scale_hot = _dspin(0.30, 3.00, 4, 0.05, 1.0)
        self.sp_dp_scale_cold = _dspin(0.30, 3.00, 4, 0.05, 1.0)
        self.chk_wall_visc = QCheckBox("启用单相壁面黏度修正 (μ/μ_w 真实壁温迭代)")
        self.chk_wall_visc.setChecked(True)
        self.chk_wall_visc.toggled.connect(lambda: (not self._loading) and self.settingsChanged.emit())
        self.chk_evap_dryout_blend = QCheckBox("启用蒸发高干度数值过渡（默认 x>0.88 向汽相线性过渡）")
        self.chk_evap_dryout_blend.setChecked(True)
        self.chk_evap_dryout_blend.toggled.connect(lambda: (not self._loading) and self.settingsChanged.emit())
        self.sp_evap_dryout_onset = _dspin(0.50, 0.98, 2, 0.02, 0.88)
        self.cmb_longo_area_basis = QComboBox()
        self.cmb_longo_area_basis.addItem("展开面积 A_plate（兼容默认）", "plate")
        self.cmb_longo_area_basis.addItem("投影面积 A_proj（hA 守恒换算对照）", "projected")
        self.cmb_longo_h0_mode = QComboBox()
        self.cmb_longo_h0_mode.addItem("历史表值 h₀（兼容默认，R1234ze(E)=4200）", "legacy")
        self.cmb_longo_h0_mode.addItem("HEOS 流体参数估算 h₀（R1234ze(E)≈3884.9，仅对照）", "heos_pf")

        rp_row = QHBoxLayout()
        self.ed_refprop_path = QLineEdit()
        self.ed_refprop_path.setPlaceholderText("留空自动检测默认安装目录 (如 C:/Program Files (x86)/REFPROP)")
        self.ed_refprop_path.editingFinished.connect(self._on_rp_path_edited)
        btn_rp = QPushButton("浏览...")
        btn_rp.setFixedWidth(64)
        btn_rp.clicked.connect(self._browse_refprop_dir)
        rp_row.addWidget(self.ed_refprop_path, 1)
        rp_row.addWidget(btn_rp)

        nf.addRow("轴向分段数 N:", self.sp_nseg)
        nf.addRow("", self.chk_auto_mesh)
        nf.addRow("最大迭代步数 max_iter:", self.sp_max_iter)
        nf.addRow("相对收敛容差 tolerance:", self.sp_tol)
        nf.addRow("全局传热标定修正倍率:", self.sp_ht_scale)
        nf.addRow("全局压降标定修正倍率:", self.sp_dp_scale)
        nf.addRow("热侧传热分侧倍率:", self.sp_ht_scale_hot)
        nf.addRow("冷侧传热分侧倍率:", self.sp_ht_scale_cold)
        nf.addRow("热侧压降分侧倍率:", self.sp_dp_scale_hot)
        nf.addRow("冷侧压降分侧倍率:", self.sp_dp_scale_cold)
        nf.addRow("自定义 REFPROP 目录:", rp_row)
        nf.addRow("", self.chk_wall_visc)
        nf.addRow("", self.chk_evap_dryout_blend)
        nf.addRow("蒸发过渡起始干度 x_onset:", self.sp_evap_dryout_onset)
        nf.addRow("Longo 蒸发面积口径:", self.cmb_longo_area_basis)
        nf.addRow("Longo 参考 h₀ 模式:", self.cmb_longo_h0_mode)
        root.addWidget(grp_n)

        grp_p = QGroupBox("自定义幂律参数（选 CustomPowerLaw 时生效）")
        pf = QFormLayout(grp_p)
        self.sp_C = _dspin(0.01, 5.0, 4, 0.02, 0.30)
        self.sp_m = _dspin(0.20, 1.20, 3, 0.02, 0.68)
        self.sp_n = _dspin(0.10, 0.60, 3, 0.02, 0.333)
        self.sp_K1 = _dspin(0.05, 30.0, 3, 0.1, 1.20)
        self.sp_n1 = _dspin(-1.00, 0.00, 3, 0.02, -0.25)
        pf.addRow("Nu = C · Re^m · Pr^n  中 C:", self.sp_C)
        pf.addRow("雷诺数指数 m:", self.sp_m)
        pf.addRow("普朗特数指数 n:", self.sp_n)
        pf.addRow("f_Darcy = K1 · Re^n1  中 K1:", self.sp_K1)
        pf.addRow("压降指数 n1:", self.sp_n1)
        root.addWidget(grp_p)
        root.addStretch(1)

        def _on_user_calib_edit() -> None:
            if not self._loading and not self._applying_library_calib:
                # Explicit user edit promotes current settings to manual global calibration (P1-1)
                self._calib_source_plate = ""
                self._calib_base_snapshot = {}

        for w in (self.cmb_sp_hot, self.cmb_sp_cold):
            w.currentIndexChanged.connect(lambda: (_on_user_calib_edit(), (not self._loading) and self.settingsChanged.emit()))
        for w in (self.cmb_evap, self.cmb_cond, self.cmb_tp_dp, self.cmb_longo_area_basis, self.cmb_longo_h0_mode):
            w.currentIndexChanged.connect(lambda: (not self._loading) and self.settingsChanged.emit())
        for w in (
            self.sp_ht_scale, self.sp_dp_scale,
            self.sp_ht_scale_hot, self.sp_ht_scale_cold,
            self.sp_dp_scale_hot, self.sp_dp_scale_cold,
            self.sp_C, self.sp_m, self.sp_n, self.sp_K1, self.sp_n1,
        ):
            w.valueChanged.connect(lambda: (_on_user_calib_edit(), (not self._loading) and self.settingsChanged.emit()))
        for w in (self.sp_nseg, self.sp_max_iter, self.sp_tol, self.sp_evap_dryout_onset):
            w.valueChanged.connect(lambda: (not self._loading) and self.settingsChanged.emit())

    def _browse_refprop_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "选择 NIST REFPROP 安装目录", self.ed_refprop_path.text())
        if d:
            self.ed_refprop_path.setText(d)
            self._on_rp_path_edited()

    def _on_rp_path_edited(self) -> None:
        if not self._loading:
            self.refpropPathChanged.emit(self.ed_refprop_path.text().strip())
            self.settingsChanged.emit()

    def get_refprop_path(self) -> str:
        return self.ed_refprop_path.text().strip()

    def _capture_calib_snapshot(self) -> dict[str, Any]:
        return {
            "sp_corr_hot": str(self.cmb_sp_hot.currentData() or "Martin1996"),
            "sp_corr_cold": str(self.cmb_sp_cold.currentData() or "Martin1996"),
            "calib_ht_scale": float(self.sp_ht_scale.value()),
            "calib_dp_scale": float(self.sp_dp_scale.value()),
            "calib_ht_scale_hot": float(self.sp_ht_scale_hot.value()),
            "calib_ht_scale_cold": float(self.sp_ht_scale_cold.value()),
            "calib_dp_scale_hot": float(self.sp_dp_scale_hot.value()),
            "calib_dp_scale_cold": float(self.sp_dp_scale_cold.value()),
            "custom_C": float(self.sp_C.value()),
            "custom_m": float(self.sp_m.value()),
            "custom_n": float(self.sp_n.value()),
            "custom_K1": float(self.sp_K1.value()),
            "custom_n1": float(self.sp_n1.value()),
        }

    def get_settings(self, backend_mode: str = "auto") -> SolverSettings:
        return SolverSettings(
            property_backend=backend_mode,
            refprop_path=self.ed_refprop_path.text().strip(),
            n_segments=self.sp_nseg.value(),
            auto_mesh_refine=self.chk_auto_mesh.isChecked(),
            max_iter=self.sp_max_iter.value(),
            tolerance=self.sp_tol.value(),
            sp_corr_hot=str(self.cmb_sp_hot.currentData() or "Martin1996"),
            sp_corr_cold=str(self.cmb_sp_cold.currentData() or "Martin1996"),
            evap_corr=str(self.cmb_evap.currentData() or "Amalfi2016"),
            cond_corr=str(self.cmb_cond.currentData() or "LongoCond2015"),
            tp_dp_corr=str(self.cmb_tp_dp.currentData() or "Friedel1979"),
            enable_wall_viscosity=self.chk_wall_visc.isChecked(),
            evap_dryout_blend=self.chk_evap_dryout_blend.isChecked(),
            evap_dryout_onset=float(self.sp_evap_dryout_onset.value()),
            longo_evap_area_basis=str(self.cmb_longo_area_basis.currentData() or "plate"),
            longo_h0_mode=str(self.cmb_longo_h0_mode.currentData() or "legacy"),
            calib_ht_scale=self.sp_ht_scale.value(),
            calib_dp_scale=self.sp_dp_scale.value(),
            calib_ht_scale_hot=self.sp_ht_scale_hot.value(),
            calib_ht_scale_cold=self.sp_ht_scale_cold.value(),
            calib_dp_scale_hot=self.sp_dp_scale_hot.value(),
            calib_dp_scale_cold=self.sp_dp_scale_cold.value(),
            custom_C=self.sp_C.value(),
            custom_m=self.sp_m.value(),
            custom_n=self.sp_n.value(),
            custom_K1=self.sp_K1.value(),
            custom_n1=self.sp_n1.value(),
            calib_source_plate=self._calib_source_plate,
            calib_base_snapshot=copy.deepcopy(self._calib_base_snapshot),
        )

    def apply_library_entry_calibration(self, entry: Any) -> str:
        """Apply library plate calibration while snapshotting/restoring global user calibration (P1-1)."""
        self._applying_library_calib = True
        try:
            if getattr(entry, "is_calibrated", False) and getattr(entry, "calib_mode", "generic") in ("power_law", "scale"):
                if not self._calib_source_plate:
                    self._calib_base_snapshot = self._capture_calib_snapshot()
                self.sp_ht_scale_hot.setValue(1.0)
                self.sp_ht_scale_cold.setValue(1.0)
                self.sp_dp_scale_hot.setValue(1.0)
                self.sp_dp_scale_cold.setValue(1.0)
                if entry.calib_mode == "power_law":
                    self.apply_power_law_params(
                        entry.custom_C, entry.custom_m, entry.custom_K1, entry.custom_n1, n=entry.custom_n,
                    )
                    mode_tag = "power_law"
                else:
                    self.apply_scale_with_base_corr(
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
                    mode_tag = "scale_custom_pl" if uses_pl else "scale"
                self._calib_source_plate = f"{entry.exchanger_type}:{entry.plate.name}"
                return mode_tag
            if self._calib_source_plate:
                snap = self._calib_base_snapshot or {}
                if snap:
                    for cmb, key in ((self.cmb_sp_hot, "sp_corr_hot"), (self.cmb_sp_cold, "sp_corr_cold")):
                        target_corr = snap.get(key, "Martin1996")
                        if target_corr == "CustomPowerLaw":
                            target_corr = "Martin1996"
                        idx = cmb.findData(target_corr)
                        if idx >= 0:
                            cmb.setCurrentIndex(idx)
                    self.sp_ht_scale.setValue(float(snap.get("calib_ht_scale", 1.0)))
                    self.sp_dp_scale.setValue(float(snap.get("calib_dp_scale", 1.0)))
                    self.sp_ht_scale_hot.setValue(float(snap.get("calib_ht_scale_hot", 1.0)))
                    self.sp_ht_scale_cold.setValue(float(snap.get("calib_ht_scale_cold", 1.0)))
                    self.sp_dp_scale_hot.setValue(float(snap.get("calib_dp_scale_hot", 1.0)))
                    self.sp_dp_scale_cold.setValue(float(snap.get("calib_dp_scale_cold", 1.0)))
                    self.sp_C.setValue(0.30 if snap.get("sp_corr_hot") == "CustomPowerLaw" else float(snap.get("custom_C", 0.30)))
                    self.sp_m.setValue(0.68 if snap.get("sp_corr_hot") == "CustomPowerLaw" else float(snap.get("custom_m", 0.68)))
                    self.sp_n.setValue(0.333 if snap.get("sp_corr_hot") == "CustomPowerLaw" else float(snap.get("custom_n", 0.333)))
                    self.sp_K1.setValue(1.20 if snap.get("sp_corr_hot") == "CustomPowerLaw" else float(snap.get("custom_K1", 1.20)))
                    self.sp_n1.setValue(-0.25 if snap.get("sp_corr_hot") == "CustomPowerLaw" else float(snap.get("custom_n1", -0.25)))
                else:
                    self.reset_plate_library_calibration(reset_power_law=True)
                self._calib_source_plate = ""
                self._calib_base_snapshot = {}
                return "restored"
            return ""
        finally:
            self._applying_library_calib = False

    def apply_calibration_scales(self, ht_scale: float, dp_scale: float) -> None:
        """Apply heat-transfer and pressure-drop scale multipliers without altering active base correlations."""
        self.sp_ht_scale.setValue(ht_scale)
        self.sp_dp_scale.setValue(dp_scale)

    def apply_scale_with_base_corr(
        self,
        ht_scale: float,
        dp_scale: float,
        base_hot: str = "",
        base_cold: str = "",
        custom_params: Optional[tuple[float, float, float, float, float]] = None,
    ) -> None:
        """Apply a library plate's scale calibration along with its recorded baseline correlations & power-law params."""
        tgt_h = base_hot or ("Martin1996" if self.cmb_sp_hot.currentData() == "CustomPowerLaw" else "")
        tgt_c = base_cold or ("Martin1996" if self.cmb_sp_cold.currentData() == "CustomPowerLaw" else "")
        if tgt_h:
            idx = self.cmb_sp_hot.findData(tgt_h)
            if idx >= 0:
                self.cmb_sp_hot.setCurrentIndex(idx)
        if tgt_c:
            idx = self.cmb_sp_cold.findData(tgt_c)
            if idx >= 0:
                self.cmb_sp_cold.setCurrentIndex(idx)
        if custom_params is not None and (tgt_h == "CustomPowerLaw" or tgt_c == "CustomPowerLaw"):
            c_v, m_v, n_v, k1_v, n1_v = custom_params
            self.sp_C.setValue(c_v)
            self.sp_m.setValue(m_v)
            self.sp_n.setValue(n_v)
            self.sp_K1.setValue(k1_v)
            self.sp_n1.setValue(n1_v)
        self.sp_ht_scale.setValue(ht_scale)
        self.sp_dp_scale.setValue(dp_scale)

    def reset_plate_library_calibration(self, reset_power_law: bool = False) -> None:
        """Reset calibration overrides that were previously installed by a calibrated library plate."""
        self.sp_ht_scale.setValue(1.0)
        self.sp_dp_scale.setValue(1.0)
        if reset_power_law:
            if self.cmb_sp_hot.currentData() == "CustomPowerLaw":
                idx = self.cmb_sp_hot.findData("Martin1996")
                if idx >= 0:
                    self.cmb_sp_hot.setCurrentIndex(idx)
            if self.cmb_sp_cold.currentData() == "CustomPowerLaw":
                idx = self.cmb_sp_cold.findData("Martin1996")
                if idx >= 0:
                    self.cmb_sp_cold.setCurrentIndex(idx)
            self.sp_C.setValue(0.30)
            self.sp_m.setValue(0.68)
            self.sp_n.setValue(0.333)
            self.sp_K1.setValue(1.20)
            self.sp_n1.setValue(-0.25)

    def apply_power_law_params(
        self, C: float, m: float, K1: float, n1: float, n: Optional[float] = None,
    ) -> None:
        idx_h = self.cmb_sp_hot.findData("CustomPowerLaw")
        idx_c = self.cmb_sp_cold.findData("CustomPowerLaw")
        if idx_h >= 0:
            self.cmb_sp_hot.setCurrentIndex(idx_h)
        if idx_c >= 0:
            self.cmb_sp_cold.setCurrentIndex(idx_c)
        self.sp_ht_scale.setValue(1.0)
        self.sp_dp_scale.setValue(1.0)
        self.sp_C.setValue(C)
        self.sp_m.setValue(m)
        if n is not None:
            self.sp_n.setValue(n)
        self.sp_K1.setValue(K1)
        self.sp_n1.setValue(n1)

    def load_project(self, project: PHEProject) -> None:
        self._loading = True
        try:
            s = project.solver
            for cmb, val in (
                (self.cmb_sp_hot, s.sp_corr_hot),
                (self.cmb_sp_cold, s.sp_corr_cold),
                (self.cmb_evap, s.evap_corr),
                (self.cmb_cond, s.cond_corr),
                (self.cmb_tp_dp, s.tp_dp_corr),
                (self.cmb_longo_area_basis, s.longo_evap_area_basis),
                (self.cmb_longo_h0_mode, s.longo_h0_mode),
            ):
                idx = cmb.findData(val)
                if idx >= 0:
                    cmb.setCurrentIndex(idx)
            self.sp_nseg.setValue(s.n_segments)
            self.chk_auto_mesh.setChecked(s.auto_mesh_refine)
            self.sp_max_iter.setValue(s.max_iter)
            self.sp_tol.setValue(s.tolerance)
            self.ed_refprop_path.setText(s.refprop_path)
            self.chk_wall_visc.setChecked(s.enable_wall_viscosity)
            self.chk_evap_dryout_blend.setChecked(bool(s.evap_dryout_blend))
            self.sp_evap_dryout_onset.setValue(float(s.evap_dryout_onset))
            self.sp_ht_scale.setValue(s.calib_ht_scale)
            self.sp_dp_scale.setValue(s.calib_dp_scale)
            self.sp_ht_scale_hot.setValue(float(getattr(s, "calib_ht_scale_hot", 1.0)))
            self.sp_ht_scale_cold.setValue(float(getattr(s, "calib_ht_scale_cold", 1.0)))
            self.sp_dp_scale_hot.setValue(float(getattr(s, "calib_dp_scale_hot", 1.0)))
            self.sp_dp_scale_cold.setValue(float(getattr(s, "calib_dp_scale_cold", 1.0)))
            self.sp_C.setValue(s.custom_C)
            self.sp_m.setValue(s.custom_m)
            self.sp_n.setValue(s.custom_n)
            self.sp_K1.setValue(s.custom_K1)
            self.sp_n1.setValue(s.custom_n1)
            self._calib_source_plate = str(getattr(s, "calib_source_plate", "") or "")
            self._calib_base_snapshot = copy.deepcopy(getattr(s, "calib_base_snapshot", {}) or {})
        finally:
            self._loading = False

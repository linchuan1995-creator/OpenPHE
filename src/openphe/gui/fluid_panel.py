"""Operating conditions panel: Hot/Cold fluids, custom solution concentrations, multi-unit flow, and REFPROP cycle helper."""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..models.fluid_case import (
    FLOW_UNITS,
    UNIT_SPIN_LIMITS,
    FluidStreamSpec,
    OperatingConditions,
    kgs_to_unit,
    unit_to_kgs,
)
from ..models.project import PHEProject
from ..properties.backend import PropertyEngine
from ..properties.catalog import (
    AQUEOUS_SOLUTIONS,
    FLUID_CATALOG,
    build_solution_id,
    parse_solution_id,
    vol_to_wt_pct,
    wt_to_vol_pct,
)


def _dspin(lo: float, hi: float, dec: int, step: float, val: float) -> QDoubleSpinBox:
    sb = QDoubleSpinBox()
    sb.setRange(lo, hi)
    sb.setDecimals(dec)
    sb.setSingleStep(step)
    sb.setValue(val)
    return sb


class StreamEditorWidget(QWidget):
    """Single-side (hot or cold) fluid selector with custom concentration & multi-unit flow conversion."""

    changed = Signal()

    def __init__(self, side_name: str, get_engine: Callable[[], PropertyEngine], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._side = side_name
        self._get_engine = get_engine
        self._loading = False
        self._last_unit = "kg/s"
        self._last_basis_idx = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        form = QFormLayout()

        # Fluid selection
        self.cmb_fluid = QComboBox()
        for entry in FLUID_CATALOG:
            self.cmb_fluid.addItem(f"[{entry.category}] {entry.label}", entry.fluid_id)
        form.addRow("流体介质:", self.cmb_fluid)

        # Custom concentration box (shown only for aqueous solutions)
        self.conc_box = QWidget()
        ch = QHBoxLayout(self.conc_box)
        ch.setContentsMargins(0, 0, 0, 0)
        self.sp_conc = _dspin(0.1, 60.0, 1, 1.0, 30.0)
        self.cmb_basis = QComboBox()
        self.cmb_basis.addItems(["wt% (质量)", "vol% (体积)"])
        ch.addWidget(self.sp_conc, 1)
        ch.addWidget(self.cmb_basis)
        self.lbl_conc_title = QLabel("自定义浓度:")
        form.addRow(self.lbl_conc_title, self.conc_box)

        self.lbl_conc_info = QLabel("")
        self.lbl_conc_info.setStyleSheet("color: #0f766e; font-size: 11px;")
        form.addRow("", self.lbl_conc_info)

        # Phase mode
        self.cmb_phase = QComboBox()
        self.cmb_phase.addItem("自动判定 (根据 T/P/x)", "auto")
        self.cmb_phase.addItem("单相液/气", "single_phase")
        self.cmb_phase.addItem("蒸发沸腾 (Evap)", "evap")
        self.cmb_phase.addItem("冷凝相变 (Cond)", "cond")
        form.addRow("换热相态:", self.cmb_phase)

        # Multi-unit flow rate row
        flow_row = QWidget()
        fl = QHBoxLayout(flow_row)
        fl.setContentsMargins(0, 0, 0, 0)
        self.sp_flow = _dspin(0.0001, 2000.0, 4, 0.1, 3.0)
        self.cmb_unit = QComboBox()
        self.cmb_unit.addItems(list(FLOW_UNITS))
        fl.addWidget(self.sp_flow, 1)
        fl.addWidget(self.cmb_unit)
        form.addRow("介质流量:", flow_row)

        self.lbl_flow_hint = QLabel("")
        self.lbl_flow_hint.setStyleSheet("color: #475569; font-size: 11px;")
        form.addRow("", self.lbl_flow_hint)

        # Inlet mode: Temperature / Vapor Quality / TXV Subcooled Liquid Expansion
        self.lbl_inlet_mode = QLabel("进口状态指定:")
        self.cmb_inlet_mode = QComboBox()
        self.cmb_inlet_mode.addItem("按进口温度 T_in (°C)", "temp")
        self.cmb_inlet_mode.addItem("按进口干度 x_in（两相）", "quality")
        self.cmb_inlet_mode.addItem("按节流前过冷液温自动算干度（蒸发器）", "txv_liq")
        form.addRow(self.lbl_inlet_mode, self.cmb_inlet_mode)

        self.sp_Tin = _dspin(-80.0, 400.0, 2, 1.0, 60.0 if side_name == "hot" else 15.0)
        self.sp_xin = _dspin(0.0, 1.0, 3, 0.05, 0.22)
        self.sp_Tliq = _dspin(-20.0, 80.0, 1, 1.0, 38.0)
        self.lbl_Tin = QLabel("进口温度 (°C):")
        self.lbl_xin = QLabel("进口干度 x_in:")
        self.lbl_Tliq = QLabel("节流前过冷液温 (°C):")
        form.addRow(self.lbl_Tin, self.sp_Tin)
        form.addRow(self.lbl_xin, self.sp_xin)
        form.addRow(self.lbl_Tliq, self.sp_Tliq)

        # Inlet pressure + saturation lookup button
        p_row = QWidget()
        pl = QHBoxLayout(p_row)
        pl.setContentsMargins(0, 0, 0, 0)
        self.sp_Pin = _dspin(20.0, 20000.0, 2, 20.0, 400.0)
        self.btn_psat = QPushButton("查饱和压")
        self.btn_psat.setToolTip("根据进口温度调用 REFPROP/CoolProp 填入饱和压力")
        self.btn_psat.clicked.connect(self._fill_psat)
        pl.addWidget(self.sp_Pin, 1)
        self.psat_basis = QComboBox()
        for label, value in (("泡点", "bubble"), ("露点", "dew"), ("中点", "midpoint")):
            self.psat_basis.addItem(label, value)
        pl.addWidget(self.psat_basis)
        pl.addWidget(self.btn_psat)
        form.addRow("进口绝压 (kPa):", p_row)

        # Evaporator distributor pressure drop
        self.lbl_dp_dist = QLabel("分液器压降 (kPa):")
        self.sp_dp_dist = _dspin(0.0, 300.0, 1, 5.0, 0.0)
        self.sp_dp_dist.setSpecialValueText("0.0 (无分液器)")
        form.addRow(self.lbl_dp_dist, self.sp_dp_dist)

        # Inlet state measurement plane (R7-06)
        self.lbl_inlet_loc = QLabel("进口测点位置:")
        self.cmb_inlet_loc = QComboBox()
        self.cmb_inlet_loc.addItem("接管入口 (nozzle · 含分液器前)", "nozzle")
        self.cmb_inlet_loc.addItem("分液器后 (post_distributor)", "post_distributor")
        self.cmb_inlet_loc.addItem("首段流道面 (first_cell_face)", "first_cell_face")
        self.cmb_inlet_loc.setToolTip("指定进口温度 T_in 或干度 x_in 对应的压力基准面，其余断面按同一入口焓等焓回算")
        form.addRow(self.lbl_inlet_loc, self.cmb_inlet_loc)

        # Compressor lubrication mode: Oil-free (default 0%) vs Oil-lubricated (0.5%~5.0%)
        self.lbl_oil_mode = QLabel("润滑油系统:")
        self.oil_row = QWidget()
        ol = QHBoxLayout(self.oil_row)
        ol.setContentsMargins(0, 0, 0, 0)
        self.cmb_oil_mode = QComboBox()
        self.cmb_oil_mode.addItem("无油压缩机 / 单相 (0%)", "oil_free")
        self.cmb_oil_mode.addItem("含油压缩机 (POE/PAG)", "lubricated")
        self.sp_oil_pct = _dspin(0.0, 5.0, 2, 0.5, 0.0)
        self.sp_oil_pct.setSuffix(" %")
        self.sp_oil_pct.setEnabled(False)
        ol.addWidget(self.cmb_oil_mode, 2)
        ol.addWidget(self.sp_oil_pct, 1)
        form.addRow(self.lbl_oil_mode, self.oil_row)
        self.losses = QLineEdit()
        self.losses.setPlaceholderText("进口,分配,每次转弯,汇流,出口")
        self.losses.setToolTip("以角孔总质量通量为基准，逗号分隔。留空沿用默认关联式")
        form.addRow("实测局部 K", self.losses)
        self.inventory = QComboBox()
        self.inventory.addItem("均相", "homogeneous")
        self.inventory.addItem("Zivi 滑移（估算）", "zivi")
        form.addRow("流道充注量模型", self.inventory)

        self.sp_dp_allow = _dspin(1.0, 2000.0, 1, 5.0, 50.0)
        self.sp_rfoul = _dspin(0.0, 0.002, 6, 0.00001, 0.00002)
        form.addRow("允许压降 (kPa):", self.sp_dp_allow)
        form.addRow("污垢热阻 (m²·K/W):", self.sp_rfoul)

        layout.addLayout(form)
        layout.addStretch(1)

        # Signals
        self.cmb_fluid.currentIndexChanged.connect(self._on_fluid_changed)
        self.sp_conc.valueChanged.connect(self._on_value_changed)
        self.cmb_basis.currentIndexChanged.connect(self._on_basis_changed)
        self.cmb_unit.currentTextChanged.connect(self._on_unit_changed)
        self.cmb_inlet_mode.currentIndexChanged.connect(self._sync_inlet_mode)
        self.cmb_oil_mode.currentIndexChanged.connect(self._sync_oil_mode)
        for w in (self.sp_flow, self.sp_Tin, self.sp_xin, self.sp_Tliq, self.sp_Pin, self.sp_dp_dist, self.sp_oil_pct, self.sp_dp_allow, self.sp_rfoul):
            w.valueChanged.connect(self._on_value_changed)
        self.cmb_phase.currentIndexChanged.connect(self._on_value_changed)
        self.cmb_inlet_loc.currentIndexChanged.connect(self._on_value_changed)
        self.losses.editingFinished.connect(self._on_value_changed)
        self.inventory.currentIndexChanged.connect(self._on_value_changed)

        self._sync_solution_visibility()
        self._sync_inlet_mode()
        self._sync_oil_mode()
        self._update_hints()

    def _canonical_fluid_id(self) -> str:
        raw = str(self.cmb_fluid.currentData() or "Water")
        if raw.startswith("SOL::"):
            sk = raw.split("::", 1)[1]
            val = self.sp_conc.value()
            wt = vol_to_wt_pct(sk, val) if self.cmb_basis.currentIndex() == 1 else val
            return build_solution_id(sk, wt)
        return raw

    def _current_rho_info(self) -> tuple[float, bool]:
        """Return ``(rho_kg_m3, is_estimated)`` with reference-temperature fallback when inlet is out of range."""
        eng = self._get_engine()
        fid = self._canonical_fluid_id()
        mode = str(self.cmb_inlet_mode.currentData() or "temp")
        p_ch = max(20.0, self.sp_Pin.value() - self.sp_dp_dist.value())
        try:
            if mode == "quality" and not eng.is_incompressible(fid):
                return eng.state_PQ(fid, p_ch, self.sp_xin.value()).rho, False
            if mode == "txv_liq" and not eng.is_incompressible(fid):
                p_sat = eng.saturation_pressure_at_T(fid, self.sp_Tliq.value())
                st_l = eng.state_TP(fid, self.sp_Tliq.value(), max(p_sat * 1.05, p_ch + 50.0))
                return eng.state_HP(fid, st_l.h, p_ch).rho, False
            return eng.state_TP(fid, self.sp_Tin.value(), p_ch).rho, False
        except Exception:
            try:
                t_frz = eng.freezing_point_C(fid)
                t_ref = max(20.0, (t_frz + 5.0) if t_frz is not None else 20.0)
                return eng.state_TP(fid, t_ref, max(p_ch, 101.325)).rho, True
            except Exception:
                return 1000.0, True

    def _current_rho(self) -> float:
        return self._current_rho_info()[0]

    def _sync_solution_visibility(self) -> None:
        raw = str(self.cmb_fluid.currentData() or "")
        is_sol = raw.startswith("SOL::")
        self.lbl_conc_title.setVisible(is_sol)
        self.conc_box.setVisible(is_sol)
        self.lbl_conc_info.setVisible(is_sol)
        if is_sol:
            sk = raw.split("::", 1)[1]
            sdef = AQUEOUS_SOLUTIONS[sk]
            if not sdef.supports_vol_pct:
                self.cmb_basis.blockSignals(True)
                self.cmb_basis.setCurrentIndex(0)
                self.cmb_basis.blockSignals(False)
                self.cmb_basis.setEnabled(False)
            else:
                self.cmb_basis.setEnabled(True)
            is_vol = (self.cmb_basis.currentIndex() == 1) and sdef.supports_vol_pct
            lo = round(wt_to_vol_pct(sk, sdef.min_wt_pct), 1) if is_vol else sdef.min_wt_pct
            hi = round(wt_to_vol_pct(sk, sdef.max_wt_pct), 1) if is_vol else sdef.max_wt_pct
            # Floor hi slightly (0.1%) if vol->wt rounding would exceed max_wt_pct
            if is_vol and vol_to_wt_pct(sk, hi) > sdef.max_wt_pct + 1e-6:
                hi = max(lo, round(hi - 0.1, 1))
            self.sp_conc.blockSignals(True)
            self.sp_conc.setRange(lo, hi)
            if self.sp_conc.value() < lo or self.sp_conc.value() > hi:
                def_v = round(wt_to_vol_pct(sk, sdef.default_wt_pct), 1) if is_vol else sdef.default_wt_pct
                self.sp_conc.setValue(max(lo, min(hi, def_v)))
            self.sp_conc.blockSignals(False)

    def _on_basis_changed(self) -> None:
        new_idx = self.cmb_basis.currentIndex()
        if self._loading:
            self._last_basis_idx = new_idx
            return
        raw = str(self.cmb_fluid.currentData() or "")
        if raw.startswith("SOL::") and new_idx != self._last_basis_idx:
            sk = raw.split("::", 1)[1]
            sdef = AQUEOUS_SOLUTIONS[sk]
            if sdef.supports_vol_pct:
                old_val = self.sp_conc.value()
                # Preserve physical concentration when switching display basis (wt% <-> vol%)
                new_val = wt_to_vol_pct(sk, old_val) if new_idx == 1 else vol_to_wt_pct(sk, old_val)
                self._sync_solution_visibility()
                self.sp_conc.blockSignals(True)
                self.sp_conc.setValue(max(self.sp_conc.minimum(), min(self.sp_conc.maximum(), round(new_val, 2))))
                self.sp_conc.blockSignals(False)
                self._last_basis_idx = new_idx
                self._update_hints()
                self.changed.emit()
                return
        self._last_basis_idx = new_idx
        self._sync_solution_visibility()
        self._update_hints()
        self.changed.emit()

    def _sync_inlet_mode(self) -> None:
        mode = str(self.cmb_inlet_mode.currentData() or "temp")
        self.lbl_Tin.setVisible(mode == "temp")
        self.sp_Tin.setVisible(mode == "temp")
        self.lbl_xin.setVisible(mode == "quality")
        self.sp_xin.setVisible(mode == "quality")
        self.lbl_Tliq.setVisible(mode == "txv_liq")
        self.sp_Tliq.setVisible(mode == "txv_liq")
        if not self._loading:
            self._update_hints()
            self.changed.emit()

    def set_duty_role(self, allow_two_phase: bool, allow_distributor: bool, default_phase_mode: str, reset_single_phase_fields: bool = False) -> None:
        """Dynamically adapt visible controls to the active duty_mode (single-phase vs evap vs cond)."""
        prev_loading = self._loading
        self._loading = True
        try:
            # Only overwrite saved phase_mode when the user actively switches duty_mode in the UI
            if reset_single_phase_fields:
                idx_ph = self.cmb_phase.findData(default_phase_mode)
                if idx_ph >= 0:
                    self.cmb_phase.setCurrentIndex(idx_ph)
            self.lbl_inlet_mode.setVisible(allow_two_phase)
            self.cmb_inlet_mode.setVisible(allow_two_phase)
            self.btn_psat.setVisible(allow_two_phase)
            self.psat_basis.setVisible(allow_two_phase)
            self.lbl_dp_dist.setVisible(allow_distributor)
            self.sp_dp_dist.setVisible(allow_distributor)
            self.lbl_oil_mode.setVisible(allow_two_phase)
            self.oil_row.setVisible(allow_two_phase)

            if not allow_two_phase:
                self.cmb_inlet_mode.setCurrentIndex(0)  # force T_in mode
                if reset_single_phase_fields:
                    self.sp_dp_dist.setValue(0.0)
                    self.cmb_oil_mode.setCurrentIndex(0)
                    self.sp_oil_pct.setValue(0.0)
            if not allow_distributor and reset_single_phase_fields:
                self.sp_dp_dist.setValue(0.0)
            self._sync_inlet_mode()
            self._sync_oil_mode()
        finally:
            self._loading = prev_loading
        self._update_hints()

    def _sync_oil_mode(self) -> None:
        is_oil_free = (self.cmb_oil_mode.currentData() == "oil_free")
        self.sp_oil_pct.setEnabled(not is_oil_free)
        if is_oil_free:
            self.sp_oil_pct.blockSignals(True)
            self.sp_oil_pct.setValue(0.0)
            self.sp_oil_pct.blockSignals(False)
        elif self.sp_oil_pct.value() <= 0.0:
            self.sp_oil_pct.blockSignals(True)
            self.sp_oil_pct.setValue(1.5)
            self.sp_oil_pct.blockSignals(False)
        if not self._loading:
            self.changed.emit()

    def _on_fluid_changed(self) -> None:
        self._sync_solution_visibility()
        if not self._loading:
            self._update_hints()
            self.changed.emit()

    def _on_unit_changed(self, new_unit: str) -> None:
        if self._loading or not new_unit or new_unit == self._last_unit:
            return
        rho = self._current_rho()
        old_val = self.sp_flow.value()
        m_kgs = unit_to_kgs(old_val, self._last_unit, rho)
        new_val = kgs_to_unit(m_kgs, new_unit, rho)
        lo, hi, dec, step = UNIT_SPIN_LIMITS.get(new_unit, (0.0001, 1e6, 4, 0.1))
        self.sp_flow.blockSignals(True)
        self.sp_flow.setRange(lo, hi)
        self.sp_flow.setDecimals(dec)
        self.sp_flow.setSingleStep(step)
        self.sp_flow.setValue(max(lo, min(hi, new_val)))
        self.sp_flow.blockSignals(False)
        self._last_unit = new_unit
        self._update_hints()
        self.changed.emit()

    def _on_value_changed(self) -> None:
        if self._loading:
            return
        self._update_hints()
        self.changed.emit()

    def _update_hints(self) -> None:
        eng = self._get_engine()
        fid = self._canonical_fluid_id()
        raw = str(self.cmb_fluid.currentData() or "")
        rho, rho_est = self._current_rho_info()
        est_tag = " (参考温估算，进口超温/低于冰点)" if rho_est else ""
        if raw.startswith("SOL::"):
            sk = raw.split("::", 1)[1]
            sdef = AQUEOUS_SOLUTIONS[sk]
            val = self.sp_conc.value()
            wt_raw = vol_to_wt_pct(sk, val) if self.cmb_basis.currentIndex() == 1 else val
            wt_eff = max(sdef.min_wt_pct, min(sdef.max_wt_pct, wt_raw))
            clamp_tag = f"（已按上限钳位至 {wt_eff:.1f} wt%）" if abs(wt_raw - wt_eff) > 0.05 else ""
            self.lbl_conc_info.setText(f"CoolProp ID: {fid}（折合 {wt_eff:.1f} wt%{clamp_tag}，进口密度 ρ ≈ {rho:.1f} kg/m³{est_tag}）")
        unit = self.cmb_unit.currentText()
        m_kgs = unit_to_kgs(self.sp_flow.value(), unit, rho)
        v_m3h = kgs_to_unit(m_kgs, "m³/h", rho)
        backend_tag = "CoolProp 溶液" if eng.is_incompressible(fid) else ("REFPROP 10" if eng.refprop_available and eng.mode != "coolprop" else "CoolProp")
        self.lbl_flow_hint.setText(f"≈ {m_kgs:.4f} kg/s | {v_m3h:.2f} m³/h | ρ={rho:.1f} kg/m³{est_tag} [{backend_tag}]")

    def _fill_psat(self) -> None:
        eng = self._get_engine()
        fid = self._canonical_fluid_id()
        if eng.is_incompressible(fid):
            QMessageBox.information(self, "提示", "不可压缩载冷剂无饱和蒸汽压曲线。")
            return
        try:
            psat = eng.saturation_pressure_at_T(fid, self.sp_Tin.value(), basis=self.psat_basis.currentData())
            self.sp_Pin.setValue(psat)
        except Exception as exc:
            QMessageBox.warning(self, "饱和压力查询失败", str(exc))

    def get_spec(self) -> FluidStreamSpec:
        mode = str(self.cmb_inlet_mode.currentData() or "temp")
        is_oil_free = (self.cmb_oil_mode.currentData() == "oil_free")
        raw_losses = self.losses.text().strip()
        local_loss_k: Optional[list[float]] = None
        if raw_losses:
            tokens = [t.strip() for t in raw_losses.replace("，", ",").split(",")]
            if len(tokens) != 5 or any(not t for t in tokens):
                raise ValueError("实测局部 K 须输入 5 个逗号分隔的非负数值（进口,分配,转弯,汇流,出口）")
            try:
                local_loss_k = [float(t) for t in tokens]
            except ValueError as exc:
                raise ValueError("实测局部 K 包含非数字项，请输入 5 个逗号分隔的非负数值") from exc
        return FluidStreamSpec(
            fluid_id=self._canonical_fluid_id(),
            concentration_pct=self.sp_conc.value(),
            conc_basis="vol%" if self.cmb_basis.currentIndex() == 1 else "wt%",
            phase_mode=str(self.cmb_phase.currentData() or "auto"),
            flow_value=self.sp_flow.value(),
            flow_unit=self.cmb_unit.currentText(),
            T_in_C=self.sp_Tin.value(),
            P_in_kPa=self.sp_Pin.value(),
            use_inlet_quality=(mode == "quality"),
            x_in=self.sp_xin.value(),
            use_subcooled_liq_inlet=(mode == "txv_liq"),
            T_liq_before_txv_C=self.sp_Tliq.value(),
            dP_distributor_kPa=self.sp_dp_dist.value(),
            inlet_state_location=str(self.cmb_inlet_loc.currentData() or "nozzle"),
            local_loss_k=local_loss_k,
            inventory_model=str(self.inventory.currentData() or "homogeneous"),
            oil_free=is_oil_free,
            oil_conc_pct=0.0 if is_oil_free else self.sp_oil_pct.value(),
            dP_allow_kPa=self.sp_dp_allow.value(),
            R_fouling=self.sp_rfoul.value(),
        )

    def load_spec(self, spec: FluidStreamSpec) -> None:
        self._loading = True
        try:
            parsed = parse_solution_id(spec.fluid_id)
            if parsed is not None:
                sk, wt = parsed
                idx = self.cmb_fluid.findData(f"SOL::{sk}")
                if idx >= 0:
                    self.cmb_fluid.setCurrentIndex(idx)
                self.cmb_basis.setCurrentIndex(1 if spec.conc_basis == "vol%" else 0)
                self._sync_solution_visibility()
                self.sp_conc.setValue(spec.concentration_pct if spec.conc_basis == "vol%" else wt)
            else:
                idx = self.cmb_fluid.findData(spec.fluid_id)
                if idx >= 0:
                    self.cmb_fluid.setCurrentIndex(idx)
                self._sync_solution_visibility()
                self.cmb_basis.setCurrentIndex(1 if spec.conc_basis == "vol%" else 0)
                self.sp_conc.setRange(0.0, 100.0)
                self.sp_conc.setValue(spec.concentration_pct)

            self._last_basis_idx = self.cmb_basis.currentIndex()
            idx_ph = self.cmb_phase.findData(spec.phase_mode)
            self.cmb_phase.setCurrentIndex(max(0, idx_ph))

            unit = spec.flow_unit if spec.flow_unit in FLOW_UNITS else "kg/s"
            lo, hi, dec, step = UNIT_SPIN_LIMITS.get(unit, (0.0001, 1e6, 4, 0.1))
            self.cmb_unit.setCurrentText(unit)
            self._last_unit = unit
            self.sp_flow.setRange(lo, hi)
            self.sp_flow.setDecimals(dec)
            self.sp_flow.setSingleStep(step)
            self.sp_flow.setValue(max(lo, min(hi, spec.flow_value)))

            inlet_mode = "txv_liq" if spec.use_subcooled_liq_inlet else ("quality" if spec.use_inlet_quality else "temp")
            self.cmb_inlet_mode.setCurrentIndex(max(0, self.cmb_inlet_mode.findData(inlet_mode)))
            self.sp_Tin.setValue(spec.T_in_C)
            self.sp_xin.setValue(spec.x_in)
            self.sp_Tliq.setValue(spec.T_liq_before_txv_C)
            self.sp_Pin.setValue(spec.P_in_kPa)
            self.sp_dp_dist.setValue(spec.dP_distributor_kPa)
            self.cmb_inlet_loc.setCurrentIndex(max(0, self.cmb_inlet_loc.findData(getattr(spec, "inlet_state_location", "nozzle"))))
            self.losses.setText(",".join(map(str, spec.local_loss_k or [])))
            self.inventory.setCurrentIndex(max(0, self.inventory.findData(spec.inventory_model)))
            self.cmb_oil_mode.setCurrentIndex(0 if (spec.oil_free or spec.oil_conc_pct <= 0) else 1)
            self.sp_oil_pct.setValue(0.0 if spec.oil_free else spec.oil_conc_pct)
            self.sp_dp_allow.setValue(spec.dP_allow_kPa)
            self.sp_rfoul.setValue(spec.R_fouling)
            self._sync_inlet_mode()
            self._sync_oil_mode()
        finally:
            self._loading = False
        self._update_hints()


class FluidPanel(QWidget):
    """Operating conditions container with hot/cold editors, backend selector, and REFPROP cycle tool."""

    operatingChanged = Signal()
    backendModeChanged = Signal(str)
    templateRequested = Signal(str)

    def __init__(self, get_engine: Callable[[], PropertyEngine], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._get_engine = get_engine
        self._loading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(6)

        # Quick duty template selector
        tpl_grp = QGroupBox("快捷工况模板与物性引擎")
        tf = QFormLayout(tpl_grp)

        tpl_grid = QGridLayout()
        tpl_grid.setSpacing(4)
        tpl_items = (
            ("水-丙二醇", "glycol_chiller"),
            ("蒸发器", "evaporator"),
            ("非对称蒸发", "asym_evaporator"),
            ("冷凝器", "condenser"),
            ("水-水垫片", "gasketed_water"),
        )
        for idx, (label, key) in enumerate(tpl_items):
            btn = QPushButton(label)
            btn.setToolTip(f"载入预设模板: {label}")
            btn.clicked.connect(lambda _=False, k=key: self.templateRequested.emit(k))
            tpl_grid.addWidget(btn, idx // 3, idx % 3)
        tf.addRow("一键模板:", tpl_grid)

        self.cmb_duty = QComboBox()
        self.cmb_duty.addItem("单相液-液 / 载冷剂", "liquid_liquid")
        self.cmb_duty.addItem("蒸发器 (沸腾相变)", "evaporator")
        self.cmb_duty.addItem("冷凝器 (冷凝相变)", "condenser")
        self.cmb_duty.addItem("经济器 / 双相换热", "economizer")
        self.cmb_duty.currentIndexChanged.connect(self._on_duty_changed)
        tf.addRow("工况类型:", self.cmb_duty)

        self.lbl_duty_hint = QLabel("")
        self.lbl_duty_hint.setWordWrap(True)
        self.lbl_duty_hint.setStyleSheet("color: #b45309; font-size: 11px;")
        self.lbl_duty_hint.setVisible(False)
        tf.addRow("", self.lbl_duty_hint)

        self.cmb_backend = QComboBox()
        self.cmb_backend.addItem("自动: NIST REFPROP 优先 + CoolProp 水溶液", "auto")
        self.cmb_backend.addItem("强制 NIST REFPROP（仅纯质/制冷剂）", "refprop")
        self.cmb_backend.addItem("仅 CoolProp（对比验证）", "coolprop")
        self.cmb_backend.currentIndexChanged.connect(self._on_backend_changed)
        tf.addRow("物性引擎:", self.cmb_backend)

        self.lbl_backend_status = QLabel("")
        self.lbl_backend_status.setStyleSheet("color: #0f766e; font-size: 11px; font-weight: bold;")
        self.lbl_backend_status.setWordWrap(True)
        tf.addRow("", self.lbl_backend_status)
        root.addWidget(tpl_grp)

        # Hot / Cold / Cycle tabs (hot & cold wrapped in clean QScrollArea)
        self.tabs = QTabWidget()
        self.hot_editor = StreamEditorWidget("hot", get_engine)
        self.cold_editor = StreamEditorWidget("cold", get_engine)
        self.hot_editor.changed.connect(self.operatingChanged)
        self.cold_editor.changed.connect(self.operatingChanged)
        sc_h = QScrollArea()
        sc_h.setWidgetResizable(True)
        sc_h.setWidget(self.hot_editor)
        sc_c = QScrollArea()
        sc_c.setWidgetResizable(True)
        sc_c.setWidget(self.cold_editor)
        self.tabs.addTab(sc_h, "热侧 (Hot)")
        self.tabs.addTab(sc_c, "冷侧 (Cold)")
        self.tabs.addTab(self._build_cycle_tab(), "制冷循环助手")
        root.addWidget(self.tabs, 1)

        self.hot_editor.changed.connect(self._refresh_duty_hint)
        self.cold_editor.changed.connect(self._refresh_duty_hint)
        self.refresh_backend_badge()
        self._apply_duty_mode_ui(reset_fields=False)

    def _on_duty_changed(self) -> None:
        if self._loading:
            return
        self._apply_duty_mode_ui(reset_fields=True)
        self.operatingChanged.emit()

    def _apply_duty_mode_ui(self, reset_fields: bool = False) -> None:
        duty = str(self.cmb_duty.currentData() or "liquid_liquid")
        if duty == "liquid_liquid":
            self.hot_editor.set_duty_role(False, False, "single_phase", reset_fields)
            self.cold_editor.set_duty_role(False, False, "single_phase", reset_fields)
            self.tabs.setTabText(0, "热侧 (单相)")
            self.tabs.setTabText(1, "冷侧 (单相)")
        elif duty == "evaporator":
            self.hot_editor.set_duty_role(False, False, "single_phase", reset_fields)
            self.cold_editor.set_duty_role(True, True, "evap", reset_fields)
            self.tabs.setTabText(0, "热侧 (载冷剂/水)")
            self.tabs.setTabText(1, "冷侧 (制冷剂蒸发)")
        elif duty == "condenser":
            self.hot_editor.set_duty_role(True, False, "cond", reset_fields)
            self.cold_editor.set_duty_role(False, False, "single_phase", reset_fields)
            self.tabs.setTabText(0, "热侧 (制冷剂冷凝)")
            self.tabs.setTabText(1, "冷侧 (冷却水/载冷)")
        else:
            self.hot_editor.set_duty_role(True, True, "auto", reset_fields)
            self.cold_editor.set_duty_role(True, True, "auto", reset_fields)
            self.tabs.setTabText(0, "热侧 (Hot)")
            self.tabs.setTabText(1, "冷侧 (Cold)")
        self._refresh_duty_hint()

    def _refresh_duty_hint(self) -> None:
        eng = self._get_engine()
        duty = str(self.cmb_duty.currentData() or "liquid_liquid")
        h_id = self.hot_editor._canonical_fluid_id()
        c_id = self.cold_editor._canonical_fluid_id()
        hint = ""
        if duty == "evaporator" and eng.is_incompressible(c_id):
            hint = "提示：蒸发器工况下冷侧应选择制冷剂（当前冷侧为不可压缩载冷剂，请在「冷侧」切换制冷剂或点击上方「蒸发器」模板）。"
        elif duty == "condenser" and eng.is_incompressible(h_id):
            hint = "提示：冷凝器工况下热侧应选择制冷剂（当前热侧为不可压缩载冷剂，请在「热侧」切换制冷剂或点击上方「冷凝器」模板）。"
        self.lbl_duty_hint.setText(hint)
        self.lbl_duty_hint.setVisible(bool(hint))

    def _build_cycle_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        form = QFormLayout()

        self.cmb_cyc_ref = QComboBox()
        for label, fid in (
            ("R410A", "R410A"), ("R32", "R32"), ("R134a", "R134a"), ("R407C", "R407C"),
            ("R290", "R290"), ("R1234yf", "R1234yf"), ("R1234ze(E)", "R1234zeE"),
            ("R717 (氨)", "Ammonia"), ("R744 (CO₂)", "CO2"),
        ):
            self.cmb_cyc_ref.addItem(label, fid)
        self.sp_cyc_Te = _dspin(-45.0, 25.0, 1, 1.0, 2.0)
        self.sp_cyc_Tc = _dspin(15.0, 75.0, 1, 1.0, 45.0)
        self.sp_cyc_sh = _dspin(0.5, 25.0, 1, 1.0, 5.0)
        self.sp_cyc_sc = _dspin(0.5, 20.0, 1, 1.0, 5.0)
        self.sp_cyc_Qe = _dspin(1.0, 5000.0, 1, 5.0, 50.0)
        self.sp_cyc_eta = _dspin(0.40, 0.95, 2, 0.02, 0.72)

        form.addRow("制冷剂:", self.cmb_cyc_ref)
        form.addRow("蒸发温度 (°C):", self.sp_cyc_Te)
        form.addRow("冷凝温度 (°C):", self.sp_cyc_Tc)
        form.addRow("过热度 (K):", self.sp_cyc_sh)
        form.addRow("过冷度 (K):", self.sp_cyc_sc)
        form.addRow("设计制冷量 (kW):", self.sp_cyc_Qe)
        form.addRow("压缩机等熵效率:", self.sp_cyc_eta)
        lay.addLayout(form)

        btn_row = QHBoxLayout()
        btn_calc = QPushButton("计算循环")
        btn_evap = QPushButton("导入蒸发器(冷侧)")
        btn_cond = QPushButton("导入冷凝器(热侧)")
        btn_calc.clicked.connect(self._calc_cycle)
        btn_evap.clicked.connect(lambda: self._apply_cycle("evap"))
        btn_cond.clicked.connect(lambda: self._apply_cycle("cond"))
        btn_row.addWidget(btn_calc)
        btn_row.addWidget(btn_evap)
        btn_row.addWidget(btn_cond)
        lay.addLayout(btn_row)

        self.lbl_cyc_out = QLabel("点击「计算循环」使用 REFPROP 10 自动推算蒸发/冷凝压力、排气温度与节流干度。")
        self.lbl_cyc_out.setWordWrap(True)
        self.lbl_cyc_out.setStyleSheet("background: #f1f5f9; border: 1px solid #cbd5e1; border-radius: 4px; padding: 6px; font-size: 11px;")
        lay.addWidget(self.lbl_cyc_out)
        lay.addStretch(1)
        self._last_cycle: Optional[dict] = None
        return w

    def _calc_cycle(self) -> Optional[dict]:
        eng = self._get_engine()
        ref = str(self.cmb_cyc_ref.currentData())
        try:
            cyc = eng.compute_vapor_compression_cycle(
                refrigerant=ref,
                T_evap_C=self.sp_cyc_Te.value(),
                T_cond_C=self.sp_cyc_Tc.value(),
                superheat_K=self.sp_cyc_sh.value(),
                subcool_K=self.sp_cyc_sc.value(),
                Q_evap_kW=self.sp_cyc_Qe.value(),
                eta_isentropic=self.sp_cyc_eta.value(),
            )
            self._last_cycle = cyc
            self.lbl_cyc_out.setText(
                f"[{cyc['backend']}] {ref}\n"
                f"Pe = {cyc['P_evap_kPa']:.1f} kPa | Pc = {cyc['P_cond_kPa']:.1f} kPa\n"
                f"节流后干度 x_in = {cyc['x_evap_in']:.3f} | 排气温度 T_dis = {cyc['T_cond_in_C']:.1f} °C\n"
                f"质量流量 m = {cyc['m_dot_kgs']:.4f} kg/s ({cyc['m_dot_kgs']*3600:.1f} kg/h)\n"
                f"Q_evap = {cyc['Q_evap_kW']:.1f} kW | Q_cond = {cyc['Q_cond_kW']:.1f} kW | COP制冷 = {cyc['COP_cool']:.2f}"
            )
            return cyc
        except Exception as exc:
            QMessageBox.warning(self, "制冷循环计算失败", str(exc))
            return None

    def _apply_cycle(self, target: str) -> None:
        cyc = self._calc_cycle()
        if not cyc:
            return
        if target == "evap":
            spec = FluidStreamSpec(
                fluid_id=str(cyc["refrigerant"]),
                phase_mode="evap",
                flow_value=float(cyc["m_dot_kgs"]),
                flow_unit="kg/s",
                T_in_C=float(cyc["T_evap_bub_C"]),
                P_in_kPa=float(cyc["P_evap_kPa"]),
                use_inlet_quality=True,
                x_in=float(cyc["x_evap_in"]),
                dP_allow_kPa=50.0,
            )
            self.cold_editor.load_spec(spec)
            idx = self.cmb_duty.findData("evaporator")
            if idx >= 0:
                self.cmb_duty.setCurrentIndex(idx)
            self.tabs.setCurrentIndex(1)
        else:
            spec = FluidStreamSpec(
                fluid_id=str(cyc["refrigerant"]),
                phase_mode="cond",
                flow_value=float(cyc["m_dot_kgs"]),
                flow_unit="kg/s",
                T_in_C=float(cyc["T_cond_in_C"]),
                P_in_kPa=float(cyc["P_cond_kPa"]),
                use_inlet_quality=False,
                x_in=1.0,
                dP_allow_kPa=50.0,
            )
            self.hot_editor.load_spec(spec)
            idx = self.cmb_duty.findData("condenser")
            if idx >= 0:
                self.cmb_duty.setCurrentIndex(idx)
            self.tabs.setCurrentIndex(0)
        self.operatingChanged.emit()

    def _on_backend_changed(self) -> None:
        if self._loading:
            return
        mode = str(self.cmb_backend.currentData() or "auto")
        self.backendModeChanged.emit(mode)
        self.refresh_backend_badge()
        self.hot_editor._update_hints()
        self.cold_editor._update_hints()

    def refresh_backend_badge(self) -> None:
        eng = self._get_engine()
        self.lbl_backend_status.setText(eng.status_summary)

    def get_operating(self) -> OperatingConditions:
        return OperatingConditions(
            duty_mode=str(self.cmb_duty.currentData() or "liquid_liquid"),
            hot=self.hot_editor.get_spec(),
            cold=self.cold_editor.get_spec(),
        )

    def get_backend_mode(self) -> str:
        return str(self.cmb_backend.currentData() or "auto")

    def load_project(self, project: PHEProject) -> None:
        self._loading = True
        try:
            idx_d = self.cmb_duty.findData(project.operating.duty_mode)
            self.cmb_duty.setCurrentIndex(max(0, idx_d))
            idx_b = self.cmb_backend.findData(project.solver.property_backend)
            self.cmb_backend.setCurrentIndex(max(0, idx_b))
            self.hot_editor.load_spec(project.operating.hot)
            self.cold_editor.load_spec(project.operating.cold)
        finally:
            self._loading = False
        self._apply_duty_mode_ui(reset_fields=False)
        self.refresh_backend_badge()

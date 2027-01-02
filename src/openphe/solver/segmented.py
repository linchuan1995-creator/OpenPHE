"""1D enthalpy-marching segmented thermal-hydraulic solver for PHE / BPHE.

Supports all operating regimes cleanly:
- Single-phase liquid-liquid (water, glycol/brine custom concentrations, oils)
- Evaporator with automatic 3-zone tracking (subcooled -> boiling -> superheated)
- Condenser with automatic 3-zone tracking (desuperheating -> condensing -> subcooling)
- Economizer / refrigerant-to-refrigerant two-phase on either or both sides
- Counter-flow, parallel-flow, and multi-pass (N_h / N_c) arrangements
- Coupled local pressure-drop feedback (important for low-pressure evaporators)
"""

from __future__ import annotations

import copy
import math
from pathlib import Path
from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np
from scipy.optimize import brentq

from ..correlations.film_comparison import BOILING, CONDENSING, FilmComparison, compare_films
from ..correlations.geometry import area_ratio, diameter_mm, flow_angle
from ..correlations.amalfi import extrapolation_notes
from ..correlations.longo import LongoComparison, compare_condensation
from ..correlations.single_phase import MARTIN_SMOOTH, eval_single_phase
from ..correlations.two_phase import (
    CONDENSATION_CORES,
    BoilingComparison,
    compare_r1234ze_boiling,
    eval_condensation,
    eval_evaporation,
    longo_reference_note,
    eval_two_phase_dp_gradient,
    surface_tension_issue,
    two_phase_dp_for_regime,
    oil_correction_factors,
)
from ..models.assembly import BRAZE_MAX_TEMP_C, GASKET_MAX_TEMP_C
from ..models.fluid_case import FluidStreamSpec, kgs_to_unit, unit_to_kgs
from ..models.plate import PLATE_MATERIALS
from ..models.project import PHEProject
from ..properties.backend import FluidState, PropertyEngine, SaturationState
from ..properties.catalog import friendly_fluid_label
from .diagnostics import (
    MechanicalHydraulicDiagnostics,
    ThermalResistanceBreakdown,
    TwoPhaseRegimeSummary,
    analyze_two_phase_regime,
    compute_mechanical_hydraulics,
    compute_resistance_breakdown,
)
from .mesh import MeshVerification, compare_grids, next_grid
from .multipass import (
    analyze_bassiouny_martin_maldistribution,
    build_multipass_topology,
    end_plate_correction_factor,
    solve_multipass_network_detailed,
)
from .pressure_drop import (
    PressureDropBreakdown,
    acceleration_pressure_drop_Pa,
    estimate_dry_weight_kg,
    gravity_pressure_drop_Pa,
    port_pressure_drop_Pa,
    local_losses,
)


@dataclass
class SegmentResult:
    """Local state and heat transfer data for one axial plate segment."""

    index: int
    z_frac: float               # Normalized axial position (0 = hot inlet, 1 = hot outlet)
    z_mm: float                 # Axial position along L_eff (mm)
    T_hot_C: float
    T_cold_C: float
    T_wall_C: float
    P_hot_kPa: float
    P_cold_kPa: float
    x_hot: float                # <0 subcooled, [0,1] two-phase, >1 superheated
    x_cold: float
    phase_hot: str
    phase_cold: str
    h_hot: float                # W/(m²·K)
    h_cold: float               # W/(m²·K)
    U: float                    # W/(m²·K)
    q_flux_kW_m2: float         # Local heat flux (kW/m²)
    Q_seg_W: float              # Segment heat transfer rate (W)
    dP_hot_cum_kPa: float       # Cumulative frictional dP from hot inlet (kPa)
    dP_cold_cum_kPa: float      # Cumulative frictional dP from cold inlet (kPa)
    Re_hot: float
    Re_cold: float
    valid_domain: bool = True
    rho_hot: float = 1000.0
    rho_cold: float = 1000.0
    T_wall_hot_C: float = 0.0
    T_wall_cold_C: float = 0.0


@dataclass
class ZoneSummary:
    """Summary of subcooled / two-phase / superheated zone fractions on one side."""

    subcooled_area_pct: float = 0.0
    two_phase_area_pct: float = 0.0
    superheated_area_pct: float = 0.0
    subcooled_Q_kW: float = 0.0
    two_phase_Q_kW: float = 0.0
    superheated_Q_kW: float = 0.0


@dataclass
class SimulationResult:
    """Complete thermal-hydraulic simulation output."""

    project_name: str
    duty_mode: str
    converged: bool
    iterations: int
    # Thermal KPIs
    Q_total_W: float
    U_avg: float                # Area-averaged overall U (W/(m²·K))
    LMTD_K: float
    F_multipass: float
    effectiveness: float
    NTU: float
    A_total_m2: float
    heat_flux_avg_kW_m2: float
    energy_balance_err_pct: float
    # Hot side summary
    T_hot_in_C: float
    T_hot_out_C: float
    P_hot_in_kPa: float
    P_hot_out_kPa: float
    x_hot_in: float
    x_hot_out: float
    phase_hot_in: str
    phase_hot_out: str
    m_dot_hot_kgs: float
    vol_hot_m3h: float
    vol_hot_Lmin: float
    rho_hot_in: float
    h_hot_avg: float
    Re_hot_avg: float
    v_ch_hot: float
    v_port_hot: float
    G_hot: float
    dp_hot: PressureDropBreakdown
    backend_hot: str
    zones_hot: ZoneSummary
    # Cold side summary
    T_cold_in_C: float
    T_cold_out_C: float
    P_cold_in_kPa: float
    P_cold_out_kPa: float
    x_cold_in: float
    x_cold_out: float
    phase_cold_in: str
    phase_cold_out: str
    m_dot_cold_kgs: float
    vol_cold_m3h: float
    vol_cold_Lmin: float
    rho_cold_in: float
    h_cold_avg: float
    Re_cold_avg: float
    v_ch_cold: float
    v_port_cold: float
    G_cold: float
    dp_cold: PressureDropBreakdown
    backend_cold: str
    zones_cold: ZoneSummary
    # Profiles & diagnostics
    segments: list[SegmentResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Extended engineering diagnostics (Items 1-10)
    U_clean: float = 0.0                # Clean overall U without fouling (W/(m²·K))
    fouling_margin_pct: float = 0.0     # (U_clean / U_avg - 1) * 100 (%)
    T_wall_min_C: float = 0.0
    T_wall_max_C: float = 0.0
    T_wall_hot_min_C: float = 0.0
    T_wall_cold_min_C: float = 0.0
    is_two_phase_case: bool = False
    T_freeze_hot_C: Optional[float] = None
    T_freeze_cold_C: Optional[float] = None
    freeze_margin_hot_K: Optional[float] = None
    freeze_margin_cold_K: Optional[float] = None
    vol_internal_hot_L: float = 0.0     # Internal hold-up volume (L)
    vol_internal_cold_L: float = 0.0
    charge_hot_kg: float = 0.0          # Fluid/refrigerant mass inventory inside exchanger (kg)
    charge_cold_kg: float = 0.0
    weight_dry_kg: float = 0.0          # Dry metal mass (kg)
    weight_wet_kg: float = 0.0          # Operating wet mass (kg)
    maldist_m2_hot: float = 0.0         # Bassiouny-Martin / Shah-Focke m^2
    maldist_m2_cold: float = 0.0
    flow_ratio_hot: float = 1.0         # Estimated max/min channel velocity ratio
    flow_ratio_cold: float = 1.0
    # Engineering multi-pass, end-plate, resistance breakdown, shear/erosion, and two-phase regime diagnostics
    end_plate_factor: float = 1.0
    maldist_penalty_pct: float = 0.0
    counterflow_area_pct: float = 100.0
    pass_temps_hot_C: list[float] = field(default_factory=list)
    pass_temps_cold_C: list[float] = field(default_factory=list)
    resistance: ThermalResistanceBreakdown = field(default_factory=ThermalResistanceBreakdown)
    mech_hydraulics: MechanicalHydraulicDiagnostics = field(default_factory=MechanicalHydraulicDiagnostics)
    regime_hot: TwoPhaseRegimeSummary = field(default_factory=TwoPhaseRegimeSummary)
    regime_cold: TwoPhaseRegimeSummary = field(default_factory=TwoPhaseRegimeSummary)
    A_clean_required_m2: float = 0.0
    overdesign_clean_pct: float = 0.0
    solver_method: str = "shooting"     # "shooting" | "bvp" | "parallel"
    cell_residual_pct: float = 0.0      # BVP cell-wise ε-NTU residual (%)
    pressure_converged: bool = False
    pressure_residual_kPa: float = 0.0
    profile_residual: float = 0.0
    multipass_converged: bool = False
    multipass_network_converged: bool = True
    multipass_inversion_ok: bool = True
    multipass_note: str = ""
    correlation_domain_note: str = ""
    film_comparison: dict[str, FilmComparison] = field(default_factory=dict)
    longo_boiling: dict[str, BoilingComparison] = field(default_factory=dict)
    longo_comparison: dict[str, LongoComparison] = field(default_factory=dict)
    design_limits_ok: bool = False
    dp_limits_ok: bool = True
    property_domain_valid: bool = True  # False if final states used extrapolated/out-of-domain properties or invalid pressure
    energy_balance_err_W: float = 0.0
    h_hot_in_J_kg: float = 0.0
    h_hot_out_J_kg: float = 0.0
    h_cold_in_J_kg: float = 0.0
    h_cold_out_J_kg: float = 0.0
    # Separated post-distributor channel inlet states (equal to nozzle inlet when dP_distributor == 0) (R6-08)
    P_hot_channel_in_kPa: float = 0.0
    T_hot_channel_in_C: float = 0.0
    h_hot_channel_in_J_kg: float = 0.0
    x_hot_channel_in: float = -1.0
    phase_hot_channel_in: str = ""
    P_cold_channel_in_kPa: float = 0.0
    T_cold_channel_in_C: float = 0.0
    h_cold_channel_in_J_kg: float = 0.0
    x_cold_channel_in: float = -1.0
    phase_cold_channel_in: str = ""
    # True first heat-transfer cell inlet face states (after distributor + inlet port & distribution loss) (R7-06)
    inlet_state_location_hot: str = "nozzle"
    inlet_state_location_cold: str = "nozzle"
    P_hot_first_cell_in_kPa: float = 0.0
    T_hot_first_cell_in_C: float = 0.0
    h_hot_first_cell_in_J_kg: float = 0.0
    x_hot_first_cell_in: float = -1.0
    phase_hot_first_cell_in: str = ""
    P_cold_first_cell_in_kPa: float = 0.0
    T_cold_first_cell_in_C: float = 0.0
    h_cold_first_cell_in_J_kg: float = 0.0
    x_cold_first_cell_in: float = -1.0
    phase_cold_first_cell_in: str = ""
    # True channel exit face states (before exit nozzle/collector loss, flashed at exit face pressure) (R6-08)
    T_hot_channel_out_C: float = 0.0
    T_cold_channel_out_C: float = 0.0
    P_hot_channel_out_kPa: float = 0.0
    P_cold_channel_out_kPa: float = 0.0
    h_hot_channel_out_J_kg: float = 0.0
    h_cold_channel_out_J_kg: float = 0.0
    x_hot_channel_out: float = -1.0
    x_cold_channel_out: float = -1.0
    phase_hot_channel_out: str = ""
    phase_cold_channel_out: str = ""
    mesh_verification: MeshVerification = field(default_factory=MeshVerification)

    @property
    def Q_total_kW(self) -> float:
        return self.Q_total_W / 1000.0


VALID_INLET_STATE_LOCATIONS: tuple[str, ...] = ("nozzle", "post_distributor", "first_cell_face")


def _normalize_inlet_location(value: str | None) -> str:
    loc = str(value or "nozzle").strip().lower()
    if loc not in VALID_INLET_STATE_LOCATIONS:
        raise ValueError(
            f"不支持的入口测点位置: {value!r}（有效值: {', '.join(VALID_INLET_STATE_LOCATIONS)}）"
        )
    return loc


def _resolve_inlet_state(
    spec: FluidStreamSpec,
    eng: PropertyEngine,
    *,
    dp_in_port_kPa: float = 0.0,
) -> FluidState:
    """Evaluate post-distributor channel-inlet FluidState while honoring spec.inlet_state_location (R7-06)."""
    loc = _normalize_inlet_location(getattr(spec, "inlet_state_location", "nozzle"))
    P_nozzle = float(spec.P_in_kPa)
    dp_dist = max(0.0, float(spec.dP_distributor_kPa))
    dp_in_p = max(0.0, float(dp_in_port_kPa))
    if not math.isfinite(P_nozzle) or P_nozzle <= 0.0:
        raise ValueError(f"介质 {friendly_fluid_label(spec.fluid_id)} 进口绝对压力必须为正 (当前 {spec.P_in_kPa} kPa)")
    P_post_dist = P_nozzle - dp_dist
    if not math.isfinite(P_post_dist) or P_post_dist < 10.0:
        raise ValueError(
            f"介质 {friendly_fluid_label(spec.fluid_id)} 入口压力不可实现："
            f"进口绝压 {P_nozzle:.2f} kPa 扣除分液器压降 {dp_dist:.2f} kPa 后为 {P_post_dist:.2f} kPa (< 10 kPa)"
        )
    P_first_face = P_post_dist - dp_in_p
    if loc == "first_cell_face" and (not math.isfinite(P_first_face) or P_first_face < 10.0):
        raise ValueError(
            f"介质 {friendly_fluid_label(spec.fluid_id)} 首段流道入口压力不可实现："
            f"扣除分液器 ({dp_dist:.2f} kPa) 与入口角孔/分配压降 ({dp_in_p:.2f} kPa) 后为 {P_first_face:.2f} kPa (< 10 kPa)"
        )
    if loc == "nozzle":
        P_ref = P_nozzle
    elif loc == "post_distributor":
        P_ref = P_post_dist
    else:
        P_ref = P_first_face

    def _to_post_distributor(st_ref: FluidState) -> FluidState:
        if abs(P_post_dist - st_ref.P_kPa) <= 1e-9:
            return st_ref
        return eng.state_HP(spec.fluid_id, st_ref.h, P_post_dist, T_guess_C=st_ref.T_C)

    if not eng.is_incompressible(spec.fluid_id):
        if spec.use_subcooled_liq_inlet:
            # Isenthalpic expansion from subcooled liquid at T_liq_before_txv_C into post-distributor pressure
            try:
                P_sat_liq = eng.saturation_pressure_at_T(spec.fluid_id, spec.T_liq_before_txv_C)
                st_liq = eng.state_TP(spec.fluid_id, spec.T_liq_before_txv_C, max(P_sat_liq * 1.05, P_post_dist + 50.0))
                return eng.state_HP(spec.fluid_id, st_liq.h, P_post_dist, T_guess_C=spec.T_in_C)
            except Exception as exc:
                raise ValueError(
                    f"介质 {friendly_fluid_label(spec.fluid_id)} 膨胀阀 (TXV) 入口闪蒸失败"
                    f"（阀前液温 {spec.T_liq_before_txv_C:.2f}°C → 通道压力 {P_post_dist:.1f} kPa）: {exc}"
                ) from exc
        if spec.use_inlet_quality:
            x_in = float(spec.x_in)
            if not math.isfinite(x_in) or x_in < 0.0 or x_in > 1.0:
                raise ValueError(f"介质 {friendly_fluid_label(spec.fluid_id)} 进口干度 x_in={spec.x_in} 超出 [0, 1] 范围")
            st_ref = eng.state_PQ(spec.fluid_id, P_ref, x_in)
            return _to_post_distributor(st_ref)
    T_in = float(spec.T_in_C)
    if not math.isfinite(T_in):
        raise ValueError(f"介质 {friendly_fluid_label(spec.fluid_id)} 进口温度无效: {spec.T_in_C}")
    T_frz = eng.freezing_point_C(spec.fluid_id)
    if T_frz is not None and T_in <= T_frz + 0.05:
        raise ValueError(
            f"介质 {friendly_fluid_label(spec.fluid_id)} 进口温度 {T_in:.2f}°C 低于冰点/最低物性下限 ({T_frz:.2f}°C)，"
            f"请提高进口温度或调整溶液浓度"
        )
    # Reject ambiguous pure-fluid exact-saturation (T, P) inlets at the user-selected reference plane (R6-03, R7-06)
    if not eng.is_incompressible(spec.fluid_id):
        try:
            sat_chk = eng.saturation_P(spec.fluid_id, P_ref)
        except Exception:
            sat_chk = None
        if sat_chk is not None and abs(sat_chk.T_dew_C - sat_chk.T_bub_C) < 0.05:
            t_sat_mid = 0.5 * (sat_chk.T_bub_C + sat_chk.T_dew_C)
            if abs(T_in - t_sat_mid) <= 2e-4:
                raise ValueError(
                    f"介质 {friendly_fluid_label(spec.fluid_id)} 进口温度 {T_in:.4f}°C 落在测点 {loc} 压力 {P_ref:.2f} kPa 饱和边界"
                    f" ({t_sat_mid:.4f}°C)，仅靠 (T, P) 无法唯一确定液相/汽相或干度，请改用「按进口干度 x_in」模式或提供明确过冷/过热温度"
                )
    st_ref = eng.state_TP(spec.fluid_id, T_in, P_ref)
    return _to_post_distributor(st_ref)


def _local_htc_and_dp(
    side: str,
    spec: FluidStreamSpec,
    state: FluidState,
    G: float,
    dz_m: float,
    q_flux_est: float,
    project: PHEProject,
    eng: PropertyEngine,
    sat_cache: dict[tuple[str, float], Optional[SaturationState]],
    T_wall_est: Optional[float] = None,
) -> tuple[float, float, float]:
    """Return ``(h_W_m2K, dP_fric_Pa, Re)`` for one segment on hot or cold side."""
    plate = project.plate
    settings = project.solver
    cg = plate.side_geometry(side)

    # Determine whether this segment is in two-phase boiling/condensation
    force_sp = (project.operating.duty_mode == "liquid_liquid") or (spec.phase_mode == "single_phase")
    is_two_phase = (not force_sp) and (state.phase == "two_phase") and (not eng.is_incompressible(spec.fluid_id))

    if is_two_phase:
        pkey = (spec.fluid_id, round(state.P_kPa, 1))
        if pkey not in sat_cache:
            try:
                sat_cache[pkey] = eng.saturation_P(spec.fluid_id, state.P_kPa)
            except Exception:
                sat_cache[pkey] = None
        sat = sat_cache[pkey]
        if sat is not None:
            # Respect explicit phase_mode ('evap'/'cond'); only default to heat direction when 'auto'
            if spec.phase_mode == "evap":
                is_evap = True
            elif spec.phase_mode == "cond":
                is_evap = False
            else:
                is_evap = (side == "cold")
            if is_evap:
                h_val = eval_evaporation(
                    settings.evap_corr, plate, sat, G, state.quality, q_flux_est, settings,
                    side=side, fluid_id=spec.fluid_id,
                )
            else:
                dT_film = abs(state.T_C - T_wall_est) if T_wall_est is not None else 5.0
                h_val = eval_condensation(settings.cond_corr, plate, sat, G, state.quality, settings, side=side, dT_film_K=dT_film)
            dp_corr = two_phase_dp_for_regime(settings.tp_dp_corr, is_evap)
            De_m = diameter_mm(dp_corr, cg) * .001
            gradient = eval_two_phase_dp_gradient(dp_corr, plate, sat, G, state.quality, settings, side=side)
            # Apply compressor oil correction (exact 1.0, 1.0 for oil-free compressors!)
            oil_h, oil_dp = oil_correction_factors(spec.oil_free, spec.oil_conc_pct, is_evap=is_evap, x=state.quality)
            # Diagnostic HTC is unscaled. The independent hydraulic model
            # retains its own oil and pressure calibration settings.
            if is_evap or (settings.cond_corr or "").strip() not in CONDENSATION_CORES:
                h_val *= oil_h
            dP_fric = oil_dp * gradient * dz_m
            Re_eq = G * ((1.0 - state.quality) + state.quality * math.sqrt(sat.rho_l / max(sat.rho_g, 0.1))) * De_m / max(sat.mu_l, 1e-7)
            return h_val, dP_fric, Re_eq

    # Optional real wall-viscosity lookup (mu / mu_w) for single-phase liquids (glycols, oils, water)
    mu_wall: Optional[float] = None
    if settings.enable_wall_viscosity and T_wall_est is not None and state.phase == "liquid" and abs(T_wall_est - state.T_C) > 1.5:
        is_pure_water = spec.fluid_id.strip().lower() == "water"
        if (not is_pure_water) or T_wall_est > 0.5:
            try:
                mu_wall = eng.state_TP(spec.fluid_id, round(T_wall_est, 1), round(state.P_kPa, 0)).mu
            except Exception:
                mu_wall = None

    corr = settings.sp_corr_hot if side == "hot" else settings.sp_corr_cold
    sp = eval_single_phase(corr, plate, state, G, settings, mu_wall=mu_wall, side=side)
    De_m = diameter_mm(corr, cg) * .001
    dP_fric = sp.f_darcy * (dz_m / max(De_m, 1e-5)) * (G * G) / (2.0 * max(state.rho, 0.05))
    return sp.h, dP_fric, sp.Re


def _effective_inv_C(
    state: FluidState,
    m_dot: float,
    spec: FluidStreamSpec,
    eng: PropertyEngine,
    sat_cache: dict[tuple[str, float], Optional[SaturationState]],
) -> float:
    """Return dT/dQ = 1 / C_eff (K/W) locally (0 for isothermal pure-fluid phase change)."""
    if state.phase == "two_phase" and not eng.is_incompressible(spec.fluid_id):
        pkey = (spec.fluid_id, round(state.P_kPa, 1))
        if pkey not in sat_cache:
            try:
                sat_cache[pkey] = eng.saturation_P(spec.fluid_id, state.P_kPa)
            except Exception:
                sat_cache[pkey] = None
        sat = sat_cache[pkey]
        if sat is not None:
            if sat.glide_K < 0.05:
                return 0.0
            # Zeotropic blend: dT/dH ~ glide / h_fg
            return (sat.glide_K / max(sat.h_fg, 1000.0)) / max(m_dot, 1e-6)
        return 0.0
    return 1.0 / max(m_dot * max(state.cp, 200.0), 1e-3)


def axial_mean_u(hot, cold, fixed):
    """Exact overlap integral on two unit-length, piecewise constant meshes."""
    nh, nc = len(hot), len(cold)
    if not nh or not nc:
        raise ValueError("流程分段为空")
    i = j = left = 0
    total = 0.
    while i < nh and j < nc:
        a, b = (i + 1) * nc, (j + 1) * nh
        right = min(a, b)
        total += (right - left) / (1 / hot[i] + fixed + 1 / cold[j])
        left = right
        if a == right:
            i += 1
        if b == right:
            j += 1
    return total / (nh * nc)


def inventory_density(x, rho_l, rho_g, model):
    """Steady phase mass balances. Zivi (1964), DOI 10.1115/1.3687113."""
    if model not in ("homogeneous", "zivi") or not 0 <= x <= 1 or min(rho_l, rho_g) <= 0:
        raise ValueError("无效的空泡率模型、干度或密度")
    slip = (rho_l / rho_g) ** (1 / 3) if model == "zivi" else 1.0
    alpha = x * rho_l / (x * rho_l + (1 - x) * rho_g * slip)
    return alpha * rho_g + (1 - alpha) * rho_l


def solve_project(
    project: PHEProject,
    engine: Optional[PropertyEngine] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    *, verify_mesh: bool | None = None,
) -> SimulationResult:
    """Solve a fixed mesh or opt into bounded grid sensitivity verification.

    Batch/sizing/calibration callers may explicitly request a fixed mesh. Each
    refinement uses identical inputs and the same property engine; the caller's
    project and iterative convergence/engineering validity flags are preserved.
    """
    if errors := project.plate.volume_errors():
        raise ValueError(errors[0])
    enabled = project.solver.auto_mesh_refine if verify_mesh is None else verify_mesh
    eng = engine or PropertyEngine(mode=project.solver.property_backend,
                                   refprop_path=project.solver.refprop_path)
    result = _solve_project_fixed(project, eng, cancel_check)
    requested = int(project.solver.n_segments)
    n = len(result.segments)
    diagnostic = MeshVerification(requested_n=requested, actual_n=n, grids=[n])
    result.mesh_verification = diagnostic
    if not enabled:
        return result
    stable_count = 0
    while 10 <= n < 120:
        if cancel_check is not None and cancel_check():
            raise InterruptedError("计算已取消")
        finer = copy.deepcopy(project)
        finer.solver.n_segments = next_grid(n)
        finer.solver.auto_mesh_refine = False
        ref = _solve_project_fixed(finer, eng, cancel_check)
        step = compare_grids(result, ref)
        diagnostic.steps.append(step)
        diagnostic.grids.append(len(ref.segments))
        stable_count = stable_count + 1 if step.stable else 0
        result = ref
        if len(ref.segments) <= n:
            break
        n = len(ref.segments)
        if stable_count >= 2:
            break
    diagnostic.actual_n = len(result.segments)
    if len(result.segments) < 10 or not (result.converged and result.property_domain_valid and result.pressure_converged and result.multipass_converged):
        diagnostic.status = "invalid"
        diagnostic.message = "网格复核未通过：最终网格求解或物性域无效，不能据此判断网格稳定性。"
    elif stable_count >= 2:
        diagnostic.status = "stable"
        diagnostic.message = "网格加密复核：连续两次加密满足敏感性阈值（不代表实验精度）。"
    elif len(diagnostic.steps) < 2:
        diagnostic.status = "insufficient"
        diagnostic.message = "网格复核不足：分段上限内无法完成两次加密比较；请用较低起始 N 复核。"
    else:
        diagnostic.status = "limit"
        diagnostic.message = "网格敏感告警：达到分段上限，未获得连续两次满足阈值的比较；结果需人工复核。"
    if diagnostic.steps and diagnostic.steps[-1].phase_note:
        diagnostic.message += " " + diagnostic.steps[-1].phase_note
    if diagnostic.status != "stable":
        result.warnings.append(diagnostic.message)
    result.mesh_verification = diagnostic
    return result


def _solve_project_fixed(
    project: PHEProject,
    engine: Optional[PropertyEngine] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> SimulationResult:
    """Solve the complete 1D segmented thermal-hydraulic problem at one fixed grid."""
    settings = project.solver
    eng = engine or PropertyEngine(mode=settings.property_backend, refprop_path=settings.refprop_path)
    plate = project.plate
    asm = project.assembly
    passes = project.passes
    op = project.operating
    for stream in (op.hot, op.cold):
        if stream.inventory_model not in ("homogeneous", "zivi"):
            raise ValueError("未知充注量模型")
        if not stream.oil_free and not 0 <= stream.oil_conc_pct <= 5:
            raise ValueError("含油量必须在 0–5% 之间")

    def _check_cancel() -> None:
        if cancel_check is not None and cancel_check():
            raise InterruptedError("计算已取消")

    warnings: list[str] = list(plate.validate())
    if MARTIN_SMOOTH in (settings.sp_corr_hot, settings.sp_corr_cold):
        warnings.append("已选 Martin1996Smooth：局部 Re 1800–2200 平滑过渡为工程修正，未经独立实验标定")
    if eng.refprop_error and settings.property_backend != "coolprop":
        warnings.append(f"REFPROP 加载回退 CoolProp: {eng.refprop_error}")

    # 1. Inlet states & flow rates (converting user units using inlet density)
    st_h_in = _resolve_inlet_state(op.hot, eng)
    st_c_in = _resolve_inlet_state(op.cold, eng)

    if not math.isfinite(float(op.hot.flow_value)) or float(op.hot.flow_value) <= 0.0:
        raise ValueError(f"热侧流量必须严格大于 0 (当前 {op.hot.flow_value} {op.hot.flow_unit})")
    if not math.isfinite(float(op.cold.flow_value)) or float(op.cold.flow_value) <= 0.0:
        raise ValueError(f"冷侧流量必须严格大于 0 (当前 {op.cold.flow_value} {op.cold.flow_unit})")
    m_h = float(unit_to_kgs(op.hot.flow_value, op.hot.flow_unit, st_h_in.rho))
    m_c = float(unit_to_kgs(op.cold.flow_value, op.cold.flow_unit, st_c_in.rho))

    if not all(math.isfinite(m) and m >= 1e-5 for m in (m_h, m_c)):
        raise ValueError("质量流量低于支持范围 (1e-5 kg/s) 或无效")

    # Channel distribution & per-pass mass fluxes (enforce n_pass <= n_channels on both sides)
    n_pass_h_eff = max(1, min(int(passes.n_pass_hot), asm.n_channels_hot))
    n_pass_c_eff = max(1, min(int(passes.n_pass_cold), asm.n_channels_cold))
    if passes.n_pass_hot > asm.n_channels_hot:
        warnings.append(f"热侧流程数 ({passes.n_pass_hot}) 大于热侧总流道数 ({asm.n_channels_hot})，已自动限幅为 {n_pass_h_eff} 流程")
    if passes.n_pass_cold > asm.n_channels_cold:
        warnings.append(f"冷侧流程数 ({passes.n_pass_cold}) 大于冷侧总流道数 ({asm.n_channels_cold})，已自动限幅为 {n_pass_c_eff} 流程")
    ch_h_list = passes.channels_per_pass(asm.n_channels_hot, n_pass_h_eff)
    ch_c_list = passes.channels_per_pass(asm.n_channels_cold, n_pass_c_eff)
    n_ch_h_pass = max(1.0, sum(ch_h_list) / len(ch_h_list))
    n_ch_c_pass = max(1.0, sum(ch_c_list) / len(ch_c_list))

    A_ch_h = max(plate.side_geometry("hot").A_channel_m2, 1e-7)
    A_ch_c = max(plate.side_geometry("cold").A_channel_m2, 1e-7)
    G_h = m_h / (n_ch_h_pass * A_ch_h)
    G_c = m_c / (n_ch_c_pass * A_ch_c)

    A_total = asm.n_thermal_plates * plate.A_plate_m2
    N = max(10, n_pass_h_eff, n_pass_c_eff, min(120, int(settings.n_segments)))
    if N > 120:
        raise ValueError("流程数超过可用分段上限")
    dA = A_total / N
    L_flow_m = plate.L_flow_mm * 1e-3
    is_counter = passes.arrangement != "parallel"
    if not asm.is_brazed and plate.normalized_area_model == "bphe_port_net":
        warnings.append(
            "可拆垫片板 (GPHE) 角孔周围通常为垫片密封与独立导流槽，开启 BPHE 扣孔净面积模式可能高估有效面积，"
            "建议改用 core_rect 或下调角孔区参与系数 η_port"
        )

    # Per-segment pass index, exact per-pass mass flux G_p, and alternating vertical elevation sign
    h_pass_of_seg = [min(n_pass_h_eff - 1, int(i * n_pass_h_eff / N)) for i in range(N)]
    c_pass_of_seg = [
        min(n_pass_c_eff - 1, int((((N - 1 - i) if is_counter else i) * n_pass_c_eff) / N))
        for i in range(N)
    ]
    # Integrate exactly one hydraulic flow path length per pass, including remainder cells.
    dz_h = [L_flow_m / h_pass_of_seg.count(k) for k in h_pass_of_seg]
    G_h_seg = [m_h / (max(1, ch_h_list[p]) * A_ch_h) for p in h_pass_of_seg]
    # Integrate exactly one hydraulic flow path length per pass, including remainder cells.
    dz_c = [L_flow_m / c_pass_of_seg.count(k) for k in c_pass_of_seg]
    G_c_seg = [m_c / (max(1, ch_c_list[p]) * A_ch_c) for p in c_pass_of_seg]
    from ..models.assembly import resolve_flow_directions

    flow_info = resolve_flow_directions(asm, passes, n_pass_h_eff, n_pass_c_eff)
    if flow_info["warning"]:
        warnings.append(flow_info["warning"])
    hot_pass_signs = flow_info["hot_pass_signs"]
    cold_pass_signs = flow_info["cold_pass_signs"]
    s_h_seg = [hot_pass_signs[p] for p in h_pass_of_seg]
    s_c_seg = [cold_pass_signs[p] for p in c_pass_of_seg]

    R_wall = (plate.delta * 1e-3) / max(plate.k_wall, 1.0)
    R_fixed = R_wall + max(0.0, op.hot.R_fouling) + max(0.0, op.cold.R_fouling)

    # Multi-pass plate-stack topology + finite-plate end-channel & maldistribution network factors
    mp_topo = build_multipass_topology(
        asm.n_channels_hot,
        asm.n_channels_cold,
        n_pass_h_eff,
        n_pass_c_eff,
        passes.arrangement,
        ch_h_list,
        ch_c_list,
        hot_pass_signs=hot_pass_signs,
        cold_pass_signs=cold_pass_signs,
    )
    C_h_init = max(m_h * max(st_h_in.cp, 500.0), 10.0)
    C_c_init = max(m_c * max(st_c_in.cp, 500.0), 10.0)
    UA_init = 2500.0 * A_total
    mp_res = solve_multipass_network_detailed(mp_topo, UA_init, C_h_init, C_c_init)
    F_mp, th_nodes_norm, tc_nodes_norm = mp_res.F_mp, mp_res.T_hot_nodes, mp_res.T_cold_nodes
    end_plate_fac = end_plate_correction_factor(asm.n_thermal_plates, UA_init / max(min(C_h_init, C_c_init), 10.0))
    eta_maldist_active = 1.0
    F_eff_active = F_mp * end_plate_fac * eta_maldist_active

    sat_cache: dict[tuple[str, float], Optional[SaturationState]] = {}

    dT_inlet = st_h_in.T_C - st_c_in.T_C
    streams_reversed = dT_inlet < -1e-6
    is_isothermal = abs(dT_inlet) <= 1e-6
    if streams_reversed:
        warnings.append(f"冷热侧进口温度标反：热侧进口 ({st_h_in.T_C:.2f}°C) 低于冷侧进口 ({st_c_in.T_C:.2f}°C)，无法正向换热")
    elif is_isothermal:
        warnings.append(f"热侧进口温度 ({st_h_in.T_C:.2f}°C) 与冷侧进口温度 ({st_c_in.T_C:.2f}°C) 温差为零，无有效换热驱动力")

    # Helper: march along z=0..L for a given counter-flow trial Q (or parallel-flow)
    def march_profile(
        Q_trial: float,
        P_h_prof: list[float],
        P_c_prof: list[float],
        is_counter: bool,
        n_sub: int = 2,
        force_zero_flux: bool = False,
    ) -> tuple[float, list[SegmentResult], FluidState, FluidState, float, float]:
        """March all N segments from z=0 (hot inlet) to z=L (hot outlet).

        Returns (H_c_end - h_cold_in, segments, st_h_out, st_c_end, dP_h_fric_Pa, dP_c_fric_Pa).
        """
        H_h = st_h_in.h
        T_h_guess = st_h_in.T_C
        if is_counter and not force_zero_flux:
            H_c = st_c_in.h + Q_trial / m_c
            T_c_guess = min(st_h_in.T_C, st_c_in.T_C + 20.0)
        else:
            H_c = st_c_in.h
            T_c_guess = st_c_in.T_C

        segs: list[SegmentResult] = []
        dp_h_cum_Pa = 0.0
        dp_c_segs_Pa: list[float] = []
        st_h_cur = st_h_in
        st_c_cur = (
            eng.state_HP(op.cold.fluid_id, H_c, P_c_prof[0], T_c_guess)
            if (is_counter and not force_zero_flux)
            else st_c_in
        )
        st_c_at_z0 = st_c_cur
        q_flux_prev = 15000.0
        pinch_hit = False

        for i in range(N):
            Ph_i = P_h_prof[i]
            Pc_i = P_c_prof[i]
            Gh_i = G_h_seg[i]
            Gc_i = G_c_seg[i]

            # A cell uses one midpoint pressure. Carry enthalpy across the
            # pressure step, not the previous cell’s saturation temperature.
            if not force_zero_flux:
                if st_h_cur.phase == "two_phase" and st_h_cur.P_kPa != Ph_i:
                    st_h_cur = eng.state_HP(op.hot.fluid_id, H_h, Ph_i, st_h_cur.T_C)
                if st_c_cur.phase == "two_phase" and st_c_cur.P_kPa != Pc_i:
                    st_c_cur = eng.state_HP(op.cold.fluid_id, H_c, Pc_i, st_c_cur.T_C)
            dT_start = st_h_cur.T_C - st_c_cur.T_C
            if force_zero_flux or dT_start <= 1e-6:
                q_seg = 0.0
                st_h_mid = eng.state_HP(op.hot.fluid_id, H_h, Ph_i, st_h_cur.T_C) if force_zero_flux else st_h_cur
                st_c_mid = eng.state_HP(op.cold.fluid_id, H_c, Pc_i, st_c_cur.T_C) if force_zero_flux else st_c_cur
                h_h, dph_i, Re_h = _local_htc_and_dp("hot", op.hot, st_h_mid, Gh_i, dz_h[i], 1000.0, project, eng, sat_cache)
                h_c, dpc_i, Re_c = _local_htc_and_dp("cold", op.cold, st_c_mid, Gc_i, dz_c[i], 1000.0, project, eng, sat_cache)
                U_i = F_eff_active / (1.0 / max(h_h, 1.0) + R_fixed + 1.0 / max(h_c, 1.0))
                st_h_next, st_c_next = st_h_mid, st_c_mid
                if force_zero_flux and i == 0 and is_counter:
                    st_c_at_z0 = st_c_mid
            else:
                # Smooth cell balance with strict non-crossing exit-face bisection (continuous across phase boundaries)
                q_seg = 0.0
                st_h_mid, st_c_mid = st_h_cur, st_c_cur
                h_h = h_c = U_i = Re_h = Re_c = dph_i = dpc_i = 0.0

                def _cell_end_states(q_try: float) -> tuple[FluidState, FluidState]:
                    hh_n = H_h - q_try / m_h
                    hc_n = (H_c - q_try / m_c) if is_counter else (H_c + q_try / m_c)
                    sh_n = eng.state_HP(op.hot.fluid_id, hh_n, Ph_i, st_h_cur.T_C)
                    sc_n = eng.state_HP(op.cold.fluid_id, hc_n, Pc_i, st_c_cur.T_C)
                    return sh_n, sc_n

                T_w_est = 0.5 * (st_h_cur.T_C + st_c_cur.T_C)
                for _sub in range(n_sub):
                    h_h, dph_i, Re_h = _local_htc_and_dp("hot", op.hot, st_h_mid, Gh_i, dz_h[i], q_flux_prev, project, eng, sat_cache, T_wall_est=T_w_est)
                    h_c, dpc_i, Re_c = _local_htc_and_dp("cold", op.cold, st_c_mid, Gc_i, dz_c[i], q_flux_prev, project, eng, sat_cache, T_wall_est=T_w_est)
                    U_i = F_eff_active / (1.0 / max(h_h, 1.0) + R_fixed + 1.0 / max(h_c, 1.0))
                    UA_i = U_i * dA

                    R_h_s = 1.0 / max(h_h, 1.0) + max(0.0, op.hot.R_fouling) + 0.5 * R_wall
                    R_t_s = R_h_s + 0.5 * R_wall + max(0.0, op.cold.R_fouling) + 1.0 / max(h_c, 1.0)
                    T_w_est = st_h_mid.T_C - (R_h_s / max(R_t_s, 1e-9)) * (st_h_mid.T_C - st_c_mid.T_C)

                    inv_Ch = _effective_inv_C(st_h_mid, m_h, op.hot, eng, sat_cache)
                    inv_Cc = _effective_inv_C(st_c_mid, m_c, op.cold, eng, sat_cache)
                    alpha = UA_i * (inv_Ch - inv_Cc) if is_counter else UA_i * (inv_Ch + inv_Cc)
                    # Conservative negative alpha bound prevents explosive overshoot when straddling phase boundaries
                    alpha_c = max(-1.2, min(25.0, alpha))
                    if abs(alpha_c) < 1e-5:
                        factor = 1.0
                    else:
                        factor = (1.0 - math.exp(-alpha_c)) / alpha_c
                    q_seg = max(0.0, UA_i * dT_start * factor)

                    # Midpoint state update with safe damping if midpoint crosses
                    H_h_mid = H_h - 0.5 * q_seg / m_h
                    H_c_mid = (H_c - 0.5 * q_seg / m_c) if is_counter else (H_c + 0.5 * q_seg / m_c)
                    st_h_mid = eng.state_HP(op.hot.fluid_id, H_h_mid, Ph_i, st_h_cur.T_C)
                    st_c_mid = eng.state_HP(op.cold.fluid_id, H_c_mid, Pc_i, st_c_cur.T_C)
                    if st_h_mid.T_C < st_c_mid.T_C:
                        lo_q, hi_q = 0.0, q_seg
                        for _ in range(8):
                            mid_q = 0.5 * (lo_q + hi_q)
                            shm = eng.state_HP(op.hot.fluid_id, H_h - 0.5 * mid_q / m_h, Ph_i, st_h_cur.T_C)
                            scm = eng.state_HP(op.cold.fluid_id, (H_c - 0.5 * mid_q / m_c) if is_counter else (H_c + 0.5 * mid_q / m_c), Pc_i, st_c_cur.T_C)
                            if shm.T_C >= scm.T_C + 1e-4:
                                lo_q = mid_q
                                st_h_mid, st_c_mid = shm, scm
                            else:
                                hi_q = mid_q
                        q_seg = lo_q
                    q_flux_prev = max(500.0, q_seg / max(dA, 1e-6))

                # Step to cell exit face & enforce strict non-crossing via continuous bisection on [0, q_seg]
                q_adjusted = False
                st_h_next, st_c_next = _cell_end_states(q_seg)
                dT_end = st_h_next.T_C - st_c_next.T_C
                if dT_end < 0.0:
                    # Continuous pinch limit: bisect q_seg so exit face satisfies T_h_next >= T_c_next
                    # and q_seg <= UA_i * LMTD(dT_start, dT_end)
                    lo_q, hi_q = 0.0, q_seg
                    best_sh, best_sc = st_h_cur, st_c_cur
                    for _ in range(20):
                        mid_q = 0.5 * (lo_q + hi_q)
                        sh_t, sc_t = _cell_end_states(mid_q)
                        dt_t = sh_t.T_C - sc_t.T_C
                        if dt_t > 1e-6:
                            if abs(dT_start - dt_t) < 1e-4:
                                lmtd_c = 0.5 * (dT_start + dt_t)
                            else:
                                lmtd_c = (dT_start - dt_t) / math.log(dT_start / dt_t)
                            if mid_q <= UA_i * lmtd_c:
                                lo_q = mid_q
                                best_sh, best_sc = sh_t, sc_t
                            else:
                                hi_q = mid_q
                        else:
                            hi_q = mid_q
                    q_seg = lo_q
                    st_h_next, st_c_next = best_sh, best_sc
                    q_adjusted = True
                elif is_counter and dT_end > 1.35 * dT_start:
                    # Guard against over-predicting q across a boiling->superheat jump when dT expands sharply
                    lmtd_c = (dT_end - dT_start) / math.log(dT_end / max(dT_start, 1e-6))
                    q_lmtd = UA_i * lmtd_c
                    if q_seg > q_lmtd * 1.05:
                        q_seg = 0.5 * (q_seg + q_lmtd)
                        st_h_next, st_c_next = _cell_end_states(q_seg)
                        q_adjusted = True

                if q_adjusted:
                    # Keep midpoint states consistent with finalized q_seg (prevents stale negative mid-cell dT)
                    H_h_mid = H_h - 0.5 * q_seg / m_h
                    H_c_mid = (H_c - 0.5 * q_seg / m_c) if is_counter else (H_c + 0.5 * q_seg / m_c)
                    st_h_mid = eng.state_HP(op.hot.fluid_id, H_h_mid, Ph_i, st_h_cur.T_C)
                    st_c_mid = eng.state_HP(op.cold.fluid_id, H_c_mid, Pc_i, st_c_cur.T_C)

                H_h = H_h - q_seg / m_h
                H_c = (H_c - q_seg / m_c) if is_counter else (H_c + q_seg / m_c)

            dp_h_cum_Pa += dph_i
            dp_c_segs_Pa.append(dpc_i)

            # Per-side local wall surface temperatures (hot surface & cold surface) + mid-wall T
            R_conv_h = 1.0 / max(h_h, 1.0) + max(0.0, op.hot.R_fouling)
            R_conv_c = 1.0 / max(h_c, 1.0) + max(0.0, op.cold.R_fouling)
            R_tot_local = R_conv_h + R_wall + R_conv_c
            dT_local = st_h_mid.T_C - st_c_mid.T_C
            T_wall_hot = st_h_mid.T_C - (R_conv_h / max(R_tot_local, 1e-9)) * dT_local
            T_wall_cold = st_c_mid.T_C + (R_conv_c / max(R_tot_local, 1e-9)) * dT_local
            T_wall = 0.5 * (T_wall_hot + T_wall_cold)

            z_frac = (i + 0.5) / N
            segs.append(SegmentResult(
                index=i,
                z_frac=z_frac,
                z_mm=z_frac * plate.L_flow_mm,
                T_hot_C=st_h_mid.T_C,
                T_cold_C=st_c_mid.T_C,
                T_wall_C=T_wall,
                P_hot_kPa=Ph_i,
                P_cold_kPa=Pc_i,
                x_hot=st_h_mid.quality,
                x_cold=st_c_mid.quality,
                phase_hot=st_h_mid.phase,
                phase_cold=st_c_mid.phase,
                valid_domain=st_h_mid.valid_domain and st_c_mid.valid_domain,
                h_hot=h_h,
                h_cold=h_c,
                U=U_i,
                q_flux_kW_m2=(q_seg / max(dA, 1e-7)) / 1000.0,
                Q_seg_W=q_seg,
                dP_hot_cum_kPa=dp_h_cum_Pa / 1000.0,
                dP_cold_cum_kPa=0.0,
                Re_hot=Re_h,
                Re_cold=Re_c,
                rho_hot=st_h_mid.rho,
                rho_cold=st_c_mid.rho,
                T_wall_hot_C=T_wall_hot,
                T_wall_cold_C=T_wall_cold,
            ))

            st_h_cur = st_h_next
            st_c_cur = st_c_next

        # Fill cumulative cold frictional dP from cold inlet
        dp_c_tot_Pa = sum(dp_c_segs_Pa)
        if is_counter:
            cum = 0.0
            for idx in range(N - 1, -1, -1):
                cum += dp_c_segs_Pa[idx]
                segs[idx].dP_cold_cum_kPa = cum / 1000.0
            st_c_out = st_c_at_z0
        else:
            cum = 0.0
            for idx in range(N):
                cum += dp_c_segs_Pa[idx]
                segs[idx].dP_cold_cum_kPa = cum / 1000.0
            st_c_out = st_c_cur

        residual = H_c - st_c_in.h
        return residual, segs, st_h_cur, st_c_out, dp_h_cum_Pa, dp_c_tot_Pa

    def solve_bvp_counterflow(
        P_h_prof: list[float],
        P_c_prof: list[float],
        q_max_bound: float,
        max_sweeps: int = 60,
    ) -> tuple[bool, float, list[SegmentResult], FluidState, FluidState, float, float]:
        """Simultaneous coupled linear ε-NTU boundary-value counter-flow solver.

        Assembles and directly solves the coupled 2(N+1) x 2(N+1) cell enthalpy linear
        system at every outer iteration using cell secant dT/dH slopes and resistance-ratio
        wall temperatures. Eliminates Gauss-Seidel oscillation on equal-capacity high-NTU
        micro-flow and stiff two-phase pinch cases, enforces post-relaxation global Q_max
        and strict face-wise 2nd-law non-crossing, and checks true cell ε-NTU residuals.
        """
        n_nodes = N + 1
        # Initialize with gentle linear enthalpy profile (25% of Q_max) to avoid flat-slope startup
        q_init = min(q_max_bound * 0.25, q_max_bound * 0.95)
        Hh = [st_h_in.h - (q_init * (k / N)) / m_h for k in range(n_nodes)]
        Hc = [st_c_in.h + (q_init * ((N - k) / N)) / m_c for k in range(n_nodes)]
        Th = [st_h_in.T_C] * n_nodes
        Tc = [st_c_in.T_C] * n_nodes
        q_arr = [q_init / N] * N
        U_arr = [2000.0] * N
        hh_arr = [4000.0] * N
        hc_arr = [4000.0] * N
        dph_arr = [0.0] * N
        dpc_arr = [0.0] * N
        reh_arr = [500.0] * N
        rec_arr = [500.0] * N
        bvp_conv = False
        bvp_iters = 0
        last_cell_res = 1.0

        def _eval_faces(
            hh_v: list[float], hc_v: list[float]
        ) -> tuple[list[FluidState], list[FluidState], float]:
            sh_f: list[FluidState] = []
            sc_f: list[FluidState] = []
            min_dt_v = 1e9
            for k in range(n_nodes):
                if k == 0:
                    sh_k = st_h_in
                else:
                    sh_k = eng.state_HP(op.hot.fluid_id, hh_v[k], P_h_prof[min(k, N - 1)], Th[k])
                if k == N:
                    sc_k = st_c_in
                else:
                    sc_k = eng.state_HP(op.cold.fluid_id, hc_v[k], P_c_prof[min(k, N - 1)], Tc[k])
                sh_f.append(sh_k)
                sc_f.append(sc_k)
                dt_k = sh_k.T_C - sc_k.T_C
                if dt_k < min_dt_v:
                    min_dt_v = dt_k
            return sh_f, sc_f, min_dt_v

        def _compute_slopes(
            sh_f: list[FluidState], sc_f: list[FluidState]
        ) -> tuple[list[float], list[float]]:
            sh_sl: list[float] = []
            sc_sl: list[float] = []
            for i in range(N):
                dHh = Hh[i] - Hh[i + 1]
                if dHh > 1.0:
                    s_h = max(0.0, (sh_f[i].T_C - sh_f[i + 1].T_C) / dHh)
                else:
                    s_h = _effective_inv_C(sh_f[i], m_h, op.hot, eng, sat_cache) * m_h
                dHc = Hc[i] - Hc[i + 1]
                if dHc > 1.0:
                    s_c = max(0.0, (sc_f[i].T_C - sc_f[i + 1].T_C) / dHc)
                else:
                    s_c = _effective_inv_C(sc_f[i + 1], m_c, op.cold, eng, sat_cache) * m_c
                sh_sl.append(s_h)
                sc_sl.append(s_c)
            return sh_sl, sc_sl

        def _wall_temp_est(T_hm: float, T_cm: float, hh_v: float, hc_v: float) -> float:
            Rc_h = 1.0 / max(hh_v, 1.0) + max(0.0, op.hot.R_fouling)
            Rc_c = 1.0 / max(hc_v, 1.0) + max(0.0, op.cold.R_fouling)
            R_tot = Rc_h + R_wall + Rc_c
            dT_l = T_hm - T_cm
            T_wh = T_hm - (Rc_h / max(R_tot, 1e-9)) * dT_l
            T_wc = T_cm + (Rc_c / max(R_tot, 1e-9)) * dT_l
            return 0.5 * (T_wh + T_wc)

        def _cell_G(UA_i: float, s_h: float, s_c: float) -> float:
            C_h_loc = (m_h / s_h) if s_h > 1e-11 else 1e12
            C_c_loc = (m_c / s_c) if s_c > 1e-11 else 1e12
            C_min = min(C_h_loc, C_c_loc)
            C_max = max(C_h_loc, C_c_loc)
            if C_min > 1e11:
                return UA_i
            ntu_i = UA_i / C_min
            cr_i = C_min / C_max
            if abs(1.0 - cr_i) < 1e-4:
                eps_i = ntu_i / (1.0 + ntu_i)
            else:
                e_v = math.exp(-min(50.0, ntu_i * (1.0 - cr_i)))
                eps_i = (1.0 - e_v) / max(1.0 - cr_i * e_v, 1e-9)
            return eps_i * C_min

        def _enforce_post_relax_2nd_law() -> tuple[list[FluidState], list[FluidState], float]:
            """Project q_arr onto exact enthalpy balance, global Q_max, and non-crossing faces."""
            nonlocal Hh, Hc
            for idx in range(N):
                if q_arr[idx] < 0.0:
                    q_arr[idx] = 0.0
            qt_cur = sum(q_arr)
            # Soft safety ceiling above Q_max (strict face-wise 2nd-law bisection below enforces exact T_h >= T_c)
            q_cap = max(0.0, q_max_bound * 1.005)
            if qt_cur > q_cap and qt_cur > 1e-9:
                sc_f = q_cap / qt_cur
                for idx in range(N):
                    q_arr[idx] *= sc_f

            def _rebuild_and_eval(scale: float) -> tuple[list[float], list[float], list[FluidState], list[FluidState], float]:
                hh_t = [0.0] * n_nodes
                hc_t = [0.0] * n_nodes
                hh_t[0] = st_h_in.h
                for idx in range(N):
                    hh_t[idx + 1] = hh_t[idx] - (scale * q_arr[idx]) / m_h
                hc_t[N] = st_c_in.h
                for idx in range(N - 1, -1, -1):
                    hc_t[idx] = hc_t[idx + 1] + (scale * q_arr[idx]) / m_c
                sh_t, sc_t, min_dt_val = _eval_faces(hh_t, hc_t)
                return hh_t, hc_t, sh_t, sc_t, min_dt_val

            hh_try, hc_try, sh_try, sc_try, min_dt_try = _rebuild_and_eval(1.0)
            if min_dt_try >= -1e-4:
                Hh, Hc = hh_try, hc_try
                for k in range(n_nodes):
                    Th[k], Tc[k] = sh_try[k].T_C, sc_try[k].T_C
                return sh_try, sc_try, min_dt_try

            # Bisect global scale factor in [lo_s, 1] with tight bracket so pinch precision is ~1e-6
            lo_s, hi_s = 0.0, 1.0
            best_hh, best_hc, best_sh, best_sc, best_dt = hh_try, hc_try, sh_try, sc_try, min_dt_try
            for probe in (0.98, 0.90, 0.50):
                hh_p, hc_p, sh_p, sc_p, dt_p = _rebuild_and_eval(probe)
                if dt_p >= 1e-6:
                    lo_s = probe
                    best_hh, best_hc, best_sh, best_sc, best_dt = hh_p, hc_p, sh_p, sc_p, dt_p
                    break
                else:
                    hi_s = probe
            for _ in range(14):
                mid_s = 0.5 * (lo_s + hi_s)
                hh_m, hc_m, sh_m, sc_m, dt_m = _rebuild_and_eval(mid_s)
                if dt_m >= 1e-6:
                    lo_s = mid_s
                    best_hh, best_hc, best_sh, best_sc, best_dt = hh_m, hc_m, sh_m, sc_m, dt_m
                else:
                    hi_s = mid_s
            for idx in range(N):
                q_arr[idx] *= lo_s
            if best_dt < -1e-4:
                best_hh, best_hc, best_sh, best_sc, best_dt = _rebuild_and_eval(lo_s)
            Hh, Hc = best_hh, best_hc
            for k in range(n_nodes):
                Th[k], Tc[k] = best_sh[k].T_C, best_sc[k].T_C
            return best_sh, best_sc, best_dt

        # Repeated cold starts can alternate between phase-front locations.
        # Rebuild both enthalpy profiles under the current pressure and
        # recheck pinch, cell, energy and profile residuals as usual.
        if outer >= 3 and bvp_seed is not None:
            q_arr = bvp_seed.copy()
            sh_faces, sc_faces, _ = _enforce_post_relax_2nd_law()
        else:
            sh_faces, sc_faces, _ = _eval_faces(Hh, Hc)
        for k in range(n_nodes):
            Th[k], Tc[k] = sh_faces[k].T_C, sc_faces[k].T_C
        sh_slopes, sc_slopes = _compute_slopes(sh_faces, sc_faces)

        prev_res = 1e9
        for it in range(max_sweeps):
            _check_cancel()
            bvp_iters = it + 1
            q_prev = list(q_arr)

            # Update HTCs using resistance-ratio wall temperature (freeze U_arr after it>=24 to eliminate dryout-cell limit cycles)
            recompute_htc = (it < 3) or (it < 24 and it % 3 == 0)
            if recompute_htc:
                for i in range(N):
                    Ph_i = P_h_prof[i]
                    Pc_i = P_c_prof[i]
                    sh_m = eng.state_HP(op.hot.fluid_id, 0.5 * (Hh[i] + Hh[i + 1]), Ph_i, Th[i])
                    sc_m = eng.state_HP(op.cold.fluid_id, 0.5 * (Hc[i] + Hc[i + 1]), Pc_i, Tc[i + 1])
                    qf = max(500.0, q_arr[i] / max(dA, 1e-6))
                    T_w_est = _wall_temp_est(sh_m.T_C, sc_m.T_C, hh_arr[i], hc_arr[i])
                    hh_v, dph_v, reh_v = _local_htc_and_dp("hot", op.hot, sh_m, G_h_seg[i], dz_h[i], qf, project, eng, sat_cache, T_wall_est=T_w_est)
                    hc_v, dpc_v, rec_v = _local_htc_and_dp("cold", op.cold, sc_m, G_c_seg[i], dz_c[i], qf, project, eng, sat_cache, T_wall_est=T_w_est)
                    U_new = F_eff_active / (1.0 / max(hh_v, 1.0) + R_fixed + 1.0 / max(hc_v, 1.0))
                    # Smooth U updates after initial transient to damp phase-boundary cell jumping
                    u_blend = 1.0 if it < 9 else 0.45
                    U_arr[i] = (1.0 - u_blend) * U_arr[i] + u_blend * U_new
                    hh_arr[i], hc_arr[i] = hh_v, hc_v
                    dph_arr[i], dpc_arr[i] = dph_v, dpc_v
                    reh_arr[i], rec_arr[i] = reh_v, rec_v

            # Assemble 2(N+1) x 2(N+1) simultaneous coupled linear system for [Hh_0..N, Hc_0..N]
            dim = 2 * n_nodes
            A_mat = np.zeros((dim, dim), dtype=np.float64)
            b_vec = np.zeros(dim, dtype=np.float64)
            # Fixed inlet Dirichlet BCs
            A_mat[0, 0] = 1.0
            b_vec[0] = st_h_in.h
            A_mat[1, n_nodes + N] = 1.0
            b_vec[1] = st_c_in.h

            row = 2
            for i in range(N):
                G_i = _cell_G(U_arr[i] * dA, sh_slopes[i], sc_slopes[i])
                s_h = sh_slopes[i]
                s_c = sc_slopes[i]
                # Eq 1: cell enthalpy conservation m_h*(Hh[i] - Hh[i+1]) - m_c*(Hc[i] - Hc[i+1]) = 0
                A_mat[row, i] = m_h
                A_mat[row, i + 1] = -m_h
                A_mat[row, n_nodes + i] = -m_c
                A_mat[row, n_nodes + i + 1] = m_c
                b_vec[row] = 0.0
                row += 1
                # Eq 2: linearized ε-NTU duty m_h*(Hh[i] - Hh[i+1]) = G_i*(T_h_lin(Hh[i]) - T_c_lin(Hc[i+1]))
                A_mat[row, i] = m_h - G_i * s_h
                A_mat[row, i + 1] = -m_h
                A_mat[row, n_nodes + i + 1] = G_i * s_c
                b_vec[row] = G_i * ((Th[i] - s_h * Hh[i]) - (Tc[i + 1] - s_c * Hc[i + 1]))
                row += 1

            try:
                sol = np.linalg.solve(A_mat, b_vec)
            except np.linalg.LinAlgError:
                sol, *_ = np.linalg.lstsq(A_mat, b_vec, rcond=None)

            Hh_sol = sol[:n_nodes]
            q_sol = [max(0.0, m_h * float(Hh_sol[i] - Hh_sol[i + 1])) for i in range(N)]

            # Adaptive relaxation to guarantee smooth convergence even on coarse N=12 phase transitions
            if it < 12:
                omega = 0.72
            elif it < 26:
                omega = 0.45
            else:
                omega = 0.25 if prev_res < 0.05 else 0.18

            for i in range(N):
                q_arr[i] = max(0.0, (1.0 - omega) * q_arr[i] + omega * q_sol[i])

            # Post-relaxation strict 2nd-law & global Q_max clamp (reuses evaluated faces directly!)
            sh_faces, sc_faces, min_face_dt = _enforce_post_relax_2nd_law()
            sh_slopes, sc_slopes = _compute_slopes(sh_faces, sc_faces)

            # Compute grid-independent area-averaged normalized cell-temperature residual:
            # |(T_h,i - T_c,i+1) - q_i/G_i| averaged over N cells, divided by terminal dT_span.
            # Unlike sum(|G*dT - q|)/Q, this does NOT diverge linearly with N in pinched zones!
            qt = sum(q_arr)
            dT_span_bvp = max(st_h_in.T_C - st_c_in.T_C, 0.1)
            dT_res_sum = 0.0
            for i in range(N):
                dT_in_i = max(0.0, Th[i] - Tc[i + 1])
                G_chk = _cell_G(U_arr[i] * dA, sh_slopes[i], sc_slopes[i])
                dT_eq_i = q_arr[i] / max(G_chk, 1e-9)
                dT_res_sum += abs(dT_in_i - dT_eq_i)
            cell_res = (dT_res_sum / max(N, 1)) / dT_span_bvp
            dq_rel = sum(abs(q_arr[i] - q_prev[i]) for i in range(N)) / max(qt, 1e-6)
            last_cell_res = cell_res
            prev_res = cell_res

            tol_step = max(settings.tolerance * 5.0, 1.5e-3)
            if it >= 3 and dq_rel < tol_step and cell_res < 5e-3 and min_face_dt >= -5e-3:
                bvp_conv = True
                break

        # Final clean pass to build exact SegmentResult list with unified resistance-ratio wall temperatures & dP
        eng.consume_fallback_warnings()
        segs_out: list[SegmentResult] = []
        dp_h_cum = 0.0
        dp_c_list: list[float] = []
        for i in range(N):
            Ph_i = P_h_prof[i]
            Pc_i = P_c_prof[i]
            sh_m = eng.state_HP(op.hot.fluid_id, 0.5 * (Hh[i] + Hh[i + 1]), Ph_i, Th[i])
            sc_m = eng.state_HP(op.cold.fluid_id, 0.5 * (Hc[i] + Hc[i + 1]), Pc_i, Tc[i + 1])
            qf = max(500.0, q_arr[i] / max(dA, 1e-6))
            T_w_est = _wall_temp_est(sh_m.T_C, sc_m.T_C, hh_arr[i], hc_arr[i])
            hh_v, dph_v, reh_v = _local_htc_and_dp("hot", op.hot, sh_m, G_h_seg[i], dz_h[i], qf, project, eng, sat_cache, T_wall_est=T_w_est)
            hc_v, dpc_v, rec_v = _local_htc_and_dp("cold", op.cold, sc_m, G_c_seg[i], dz_c[i], qf, project, eng, sat_cache, T_wall_est=T_w_est)
            U_i = F_eff_active / (1.0 / max(hh_v, 1.0) + R_fixed + 1.0 / max(hc_v, 1.0))
            dp_h_cum += dph_v
            dp_c_list.append(dpc_v)

            R_conv_h = 1.0 / max(hh_v, 1.0) + max(0.0, op.hot.R_fouling)
            R_conv_c = 1.0 / max(hc_v, 1.0) + max(0.0, op.cold.R_fouling)
            R_tot_loc = R_conv_h + R_wall + R_conv_c
            dT_loc = sh_m.T_C - sc_m.T_C
            T_wh = sh_m.T_C - (R_conv_h / max(R_tot_loc, 1e-9)) * dT_loc
            T_wc = sc_m.T_C + (R_conv_c / max(R_tot_loc, 1e-9)) * dT_loc
            z_f = (i + 0.5) / N
            segs_out.append(SegmentResult(
                index=i, z_frac=z_f, z_mm=z_f * plate.L_flow_mm,
                T_hot_C=sh_m.T_C, T_cold_C=sc_m.T_C, T_wall_C=0.5 * (T_wh + T_wc),
                P_hot_kPa=Ph_i, P_cold_kPa=Pc_i,
                x_hot=sh_m.quality, x_cold=sc_m.quality,
                phase_hot=sh_m.phase, phase_cold=sc_m.phase,
                valid_domain=sh_m.valid_domain and sc_m.valid_domain,
                h_hot=hh_v, h_cold=hc_v, U=U_i,
                q_flux_kW_m2=(q_arr[i] / max(dA, 1e-7)) / 1000.0,
                Q_seg_W=q_arr[i],
                dP_hot_cum_kPa=dp_h_cum / 1000.0, dP_cold_cum_kPa=0.0,
                Re_hot=reh_v, Re_cold=rec_v,
                rho_hot=sh_m.rho, rho_cold=sc_m.rho,
                T_wall_hot_C=T_wh, T_wall_cold_C=T_wc,
            ))

        cum_c = 0.0
        for idx in range(N - 1, -1, -1):
            cum_c += dp_c_list[idx]
            segs_out[idx].dP_cold_cum_kPa = cum_c / 1000.0
        sh_end = eng.state_HP(op.hot.fluid_id, Hh[N], P_h_prof[-1], Th[N])
        sc_end = eng.state_HP(op.cold.fluid_id, Hc[0], P_c_prof[0], Tc[0])
        return bvp_conv, bvp_iters, last_cell_res * 100.0, segs_out, sh_end, sc_end, dp_h_cum, sum(dp_c_list)

    def solve_bvp_parallel(
        P_h_prof: list[float],
        P_c_prof: list[float],
    ) -> tuple[bool, float, list[SegmentResult], FluidState, FluidState, float, float]:
        """Exact cell-by-cell parallel-flow ε-NTU solver with Joule-Thomson thermal re-equilibration.

        Handles stiff micro-flow parallel-flow condensers and evaporators without overshoot or
        local midpoint crossing. If axial pressure drop causes Joule-Thomson vapor cooling below
        the equilibrated cold stream temperature, permits physical micro-re-equilibration so both
        co-flowing streams track thermal equilibrium cleanly.
        """
        eng.consume_fallback_warnings()
        H_h = st_h_in.h
        H_c = st_c_in.h
        T_h_g = st_h_in.T_C
        T_c_g = st_c_in.T_C
        segs_out: list[SegmentResult] = []
        dp_h_cum = 0.0
        dp_c_cum = 0.0
        dT_span_p = max(st_h_in.T_C - st_c_in.T_C, 0.1)
        dT_res_sum = 0.0

        def _par_G(ua_loc: float, sh_st: FluidState, sc_st: FluidState) -> float:
            inv_Ch = _effective_inv_C(sh_st, m_h, op.hot, eng, sat_cache)
            inv_Cc = _effective_inv_C(sc_st, m_c, op.cold, eng, sat_cache)
            C_h_loc = (1.0 / inv_Ch) if inv_Ch > 1e-11 else 1e12
            C_c_loc = (1.0 / inv_Cc) if inv_Cc > 1e-11 else 1e12
            C_min = min(C_h_loc, C_c_loc)
            C_max = max(C_h_loc, C_c_loc)
            if C_min > 1e11:
                return ua_loc
            ntu_i = ua_loc / C_min
            cr_i = C_min / C_max
            eps_i = (1.0 - math.exp(-min(50.0, ntu_i * (1.0 + cr_i)))) / (1.0 + cr_i)
            return eps_i * C_min

        for i in range(N):
            Ph_i = P_h_prof[i]
            Pc_i = P_c_prof[i]
            Gh_i = G_h_seg[i]
            Gc_i = G_c_seg[i]
            sh_in = eng.state_HP(op.hot.fluid_id, H_h, Ph_i, T_h_g)
            sc_in = eng.state_HP(op.cold.fluid_id, H_c, Pc_i, T_c_g)
            dT_in = sh_in.T_C - sc_in.T_C

            sh_m, sc_m = sh_in, sc_in
            qf = 15000.0
            T_w_e = 0.5 * (sh_in.T_C + sc_in.T_C)
            q_seg = 0.0
            hh_v = hc_v = U_i = dph_v = dpc_v = reh_v = rec_v = 0.0
            for _sub in range(2):
                hh_v, dph_v, reh_v = _local_htc_and_dp("hot", op.hot, sh_m, Gh_i, dz_h[i], qf, project, eng, sat_cache, T_wall_est=T_w_e)
                hc_v, dpc_v, rec_v = _local_htc_and_dp("cold", op.cold, sc_m, Gc_i, dz_c[i], qf, project, eng, sat_cache, T_wall_est=T_w_e)
                U_i = F_eff_active / (1.0 / max(hh_v, 1.0) + R_fixed + 1.0 / max(hc_v, 1.0))
                G_i = _par_G(U_i * dA, sh_m, sc_m)

                q_seg = G_i * dT_in
                if q_seg > 0.0:
                    sh_o = eng.state_HP(op.hot.fluid_id, H_h - q_seg / m_h, Ph_i, sh_in.T_C)
                    sc_o = eng.state_HP(op.cold.fluid_id, H_c + q_seg / m_c, Pc_i, sc_in.T_C)
                    if sh_o.T_C < sc_o.T_C:
                        lo_q, hi_q = 0.0, q_seg
                        for _ in range(20):
                            mid_q = 0.5 * (lo_q + hi_q)
                            sho = eng.state_HP(op.hot.fluid_id, H_h - mid_q / m_h, Ph_i, sh_in.T_C)
                            sco = eng.state_HP(op.cold.fluid_id, H_c + mid_q / m_c, Pc_i, sc_in.T_C)
                            if sho.T_C >= sco.T_C:
                                lo_q = mid_q
                            else:
                                hi_q = mid_q
                        q_seg = lo_q
                elif q_seg < 0.0:
                    # Physical Joule-Thomson re-equilibration: bisect so streams equilibrate without crossing back
                    lo_q, hi_q = q_seg, 0.0
                    sh_o = eng.state_HP(op.hot.fluid_id, H_h - q_seg / m_h, Ph_i, sh_in.T_C)
                    sc_o = eng.state_HP(op.cold.fluid_id, H_c + q_seg / m_c, Pc_i, sc_in.T_C)
                    if sh_o.T_C > sc_o.T_C:
                        for _ in range(18):
                            mid_q = 0.5 * (lo_q + hi_q)
                            sho = eng.state_HP(op.hot.fluid_id, H_h - mid_q / m_h, Ph_i, sh_in.T_C)
                            sco = eng.state_HP(op.cold.fluid_id, H_c + mid_q / m_c, Pc_i, sc_in.T_C)
                            if sho.T_C >= sco.T_C:
                                lo_q = mid_q
                            else:
                                hi_q = mid_q
                        q_seg = lo_q

                sh_m = eng.state_HP(op.hot.fluid_id, H_h - 0.5 * q_seg / m_h, Ph_i, sh_in.T_C)
                sc_m = eng.state_HP(op.cold.fluid_id, H_c + 0.5 * q_seg / m_c, Pc_i, sc_in.T_C)
                qf = max(500.0, abs(q_seg) / max(dA, 1e-6))
                R_ch = 1.0 / max(hh_v, 1.0) + max(0.0, op.hot.R_fouling)
                R_cc = 1.0 / max(hc_v, 1.0) + max(0.0, op.cold.R_fouling)
                T_w_e = 0.5 * (
                    sh_m.T_C - (R_ch / max(R_ch + R_wall + R_cc, 1e-9)) * (sh_m.T_C - sc_m.T_C)
                    + sc_m.T_C + (R_cc / max(R_ch + R_wall + R_cc, 1e-9)) * (sh_m.T_C - sc_m.T_C)
                )

            # Independent post-update audit with finalized midpoint U* and local capacity rates G*
            hh_v, dph_v, reh_v = _local_htc_and_dp("hot", op.hot, sh_m, Gh_i, dz_h[i], qf, project, eng, sat_cache, T_wall_est=T_w_e)
            hc_v, dpc_v, rec_v = _local_htc_and_dp("cold", op.cold, sc_m, Gc_i, dz_c[i], qf, project, eng, sat_cache, T_wall_est=T_w_e)
            U_i = F_eff_active / (1.0 / max(hh_v, 1.0) + R_fixed + 1.0 / max(hc_v, 1.0))
            G_star = _par_G(U_i * dA, sh_m, sc_m)

            H_h -= q_seg / m_h
            H_c += q_seg / m_c
            sh_end_i = eng.state_HP(op.hot.fluid_id, H_h, Ph_i, sh_m.T_C)
            sc_end_i = eng.state_HP(op.cold.fluid_id, H_c, Pc_i, sc_m.T_C)
            T_h_g, T_c_g = sh_end_i.T_C, sc_end_i.T_C
            dp_h_cum += dph_v
            dp_c_cum += dpc_v
            dT_res_sum += abs(dT_in - q_seg / max(G_star, 1e-9))

            R_conv_h = 1.0 / max(hh_v, 1.0) + max(0.0, op.hot.R_fouling)
            R_conv_c = 1.0 / max(hc_v, 1.0) + max(0.0, op.cold.R_fouling)
            R_tot_loc = R_conv_h + R_wall + R_conv_c
            dT_loc = sh_m.T_C - sc_m.T_C
            T_wh = sh_m.T_C - (R_conv_h / max(R_tot_loc, 1e-9)) * dT_loc
            T_wc = sc_m.T_C + (R_conv_c / max(R_tot_loc, 1e-9)) * dT_loc
            z_f = (i + 0.5) / N
            segs_out.append(SegmentResult(
                index=i, z_frac=z_f, z_mm=z_f * plate.L_flow_mm,
                T_hot_C=sh_m.T_C, T_cold_C=sc_m.T_C, T_wall_C=0.5 * (T_wh + T_wc),
                P_hot_kPa=Ph_i, P_cold_kPa=Pc_i,
                x_hot=sh_m.quality, x_cold=sc_m.quality,
                phase_hot=sh_m.phase, phase_cold=sc_m.phase,
                valid_domain=sh_m.valid_domain and sc_m.valid_domain,
                h_hot=hh_v, h_cold=hc_v, U=U_i,
                q_flux_kW_m2=(q_seg / max(dA, 1e-7)) / 1000.0,
                Q_seg_W=q_seg,
                dP_hot_cum_kPa=dp_h_cum / 1000.0, dP_cold_cum_kPa=dp_c_cum / 1000.0,
                Re_hot=reh_v, Re_cold=rec_v,
                rho_hot=sh_m.rho, rho_cold=sc_m.rho,
                T_wall_hot_C=T_wh, T_wall_cold_C=T_wc,
            ))

        sh_out = eng.state_HP(op.hot.fluid_id, H_h, P_h_prof[-1], T_h_g)
        sc_out = eng.state_HP(op.cold.fluid_id, H_c, P_c_prof[-1], T_c_g)
        cres_pct = 100.0 * (dT_res_sum / max(N, 1)) / dT_span_p
        min_dt_p = min((s.T_hot_C - s.T_cold_C for s in segs_out), default=0.0)
        p_ok = (sc_out.T_C <= sh_out.T_C + 0.005) and (min_dt_p >= -0.005) and (cres_pct < 2.0)
        return p_ok, cres_pct, segs_out, sh_out, sc_out, dp_h_cum, dp_c_cum

    # Outer coupled pressure-drop & multi-pass factor iterations (converge P(z) and F_eff together)
    P_h_ch_in = max(10.0, op.hot.P_in_kPa - max(0.0, op.hot.dP_distributor_kPa))
    P_c_ch_in = max(10.0, op.cold.P_in_kPa - max(0.0, op.cold.dP_distributor_kPa))
    P_h_prof = [P_h_ch_in] * N
    P_c_prof = [P_c_ch_in] * N

    def _compute_Q_max(p_h_out: float, p_c_out: float) -> float:
        try:
            st_h_at_Tc = eng.state_TP(op.hot.fluid_id, st_c_in.T_C + 1e-3, p_h_out)
            qm_h = max(0.0, m_h * (st_h_in.h - st_h_at_Tc.h))
        except Exception:
            qm_h = max(0.0, m_h * st_h_in.cp * max(0.0, st_h_in.T_C - st_c_in.T_C))
        try:
            # Stay strictly below T_hot_in so Q_max never violates 2nd-law (T_cold_out <= T_hot_in)
            st_c_at_Th = eng.state_TP(op.cold.fluid_id, st_h_in.T_C - 1e-3, p_c_out)
            qm_c = max(0.0, m_c * (st_c_at_Th.h - st_c_in.h))
        except Exception:
            qm_c = max(0.0, m_c * st_c_in.cp * max(0.0, st_h_in.T_C - st_c_in.T_C))
        return max(1e-3, min(qm_h, qm_c))

    Q_max = _compute_Q_max(P_h_ch_in, P_c_ch_in)
    converged = True
    solver_method = "shooting" if is_counter else "parallel"
    cell_res_pct = 0.0
    total_evals = 0
    best_Q = 0.0
    segs: list[SegmentResult] = []
    st_h_out = st_h_in
    st_c_out = st_c_in
    dp_h_fric_Pa = 0.0
    dp_c_fric_Pa = 0.0
    mp_net_converged = True
    mp_network_converged = True
    mp_inversion_ok = True
    mp_failure_reason = ""

    def measured_losses(spec, mass, area, inlet, outlet, index, side):
        if spec.local_loss_k is None:
            return None
        order = list(range(N))
        if side == "cold" and is_counter:
            order.reverse()
        densities = [getattr(segs[i], "rho_" + side)
                     for i, j in zip(order, order[1:]) if index[i] != index[j]]
        return local_losses(spec.local_loss_k, mass / area, inlet.rho, outlet.rho, densities)

    losses_h = losses_c = None
    previous_profile = None
    profile_residual = 0.0
    pressure_ok = False
    profile_valid = True
    max_dp_change = 0.0
    last_delta = 0.0
    p_h_ch_exit_face = P_h_ch_in
    p_c_ch_exit_face = P_c_ch_in
    dp_h_in_port_kPa = 0.0
    dp_c_in_port_kPa = 0.0
    loc_hot = _normalize_inlet_location(getattr(op.hot, "inlet_state_location", "nozzle"))
    loc_cold = _normalize_inlet_location(getattr(op.cold, "inlet_state_location", "nozzle"))
    bvp_seed: list[float] | None = None
    for outer in range(24):
        _check_cancel()
        p_c_out_est = P_c_prof[0] if is_counter else P_c_prof[-1]
        Q_max = _compute_Q_max(P_h_prof[-1], p_c_out_est)
        if is_isothermal or streams_reversed:
            best_Q = 0.0
            solver_method = "isothermal" if is_isothermal else "reversed"
            cell_res_pct = 0.0
            _, segs, st_h_out, st_c_out, dp_h_fric_Pa, dp_c_fric_Pa = march_profile(
                0.0, P_h_prof, P_c_prof, is_counter, n_sub=1, force_zero_flux=True
            )
            total_evals += 1
            converged = not streams_reversed
        elif not is_counter:
            converged = True
            solver_method = "parallel"
            cell_res_pct = 0.0
            _, segs, st_h_out, st_c_out, dp_h_fric_Pa, dp_c_fric_Pa = march_profile(0.0, P_h_prof, P_c_prof, False)
            best_Q = sum(s.Q_seg_W for s in segs)
            total_evals += 1
            _qh_p = m_h * (st_h_in.h - st_h_out.h)
            _qc_p = m_c * (st_c_out.h - st_c_in.h)
            _qt_p = 0.5 * (_qh_p + _qc_p) if (_qh_p > 0 and _qc_p > 0) else best_Q
            _eb_abs_p = max(abs(_qh_p - _qc_p), abs(_qh_p - best_Q), abs(_qc_p - best_Q))
            _eb_p = (100.0 * _eb_abs_p / max(abs(_qt_p), 1e-3)) if abs(_qt_p) > 1e-3 else 0.0
            _min_seg_p = min((s.T_hot_C - s.T_cold_C for s in segs), default=0.0)
            _law2_p_bad = (
                (st_c_out.T_C > st_h_out.T_C + 0.005)
                or (_min_seg_p < -0.005)
                or (_eb_p > 0.10 and _eb_abs_p > 0.05)
            )
            if _law2_p_bad:
                p_ok, cell_res_pct, segs, st_h_out, st_c_out, dp_h_fric_Pa, dp_c_fric_Pa = solve_bvp_parallel(
                    P_h_prof, P_c_prof
                )
                solver_method = "bvp"
                converged = p_ok
                best_Q = sum(s.Q_seg_W for s in segs)
                total_evals += 1
        else:
            converged = True
            if outer and solver_method != "bvp":
                bvp_seed = None
            solver_method = "shooting"
            cell_res_pct = 0.0

            def resid_fn(q_val: float) -> float:
                nonlocal total_evals
                _check_cancel()
                total_evals += 1
                res, *_ = march_profile(q_val, P_h_prof, P_c_prof, True, n_sub=1)
                return res

            prev_Q_hint = best_Q if (outer >= 1 and 0.0 < best_Q < Q_max * 0.9998) else None
            bracket_lo, bracket_hi = 0.0, Q_max * 0.9999
            warm_ok = False
            if prev_Q_hint is not None:
                q_w_lo = max(0.0, prev_Q_hint * 0.88)
                q_w_hi = min(Q_max * 0.9999, prev_Q_hint * 1.12)
                if q_w_hi > q_w_lo + 1e-6:
                    fw_lo = resid_fn(q_w_lo)
                    fw_hi = resid_fn(q_w_hi)
                    if fw_lo <= 0.0 <= fw_hi:
                        bracket_lo, bracket_hi = q_w_lo, q_w_hi
                        f_lo, f_hi = fw_lo, fw_hi
                        warm_ok = True
            if not warm_ok:
                f_lo = resid_fn(0.0)
                f_hi = resid_fn(Q_max * 0.9999)
            if f_lo >= 0.0:
                best_Q = 0.0
            elif f_hi <= 0.0:
                best_Q = Q_max * 0.9999
                converged = False
                warnings.append("传热面积极大，出口逼近热力学夹点极限")
            else:
                try:
                    # Scale xtol strictly to Q_max so micro-flow cases (Q_max ~ 10 W) converge accurately
                    xtol_scaled = max(1e-6, Q_max * min(settings.tolerance, 1e-4) * 0.25)
                    rtol_scaled = min(max(settings.tolerance, 1e-6), 1e-4)
                    best_Q = float(brentq(
                        resid_fn, bracket_lo, bracket_hi,
                        xtol=xtol_scaled,
                        rtol=rtol_scaled,
                        maxiter=max(35, settings.max_iter),
                    ))
                except Exception as exc:
                    converged = False
                    warnings.append(f"逆流迭代求解未完全收敛: {exc}")
                    best_Q = 0.5 * Q_max

            # Clear transient out-of-range bracket probes, then evaluate converged profile.
            # On outer >= 1 with wall-viscosity feedback enabled, polish best_Q with n_sub=2 so
            # wall-T viscosity coupling stays strictly energy-balanced without triggering false BVP fallback (#18).
            eng.consume_fallback_warnings()
            use_n2 = (outer >= 1) and settings.enable_wall_viscosity and converged and (0.0 < best_Q < Q_max * 0.9998)
            if use_n2:
                res2, segs, st_h_out, st_c_out, dp_h_fric_Pa, dp_c_fric_Pa = march_profile(
                    best_Q, P_h_prof, P_c_prof, True, n_sub=2
                )
                if abs(res2) > max(1e-5, abs(st_h_in.h - st_h_out.h) * 2e-4):
                    def resid_fn_n2(q_val: float) -> float:
                        nonlocal total_evals
                        _check_cancel()
                        total_evals += 1
                        r_val, *_ = march_profile(q_val, P_h_prof, P_c_prof, True, n_sub=2)
                        return r_val

                    try:
                        if res2 > 0.0:
                            q_lo2 = max(0.0, best_Q * 0.92)
                            if resid_fn_n2(q_lo2) > 0.0:
                                q_lo2 = 0.0
                            if resid_fn_n2(q_lo2) <= 0.0:
                                best_Q = float(brentq(
                                    resid_fn_n2, q_lo2, best_Q,
                                    xtol=max(1e-6, Q_max * min(settings.tolerance, 1e-4) * 0.25),
                                    rtol=min(max(settings.tolerance, 1e-6), 1e-4),
                                    maxiter=16,
                                ))
                        else:
                            q_hi2 = min(Q_max * 0.9999, best_Q * 1.08)
                            if resid_fn_n2(q_hi2) < 0.0:
                                q_hi2 = Q_max * 0.9999
                            if resid_fn_n2(q_hi2) >= 0.0:
                                best_Q = float(brentq(
                                    resid_fn_n2, best_Q, q_hi2,
                                    xtol=max(1e-6, Q_max * min(settings.tolerance, 1e-4) * 0.25),
                                    rtol=min(max(settings.tolerance, 1e-6), 1e-4),
                                    maxiter=16,
                                ))
                        eng.consume_fallback_warnings()
                        _, segs, st_h_out, st_c_out, dp_h_fric_Pa, dp_c_fric_Pa = march_profile(
                            best_Q, P_h_prof, P_c_prof, True, n_sub=2
                        )
                    except Exception:
                        pass
            else:
                _, segs, st_h_out, st_c_out, dp_h_fric_Pa, dp_c_fric_Pa = march_profile(
                    best_Q, P_h_prof, P_c_prof, True, n_sub=1
                )

            # Auto-fallback to simultaneous coupled linear ε-NTU BVP solver if shooting hit stiff pinch / micro-flow
            _qh_chk = m_h * (st_h_in.h - st_h_out.h)
            _qc_chk = m_c * (st_c_out.h - st_c_in.h)
            _qs_chk = sum(s.Q_seg_W for s in segs)
            _qt_chk = 0.5 * (_qh_chk + _qc_chk) if (_qh_chk > 0 and _qc_chk > 0) else _qs_chk
            _eb_abs_chk = max(abs(_qh_chk - _qc_chk), abs(_qh_chk - _qs_chk), abs(_qc_chk - _qs_chk))
            _eb_chk = (
                100.0 * _eb_abs_chk / max(abs(_qt_chk), 1e-3)
                if abs(_qt_chk) > 1e-3
                else 0.0
            )
            _min_seg_chk = min((s.T_hot_C - s.T_cold_C for s in segs), default=0.0)
            _law2_bad = (
                (st_c_out.T_C > st_h_in.T_C + 0.005)
                or (st_h_out.T_C < st_c_in.T_C - 0.005)
                or (_min_seg_chk < -0.005)
            )
            if (not converged) or (_eb_chk > 0.10 and _eb_abs_chk > 0.05) or _law2_bad:
                bvp_ok, bvp_n_it, cell_res_pct, segs, st_h_out, st_c_out, dp_h_fric_Pa, dp_c_fric_Pa = solve_bvp_counterflow(
                    P_h_prof, P_c_prof, Q_max
                )
                solver_method = "bvp"
                converged = bvp_ok
                best_Q = sum(s.Q_seg_W for s in segs)
                total_evals += bvp_n_it
                bvp_seed = [s.Q_seg_W for s in segs] if bvp_ok else None
                # Remove transient shooting pinch warning if BVP converged cleanly
                if bvp_ok:
                    warnings = [w for w in warnings if "逼近热力学夹点极限" not in w and "逆流迭代求解未完全收敛" not in w]

        # Update axial pressure profile (including inlet port, friction, signed gravity, and momentum)
        # AND refined multi-pass / end-plate / maldistribution factors; stop early once coupled loop converges
        if segs:
            dp_h_port_est, _ = port_pressure_drop_Pa(m_h, st_h_in.rho, st_h_out.rho, plate, n_pass_h_eff, side="hot", nozzle_layout=passes.nozzle_layout)
            dp_c_port_est, _ = port_pressure_drop_Pa(m_c, st_c_in.rho, st_c_out.rho, plate, n_pass_c_eff, side="cold", nozzle_layout=passes.nozzle_layout)
            # Split equal K contributions using local densities; accumulate local gravity & momentum along flow direction
            dp_h_in_port_kPa = dp_h_port_est * st_h_out.rho / (st_h_in.rho + st_h_out.rho) / 1000.0
            dp_c_in_port_kPa = dp_c_port_est * st_c_out.rho / (st_c_in.rho + st_c_out.rho) / 1000.0
            losses_h = measured_losses(op.hot, m_h, plate.hot_channel.A_port_m2,
                                       st_h_in, st_h_out, h_pass_of_seg, "hot")
            losses_c = measured_losses(op.cold, m_c, plate.cold_channel.A_port_m2,
                                       st_c_in, st_c_out, c_pass_of_seg, "cold")
            if losses_h:
                dp_h_in_port_kPa = losses_h["inlet_port"] + losses_h["distribution"]
            if losses_c:
                dp_c_in_port_kPa = losses_c["inlet_port"] + losses_c["distribution"]
            inlet_dh = 0.0
            if loc_hot == "first_cell_face":
                st_h_in_new = _resolve_inlet_state(op.hot, eng, dp_in_port_kPa=dp_h_in_port_kPa)
                inlet_dh = max(inlet_dh, abs(st_h_in_new.h - st_h_in.h))
                st_h_in = st_h_in_new
            if loc_cold == "first_cell_face":
                st_c_in_new = _resolve_inlet_state(op.cold, eng, dp_in_port_kPa=dp_c_in_port_kPa)
                inlet_dh = max(inlet_dh, abs(st_c_in_new.h - st_c_in.h))
                st_c_in = st_c_in_new
            new_P_h: list[float] = [P_h_ch_in] * N
            new_P_c: list[float] = [P_c_ch_in] * N
            profile_valid = True
            prev_fric_h = 0.0
            prev_grav_h = 0.0
            prev_acc_h = 0.0
            turn_h_cum = 0.0
            for idx in range(N):
                if losses_h and idx and h_pass_of_seg[idx] != h_pass_of_seg[idx - 1]:
                    turn_h_cum += losses_h[f"turn_{h_pass_of_seg[idx]}"]
                p_in_face_h = P_h_ch_in - dp_h_in_port_kPa - turn_h_cum - prev_fric_h - prev_grav_h - prev_acc_h
                cur_fric_h = segs[idx].dP_hot_cum_kPa
                cur_grav_h = prev_grav_h + (
                    segs[idx].rho_hot * 9.81 * dz_h[idx] * s_h_seg[idx] / 1000.0
                    if asm.orientation != "horizontal" else 0.0
                )
                cur_acc_h = (
                    (G_h_seg[idx] ** 2) / max(st_h_out.rho if idx == N - 1 else segs[idx].rho_hot, 0.1)
                    - (G_h_seg[0] ** 2) / max(st_h_in.rho, 0.1)
                ) / 1000.0
                p_out_face_h = P_h_ch_in - dp_h_in_port_kPa - turn_h_cum - cur_fric_h - cur_grav_h - cur_acc_h
                p_raw = 0.5 * (p_in_face_h + p_out_face_h)
                profile_valid = profile_valid and math.isfinite(p_out_face_h) and p_out_face_h >= 10.0 and math.isfinite(p_raw) and p_raw >= 10.0
                new_P_h[idx] = max(10.0, p_raw)
                if idx == N - 1:
                    p_h_ch_exit_face = p_out_face_h
                prev_fric_h, prev_grav_h, prev_acc_h = cur_fric_h, cur_grav_h, cur_acc_h

            prev_fric_c = 0.0
            prev_grav_c = 0.0
            prev_acc_c = 0.0
            turn_c_cum = 0.0
            G_c_in_val = G_c_seg[-1] if is_counter else G_c_seg[0]
            c_indices = range(N - 1, -1, -1) if is_counter else range(N)
            for idx in c_indices:
                if losses_c and idx != c_indices[0] and c_pass_of_seg[idx] != c_pass_of_seg[idx - c_indices.step]:
                    turn_c_cum += losses_c[f"turn_{c_pass_of_seg[idx]}"]
                p_in_face_c = P_c_ch_in - dp_c_in_port_kPa - turn_c_cum - prev_fric_c - prev_grav_c - prev_acc_c
                cur_fric_c = segs[idx].dP_cold_cum_kPa
                cur_grav_c = prev_grav_c + (
                    segs[idx].rho_cold * 9.81 * dz_c[idx] * s_c_seg[idx] / 1000.0
                    if asm.orientation != "horizontal" else 0.0
                )
                cur_acc_c = (
                    (G_c_seg[idx] ** 2) / max(st_c_out.rho if idx == (0 if is_counter else N - 1) else segs[idx].rho_cold, 0.1)
                    - (G_c_in_val ** 2) / max(st_c_in.rho, 0.1)
                ) / 1000.0
                p_out_face_c = P_c_ch_in - dp_c_in_port_kPa - turn_c_cum - cur_fric_c - cur_grav_c - cur_acc_c
                p_raw = 0.5 * (p_in_face_c + p_out_face_c)
                profile_valid = profile_valid and math.isfinite(p_out_face_c) and p_out_face_c >= 10.0 and math.isfinite(p_raw) and p_raw >= 10.0
                new_P_c[idx] = max(10.0, p_raw)
                if idx == (0 if is_counter else N - 1):
                    p_c_ch_exit_face = p_out_face_c
                prev_fric_c, prev_grav_c, prev_acc_c = cur_fric_c, cur_grav_c, cur_acc_c

            max_dp_change = max(
                max(abs(a - b) for a, b in zip(new_P_h, P_h_prof)),
                max(abs(a - b) for a, b in zip(new_P_c, P_c_prof)),
            )
            P_h_prof = [0.75 * a + 0.25 * b for a, b in zip(new_P_h, P_h_prof)] if outer >= 1 else new_P_h
            P_c_prof = [0.75 * a + 0.25 * b for a, b in zip(new_P_c, P_c_prof)] if outer >= 1 else new_P_c

            if is_isothermal or streams_reversed:
                if outer >= 1 and max_dp_change < 0.25:
                    pressure_ok = True
                    break
                continue

            U_bare_0 = sum(
                1.0 / (1.0 / max(s.h_hot, 1.0) + R_fixed + 1.0 / max(s.h_cold, 1.0))
                for s in segs
            ) / max(len(segs), 1)
            UA_0 = U_bare_0 * A_total
            Q_0 = max(sum(s.Q_seg_W for s in segs), 1.0)
            C_h_eff = Q_0 / max(st_h_in.T_C - st_h_out.T_C, 0.25) if (st_h_in.phase != "two_phase" and st_h_out.phase != "two_phase") else 1e9
            C_c_eff = Q_0 / max(st_c_out.T_C - st_c_in.T_C, 0.25) if (st_c_in.phase != "two_phase" and st_c_out.phase != "two_phase") else 1e9
            block_ua = None
            if n_pass_h_eff > 1 or n_pass_c_eff > 1:
                # Hot cells are in flow order. Restore cold flow order, then
                # reverse it for counterflow interfaces to align physical z.
                hot_films = [[] for _ in ch_h_list]
                cold_films = [[] for _ in ch_c_list]
                for i, cell in enumerate(segs):
                    hot_films[h_pass_of_seg[i]].append(cell.h_hot)
                    cold_films[c_pass_of_seg[i]].append(cell.h_cold)
                if is_counter:
                    for film in cold_films:
                        film.reverse()
                block_ua = []
                for block in mp_topo.blocks:
                    hot = hot_films[block.hot_pass]
                    cold = cold_films[block.cold_pass]
                    if block.is_counterflow:
                        cold = cold[::-1]
                    block_ua.append(block.n_plates * plate.A_plate_m2 *
                                    axial_mean_u(hot, cold, R_fixed))
                UA_0 = math.fsum(block_ua)
            mp_res = solve_multipass_network_detailed(mp_topo, UA_0, C_h_eff, C_c_eff, block_ua=block_ua)
            F_mp, th_nodes_norm, tc_nodes_norm = mp_res.F_mp, mp_res.T_hot_nodes, mp_res.T_cold_nodes
            mp_net_converged = mp_res.converged
            mp_network_converged = mp_res.network_converged
            mp_inversion_ok = mp_res.equiv_inversion_ok
            mp_failure_reason = mp_res.failure_reason
            ntu_0 = UA_0 / max(min(C_h_eff, C_c_eff), 10.0)
            end_plate_fac = end_plate_correction_factor(asm.n_thermal_plates, ntu_0)
            rho_h_0 = sum(s.rho_hot for s in segs) / max(len(segs), 1)
            rho_c_0 = sum(s.rho_cold for s in segs) / max(len(segs), 1)
            mal_h_0 = analyze_bassiouny_martin_maldistribution(
                n_ch_h_pass, A_ch_h, plate.hot_channel.A_port_m2, dp_h_fric_Pa, G_h, rho_h_0,
                nozzle_layout=passes.nozzle_layout, ntu_side=ntu_0,
            )
            mal_c_0 = analyze_bassiouny_martin_maldistribution(
                n_ch_c_pass, A_ch_c, plate.cold_channel.A_port_m2, dp_c_fric_Pa, G_c, rho_c_0,
                nozzle_layout=passes.nozzle_layout, ntu_side=ntu_0,
            )
            eta_maldist_active = min(mal_h_0.thermal_factor, mal_c_0.thermal_factor)
            # Map the network conductance back onto the 1-D reference mesh.
            ua_ratio = UA_0 / (U_bare_0 * A_total) if block_ua is not None else 1.
            new_F_eff = F_mp * ua_ratio * end_plate_fac * eta_maldist_active
            dF_eff = abs(new_F_eff - F_eff_active)
            # Secant step for sign-changing fixed-point residuals. Keep
            # testing the undamped residual, even on a very small step.
            delta = new_F_eff - F_eff_active
            if delta * last_delta < 0:
                F_eff_active += delta * abs(last_delta) / (abs(delta) + abs(last_delta))
            else:
                F_eff_active = new_F_eff
            last_delta = delta

            profile = [(s.T_hot_C, s.T_cold_C, s.T_wall_hot_C, s.T_wall_cold_C,
                        s.Q_seg_W / m_h, s.Q_seg_W / m_c) for s in segs]
            if previous_profile is not None:
                # Scale K and J/kg separately. Monitor changes in both
                # sensible temperature and latent enthalpy increments.
                profile_residual = max(
                    abs(a - b) / scale
                    for old, new in zip(previous_profile, profile)
                    for a, b, scale in zip(old, new, (.05, .05, .05, .05, 50., 50.))
                )
            previous_profile = profile
            if outer >= 1 and max_dp_change < 0.25 and dF_eff < 1e-3 and profile_residual < 1 and inlet_dh < 5.0:
                pressure_ok = True
                if mp_net_converged or (mp_network_converged and not mp_inversion_ok):
                    break

    if not pressure_ok:
        warnings.append(f"压力或换热修正未闭合，末次压力残差 {max_dp_change:.4g} kPa")
    if not mp_net_converged:
        warnings.append(
            mp_failure_reason
            or "多流程等效网络反演未完全收敛或超出单程并流理论极限，请谨慎复核该多流程布置"
        )

    # 3. Final KPIs, universal independent energy balance audit, pressure drop breakdown, and 3-zone stats
    Q_h = m_h * (st_h_in.h - st_h_out.h)
    Q_c = m_c * (st_c_out.h - st_c_in.h)
    Q_seg_sum = sum(s.Q_seg_W for s in segs)
    err_W = max(abs(Q_h - Q_c), abs(Q_h - Q_seg_sum), abs(Q_c - Q_seg_sum))
    scale_W = max(abs(Q_h), abs(Q_c), abs(Q_seg_sum))
    if is_isothermal or streams_reversed:
        Q_total = 0.0
    elif Q_h > 0.0 and Q_c > 0.0:
        Q_total = 0.5 * (Q_h + Q_c)
    else:
        Q_total = max(0.0, Q_seg_sum)
    # Universal absolute + relative energy conservation check (never zeroed for small positive dT)
    energy_ok = err_W <= (0.5 + 0.01 * scale_W)
    if is_isothermal or streams_reversed:
        # Relative % is undefined at zero heat duty; report 0% when absolute Watt balance holds (P2-1)
        eb_err = 0.0 if energy_ok else 100.0
    else:
        eb_err = (100.0 * err_W / scale_W) if scale_W > 1e-6 else (0.0 if err_W <= 1e-6 else 100.0)

    # Enforce strict convergence & 2nd-law thermodynamics audit (covers BOTH counter-flow and parallel-flow + internal min dT)
    min_seg_dT = min((s.T_hot_C - s.T_cold_C for s in segs), default=0.0)
    if dT_inlet > 1e-6:
        if is_counter:
            second_law_bad = (
                st_c_out.T_C > st_h_in.T_C + 0.005
                or st_h_out.T_C < st_c_in.T_C - 0.005
                or min_seg_dT < -0.005
            )
        else:
            second_law_bad = (
                st_c_out.T_C > st_h_out.T_C + 0.005
                or st_c_out.T_C > st_h_in.T_C + 0.005
                or st_h_out.T_C < st_c_in.T_C - 0.005
                or min_seg_dT < -0.005
            )
    else:
        second_law_bad = streams_reversed
    if (not energy_ok) or second_law_bad:
        converged = False

    # Port, distributor, acceleration, gravity pressure drops
    dp_h_port_Pa, v_port_h = port_pressure_drop_Pa(m_h, st_h_in.rho, st_h_out.rho, plate, n_pass_h_eff, side="hot", nozzle_layout=passes.nozzle_layout)
    dp_c_port_Pa, v_port_c = port_pressure_drop_Pa(m_c, st_c_in.rho, st_c_out.rho, plate, n_pass_c_eff, side="cold", nozzle_layout=passes.nozzle_layout)

    # Momentum / acceleration dP accounting for unequal first/last pass channel counts (G_out^2/rho_out - G_in^2/rho_in)
    G_h_in_p, G_h_out_p = G_h_seg[0], G_h_seg[-1]
    G_c_in_p = G_c_seg[-1] if is_counter else G_c_seg[0]
    G_c_out_p = G_c_seg[0] if is_counter else G_c_seg[-1]
    dp_h_acc_Pa = acceleration_pressure_drop_Pa(G_h_in_p, st_h_in.rho, st_h_out.rho, G_out_kg_m2s=G_h_out_p)
    dp_c_acc_Pa = acceleration_pressure_drop_Pa(G_c_in_p, st_c_in.rho, st_c_out.rho, G_out_kg_m2s=G_c_out_p)

    # Vertical static gravity head integrated per pass with alternating return direction (even passes cancel at const rho)
    rho_h_mean = sum(s.rho_hot for s in segs) / max(len(segs), 1) if segs else 0.5 * (st_h_in.rho + st_h_out.rho)
    rho_c_mean = sum(s.rho_cold for s in segs) / max(len(segs), 1) if segs else 0.5 * (st_c_in.rho + st_c_out.rho)
    if asm.orientation == "horizontal":
        dp_h_grav_Pa = 0.0
        dp_c_grav_Pa = 0.0
    elif segs:
        dp_h_grav_Pa = sum(segs[idx].rho_hot * 9.81 * dz_h[idx] * s_h_seg[idx] for idx in range(N))
        dp_c_grav_Pa = sum(segs[idx].rho_cold * 9.81 * dz_c[idx] * s_c_seg[idx] for idx in range(N))
    else:
        dp_h_grav_Pa = gravity_pressure_drop_Pa(rho_h_mean, L_flow_m, flow_upward=(flow_info["hot_flow_dir"] == "up")) if (n_pass_h_eff % 2 == 1) else 0.0
        dp_c_grav_Pa = gravity_pressure_drop_Pa(rho_c_mean, L_flow_m, flow_upward=(flow_info["cold_flow_dir"] == "up")) if (n_pass_c_eff % 2 == 1) else 0.0

    dp_hot = PressureDropBreakdown(
        friction_kPa=dp_h_fric_Pa / 1000.0,
        port_kPa=sum(losses_h.values()) if losses_h else dp_h_port_Pa / 1000.0,
        local_losses_kPa=losses_h,
        distributor_kPa=max(0.0, float(op.hot.dP_distributor_kPa)),
        accel_kPa=dp_h_acc_Pa / 1000.0,
        gravity_kPa=dp_h_grav_Pa / 1000.0,
    )
    dp_cold = PressureDropBreakdown(
        friction_kPa=dp_c_fric_Pa / 1000.0,
        port_kPa=sum(losses_c.values()) if losses_c else dp_c_port_Pa / 1000.0,
        local_losses_kPa=losses_c,
        distributor_kPa=max(0.0, float(op.cold.dP_distributor_kPa)),
        accel_kPa=dp_c_acc_Pa / 1000.0,
        gravity_kPa=dp_c_grav_Pa / 1000.0,
    )

    # Terminal LMTD (for reference; true segmented driving force uses local dT)
    if is_counter:
        dT1 = st_h_in.T_C - st_c_out.T_C
        dT2 = st_h_out.T_C - st_c_in.T_C
    else:
        dT1 = st_h_in.T_C - st_c_in.T_C
        dT2 = st_h_out.T_C - st_c_out.T_C
    if dT1 > 1e-4 and dT2 > 1e-4:
        if abs(dT1 - dT2) < 1e-3:
            lmtd = 0.5 * (dT1 + dT2)
        else:
            lmtd = (dT1 - dT2) / math.log(dT1 / dT2)
    else:
        lmtd = max(0.01, sum(max(0.0, s.T_hot_C - s.T_cold_C) for s in segs) / max(len(segs), 1))

    U_avg = sum(s.U for s in segs) / max(len(segs), 1)
    # Clean U (without fouling resistance) & overdesign / fouling surface margin
    U_clean = (
        sum(F_eff_active / (1.0 / max(s.h_hot, 1.0) + R_wall + 1.0 / max(s.h_cold, 1.0)) for s in segs) / max(len(segs), 1)
        if segs else U_avg
    )
    fouling_margin_pct = 100.0 * (U_clean / max(U_avg, 1.0) - 1.0)
    A_clean_req = Q_total / max(U_clean * max(lmtd, 0.05), 1.0) if Q_total > 0 else 0.0
    overdesign_clean_pct = 100.0 * (A_total / max(A_clean_req, 1e-6) - 1.0) if A_clean_req > 1e-6 else 0.0

    # Per-side local wall surface temperatures & freeze-risk diagnostics
    T_wall_hot_min = min((s.T_wall_hot_C for s in segs), default=st_h_in.T_C)
    T_wall_cold_min = min((s.T_wall_cold_C for s in segs), default=st_c_in.T_C)
    T_wall_min = min(T_wall_hot_min, T_wall_cold_min)
    T_wall_max = max((max(s.T_wall_hot_C, s.T_wall_cold_C) for s in segs), default=max(st_h_in.T_C, st_c_in.T_C))
    T_frz_h = eng.freezing_point_C(op.hot.fluid_id)
    T_frz_c = eng.freezing_point_C(op.cold.fluid_id)
    frz_m_h = (T_wall_hot_min - T_frz_h) if T_frz_h is not None else None
    frz_m_c = (T_wall_cold_min - T_frz_c) if T_frz_c is not None else None

    # Hold-up volumes (L), exact density-integrated fluid/refrigerant charge (kg), dry/wet weight (kg)
    pack_m = asm.n_thermal_plates * asm.plate_pitch_mm(plate.b_mm, plate.delta, plate.b_cold_mm if plate.asymmetric else None) * 1e-3
    vol_ch_h_m3 = asm.n_channels_hot * plate.hot_channel.active_volume_ml * 1e-6
    vol_ch_c_m3 = asm.n_channels_cold * plate.cold_channel.active_volume_ml * 1e-6
    vol_port_h_m3 = 2.0 * plate.hot_channel.A_port_m2 * pack_m * 0.5
    vol_port_c_m3 = 2.0 * plate.cold_channel.A_port_m2 * pack_m * 0.5
    vol_h_L = (vol_ch_h_m3 + vol_port_h_m3) * 1000.0
    vol_c_L = (vol_ch_c_m3 + vol_port_c_m3) * 1000.0
    def channel_mass(side, spec, indices, channels, dz, area):
        total = 0.
        for i, cell in enumerate(segs):
            rho = getattr(cell, "rho_" + side)
            x = getattr(cell, "x_" + side)
            if spec.inventory_model == "zivi" and 0 < x < 1:
                sat = eng.saturation_P(spec.fluid_id, getattr(cell, "P_" + side + "_kPa"))
                rho = inventory_density(x, sat.rho_l, sat.rho_g, "zivi")
            total += rho * channels[indices[i]] * dz[i] * area
        return total

    charge_h_kg = channel_mass("hot", op.hot, h_pass_of_seg, ch_h_list, dz_h, A_ch_h) + 0.5 * (st_h_in.rho + st_h_out.rho) * vol_port_h_m3
    charge_c_kg = channel_mass("cold", op.cold, c_pass_of_seg, ch_c_list, dz_c, A_ch_c) + 0.5 * (st_c_in.rho + st_c_out.rho) * vol_port_c_m3
    wt_dry_kg = estimate_dry_weight_kg(plate, asm)
    wt_wet_kg = wt_dry_kg + charge_h_kg + charge_c_kg

    h_h_avg = sum(s.h_hot for s in segs) / max(len(segs), 1)
    h_c_avg = sum(s.h_cold for s in segs) / max(len(segs), 1)
    Re_h_avg = sum(s.Re_hot for s in segs) / max(len(segs), 1)
    Re_c_avg = sum(s.Re_cold for s in segs) / max(len(segs), 1)

    eff = max(0.0, min(1.0, Q_total / max(Q_max, 1.0)))
    C_min_approx = Q_max / max(st_h_in.T_C - st_c_in.T_C, 0.1)
    ntu = (U_avg * A_total) / max(C_min_approx, 1.0)

    # Bassiouny-Martin (1984) full channel-by-channel flow maldistribution & thermal penalty
    mal_h = analyze_bassiouny_martin_maldistribution(
        n_ch_h_pass, A_ch_h, plate.hot_channel.A_port_m2, dp_h_fric_Pa, G_h, rho_h_mean,
        nozzle_layout=passes.nozzle_layout, ntu_side=ntu,
    )
    mal_c = analyze_bassiouny_martin_maldistribution(
        n_ch_c_pass, A_ch_c, plate.cold_channel.A_port_m2, dp_c_fric_Pa, G_c, rho_c_mean,
        nozzle_layout=passes.nozzle_layout, ntu_side=ntu,
    )
    m2_h, fr_h = mal_h.m2, mal_h.flow_ratio_max_min
    m2_c, fr_c = mal_c.m2, mal_c.flow_ratio_max_min
    maldist_penalty_pct = max(mal_h.thermal_penalty_pct, mal_c.thermal_penalty_pct)

    # Pass-by-pass intermediate temperature nodes (mapped from normalized network nodes to °C)
    dT_span = st_h_in.T_C - st_c_in.T_C
    pass_T_h = [st_c_in.T_C + dT_span * tn for tn in th_nodes_norm] if len(th_nodes_norm) > 2 else [st_h_in.T_C, st_h_out.T_C]
    pass_T_c = [st_c_in.T_C + dT_span * tn for tn in tc_nodes_norm] if len(tc_nodes_norm) > 2 else [st_c_in.T_C, st_c_out.T_C]

    # Thermal resistance breakdown, wall shear stress tau_w, port rho*v^2, and two-phase regime diagnostics
    res_breakdown = compute_resistance_breakdown(h_h_avg, h_c_avg, R_wall, op.hot.R_fouling, op.cold.R_fouling)
    mech_diag = compute_mechanical_hydraulics(
        dp_h_fric_Pa, dp_c_fric_Pa,
        plate.hot_channel.De_mm * 1e-3, plate.cold_channel.De_mm * 1e-3,
        n_pass_h_eff * L_flow_m, n_pass_c_eff * L_flow_m,
        0.5 * (st_h_in.rho + st_h_out.rho), v_port_h,
        0.5 * (st_c_in.rho + st_c_out.rho), v_port_c,
        st_h_in.phase, st_c_in.phase,
    )

    hot_tp_samples: list[tuple[float, float, float, Optional[SaturationState]]] = []
    cold_tp_samples: list[tuple[float, float, float, Optional[SaturationState]]] = []
    for s in segs:
        if s.phase_hot == "two_phase":
            sat_s = sat_cache.get((op.hot.fluid_id, round(s.P_hot_kPa, 1)))
            hot_tp_samples.append((s.x_hot, s.q_flux_kW_m2 * 1000.0, s.Re_hot, sat_s))
        if s.phase_cold == "two_phase":
            sat_s = sat_cache.get((op.cold.fluid_id, round(s.P_cold_kPa, 1)))
            cold_tp_samples.append((s.x_cold, s.q_flux_kW_m2 * 1000.0, s.Re_cold, sat_s))

    # Check only final two-phase cells, not discarded BVP trials.
    film_comparison = {}
    longo_boiling = {}
    domain_notes = []
    for side, label, spec, samples in (
        ("hot", "热侧", op.hot, hot_tp_samples), ("cold", "冷侧", op.cold, cold_tp_samples)
    ):
        if not samples or spec.phase_mode == "single_phase" or op.duty_mode == "liquid_liquid":
            continue
        evap = spec.phase_mode == "evap" or (spec.phase_mode != "cond" and side == "cold")
        dp_corr = two_phase_dp_for_regime(settings.tp_dp_corr, evap)
        htc = (settings.evap_corr or "Amalfi2016").strip() if evap else (settings.cond_corr or "").strip()
        check_boiling = (htc == "Longo2015" and spec.fluid_id.strip().lower() in ("r1234zee", "r1234ze(e)"))
        check_amalfi = htc == "Amalfi2016" or dp_corr == "Amalfi2016DP"
        compare = htc in (BOILING if evap else CONDENSING)
        if compare or (evap and (check_amalfi or check_boiling)):
            cg = plate.side_geometry(side)
            beta = flow_angle(plate, cg)
            fluxes = G_h_seg if side == "hot" else G_c_seg
            local = [(g, seg) for g, seg in zip(fluxes, segs, strict=True)
                     if getattr(seg, "phase_" + side) == "two_phase"]
            cells = [(g, x, q, sat) for (g, _), (x, q, _, sat) in zip(local, samples, strict=True)]
            if compare:
                replay = ((g, x, abs(q), sat,
                           abs(getattr(seg, f"T_{side}_C") - getattr(seg, f"T_wall_{side}_C")))
                          for (g, x, q, sat), (_, seg) in zip(cells, local, strict=True))
                try:
                    film_comparison[side] = compare_films(htc, plate, settings, side, replay)
                except (ValueError, ArithmeticError) as exc:
                    film_comparison[side] = FilmComparison(htc, f"公式对照不可用（{exc}）")
                if htc.startswith("HanLeeKim") and not 45 <= beta <= 70:
                    mode = "蒸发" if evap else "冷凝"
                    warnings.append(f"{label}{mode} Han-Lee-Kim 主流轴角 {beta:.1f}° 超出程序对照范围 "
                                    "45°~70°，工程版使用角度限幅或软板外推")
                if htc == "HanLeeKim2003":
                    notes = ["Han 蒸发对照采用二次文献转录，角度基准待原文核实"]
                    if spec.fluid_id.upper() not in ("R410A", "R22"):
                        notes.append(f"{spec.fluid_id} 超出 R410A/R22 实验工质")
                    for key, values, lo, hi in (
                        ("G [kg/(m²·s)]", (g for g, *_ in cells), 13, 34),
                        ("x", (x for _, x, _, _ in cells), .15, .9),
                        ("q [kW/m²]", (abs(q)/1000 for _, _, q, _ in cells), 2.5, 8.5),
                    ):
                        count = sum(not lo <= v <= hi for v in values)
                        if count:
                            notes.append(f"{key} 有 {count} 段超出 {lo}~{hi}")
                    warnings.append(label + " " + "；".join(notes))
                elif htc == "YanLioLin1999" and (spec.fluid_id.upper() != "R134A" or abs(beta - 60) > 1e-6):
                    warnings.append(f"{label} Yan 冷凝参考板型为 R134a、60°，当前为 {spec.fluid_id}、{beta:g}°")
            if evap and check_amalfi:
                notes = extrapolation_notes(cells, diameter_mm("Amalfi2016", cg) * 1e-3, beta,
                                            heat=htc == "Amalfi2016", friction=dp_corr == "Amalfi2016DP")
                warnings.extend(label + " " + note for note in notes)
            if check_boiling:
                try:
                    longo_boiling[side] = compare_r1234ze_boiling(plate, settings, side, cells)
                except (ImportError, RuntimeError, ValueError, ArithmeticError) as exc:
                    longo_boiling[side] = BoilingComparison(f"蒸发敏感性对照不可用（{exc}）")
        if not evap and htc in CONDENSATION_CORES:
            cg = plate.side_geometry(side)
            beta = flow_angle(plate, cg)
            note = f"{label} {htc} 冷凝公式对照，仅供诊断，不用于选型。两相冷凝换热未施加标定、含油修正或端点平滑，压降独立计算"
            if plate.thermal_mixing:
                note += "。混装板采用等效角"
            if htc == "HanLeeKimCond2003Core" and not 45 <= beta <= 70:
                note += f"。主流轴角 {beta:g}° 超出 45°~70°"
            if htc == "YanLioLin1999Core":
                note += f"。参考板型为 R134a、60°，当前为 {spec.fluid_id}、{beta:g}°"
            domain_notes.append(note)
        elif not evap and htc in ("HanLeeKimCond2003", "YanLioLin1999"):
            cg = plate.side_geometry(side)
            beta = flow_angle(plate, cg)
            detail = (f"旧版幂律角为 {90 - max(45., min(70., beta)):g}°，式 21–22 对照角为 {beta:g}°"
                      if htc == "HanLeeKimCond2003" else "含额外角度因子")
            warnings.append(f"{label} {htc} 为工程版，{detail}，含单相和膜状冷凝下限，建议用公式对照复核")
        issues = {surface_tension_issue(sat, htc, dp_corr) if sat else "两相段饱和物性不可用"
                  for _, _, _, sat in samples}
        domain_notes.extend(label + " " + note for note in sorted(issues) if note)
    warnings.extend(domain_notes)
    is_evap_h = (op.hot.phase_mode == "evap")
    is_evap_c = (op.cold.phase_mode != "cond")
    regime_h = analyze_two_phase_regime(
        is_evap_h, plate.hot_channel.De_mm * 1e-3, G_h, hot_tp_samples,
        dryout_blend=bool(settings.evap_dryout_blend),
        dryout_onset=float(settings.evap_dryout_onset),
    )
    regime_c = analyze_two_phase_regime(
        is_evap_c, plate.cold_channel.De_mm * 1e-3, G_c, cold_tp_samples,
        dryout_blend=bool(settings.evap_dryout_blend),
        dryout_onset=float(settings.evap_dryout_onset),
    )

    def _summarize_zones(is_hot: bool) -> ZoneSummary:
        zs = ZoneSummary()
        if not segs:
            return zs
        n_sub = n_tp = n_sup = 0
        for s in segs:
            ph = s.phase_hot if is_hot else s.phase_cold
            qk = s.Q_seg_W / 1000.0
            if ph == "two_phase":
                n_tp += 1
                zs.two_phase_Q_kW += qk
            elif ph in ("vapor", "supercritical"):
                n_sup += 1
                zs.superheated_Q_kW += qk
            else:
                n_sub += 1
                zs.subcooled_Q_kW += qk
        tot = float(len(segs))
        zs.subcooled_area_pct = 100.0 * n_sub / tot
        zs.two_phase_area_pct = 100.0 * n_tp / tot
        zs.superheated_area_pct = 100.0 * n_sup / tot
        return zs

    # Surface any REFPROP -> CoolProp fallback warnings explicitly
    warnings.extend(eng.consume_fallback_warnings())

    # Design pressure / temperature & material / gasket / braze limit checks (check BOTH inlet & outlet pressures!)
    p_h_out_kPa = max(10.0, op.hot.P_in_kPa - dp_hot.total_kPa)
    p_c_out_kPa = max(10.0, op.cold.P_in_kPa - dp_cold.total_kPa)
    p_max_MPa = max(op.hot.P_in_kPa, p_h_out_kPa, op.cold.P_in_kPa, p_c_out_kPa) / 1000.0
    if p_max_MPa > asm.P_design_MPa:
        warnings.append(f"运行压力 {p_max_MPa:.2f} MPa 超过整机设计压力 {asm.P_design_MPa:.2f} MPa")
    t_max_op = max(st_h_in.T_C, st_c_in.T_C, st_h_out.T_C, st_c_out.T_C, T_wall_max)
    if t_max_op > asm.T_design_C:
        warnings.append(f"最高运行温度 {t_max_op:.1f}°C 超过整机设计温度 {asm.T_design_C:.1f}°C")
    mat_tmax = PLATE_MATERIALS.get(plate.material, (16.3, 7980.0, 400.0))[2]
    if t_max_op > mat_tmax:
        warnings.append(f"运行温度 {t_max_op:.1f}°C 超过板片材料 {plate.material} 推荐上限 {mat_tmax:.0f}°C")
    if asm.is_brazed:
        brz_tmax = BRAZE_MAX_TEMP_C.get(asm.braze_filler, 225.0)
        if t_max_op > brz_tmax:
            warnings.append(f"运行温度 {t_max_op:.1f}°C 超过钎料 {asm.braze_filler} 推荐上限 {brz_tmax:.0f}°C")
    else:
        gsk_tmax = GASKET_MAX_TEMP_C.get(asm.gasket_material, 150.0)
        if t_max_op > gsk_tmax:
            warnings.append(f"运行温度 {t_max_op:.1f}°C 超过垫片 {asm.gasket_material} 推荐上限 {gsk_tmax:.0f}°C")

    estimated_blend = any(
        spec.fluid_id.strip().upper().removesuffix(".MIX") == "R515B" for spec in (op.hot, op.cold)
    ) and eng.refprop_available and not (
        Path(eng.refprop_dir) / "MIXTURES" / "R515B.MIX"
    ).is_file()
    if estimated_blend:
        warnings.append("R515B 未安装专用 MIX，使用二元组分估算，禁止自动选型")
    if second_law_bad:
        warnings.append(
            f"热力学第二定律校核异常（T_h_out={st_h_out.T_C:.2f}°C, T_c_out={st_c_out.T_C:.2f}°C, minΔT={min_seg_dT:.3f} K），求解未收敛，建议增加分段数 N 或核对流量"
        )
    elif not converged and solver_method == "bvp":
        warnings.append(
            f"联立边值求解器未达到目标残差（单元残差 {cell_res_pct:.2f}%），建议适当增大分段数 N（如 ≥20）后重新校核"
        )
    if not energy_ok:
        warnings.append(
            f"独立焓差与分段积分能量平衡偏差 {eb_err:.2f}%（残差 {err_W:.2f} W）偏大（已标记未收敛），建议增加轴向分段数 N"
        )

    # Engineering warnings (dP_allow is evaluated against core plate hydraulic dP: friction + port)
    if dp_hot.hydraulic_kPa > op.hot.dP_allow_kPa:
        warnings.append(f"热侧本体水力压降（摩擦+角孔）{dp_hot.hydraulic_kPa:.2f} kPa 超过允许值 {op.hot.dP_allow_kPa:.1f} kPa")
    elif dp_hot.distributor_kPa > 0.0 and dp_hot.with_distributor_kPa > op.hot.dP_allow_kPa:
        warnings.append(f"提示：热侧本体压降达标（{dp_hot.hydraulic_kPa:.2f} kPa），但含分液器压降 {dp_hot.with_distributor_kPa:.2f} kPa 超过允许参考值 {op.hot.dP_allow_kPa:.1f} kPa")
    if dp_cold.hydraulic_kPa > op.cold.dP_allow_kPa:
        warnings.append(f"冷侧本体水力压降（摩擦+角孔）{dp_cold.hydraulic_kPa:.2f} kPa 超过允许值 {op.cold.dP_allow_kPa:.1f} kPa")
    elif dp_cold.distributor_kPa > 0.0 and dp_cold.with_distributor_kPa > op.cold.dP_allow_kPa:
        warnings.append(f"提示：冷侧本体压降达标（{dp_cold.hydraulic_kPa:.2f} kPa），但含分液器压降 {dp_cold.with_distributor_kPa:.2f} kPa 超过允许参考值 {op.cold.dP_allow_kPa:.1f} kPa")
    if v_port_h > 6.0 and st_h_in.phase == "liquid":
        warnings.append(f"热侧角孔液相流速 {v_port_h:.2f} m/s 偏高（建议 < 5~6 m/s）")
    if v_port_c > 6.0 and st_c_in.phase == "liquid":
        warnings.append(f"冷侧角孔液相流速 {v_port_c:.2f} m/s 偏高（建议 < 5~6 m/s）")
    if frz_m_h is not None and frz_m_h < 0.0:
        warnings.append(f"严重结冰告警：热侧最低壁温 {T_wall_hot_min:.2f}°C 低于热侧冰点 {T_frz_h:.2f}°C（裕度 {frz_m_h:.2f} K）")
    elif frz_m_h is not None and frz_m_h < 2.0:
        warnings.append(f"热侧防冻预警：热侧最低壁温 {T_wall_hot_min:.2f}°C 接近冰点 {T_frz_h:.2f}°C（裕度仅 {frz_m_h:.2f} K）")
    if frz_m_c is not None and frz_m_c < 0.0:
        warnings.append(f"严重结冰告警：冷侧最低壁温 {T_wall_cold_min:.2f}°C 低于冷侧冰点 {T_frz_c:.2f}°C（裕度 {frz_m_c:.2f} K）")
    elif frz_m_c is not None and frz_m_c < 2.0:
        warnings.append(f"冷侧防冻预警：冷侧最低壁温 {T_wall_cold_min:.2f}°C 接近冰点 {T_frz_c:.2f}°C（裕度仅 {frz_m_c:.2f} K）")
    # Maldistribution warning aligned with actual Bassiouny-Martin flow-ratio & thermal penalty
    if fr_h >= 1.35 or mal_h.thermal_penalty_pct >= 1.0:
        warnings.append(f"热侧流道偏流较显著 (m²={m2_h:.2f}，流速比 {fr_h:.2f}x，传热衰减 {mal_h.thermal_penalty_pct:.2f}%)，建议增大角孔或增加流程")
    if fr_c >= 1.35 or mal_c.thermal_penalty_pct >= 1.0:
        warnings.append(f"冷侧流道偏流较显著 (m²={m2_c:.2f}，流速比 {fr_c:.2f}x，传热衰减 {mal_c.thermal_penalty_pct:.2f}%)，建议增大角孔或增加流程")
    # Wall shear stress anti-fouling & TEMA port rho*v^2 erosion checks
    if st_h_in.phase == "liquid" and op.hot.R_fouling > 0 and mech_diag.wall_shear_hot_Pa < 10.0:
        warnings.append(f"热侧壁面剪切应力 τ_w={mech_diag.wall_shear_hot_Pa:.1f} Pa 偏低（建议 ≥20 Pa 以抑制结垢）")
    if st_c_in.phase == "liquid" and op.cold.R_fouling > 0 and mech_diag.wall_shear_cold_Pa < 10.0:
        warnings.append(f"冷侧壁面剪切应力 τ_w={mech_diag.wall_shear_cold_Pa:.1f} Pa 偏低（建议 ≥20 Pa 以抑制结垢）")
    lim_rv2_h = 15000.0 if st_h_in.phase == "two_phase" else 50000.0
    lim_rv2_c = 15000.0 if st_c_in.phase == "two_phase" else 50000.0
    if mech_diag.port_rho_v2_hot_Pa > lim_rv2_h:
        warnings.append(f"热侧角孔动能 ρv²={mech_diag.port_rho_v2_hot_Pa/1000.0:.1f} kPa 超过 TEMA 防冲刷限值 ({lim_rv2_h/1000.0:.0f} kPa)")
    if mech_diag.port_rho_v2_cold_Pa > lim_rv2_c:
        warnings.append(f"冷侧角孔动能 ρv²={mech_diag.port_rho_v2_cold_Pa/1000.0:.1f} kPa 超过 TEMA 防冲刷限值 ({lim_rv2_c/1000.0:.0f} kPa)")
    if regime_h.dryout_risk:
        warnings.append(f"热侧{regime_h.dryout_note}")
    if regime_c.dryout_risk:
        warnings.append(f"冷侧{regime_c.dryout_note}")
    zh_sum = _summarize_zones(True)
    zc_sum = _summarize_zones(False)
    if op.duty_mode != "liquid_liquid":
        for label, spec, zones, default_evap in (
            ("热侧", op.hot, zh_sum, False), ("冷侧", op.cold, zc_sum, True)
        ):
            evaporating = spec.phase_mode == "evap" or (spec.phase_mode not in ("cond", "single_phase") and default_evap)
            if not (evaporating and zones.two_phase_area_pct > 0):
                continue
            if (settings.evap_corr or "").strip() == "Longo2015":
                note = longo_reference_note(spec.fluid_id, h0_mode=settings.longo_h0_mode)
                if note:
                    warnings.append(label + note)
                if settings.longo_evap_area_basis == "projected":
                    warnings.append(
                        f"{label} Longo2015 已启用投影面积口径（q_proj=q_plate·r、h_plate=h_proj/r，r={area_ratio(plate):.4f}，保持 Q 与 hA 守恒；属模型面积口径对照假设）"
                    )
            if not settings.evap_dryout_blend:
                warnings.append(
                    f"{label}蒸发已关闭高干度向汽相对流线性过渡（仍保留干度限幅与 x→1 端点线性过渡，属数值假设而非原文献纯公式）"
                )
            elif abs(float(settings.evap_dryout_onset) - 0.88) > 1e-6:
                warnings.append(
                    f"{label}蒸发高干度数值过渡起始干度设为 x={float(settings.evap_dryout_onset):.2f}（非默认 0.88，属数值敏感性假设，未经板型干涸实测标定）"
                )
    is_tp_case = (zh_sum.two_phase_area_pct > 0.0) or (zc_sum.two_phase_area_pct > 0.0)
    if op.duty_mode == "evaporator" and zc_sum.two_phase_area_pct <= 0.0:
        warnings.append("当前工况类型为「蒸发器」，但冷侧未进入两相沸腾区，请核对冷侧工质、蒸发压力或进口状态")
    if op.duty_mode == "condenser" and zh_sum.two_phase_area_pct <= 0.0:
        warnings.append("当前工况类型为「冷凝器」，但热侧未进入两相冷凝区，请核对热侧工质、冷凝压力或进口温度")
    # Final property-domain & achievable outlet pressure audit + true nozzle-outlet HP flash (P1-3)
    bad_cells = [i + 1 for i, cell in enumerate(segs) if not cell.valid_domain]
    prop_domain_ok = not bad_cells and profile_valid
    if not profile_valid:
        warnings.append("内部绝压低于 10 kPa 或无效，压力限幅结果不可用于设计")
    if bad_cells:
        warnings.append(f"内部物性域越界，分段 {bad_cells}")

    raw_p_h_out = op.hot.P_in_kPa - dp_hot.total_kPa
    raw_p_c_out = op.cold.P_in_kPa - dp_cold.total_kPa
    p_h_out_nozzle = max(10.0, raw_p_h_out)
    p_c_out_nozzle = max(10.0, raw_p_c_out)
    if raw_p_h_out < 10.0:
        prop_domain_ok = False
        warnings.append(
            f"压力不可实现告警：热侧进口绝压 {op.hot.P_in_kPa:.1f} kPa 小于总压降 {dp_hot.total_kPa:.1f} kPa（出口压力 {raw_p_h_out:.1f} kPa < 10 kPa）"
        )
    if raw_p_c_out < 10.0:
        prop_domain_ok = False
        warnings.append(
            f"压力不可实现告警：冷侧进口绝压 {op.cold.P_in_kPa:.1f} kPa 小于总压降 {dp_cold.total_kPa:.1f} kPa（出口压力 {raw_p_c_out:.1f} kPa < 10 kPa）"
        )

    # Evaluate true isenthalpic channel-exit face states AND nozzle-outlet states so each reported
    # (P, T, h, x, phase) tuple is one exact thermodynamic state point (P1-3, R6-08).
    st_h_ch_out = st_h_out
    st_c_ch_out = st_c_out
    if math.isfinite(p_h_ch_exit_face) and p_h_ch_exit_face >= 10.0 and math.isfinite(st_h_out.h):
        try:
            st_h_ch_out = eng.state_HP(op.hot.fluid_id, st_h_out.h, p_h_ch_exit_face)
        except Exception:
            pass
    if math.isfinite(p_c_ch_exit_face) and p_c_ch_exit_face >= 10.0 and math.isfinite(st_c_out.h):
        try:
            st_c_ch_out = eng.state_HP(op.cold.fluid_id, st_c_out.h, p_c_ch_exit_face)
        except Exception:
            pass

    # One-way diagnostic on the final profile. No trial states or nozzle qualities.
    longo_comparison = {}
    if (settings.cond_corr or "LongoCond2015").strip() == "LongoCond2015" and op.duty_mode != "liquid_liquid":
        for side, spec, inlet, outlet, signs, fluxes, tp in (
            ("hot", op.hot, st_h_in, st_h_ch_out, hot_pass_signs, G_h_seg, hot_tp_samples),
            ("cold", op.cold, st_c_in, st_c_ch_out, cold_pass_signs, G_c_seg, cold_tp_samples),
        ):
            cond = spec.phase_mode == "cond" or (side == "hot" and spec.phase_mode not in ("evap", "single_phase"))
            if not cond or not tp:
                continue
            if len(signs) != 1 or asm.orientation != "vertical" or signs[0] >= 0:
                longo_comparison[side] = LongoComparison("整体判据对照仅支持冷凝侧立式单程向下流")
                continue
            cells = [cell for cell in segs if getattr(cell, "phase_" + side) == "two_phase"]
            samples = [(sat, x, getattr(cell, "T_" + side + "_C") - getattr(cell, "T_wall_" + side + "_C"),
                        getattr(cell, "h_" + side)) for cell, (x, _, _, sat) in zip(cells, tp)]
            try:
                longo_comparison[side] = compare_condensation(
                    inlet=inlet, outlet=outlet, G=fluxes[0],
                    dh_m=diameter_mm("LongoCond2015", plate.side_geometry(side))*.001,
                    length_m=L_flow_m, area_ratio=area_ratio(plate), samples=samples)
            except (ValueError, ArithmeticError) as exc:
                longo_comparison[side] = LongoComparison(f"整体判据对照不可用（{exc}）")

    st_h_out_term = st_h_ch_out
    st_c_out_term = st_c_ch_out
    if raw_p_h_out >= 10.0 and math.isfinite(st_h_out.h):
        try:
            st_h_out_term = eng.state_HP(op.hot.fluid_id, st_h_out.h, p_h_out_nozzle)
        except Exception as exc:
            prop_domain_ok = False
            warnings.append(f"热侧接管出口 (h, P={p_h_out_nozzle:.2f} kPa) 物性闪蒸失败: {exc}")
    if raw_p_c_out >= 10.0 and math.isfinite(st_c_out.h):
        try:
            st_c_out_term = eng.state_HP(op.cold.fluid_id, st_c_out.h, p_c_out_nozzle)
        except Exception as exc:
            prop_domain_ok = False
            warnings.append(f"冷侧接管出口 (h, P={p_c_out_nozzle:.2f} kPa) 物性闪蒸失败: {exc}")

    # Separate all three inlet planes from single conserved inlet enthalpy h_in:
    #   1) nozzle (P_in_kPa), 2) post_distributor (P_in_kPa - dP_dist), 3) first_cell_face (post_dist - dp_in_port) (R6-08, R7-06)
    st_h_nozzle_in = st_h_in
    st_c_nozzle_in = st_c_in
    if dp_hot.distributor_kPa > 1e-6 and math.isfinite(st_h_in.h):
        try:
            st_h_nozzle_in = eng.state_HP(op.hot.fluid_id, st_h_in.h, op.hot.P_in_kPa)
        except Exception:
            st_h_nozzle_in = st_h_in
    if dp_cold.distributor_kPa > 1e-6 and math.isfinite(st_c_in.h):
        try:
            st_c_nozzle_in = eng.state_HP(op.cold.fluid_id, st_c_in.h, op.cold.P_in_kPa)
        except Exception:
            st_c_nozzle_in = st_c_in

    p_h_first_cell = max(10.0, P_h_ch_in - max(0.0, dp_h_in_port_kPa))
    p_c_first_cell = max(10.0, P_c_ch_in - max(0.0, dp_c_in_port_kPa))
    st_h_first_cell_in = st_h_in
    st_c_first_cell_in = st_c_in
    if abs(p_h_first_cell - st_h_in.P_kPa) > 1e-6 and math.isfinite(st_h_in.h):
        try:
            st_h_first_cell_in = eng.state_HP(op.hot.fluid_id, st_h_in.h, p_h_first_cell, T_guess_C=st_h_in.T_C)
        except Exception:
            st_h_first_cell_in = st_h_in
    if abs(p_c_first_cell - st_c_in.P_kPa) > 1e-6 and math.isfinite(st_c_in.h):
        try:
            st_c_first_cell_in = eng.state_HP(op.cold.fluid_id, st_c_in.h, p_c_first_cell, T_guess_C=st_c_in.T_C)
        except Exception:
            st_c_first_cell_in = st_c_in

    if two_phase_dp_for_regime(settings.tp_dp_corr, True) == "Amalfi2016DP" and is_tp_case:
        for side, label, spec, zones in (
            ("hot", "热侧", op.hot, zh_sum), ("cold", "冷侧", op.cold, zc_sum)
        ):
            if spec.phase_mode == "single_phase" or zones.two_phase_area_pct <= 0:
                continue
            evap = spec.phase_mode == "evap" or (spec.phase_mode != "cond" and side == "cold")
            if evap:
                warnings.append(label + " Amalfi2016DP：原式仅流动沸腾（f_D=4f_F），"
                                "内置未溯源数据偏差较大，工程选型请以 Friedel1979 / MSH1986 对照复核")
            else:
                warnings.append(label + "冷凝超出 Amalfi2016DP 原式适用范围；实际摩擦压降采用 MSH1986，"
                                "请以实测复核")
    # These are range/implementation notes, not claims of experimentally verified accuracy.
    for side, label, corr, cg in (
        ("hot", "热侧", settings.sp_corr_hot, plate.hot_channel),
        ("cold", "冷侧", settings.sp_corr_cold, plate.cold_channel),
    ):
        if corr == "MuleyManglik1999":
            if (not 1 <= cg.Phi <= 1.5 or not 30 <= cg.beta <= 60 or
                    any(getattr(cell, "Re_" + side) < 1000 for cell in segs
                        if getattr(cell, "phase_" + side) != "two_phase")):
                warnings.append(label + " Muley–Manglik：几何或 Re 超出对照范围，存在几何或低 Re 外推")
        if corr == "Dovic2009":
            angles = [cg.beta] if not plate.thermal_mixing else [
                plate._normalize_beta_flow(plate.beta_H), plate._normalize_beta_flow(plate.beta_L)]
            if not (.26 <= cg.b_mm/cg.pitch <= .40 and all(15 <= a <= 67 for a in angles)):
                warnings.append(label + " Dovic2009：几何超出原文对照实验范围 "
                                "(β=15°–67°, b/λ=0.26–0.40)，外推结果须复核")
            res = [getattr(cell, "Re_" + side) for cell in segs
                   if getattr(cell, "phase_" + side) != "two_phase"]
            if any(re < 2 or re > 10000 for re in res):
                warnings.append(label + " Dovic2009：单相分段 Re 超出原文对照范围 2–10000，须复核")
        if corr in ("Kumar1984", "ChisholmWanniarachchi1992"):
            warnings.append(label + f" {corr}：当前实现尚未逐式核验原论文，仅供工程对照")
    if settings.evap_corr in ("Longo2015", "Huang2012") and is_tp_case:
        for side, label, spec, zones in (("hot", "热侧", op.hot, zh_sum),
                                         ("cold", "冷侧", op.cold, zc_sum)):
            if zones.two_phase_area_pct > 0 and (spec.phase_mode == "evap" or
                 (spec.phase_mode not in ("cond", "single_phase") and side == "cold")):
                if settings.evap_corr == "Longo2015":
                    warnings.append(label + " Longo2015：原论文面积基准及核沸腾参考参数仍需独立核验")
                else:
                    warnings.append(label + " Huang2012：原文为过量供液核态沸腾；干式蒸发/高干度结果须复核")

    dp_limits_ok = (dp_hot.hydraulic_kPa <= op.hot.dP_allow_kPa) and (dp_cold.hydraulic_kPa <= op.cold.dP_allow_kPa)

    for side_label, st_chk in (
        ("热侧接管进口", st_h_nozzle_in), ("热侧进口", st_h_in), ("热侧出口", st_h_out_term),
        ("冷侧接管进口", st_c_nozzle_in), ("冷侧进口", st_c_in), ("冷侧出口", st_c_out_term),
    ):
        if not getattr(st_chk, "valid_domain", True):
            prop_domain_ok = False
            note = getattr(st_chk, "domain_note", "") or "物性超出有效域"
            warnings.append(f"物性域越界告警：{side_label}状态无效（{note}），结果不可作为正常设计依据")

    return SimulationResult(
        project_name=project.name,
        duty_mode=op.duty_mode,
        converged=converged and pressure_ok and mp_net_converged and prop_domain_ok,
        pressure_converged=pressure_ok,
        pressure_residual_kPa=max_dp_change,
        profile_residual=profile_residual,
        multipass_converged=mp_net_converged,
        multipass_network_converged=mp_network_converged,
        multipass_inversion_ok=mp_inversion_ok,
        multipass_note=mp_failure_reason,
        correlation_domain_note="；".join(domain_notes),
        film_comparison=film_comparison,
        longo_boiling=longo_boiling,
        longo_comparison=longo_comparison,
        design_limits_ok=(
            not domain_notes and passes.n_pass_hot == n_pass_h_eff and passes.n_pass_cold == n_pass_c_eff
            and max(p_max_MPa, max(P_h_prof + P_c_prof) / 1000) <= asm.P_design_MPa
            and not estimated_blend
            and max(t_max_op, st_h_out_term.T_C, st_c_out_term.T_C) <= min(asm.T_design_C, mat_tmax, brz_tmax if asm.is_brazed else gsk_tmax)
            and all(v is None or v >= 0 for v in (frz_m_h, frz_m_c))
        ),
        dp_limits_ok=dp_limits_ok,
        iterations=total_evals,
        Q_total_W=Q_total,
        U_avg=U_avg,
        LMTD_K=lmtd,
        F_multipass=F_mp,
        effectiveness=eff,
        NTU=ntu,
        A_total_m2=A_total,
        heat_flux_avg_kW_m2=(Q_total / max(A_total, 1e-6)) / 1000.0,
        energy_balance_err_pct=eb_err,
        energy_balance_err_W=err_W,
        T_hot_in_C=st_h_nozzle_in.T_C,
        T_hot_out_C=st_h_out_term.T_C,
        P_hot_in_kPa=st_h_nozzle_in.P_kPa,
        P_hot_out_kPa=p_h_out_nozzle,
        x_hot_in=st_h_nozzle_in.quality,
        x_hot_out=st_h_out_term.quality,
        phase_hot_in=st_h_nozzle_in.phase,
        phase_hot_out=st_h_out_term.phase,
        m_dot_hot_kgs=m_h,
        vol_hot_m3h=kgs_to_unit(m_h, "m³/h", st_h_in.rho),
        vol_hot_Lmin=kgs_to_unit(m_h, "L/min", st_h_in.rho),
        rho_hot_in=st_h_in.rho,
        h_hot_avg=h_h_avg,
        Re_hot_avg=Re_h_avg,
        v_ch_hot=G_h / max(rho_h_mean, 0.1),
        v_port_hot=v_port_h,
        G_hot=G_h,
        dp_hot=dp_hot,
        backend_hot=st_h_in.backend_used,
        zones_hot=_summarize_zones(True),
        T_cold_in_C=st_c_nozzle_in.T_C,
        T_cold_out_C=st_c_out_term.T_C,
        P_cold_in_kPa=st_c_nozzle_in.P_kPa,
        P_cold_out_kPa=p_c_out_nozzle,
        x_cold_in=st_c_nozzle_in.quality,
        x_cold_out=st_c_out_term.quality,
        phase_cold_in=st_c_nozzle_in.phase,
        phase_cold_out=st_c_out_term.phase,
        m_dot_cold_kgs=m_c,
        vol_cold_m3h=kgs_to_unit(m_c, "m³/h", st_c_in.rho),
        vol_cold_Lmin=kgs_to_unit(m_c, "L/min", st_c_in.rho),
        rho_cold_in=st_c_in.rho,
        h_cold_avg=h_c_avg,
        Re_cold_avg=Re_c_avg,
        v_ch_cold=G_c / max(rho_c_mean, 0.1),
        v_port_cold=v_port_c,
        G_cold=G_c,
        dp_cold=dp_cold,
        backend_cold=st_c_in.backend_used,
        zones_cold=_summarize_zones(False),
        segments=segs,
        warnings=warnings,
        U_clean=U_clean,
        fouling_margin_pct=fouling_margin_pct,
        T_wall_min_C=T_wall_min,
        T_wall_max_C=T_wall_max,
        T_wall_hot_min_C=T_wall_hot_min,
        T_wall_cold_min_C=T_wall_cold_min,
        is_two_phase_case=is_tp_case,
        T_freeze_hot_C=T_frz_h,
        T_freeze_cold_C=T_frz_c,
        freeze_margin_hot_K=frz_m_h,
        freeze_margin_cold_K=frz_m_c,
        vol_internal_hot_L=vol_h_L,
        vol_internal_cold_L=vol_c_L,
        charge_hot_kg=charge_h_kg,
        charge_cold_kg=charge_c_kg,
        weight_dry_kg=wt_dry_kg,
        weight_wet_kg=wt_wet_kg,
        maldist_m2_hot=m2_h,
        maldist_m2_cold=m2_c,
        flow_ratio_hot=fr_h,
        flow_ratio_cold=fr_c,
        end_plate_factor=end_plate_fac,
        maldist_penalty_pct=maldist_penalty_pct,
        counterflow_area_pct=mp_topo.counterflow_area_pct,
        pass_temps_hot_C=pass_T_h,
        pass_temps_cold_C=pass_T_c,
        resistance=res_breakdown,
        mech_hydraulics=mech_diag,
        regime_hot=regime_h,
        regime_cold=regime_c,
        A_clean_required_m2=A_clean_req,
        overdesign_clean_pct=overdesign_clean_pct,
        solver_method=solver_method,
        cell_residual_pct=cell_res_pct,
        property_domain_valid=prop_domain_ok,
        h_hot_in_J_kg=st_h_nozzle_in.h,
        h_hot_out_J_kg=st_h_out_term.h,
        h_cold_in_J_kg=st_c_nozzle_in.h,
        h_cold_out_J_kg=st_c_out_term.h,
        P_hot_channel_in_kPa=st_h_in.P_kPa,
        T_hot_channel_in_C=st_h_in.T_C,
        h_hot_channel_in_J_kg=st_h_in.h,
        x_hot_channel_in=st_h_in.quality,
        phase_hot_channel_in=st_h_in.phase,
        P_cold_channel_in_kPa=st_c_in.P_kPa,
        T_cold_channel_in_C=st_c_in.T_C,
        h_cold_channel_in_J_kg=st_c_in.h,
        x_cold_channel_in=st_c_in.quality,
        phase_cold_channel_in=st_c_in.phase,
        inlet_state_location_hot=loc_hot,
        inlet_state_location_cold=loc_cold,
        P_hot_first_cell_in_kPa=st_h_first_cell_in.P_kPa,
        T_hot_first_cell_in_C=st_h_first_cell_in.T_C,
        h_hot_first_cell_in_J_kg=st_h_first_cell_in.h,
        x_hot_first_cell_in=st_h_first_cell_in.quality,
        phase_hot_first_cell_in=st_h_first_cell_in.phase,
        P_cold_first_cell_in_kPa=st_c_first_cell_in.P_kPa,
        T_cold_first_cell_in_C=st_c_first_cell_in.T_C,
        h_cold_first_cell_in_J_kg=st_c_first_cell_in.h,
        x_cold_first_cell_in=st_c_first_cell_in.quality,
        phase_cold_first_cell_in=st_c_first_cell_in.phase,
        T_hot_channel_out_C=st_h_ch_out.T_C,
        T_cold_channel_out_C=st_c_ch_out.T_C,
        P_hot_channel_out_kPa=st_h_ch_out.P_kPa,
        P_cold_channel_out_kPa=st_c_ch_out.P_kPa,
        h_hot_channel_out_J_kg=st_h_ch_out.h,
        h_cold_channel_out_J_kg=st_c_ch_out.h,
        x_hot_channel_out=st_h_ch_out.quality,
        x_cold_channel_out=st_c_ch_out.quality,
        phase_hot_channel_out=st_h_ch_out.phase,
        phase_cold_channel_out=st_c_ch_out.phase,
    )

"""Design / Sizing (inverse) solver: auto-search plate count N_total and screen plate library.

Given target heat duty Q_target (or target hot/cold outlet temperature), thermal safety margin,
and allowable pressure drops on both sides, performs fast monotonic dual-constraint bisection
on integer plate count N_total (satisfying BOTH Q >= Q_req AND dP <= dP_allow).
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ..models.fluid_case import unit_to_kgs
from ..models.plate import PlateGeometry
from ..models.plate_library import PlateLibraryEntry
from ..models.project import PHEProject
from ..properties.backend import PropertyEngine
from .mesh import phase_grid_note, phase_resolution
from .segmented import SimulationResult, _resolve_inlet_state, solve_project


@dataclass
class SizingRequest:
    """Design / inverse sizing constraints."""

    target_mode: str = "Q_kW"           # "Q_kW" | "T_hot_out" | "T_cold_out"
    target_value: float = 150.0         # kW or °C depending on target_mode
    safety_margin_pct: float = 10.0     # Extra thermal duty/area margin (%)
    n_min: int = 10
    n_max: int = 200
    n_step: int = 2                     # 2 keeps even/odd parity; 1 searches every integer
    enforce_dp_limit: bool = True
    dp_hot_max_kPa: float = 50.0
    dp_cold_max_kPa: float = 50.0
    strict_minimum: bool = False  # Exhaustive even for large catalogues
    fixed_mesh: bool = False      # Disable adaptive mesh refinement (for same-grid regression checks, R7-07)


@dataclass
class SizingCandidate:
    """Sizing outcome for one plate geometry."""

    plate: PlateGeometry
    exchanger_type: str
    feasible: bool
    status: str                         # "满足设计" | "压降超限" | "面积不足" | "目标超夹点"
    n_total_opt: int
    Q_target_kW: float
    Q_achieved_kW: float
    margin_pct: float                   # Actual achieved thermal margin vs Q_target (%)
    A_total_m2: float
    U_avg: float
    T_hot_out_C: float
    T_cold_out_C: float
    dP_hot_kPa: float
    dP_cold_kPa: float
    v_port_hot: float
    v_port_cold: float
    result: Optional[SimulationResult] = None
    source_entry: Optional[PlateLibraryEntry] = None
    requested_n_segments: int = 0
    actual_n_segments: int = 0
    mesh_warning: str = ""
    adopted_project: Optional[PHEProject] = None
    warnings: list[str] = field(default_factory=list)
    dryout_risk: bool = False
    dryout_note: str = ""
    reject_reason: str = ""
    multipass_network_converged: bool = True
    multipass_inversion_ok: bool = True
    target_valid: bool = True


def _validate_sizing_request(req: SizingRequest) -> None:
    """Validate finiteness and engineering domain of a SizingRequest (#03)."""
    if req.target_mode not in ("Q_kW", "T_hot_out", "T_cold_out"):
        raise ValueError(f"不支持的选型目标模式: {req.target_mode}")
    try:
        tval = float(req.target_value)
    except (TypeError, ValueError) as exc:
        raise ValueError("选型目标数值必须为有限实数") from exc
    if not math.isfinite(tval):
        raise ValueError("选型目标数值必须为有限实数")
    if req.target_mode == "Q_kW" and tval <= 0.0:
        raise ValueError("目标换热量 Q_kW 必须大于 0")
    try:
        margin = float(req.safety_margin_pct)
    except (TypeError, ValueError) as exc:
        raise ValueError("热力安全余量必须为有限实数") from exc
    if not math.isfinite(margin) or margin < 0.0 or margin > 200.0:
        raise ValueError(f"热力安全余量 {margin}% 超出合理范围 [0, 200]%")
    if req.enforce_dp_limit:
        for label, val in (("热侧允许压降", req.dp_hot_max_kPa), ("冷侧允许压降", req.dp_cold_max_kPa)):
            try:
                fv = float(val)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{label}必须为有限正数") from exc
            if not math.isfinite(fv) or fv <= 0.0:
                raise ValueError(f"{label}必须为有限正数")


def _check_not_saturation_boundary(
    eng: PropertyEngine,
    fluid_id: str,
    T_C: float,
    P_kPa: float,
    tol_K: float = 2e-4,
) -> None:
    """Reject target outlet temperatures on/inside the saturation dome before state_TP nudging can mask it (F03)."""
    if eng.is_incompressible(fluid_id):
        return
    try:
        sat = eng.saturation_P(fluid_id, P_kPa)
    except Exception:
        return
    t_lo = min(sat.T_bub_C, sat.T_dew_C) - tol_K
    t_hi = max(sat.T_bub_C, sat.T_dew_C) + tol_K
    if t_lo <= float(T_C) <= t_hi:
        raise ValueError(
            f"目标出口温度 {T_C:.4f}°C 落在 {fluid_id} 于 {P_kPa:.2f} kPa 下的饱和/两相边界"
            f" [{sat.T_bub_C:.4f}, {sat.T_dew_C:.4f}]°C，仅靠 (T, P) 无法唯一确定干度与目标焓，"
            f"请改用「按目标换热量 Q_kW」或指定明确过冷/过热目标"
        )


def resolve_target_Q_kW(
    project: PHEProject,
    req: SizingRequest,
    eng: PropertyEngine,
    *,
    allow_inlet_sat_defer: bool = False,
) -> float:
    """Convert Q_target or target single-phase outlet temperature into exact target heat duty (kW)."""
    _validate_sizing_request(req)
    tval = float(req.target_value)
    if req.target_mode == "Q_kW":
        return tval

    op = project.operating
    if req.target_mode == "T_hot_out":
        st_in = _resolve_inlet_state(op.hot, eng)
        m_h = max(1e-5, unit_to_kgs(op.hot.flow_value, op.hot.flow_unit, st_in.rho))
        if tval >= st_in.T_C - 1e-6:
            raise ValueError(f"热侧目标出口温度 {tval:.2f}°C 必须低于进口温度 {st_in.T_C:.2f}°C")
        try:
            _check_not_saturation_boundary(eng, op.hot.fluid_id, tval, op.hot.P_in_kPa)
            st_out = eng.state_TP(op.hot.fluid_id, tval, op.hot.P_in_kPa)
        except ValueError:
            if not allow_inlet_sat_defer:
                raise
            # Defer exact saturation judgment to each candidate's true outlet pressure P_out < P_in (R6-10)
            sat_in = eng.saturation_P(op.hot.fluid_id, op.hot.P_in_kPa)
            h_est = sat_in.h_g if st_in.h > sat_in.h_g else sat_in.h_l
            return max(0.1, m_h * (st_in.h - h_est) / 1000.0)
        if st_out.phase == "two_phase":
            if allow_inlet_sat_defer:
                sat_in = eng.saturation_P(op.hot.fluid_id, op.hot.P_in_kPa)
                h_est = sat_in.h_g if st_in.h > sat_in.h_g else sat_in.h_l
                return max(0.1, m_h * (st_in.h - h_est) / 1000.0)
            raise ValueError("热侧目标出口温度落在两相区（T-P 无法唯一确定焓值），请改用「按目标换热量 Q_kW」模式进行选型")
        q_kw = m_h * (st_in.h - st_out.h) / 1000.0
        if q_kw <= 0.05:
            raise ValueError(f"热侧目标出口温度 {tval:.2f}°C 必须低于进口温度 {st_in.T_C:.2f}°C")
        return q_kw

    if req.target_mode == "T_cold_out":
        st_in = _resolve_inlet_state(op.cold, eng)
        m_c = max(1e-5, unit_to_kgs(op.cold.flow_value, op.cold.flow_unit, st_in.rho))
        if tval <= st_in.T_C + 1e-6:
            raise ValueError(f"冷侧目标出口温度 {tval:.2f}°C 必须高于进口温度 {st_in.T_C:.2f}°C")
        try:
            _check_not_saturation_boundary(eng, op.cold.fluid_id, tval, op.cold.P_in_kPa)
            st_out = eng.state_TP(op.cold.fluid_id, tval, op.cold.P_in_kPa)
        except ValueError:
            if not allow_inlet_sat_defer:
                raise
            # Defer exact saturation judgment to each candidate's true outlet pressure P_out < P_in (R6-10)
            sat_in = eng.saturation_P(op.cold.fluid_id, op.cold.P_in_kPa)
            h_est = sat_in.h_l if st_in.h < sat_in.h_l else sat_in.h_g
            return max(0.1, m_c * (h_est - st_in.h) / 1000.0)
        if st_out.phase == "two_phase":
            if allow_inlet_sat_defer:
                sat_in = eng.saturation_P(op.cold.fluid_id, op.cold.P_in_kPa)
                h_est = sat_in.h_l if st_in.h < sat_in.h_l else sat_in.h_g
                return max(0.1, m_c * (h_est - st_in.h) / 1000.0)
            raise ValueError("冷侧目标出口温度落在两相区（T-P 无法唯一确定焓值），请改用「按目标换热量 Q_kW」模式进行选型")
        q_kw = m_c * (st_out.h - st_in.h) / 1000.0
        if q_kw <= 0.05:
            raise ValueError(f"冷侧目标出口温度 {tval:.2f}°C 必须高于进口温度 {st_in.T_C:.2f}°C")
        return q_kw

    raise ValueError(f"不支持的选型目标模式: {req.target_mode}")


def size_single_plate(
    base_project: PHEProject,
    req: SizingRequest,
    engine: Optional[PropertyEngine] = None,
    plate_override: Optional[PlateGeometry] = None,
    exchanger_type_override: Optional[str] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> SizingCandidate:
    """Find minimum plate count N_total meeting thermal duty (+margin) and pressure drop limits."""
    eng = engine or PropertyEngine(
        mode=base_project.solver.property_backend,
        refprop_path=base_project.solver.refprop_path,
    )

    proj = copy.deepcopy(base_project)
    if plate_override is not None:
        proj.plate = copy.deepcopy(plate_override)
    if exchanger_type_override is not None:
        proj.assembly.exchanger_type = exchanger_type_override

    Q_target = resolve_target_Q_kW(proj, req, eng, allow_inlet_sat_defer=True)
    margin_frac = max(0.0, float(req.safety_margin_pct)) / 100.0
    Q_req = Q_target * (1.0 + margin_frac)

    # Pre-resolve inlet state for pressure-consistent temperature-target margin evaluation (#05)
    st_in_target_side = None
    if req.target_mode == "T_hot_out":
        st_in_target_side = _resolve_inlet_state(proj.operating.hot, eng)
    elif req.target_mode == "T_cold_out":
        st_in_target_side = _resolve_inlet_state(proj.operating.cold, eng)

    # Block physically impossible / interfering plate geometry up front
    geo_errs = proj.plate.hard_errors()
    if geo_errs:
        return SizingCandidate(
            plate=proj.plate, exchanger_type=proj.assembly.exchanger_type,
            feasible=False, status=f"几何干涉: {geo_errs[0][:36]}", n_total_opt=max(6, int(req.n_min)),
            Q_target_kW=Q_target, Q_achieved_kW=0.0, margin_pct=-100.0,
            A_total_m2=0.0, U_avg=0.0,
            T_hot_out_C=0.0, T_cold_out_C=0.0,
            dP_hot_kPa=0.0, dP_cold_kPa=0.0,
            v_port_hot=0.0, v_port_cold=0.0,
            result=None,
        )

    # Use faster discretization during bisection search, then verify final N at full resolution
    orig_nseg = proj.solver.n_segments
    step = max(1, int(req.n_step))
    n_lo = max(6, int(req.n_min))
    n_hi = int(req.n_max)

    # Enforce approved plate-library rating snapshot when the project is bound to an unmodified library plate (R7-03)
    expected_src = f"{proj.assembly.exchanger_type}:{proj.plate.name}"
    if (
        getattr(proj.assembly, "library_source_plate", "") == expected_src
        and (
            not getattr(proj.assembly, "library_geom_digest", "")
            or proj.assembly.library_geom_digest
            == PlateLibraryEntry(plate=proj.plate, exchanger_type=proj.assembly.exchanger_type).geometry_digest()
        )
    ):
        lib_pdes = float(getattr(proj.assembly, "library_P_design_MPa", 0.0) or 0.0)
        if math.isfinite(lib_pdes) and lib_pdes > 0.0:
            proj.assembly.P_design_MPa = min(float(proj.assembly.P_design_MPa), lib_pdes)
        lib_min = int(getattr(proj.assembly, "library_n_min", 0) or 0)
        lib_max = int(getattr(proj.assembly, "library_n_max", 0) or 0)
        if lib_min >= 4 and lib_max >= lib_min:
            eff_min_raw = max(n_lo, lib_min)
            if eff_min_raw > n_lo:
                rem = (eff_min_raw - n_lo) % step
                n_lo = eff_min_raw if rem == 0 else eff_min_raw + (step - rem)
            n_hi = min(n_hi, lib_max)
            if n_lo > n_hi:
                return SizingCandidate(
                    plate=proj.plate, exchanger_type=proj.assembly.exchanger_type,
                    feasible=False, status="片数区间不相交", n_total_opt=0,
                    Q_target_kW=Q_target, Q_achieved_kW=0.0, margin_pct=-100.0,
                    A_total_m2=0.0, U_avg=0.0,
                    T_hot_out_C=0.0, T_cold_out_C=0.0,
                    dP_hot_kPa=0.0, dP_cold_kPa=0.0,
                    v_port_hot=0.0, v_port_cold=0.0,
                    result=None,
                    reject_reason=f"请求片数区间 [{req.n_min}, {req.n_max}] 与板片库额定片数 [{lib_min}, {lib_max}] 不相交",
                )

    if n_hi < n_lo:
        return SizingCandidate(
            plate=proj.plate, exchanger_type=proj.assembly.exchanger_type,
            feasible=False, status="片数区间无效", n_total_opt=0,
            Q_target_kW=Q_target, Q_achieved_kW=0.0, margin_pct=-100.0,
            A_total_m2=0.0, U_avg=0.0,
            T_hot_out_C=0.0, T_cold_out_C=0.0,
            dP_hot_kPa=0.0, dP_cold_kPa=0.0,
            v_port_hot=0.0, v_port_cold=0.0,
            result=None,
        )
    # Build discrete candidate N grid strictly respecting step (do not append off-grid n_hi)
    n_grid = list(range(n_lo, n_hi + 1, step))

    cache_by_nseg: dict[tuple[int, int], SimulationResult] = {}

    def _eval_n(n_val: int, fast: bool = True, nseg_override: int | None = None) -> SimulationResult:
        nseg_eff = int(nseg_override) if nseg_override is not None else (min(22, orig_nseg) if fast else orig_nseg)
        key = (int(n_val), nseg_eff)
        if key not in cache_by_nseg:
            p = copy.deepcopy(proj)
            p.assembly.n_total = n_val
            p.solver.n_segments = nseg_eff
            cache_by_nseg[key] = solve_project(p, eng, cancel_check=cancel_check, verify_mesh=False)
        return cache_by_nseg[key]

    def _dp_passes_final(res: SimulationResult) -> bool:
        return (not req.enforce_dp_limit) or (
            res.dp_hot.hydraulic_kPa <= req.dp_hot_max_kPa
            and res.dp_cold.hydraulic_kPa <= req.dp_cold_max_kPa
        )

    def _temperature_ok(res: SimulationResult) -> bool:
        if req.target_mode == "T_hot_out":
            return res.T_hot_out_C <= float(req.target_value) + 1e-6
        if req.target_mode == "T_cold_out":
            return res.T_cold_out_C >= float(req.target_value) - 1e-6
        return True

    def _thermal_duty_ok(res: SimulationResult) -> tuple[bool, bool, float, float, bool]:
        """Return (meets_req, meets_target, q_tgt_eff_kW, q_act_eff_kW, target_flash_ok) using outlet-boundary enthalpy (P1-3, P2-3, F03)."""
        if req.target_mode == "Q_kW":
            return (res.Q_total_kW >= Q_req), (res.Q_total_kW >= Q_target), Q_target, res.Q_total_kW, True
        t_ok = _temperature_ok(res)
        if req.target_mode == "T_hot_out":
            p_out_local = max(10.0, float(res.P_hot_out_kPa or (res.P_hot_in_kPa - res.dp_hot.total_kPa)))
            try:
                _check_not_saturation_boundary(eng, proj.operating.hot.fluid_id, float(req.target_value), p_out_local)
                st_tgt = eng.state_TP(proj.operating.hot.fluid_id, float(req.target_value), p_out_local)
            except Exception:
                return False, False, Q_target, res.Q_total_kW, False
            if st_tgt.phase == "two_phase" or not getattr(st_tgt, "valid_domain", True):
                return False, False, Q_target, res.Q_total_kW, False
            h_in_use = res.h_hot_in_J_kg if res.h_hot_in_J_kg != 0.0 else (st_in_target_side.h if st_in_target_side is not None else 0.0)
            q_tgt_local = res.m_dot_hot_kgs * (h_in_use - st_tgt.h) / 1000.0
            if res.h_hot_in_J_kg != 0.0 or res.h_hot_out_J_kg != 0.0:
                q_act_local = res.m_dot_hot_kgs * (res.h_hot_in_J_kg - res.h_hot_out_J_kg) / 1000.0
            else:
                q_act_local = res.Q_total_kW
            if not (math.isfinite(q_tgt_local) and q_tgt_local > 0.0):
                return False, False, Q_target, q_act_local, False
            q_req_local = q_tgt_local * (1.0 + margin_frac)
            if margin_frac <= 0.0:
                meets_tgt = t_ok and (q_act_local >= q_tgt_local - max(1e-3, 1e-4 * q_tgt_local))
                return meets_tgt, meets_tgt, q_tgt_local, q_act_local, True
            meets_tgt = t_ok and (q_act_local >= q_tgt_local - max(1e-3, 1e-4 * q_tgt_local))
            meets_req = meets_tgt and (q_act_local >= q_req_local - 1e-5)
            return meets_req, meets_tgt, q_tgt_local, q_act_local, True

        if req.target_mode == "T_cold_out":
            p_out_local = max(10.0, float(res.P_cold_out_kPa or (res.P_cold_in_kPa - res.dp_cold.total_kPa)))
            try:
                _check_not_saturation_boundary(eng, proj.operating.cold.fluid_id, float(req.target_value), p_out_local)
                st_tgt = eng.state_TP(proj.operating.cold.fluid_id, float(req.target_value), p_out_local)
            except Exception:
                return False, False, Q_target, res.Q_total_kW, False
            if st_tgt.phase == "two_phase" or not getattr(st_tgt, "valid_domain", True):
                return False, False, Q_target, res.Q_total_kW, False
            h_in_use = res.h_cold_in_J_kg if res.h_cold_in_J_kg != 0.0 else (st_in_target_side.h if st_in_target_side is not None else 0.0)
            q_tgt_local = res.m_dot_cold_kgs * (st_tgt.h - h_in_use) / 1000.0
            if res.h_cold_in_J_kg != 0.0 or res.h_cold_out_J_kg != 0.0:
                q_act_local = res.m_dot_cold_kgs * (res.h_cold_out_J_kg - res.h_cold_in_J_kg) / 1000.0
            else:
                q_act_local = res.Q_total_kW
            if not (math.isfinite(q_tgt_local) and q_tgt_local > 0.0):
                return False, False, Q_target, q_act_local, False
            q_req_local = q_tgt_local * (1.0 + margin_frac)
            if margin_frac <= 0.0:
                meets_tgt = t_ok and (q_act_local >= q_tgt_local - max(1e-3, 1e-4 * q_tgt_local))
                return meets_tgt, meets_tgt, q_tgt_local, q_act_local, True
            meets_tgt = t_ok and (q_act_local >= q_tgt_local - max(1e-3, 1e-4 * q_tgt_local))
            meets_req = meets_tgt and (q_act_local >= q_req_local - 1e-5)
            return meets_req, meets_tgt, q_tgt_local, q_act_local, True

        return False, False, Q_target, res.Q_total_kW, False

    def _is_final_feasible(res: SimulationResult) -> bool:
        q_req_ok, _, _, _, flash_ok = _thermal_duty_ok(res)
        return (
            res.design_limits_ok and bool(res.converged)
            and bool(getattr(res, "property_domain_valid", True))
            and flash_ok
            and q_req_ok
            and _temperature_ok(res) and _dp_passes_final(res)
        )

    def _needs_high_dp_mesh_check(res: SimulationResult) -> bool:
        """Trigger bidirectional mesh check on high dP/P (>= 10%) OR near-zero-margin boundaries (F02, R6-09, R7-07)."""
        if bool(getattr(req, "fixed_mesh", False)):
            return False
        cur_nseg = max(len(res.segments) if res.segments else orig_nseg, orig_nseg)
        if cur_nseg >= 120:
            return False
        if not (res.design_limits_ok and bool(res.converged) and bool(getattr(res, "property_domain_valid", True))):
            return False
        dp_ratio = max(
            abs(res.dp_hot.total_kPa) / max(res.P_hot_in_kPa, 1.0),
            abs(res.dp_cold.total_kPa) / max(res.P_cold_in_kPa, 1.0),
        )
        _, _, q_tgt_eff, q_act_eff, flash_ok = _thermal_duty_ok(res)
        if not flash_ok:
            return False
        q_req_eff = q_tgt_eff * (1.0 + margin_frac)
        if dp_ratio >= 0.10:
            if _is_final_feasible(res):
                return True
            q_near = q_act_eff >= 0.90 * q_req_eff
            dp_near = (not req.enforce_dp_limit) or (
                res.dp_hot.hydraulic_kPa <= 1.10 * req.dp_hot_max_kPa
                and res.dp_cold.hydraulic_kPa <= 1.10 * req.dp_cold_max_kPa
            )
            return q_near and dp_near
        # Preserve exact machine-precision same-grid temperature self-closure (#05 / P2-3)
        if req.target_mode in ("T_hot_out", "T_cold_out") and margin_frac <= 0.0:
            t_actual = res.T_hot_out_C if req.target_mode == "T_hot_out" else res.T_cold_out_C
            if abs(t_actual - float(req.target_value)) <= 1e-6:
                return False
        # Low-dP boundary sensitivity guard (R6-09, R7-07): no <48 cliff; refine whenever slack is within band
        slack_band = 0.015 if cur_nseg < 48 else 0.005
        q_slack_rel = abs(q_act_eff - q_req_eff) / max(abs(q_req_eff), 1e-3)
        dp_slack_rel = 1.0
        if req.enforce_dp_limit:
            dp_slack_rel = min(
                abs(req.dp_hot_max_kPa - res.dp_hot.hydraulic_kPa) / max(req.dp_hot_max_kPa, 1.0),
                abs(req.dp_cold_max_kPa - res.dp_cold.hydraulic_kPa) / max(req.dp_cold_max_kPa, 1.0),
            )
        if _is_final_feasible(res) and phase_resolution(res)[1]:
            return True
        if q_slack_rel <= slack_band or dp_slack_rel <= slack_band:
            return True
        return False

    def _verify_high_dp_mesh(n_val: int, res: SimulationResult) -> tuple[SimulationResult, int, str]:
        """Adaptive slack-aware bidirectional mesh check on high dP/P or near-zero-margin boundaries (P1-4, P1-5, F02, R6-09, R7-07)."""
        cur_nseg = max(len(res.segments) if res.segments else orig_nseg, orig_nseg)
        dp_ratio = max(
            abs(res.dp_hot.total_kPa) / max(res.P_hot_in_kPa, 1.0),
            abs(res.dp_cold.total_kPa) / max(res.P_cold_in_kPa, 1.0),
        )
        if cur_nseg >= 120:
            return res, cur_nseg, ""
        is_high_dp = dp_ratio >= 0.10
        tag = f"高相对压降 (ΔP/P={dp_ratio*100:.1f}%)" if is_high_dp else "零余量临界边界"

        if not is_high_dp and phase_resolution(res)[1]:
            tag = "相区分辨率不足"
        cur_res = res
        ever_flipped = False
        mesh_warn = ""
        consecutive = 0
        # Step upward until mesh shift is strictly smaller than BOTH 1.5% AND half the feasibility slack (or reach 120 segs)
        while cur_nseg < 120:
            if cur_nseg < 48:
                n_next = min(120, max(48, cur_nseg * 2))
            else:
                n_next = min(120, max(cur_nseg + 24, int(round(cur_nseg * 1.5))))
            if n_next <= cur_nseg:
                break
            res_ref = _eval_n(n_val, fast=False, nseg_override=n_next)
            dq_rel = abs(res_ref.Q_total_kW - cur_res.Q_total_kW) / max(abs(res_ref.Q_total_kW), 1e-3)
            ddp_rel = max(
                abs(res_ref.dp_hot.hydraulic_kPa - cur_res.dp_hot.hydraulic_kPa) / max(abs(res_ref.dp_hot.hydraulic_kPa), 1.0),
                abs(res_ref.dp_cold.hydraulic_kPa - cur_res.dp_cold.hydraulic_kPa) / max(abs(res_ref.dp_cold.hydraulic_kPa), 1.0),
            )
            _, _, q_tgt_r, q_act_r, _ = _thermal_duty_ok(res_ref)
            q_req_r = q_tgt_r * (1.0 + margin_frac)
            q_slack_rel = abs(q_act_r - q_req_r) / max(abs(q_req_r), 1e-3)
            dp_slack_rel = 1.0
            if req.enforce_dp_limit:
                dp_slack_rel = min(
                    abs(req.dp_hot_max_kPa - res_ref.dp_hot.hydraulic_kPa) / max(req.dp_hot_max_kPa, 1.0),
                    abs(req.dp_cold_max_kPa - res_ref.dp_cold.hydraulic_kPa) / max(req.dp_cold_max_kPa, 1.0),
                )
            phase_note = phase_grid_note(cur_res, res_ref)
            flipped = _is_final_feasible(res_ref) != _is_final_feasible(cur_res)
            ever_flipped = ever_flipped or flipped
            cur_res = res_ref
            cur_nseg = n_next
            # Stop once mesh shift is safely below both 1.5% and half the decision slack (and feasibility did not flip)
            within_band = (not phase_note and not flipped
                           and dq_rel <= min(0.015, max(q_slack_rel * 0.5, 1e-6))
                           and ddp_rel <= min(0.015, max(dp_slack_rel * 0.5, 1e-6)))
            consecutive = consecutive + 1 if within_band else 0
            # High-pressure-loss designs near a decision boundary need a
            # second comparison even if the first duty shift is very small.
            required = 2 if is_high_dp and min(dp_slack_rel, q_slack_rel) <= .015 else 1
            if consecutive >= required:
                if ever_flipped:
                    mesh_warn = (
                        f"临界网格敏感告警：{tag}在加密复核 ({orig_nseg}→{cur_nseg} 段) 过程中发生可行性翻转，"
                        f"已以 {cur_nseg} 段结果为准（末步 ΔQ={dq_rel*100:.2f}%）"
                    )
                elif cur_nseg != orig_nseg and (dq_rel > 0.005 or ddp_rel > 0.005):
                    mesh_warn = f"{tag}已自动加密复核 ({orig_nseg}→{cur_nseg} 段，末步 ΔQ={dq_rel*100:.2f}%)"
                break
            if cur_nseg >= 120:
                # The same acceptance threshold must apply at the upper bound.
                # Reaching it is not evidence of a stable grid, even with a large
                # thermal margin. Preserve the computed feasibility but flag it.
                mesh_warn = (
                    f"临界网格敏感告警：{tag}加密至 {cur_nseg} 段后，"
                    f"末步变化 ΔQ={dq_rel*100:.2f}%/Δ(ΔP)={ddp_rel*100:.2f}% "
                    "仍未满足网格或余量阈值，建议人工复核" + (f"。{phase_note}" if phase_note else "")
                )
                break
        if mesh_warn and mesh_warn not in cur_res.warnings:
            cur_res.warnings.append(mesh_warn)
        return cur_res, cur_nseg, mesh_warn

    def _finalize_n(n_val: int, res: SimulationResult) -> tuple[SimulationResult, int, str]:
        if _needs_high_dp_mesh_check(res):
            return _verify_high_dp_mesh(n_val, res)
        if not req.fixed_mesh and len(res.segments) >= 120:
            note = phase_resolution(res)[1]
            if note:
                return res, len(res.segments), "网格已到上限，" + note + "，请人工复核"
        return res, (len(res.segments) if res.segments else orig_nseg), ""

    def _build_cand(
        n_val: int,
        res: SimulationResult,
        non_exhaustive_note: bool = False,
        actual_nseg: int | None = None,
        mesh_warning: str = "",
    ) -> SizingCandidate:
        q_meets_req, q_meets_tgt, q_tgt_eff, q_act_eff, flash_ok = _thermal_duty_ok(res)
        if not flash_ok:
            q_tgt_out = math.nan
            margin = math.nan
        else:
            q_tgt_out = q_tgt_eff
            raw_margin = 100.0 * (q_act_eff - q_tgt_eff) / max(q_tgt_eff, 0.1)
            # Avoid negative -0.00% display noise when 0%-margin temperature target closed within tolerance (P2-3)
            if q_meets_tgt and (-1e-2 < raw_margin < 0.0):
                margin = 0.0
            else:
                margin = raw_margin
        conv_ok = bool(res.converged)
        prop_ok = bool(getattr(res, "property_domain_valid", True))
        mp_net_ok = bool(getattr(res, "multipass_network_converged", True))
        mp_inv_ok = bool(getattr(res, "multipass_inversion_ok", True))
        dp_ok_f = _dp_passes_final(res)
        feasible = _is_final_feasible(res)
        reject_reason = ""
        if feasible:
            status = "满足设计"
        elif not flash_ok:
            status = "出口目标落在饱和/两相区或闪蒸失败"
            reject_reason = "目标出口温度落在实际出口压力下的饱和/两相边界，目标焓不可唯一确定，请改用 Q_kW 或明确过冷/过热目标"
        elif getattr(res, "correlation_domain_note", ""):
            status = "关联式限用，仅供诊断"
            reject_reason = res.correlation_domain_note
        elif not res.design_limits_ok:
            status = "设计压力、温度或流程不符合要求"
            reject_reason = "运行压力、温度、防冻裕度、流道数或估算工质不满足整机设计限值"
        elif mp_net_ok and not mp_inv_ok:
            status = "并流多流程超单程反演上限"
            reject_reason = res.multipass_note or "并流多流程网络效能超出等效单程并流理论上限，无法映射至 1-D 单程模型"
        elif not conv_ok:
            status = "未收敛/夹点"
            reject_reason = "热力/压力联立求解未收敛或触发热力学夹点约束"
        elif not prop_ok:
            status = "物性越界/压力无效"
            reject_reason = "流道内物性超出有效域或绝对压力低于 10 kPa"
        elif not _temperature_ok(res):
            status = "实际出口温度未达标"
            reject_reason = "接管出口温度未达到设定目标温度"
        elif not dp_ok_f:
            status = "压降超限"
            reject_reason = f"本体水力压降 ({res.dp_hot.hydraulic_kPa:.2f}/{res.dp_cold.hydraulic_kPa:.2f} kPa) 超出选型上限"
        elif q_meets_tgt and not q_meets_req:
            status = "余量不足"
            reject_reason = f"换热量满足名义目标，但未达到 {req.safety_margin_pct:.1f}% 安全余量"
        else:
            status = "面积不足"
            reject_reason = "在指定板片数上限内换热量不足"
        if (not feasible) and non_exhaustive_note:
            status = f"{status}（快速筛选未穷举）"
        dryout_risk = bool(res.regime_hot.dryout_risk or res.regime_cold.dryout_risk)
        dry_parts: list[str] = []
        if res.regime_hot.dryout_risk and res.regime_hot.dryout_note:
            dry_parts.append(f"热侧: {res.regime_hot.dryout_note}")
        if res.regime_cold.dryout_risk and res.regime_cold.dryout_note:
            dry_parts.append(f"冷侧: {res.regime_cold.dryout_note}")
        dryout_note = " | ".join(dry_parts)
        eff_nseg = int(actual_nseg if actual_nseg is not None else (len(res.segments) if res.segments else orig_nseg))
        adopted_snap = copy.deepcopy(proj)
        if n_val >= 4:
            adopted_snap.assembly.n_total = n_val
        adopted_snap.solver.n_segments = eff_nseg
        # Replay the evaluated candidate, without starting a second refinement.
        adopted_snap.solver.auto_mesh_refine = False
        return SizingCandidate(
            plate=proj.plate, exchanger_type=proj.assembly.exchanger_type,
            feasible=feasible, status=status, n_total_opt=n_val,
            Q_target_kW=q_tgt_out, Q_achieved_kW=res.Q_total_kW, margin_pct=margin,
            A_total_m2=res.A_total_m2, U_avg=res.U_avg,
            T_hot_out_C=res.T_hot_out_C, T_cold_out_C=res.T_cold_out_C,
            dP_hot_kPa=res.dp_hot.hydraulic_kPa, dP_cold_kPa=res.dp_cold.hydraulic_kPa,
            v_port_hot=res.v_port_hot, v_port_cold=res.v_port_cold,
            result=res,
            requested_n_segments=orig_nseg,
            actual_n_segments=eff_nseg,
            mesh_warning=mesh_warning,
            adopted_project=adopted_snap,
            warnings=list(res.warnings),
            dryout_risk=dryout_risk,
            dryout_note=dryout_note,
            reject_reason=reject_reason,
            multipass_network_converged=mp_net_ok,
            multipass_inversion_ok=mp_inv_ok,
            target_valid=flash_ok,
        )

    # Small grids are cheap to certify. Large searches can explicitly request
    # a proof of minimality instead of assuming a monotone response.
    if req.strict_minimum or len(n_grid) <= 8:
        last_cand: Optional[SizingCandidate] = None
        for n in n_grid:
            res_n, nseg_used, m_warn = _finalize_n(n, _eval_n(n, fast=False))
            cand = _build_cand(n, res_n, actual_nseg=nseg_used, mesh_warning=m_warn)
            last_cand = cand
            if cand.feasible:
                return cand
        assert last_cand is not None
        return last_cand

    # Check upper bound on coarse grid first; if coarse undershoots, verify full-res before rejecting (#19/#11)
    r_max_fast = _eval_n(n_grid[-1], fast=True)
    q_max_fast_ok, _, _, _, _ = _thermal_duty_ok(r_max_fast)
    if (not q_max_fast_ok) or (not r_max_fast.converged):
        r_max_full, nseg_max, warn_max = _finalize_n(n_grid[-1], _eval_n(n_grid[-1], fast=False))
        if _is_final_feasible(r_max_full):
            idx_opt = len(n_grid) - 1
            r_final, nseg_used, m_warn = r_max_full, nseg_max, warn_max
            while idx_opt > 0:
                r_prev, nseg_p, warn_p = _finalize_n(n_grid[idx_opt - 1], _eval_n(n_grid[idx_opt - 1], fast=False))
                if _is_final_feasible(r_prev):
                    idx_opt -= 1
                    r_final, nseg_used, m_warn = r_prev, nseg_p, warn_p
                else:
                    break
            return _build_cand(n_grid[idx_opt], r_final, actual_nseg=nseg_used, mesh_warning=m_warn)
        # Non-monotonic safeguard (#11 & P2-2): for small grids (<= 32), certify exhaustively at FINAL resolution
        # so coarse-grid pre-elimination can never silently drop a valid interior design!
        if len(n_grid) <= 32:
            for p_idx in range(len(n_grid) - 1):
                r_pf, nseg_used, m_warn = _finalize_n(n_grid[p_idx], _eval_n(n_grid[p_idx], fast=False))
                if _is_final_feasible(r_pf):
                    return _build_cand(n_grid[p_idx], r_pf, actual_nseg=nseg_used, mesh_warning=m_warn)
            return _build_cand(n_grid[-1], r_max_full, non_exhaustive_note=False, actual_nseg=nseg_max, mesh_warning=warn_max)
        else:
            stride = max(1, (len(n_grid) - 1) // 10)
            probe_indices = list(range(0, len(n_grid) - 1, stride))
            for p_idx in probe_indices:
                r_p = _eval_n(n_grid[p_idx], fast=True)
                if _is_final_feasible(r_p):
                    r_pf, nseg_used, m_warn = _finalize_n(n_grid[p_idx], _eval_n(n_grid[p_idx], fast=False))
                    if _is_final_feasible(r_pf):
                        return _build_cand(n_grid[p_idx], r_pf, actual_nseg=nseg_used, mesh_warning=m_warn)
            return _build_cand(n_grid[-1], r_max_full, non_exhaustive_note=True, actual_nseg=nseg_max, mesh_warning=warn_max)

    # Phase 1: Binary search smallest index where converged thermal duty passes on coarse grid
    lo_i, hi_i = 0, len(n_grid) - 1
    while lo_i < hi_i:
        mid = (lo_i + hi_i) // 2
        r_mid = _eval_n(n_grid[mid], fast=True)
        q_mid_ok, _, _, _, flash_mid_ok = _thermal_duty_ok(r_mid)
        if r_mid.converged and getattr(r_mid, "property_domain_valid", True) and flash_mid_ok and q_mid_ok:
            hi_i = mid
        else:
            lo_i = mid + 1
    idx_q = lo_i

    # Phase 2: If pressure drop exceeds allowable limit, bisect upward to drop velocity/dP
    idx_opt = idx_q
    if req.enforce_dp_limit:
        def _dp_passes_fast(res: SimulationResult) -> bool:
            return (res.dp_hot.hydraulic_kPa <= req.dp_hot_max_kPa) and (res.dp_cold.hydraulic_kPa <= req.dp_cold_max_kPa)

        if not _dp_passes_fast(_eval_n(n_grid[idx_q], fast=True)):
            if not _dp_passes_fast(r_max_fast):
                idx_opt = len(n_grid) - 1
            else:
                lo_d, hi_d = idx_q, len(n_grid) - 1
                while lo_d < hi_d:
                    mid = (lo_d + hi_d) // 2
                    if _dp_passes_fast(_eval_n(n_grid[mid], fast=True)):
                        hi_d = mid
                    else:
                        lo_d = mid + 1
                idx_opt = lo_d

    # Full-resolution bidirectional verification & unified feasibility scan (covers Q, dP, convergence, and property domain)
    r_final, nseg_used, m_warn = _finalize_n(n_grid[idx_opt], _eval_n(n_grid[idx_opt], fast=False))
    if not _is_final_feasible(r_final):
        while (not _is_final_feasible(r_final)) and idx_opt + 1 < len(n_grid):
            idx_opt += 1
            r_final, nseg_used, m_warn = _finalize_n(n_grid[idx_opt], _eval_n(n_grid[idx_opt], fast=False))
    else:
        # Check immediate smaller grid point(s) in case coarse grid slightly over-estimated dP or under-estimated Q
        while idx_opt > 0:
            r_prev, nseg_p, warn_p = _finalize_n(n_grid[idx_opt - 1], _eval_n(n_grid[idx_opt - 1], fast=False))
            if _is_final_feasible(r_prev):
                idx_opt -= 1
                r_final, nseg_used, m_warn = r_prev, nseg_p, warn_p
            else:
                break

    return _build_cand(n_grid[idx_opt], r_final, actual_nseg=nseg_used, mesh_warning=m_warn)


def prepare_library_screening_solver(base_solver: Any, entry: PlateLibraryEntry) -> Any:
    """Build an isolated SolverSettings for a library plate without leaking another plate's calibration (#04)."""
    solver = copy.deepcopy(base_solver)
    if hasattr(solver, "restore_global_calibration"):
        solver.restore_global_calibration()
    if entry.is_calibrated:
        entry.apply_calibration_to_solver(solver)
    return solver


def screen_plate_library(
    base_project: PHEProject,
    entries: list[PlateLibraryEntry],
    req: SizingRequest,
    engine: Optional[PropertyEngine] = None,
    type_filter: str = "all",
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    raise_on_cancel: bool = False,
) -> list[SizingCandidate]:
    """Run automated sizing across multiple plates from the open library and rank feasible designs."""
    _validate_sizing_request(req)
    eng = engine or PropertyEngine(
        mode=base_project.solver.property_backend,
        refprop_path=base_project.solver.refprop_path,
    )
    target_entries = [e for e in entries if (type_filter == "all" or e.exchanger_type == type_filter)]
    total = len(target_entries)
    candidates: list[SizingCandidate] = []
    step = max(1, int(req.n_step))
    user_min = max(6, int(req.n_min))
    user_max = int(req.n_max)
    for idx, entry in enumerate(target_entries, start=1):
        if cancel_check is not None and cancel_check():
            if raise_on_cancel:
                raise InterruptedError("全库选型已取消或超时")
            break
        if progress_cb is not None:
            progress_cb(idx, total, f"正在评估 ({idx}/{total}): {entry.plate.name}")
        # Strict intersection anchored on user_min with user step
        eff_min_raw = max(user_min, int(entry.n_min))
        if eff_min_raw > user_min:
            rem = (eff_min_raw - user_min) % step
            n_start = eff_min_raw if rem == 0 else eff_min_raw + (step - rem)
        else:
            n_start = user_min
        n_end = min(user_max, int(entry.n_max))
        if n_start > n_end:
            candidates.append(SizingCandidate(
                plate=entry.plate, exchanger_type=entry.exchanger_type,
                feasible=False, status="片数区间不相交", n_total_opt=0,
                Q_target_kW=req.target_value if req.target_mode == "Q_kW" else 0.0,
                Q_achieved_kW=0.0, margin_pct=-100.0, A_total_m2=0.0, U_avg=0.0,
                T_hot_out_C=0.0, T_cold_out_C=0.0, dP_hot_kPa=0.0, dP_cold_kPa=0.0,
                v_port_hot=0.0, v_port_cold=0.0, result=None,
                source_entry=copy.deepcopy(entry),
            ))
            continue
        sub_req = copy.deepcopy(req)
        sub_req.n_min = n_start
        sub_req.n_max = n_end
        try:
            proj_entry = copy.deepcopy(base_project)
            if entry.exchanger_type == base_project.assembly.exchanger_type:
                proj_entry.assembly.P_design_MPa = min(proj_entry.assembly.P_design_MPa, entry.P_design_MPa)
            else:
                proj_entry.assembly.P_design_MPa = entry.P_design_MPa
            proj_entry.assembly.library_source_plate = f"{entry.exchanger_type}:{entry.plate.name}"
            proj_entry.assembly.library_n_min = int(entry.n_min)
            proj_entry.assembly.library_n_max = int(entry.n_max)
            proj_entry.assembly.library_P_design_MPa = float(entry.P_design_MPa)
            proj_entry.assembly.library_geom_digest = entry.geometry_digest()
            proj_entry.solver = prepare_library_screening_solver(base_project.solver, entry)
            cand = size_single_plate(
                proj_entry, sub_req, engine=eng,
                plate_override=entry.plate, exchanger_type_override=entry.exchanger_type,
                cancel_check=cancel_check,
            )
            cand.source_entry = copy.deepcopy(entry)
            candidates.append(cand)
        except InterruptedError:
            raise
        except Exception as exc:
            err_short = str(exc).splitlines()[0][:40]
            candidates.append(SizingCandidate(
                plate=entry.plate, exchanger_type=entry.exchanger_type,
                feasible=False, status=f"失败: {err_short}", n_total_opt=sub_req.n_min,
                Q_target_kW=req.target_value if req.target_mode == "Q_kW" else 0.0,
                Q_achieved_kW=0.0, margin_pct=-100.0, A_total_m2=9999.0, U_avg=0.0,
                T_hot_out_C=0.0, T_cold_out_C=0.0, dP_hot_kPa=0.0, dP_cold_kPa=0.0,
                v_port_hot=0.0, v_port_cold=0.0, result=None,
                source_entry=copy.deepcopy(entry),
            ))

    # Rank: feasible first, then smallest total heat transfer area (most compact / economical)
    candidates.sort(key=lambda c: (0 if c.feasible else 1, c.A_total_m2, c.dP_hot_kPa + c.dP_cold_kPa))
    return candidates

"""Design / Sizing (inverse) solver: auto-search plate count N_total and screen plate library.

Given target heat duty Q_target (or target hot/cold outlet temperature), thermal safety margin,
and allowable pressure drops on both sides, performs fast monotonic dual-constraint bisection
on integer plate count N_total (satisfying BOTH Q >= Q_req AND dP <= dP_allow).
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any, Callable, Optional

from ..models.fluid_case import unit_to_kgs
from ..models.plate import PlateGeometry
from ..models.plate_library import PlateLibraryEntry
from ..models.project import PHEProject
from ..properties.backend import PropertyEngine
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


def resolve_target_Q_kW(project: PHEProject, req: SizingRequest, eng: PropertyEngine) -> float:
    """Convert Q_target or target single-phase outlet temperature into exact target heat duty (kW)."""
    _validate_sizing_request(req)
    tval = float(req.target_value)
    if req.target_mode == "Q_kW":
        return tval

    op = project.operating
    if req.target_mode == "T_hot_out":
        st_in = _resolve_inlet_state(op.hot, eng)
        m_h = max(1e-5, unit_to_kgs(op.hot.flow_value, op.hot.flow_unit, st_in.rho))
        st_out = eng.state_TP(op.hot.fluid_id, tval, op.hot.P_in_kPa)
        if st_out.phase == "two_phase":
            raise ValueError("热侧目标出口温度落在两相区（T-P 无法唯一确定焓值），请改用「按目标换热量 Q_kW」模式进行选型")
        q_kw = m_h * (st_in.h - st_out.h) / 1000.0
        if q_kw <= 0.05:
            raise ValueError(f"热侧目标出口温度 {tval:.2f}°C 必须低于进口温度 {st_in.T_C:.2f}°C")
        return q_kw

    if req.target_mode == "T_cold_out":
        st_in = _resolve_inlet_state(op.cold, eng)
        m_c = max(1e-5, unit_to_kgs(op.cold.flow_value, op.cold.flow_unit, st_in.rho))
        st_out = eng.state_TP(op.cold.fluid_id, tval, op.cold.P_in_kPa)
        if st_out.phase == "two_phase":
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

    Q_target = resolve_target_Q_kW(proj, req, eng)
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

    cache_fast: dict[int, SimulationResult] = {}
    cache_full: dict[int, SimulationResult] = {}

    def _eval_n(n_val: int, fast: bool = True, nseg_override: int | None = None) -> SimulationResult:
        if nseg_override is not None:
            p = copy.deepcopy(proj)
            p.assembly.n_total = n_val
            p.solver.n_segments = nseg_override
            return solve_project(p, eng, cancel_check=cancel_check)
        if fast:
            if n_val not in cache_fast:
                p = copy.deepcopy(proj)
                p.assembly.n_total = n_val
                p.solver.n_segments = min(22, orig_nseg)
                cache_fast[n_val] = solve_project(p, eng, cancel_check=cancel_check)
            return cache_fast[n_val]
        if n_val not in cache_full:
            p = copy.deepcopy(proj)
            p.assembly.n_total = n_val
            p.solver.n_segments = orig_nseg
            cache_full[n_val] = solve_project(p, eng, cancel_check=cancel_check)
        return cache_full[n_val]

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

    def _thermal_duty_ok(res: SimulationResult) -> tuple[bool, bool, float]:
        """Return (meets_req, meets_target, effective_Q_target_kW) with exact outlet-pressure closure (#05)."""
        if req.target_mode == "Q_kW":
            return (res.Q_total_kW >= Q_req), (res.Q_total_kW >= Q_target), Q_target
        t_ok = _temperature_ok(res)
        if margin_frac <= 0.0:
            return t_ok, t_ok, Q_target
        if req.target_mode == "T_hot_out" and st_in_target_side is not None:
            p_out_local = max(10.0, res.P_hot_in_kPa - res.dp_hot.total_kPa)
            try:
                st_tgt = eng.state_TP(proj.operating.hot.fluid_id, float(req.target_value), p_out_local)
                st_act = eng.state_TP(proj.operating.hot.fluid_id, res.T_hot_out_C, p_out_local)
                q_tgt_local = res.m_dot_hot_kgs * (st_in_target_side.h - st_tgt.h) / 1000.0
                q_act_local = res.m_dot_hot_kgs * (st_in_target_side.h - st_act.h) / 1000.0
                if q_tgt_local > 0.0:
                    return (t_ok and q_act_local >= q_tgt_local * (1.0 + margin_frac)), t_ok, q_tgt_local
            except Exception:
                pass
        elif req.target_mode == "T_cold_out" and st_in_target_side is not None:
            p_out_local = max(10.0, res.P_cold_in_kPa - res.dp_cold.total_kPa)
            try:
                st_tgt = eng.state_TP(proj.operating.cold.fluid_id, float(req.target_value), p_out_local)
                st_act = eng.state_TP(proj.operating.cold.fluid_id, res.T_cold_out_C, p_out_local)
                q_tgt_local = res.m_dot_cold_kgs * (st_tgt.h - st_in_target_side.h) / 1000.0
                q_act_local = res.m_dot_cold_kgs * (st_act.h - st_in_target_side.h) / 1000.0
                if q_tgt_local > 0.0:
                    return (t_ok and q_act_local >= q_tgt_local * (1.0 + margin_frac)), t_ok, q_tgt_local
            except Exception:
                pass
        return (t_ok and res.Q_total_kW >= Q_req), (t_ok and res.Q_total_kW >= Q_target), Q_target

    def _is_final_feasible(res: SimulationResult) -> bool:
        q_req_ok, _, _ = _thermal_duty_ok(res)
        return (
            res.design_limits_ok and bool(res.converged)
            and bool(getattr(res, "property_domain_valid", True))
            and q_req_ok
            and _temperature_ok(res) and _dp_passes_final(res)
        )

    def _verify_high_dp_mesh(n_val: int, res: SimulationResult) -> SimulationResult:
        """Auto-refine mesh on high relative pressure drop (dP/P >= 10%) to guard against coarse-mesh bias (#08)."""
        dp_ratio = max(
            abs(res.dp_hot.total_kPa) / max(res.P_hot_in_kPa, 1.0),
            abs(res.dp_cold.total_kPa) / max(res.P_cold_in_kPa, 1.0),
        )
        if dp_ratio >= 0.10 and orig_nseg < 48:
            n_ref = min(120, max(48, orig_nseg * 2))
            res_ref = _eval_n(n_val, fast=False, nseg_override=n_ref)
            q_diff_pct = 100.0 * abs(res_ref.Q_total_kW - res.Q_total_kW) / max(abs(res_ref.Q_total_kW), 1e-3)
            if q_diff_pct > 2.0:
                res_ref.warnings.append(
                    f"高相对压降 (ΔP/P={dp_ratio*100:.1f}%) 自动加密复核 ({orig_nseg}→{n_ref} 段，ΔQ={q_diff_pct:.2f}%)"
                )
            return res_ref
        return res

    def _build_cand(n_val: int, res: SimulationResult, non_exhaustive_note: bool = False) -> SizingCandidate:
        q_meets_req, q_meets_tgt, q_tgt_eff = _thermal_duty_ok(res)
        margin = 100.0 * (res.Q_total_kW - q_tgt_eff) / max(q_tgt_eff, 0.1)
        conv_ok = bool(res.converged)
        prop_ok = bool(getattr(res, "property_domain_valid", True))
        dp_ok_f = _dp_passes_final(res)
        feasible = _is_final_feasible(res)
        if feasible:
            status = "满足设计"
        elif not res.design_limits_ok:
            status = "设计压力、温度或流程不符合要求"
        elif not conv_ok:
            status = "未收敛/夹点"
        elif not prop_ok:
            status = "物性越界/压力无效"
        elif not _temperature_ok(res):
            status = "实际出口温度未达标"
        elif not dp_ok_f:
            status = "压降超限"
        elif q_meets_tgt and not q_meets_req:
            status = "余量不足"
        else:
            status = "面积不足"
        if (not feasible) and non_exhaustive_note:
            status = f"{status}（快速筛选未穷举）"
        return SizingCandidate(
            plate=proj.plate, exchanger_type=proj.assembly.exchanger_type,
            feasible=feasible, status=status, n_total_opt=n_val,
            Q_target_kW=q_tgt_eff, Q_achieved_kW=res.Q_total_kW, margin_pct=margin,
            A_total_m2=res.A_total_m2, U_avg=res.U_avg,
            T_hot_out_C=res.T_hot_out_C, T_cold_out_C=res.T_cold_out_C,
            dP_hot_kPa=res.dp_hot.hydraulic_kPa, dP_cold_kPa=res.dp_cold.hydraulic_kPa,
            v_port_hot=res.v_port_hot, v_port_cold=res.v_port_cold,
            result=res,
        )

    # Small grids are cheap to certify. Large searches can explicitly request
    # a proof of minimality instead of assuming a monotone response.
    if req.strict_minimum or len(n_grid) <= 8:
        last_cand: Optional[SizingCandidate] = None
        for n in n_grid:
            res_n = _eval_n(n, fast=False)
            if _is_final_feasible(res_n):
                res_n = _verify_high_dp_mesh(n, res_n)
            cand = _build_cand(n, res_n)
            last_cand = cand
            if cand.feasible:
                return cand
        assert last_cand is not None
        return last_cand

    # Check upper bound on coarse grid first; if coarse undershoots, verify full-res before rejecting (#19/#11)
    r_max_fast = _eval_n(n_grid[-1], fast=True)
    q_max_fast_ok, _, _ = _thermal_duty_ok(r_max_fast)
    if (not q_max_fast_ok) or (not r_max_fast.converged):
        r_max_full = _eval_n(n_grid[-1], fast=False)
        if _is_final_feasible(r_max_full):
            idx_opt = len(n_grid) - 1
            r_final = r_max_full
            while idx_opt > 0:
                r_prev = _eval_n(n_grid[idx_opt - 1], fast=False)
                if _is_final_feasible(r_prev):
                    idx_opt -= 1
                    r_final = r_prev
                else:
                    break
            r_final = _verify_high_dp_mesh(n_grid[idx_opt], r_final)
            return _build_cand(n_grid[idx_opt], r_final)
        # Non-monotonic safeguard (#11): probe interior grid points before declaring infeasible
        if len(n_grid) <= 32:
            probe_indices = list(range(len(n_grid) - 1))
            exhaustive = True
        else:
            stride = max(1, (len(n_grid) - 1) // 10)
            probe_indices = list(range(0, len(n_grid) - 1, stride))
            exhaustive = False
        for p_idx in probe_indices:
            r_p = _eval_n(n_grid[p_idx], fast=True)
            if _is_final_feasible(r_p):
                r_pf = _eval_n(n_grid[p_idx], fast=False)
                if _is_final_feasible(r_pf):
                    r_pf = _verify_high_dp_mesh(n_grid[p_idx], r_pf)
                    if _is_final_feasible(r_pf):
                        return _build_cand(n_grid[p_idx], r_pf)
        return _build_cand(n_grid[-1], r_max_full, non_exhaustive_note=(not exhaustive))

    # Phase 1: Binary search smallest index where converged thermal duty passes on coarse grid
    lo_i, hi_i = 0, len(n_grid) - 1
    while lo_i < hi_i:
        mid = (lo_i + hi_i) // 2
        r_mid = _eval_n(n_grid[mid], fast=True)
        q_mid_ok, _, _ = _thermal_duty_ok(r_mid)
        if r_mid.converged and getattr(r_mid, "property_domain_valid", True) and q_mid_ok:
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

    # Full-resolution verification & unified feasibility scan (covers Q, dP, convergence, and property domain)
    r_final = _eval_n(n_grid[idx_opt], fast=False)
    if not _is_final_feasible(r_final):
        while (not _is_final_feasible(r_final)) and idx_opt + 1 < len(n_grid):
            idx_opt += 1
            r_final = _eval_n(n_grid[idx_opt], fast=False)
    else:
        # Check immediate smaller grid point(s) in case coarse grid slightly over-estimated dP or under-estimated Q
        while idx_opt > 0:
            r_prev = _eval_n(n_grid[idx_opt - 1], fast=False)
            if _is_final_feasible(r_prev):
                idx_opt -= 1
                r_final = r_prev
            else:
                break

    if _is_final_feasible(r_final):
        r_ref = _verify_high_dp_mesh(n_grid[idx_opt], r_final)
        if _is_final_feasible(r_ref):
            r_final = r_ref
        else:
            r_final = r_ref
            while (not _is_final_feasible(r_final)) and idx_opt + 1 < len(n_grid):
                idx_opt += 1
                r_cand = _eval_n(n_grid[idx_opt], fast=False)
                r_final = _verify_high_dp_mesh(n_grid[idx_opt], r_cand) if _is_final_feasible(r_cand) else r_cand

    return _build_cand(n_grid[idx_opt], r_final)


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

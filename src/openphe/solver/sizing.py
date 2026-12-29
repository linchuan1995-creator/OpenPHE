"""Design / Sizing (inverse) solver: auto-search plate count N_total and screen plate library.

Given target heat duty Q_target (or target hot/cold outlet temperature), thermal safety margin,
and allowable pressure drops on both sides, performs fast monotonic dual-constraint bisection
on integer plate count N_total (satisfying BOTH Q >= Q_req AND dP <= dP_allow).
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Callable, Optional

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


def resolve_target_Q_kW(project: PHEProject, req: SizingRequest, eng: PropertyEngine) -> float:
    """Convert Q_target or target single-phase outlet temperature into exact target heat duty (kW)."""
    if req.target_mode == "Q_kW":
        return max(0.1, float(req.target_value))

    op = project.operating
    if req.target_mode == "T_hot_out":
        st_in = _resolve_inlet_state(op.hot, eng)
        m_h = max(1e-5, unit_to_kgs(op.hot.flow_value, op.hot.flow_unit, st_in.rho))
        st_out = eng.state_TP(op.hot.fluid_id, float(req.target_value), op.hot.P_in_kPa)
        if st_out.phase == "two_phase":
            raise ValueError("热侧目标出口温度落在两相区（T-P 无法唯一确定焓值），请改用「按目标换热量 Q_kW」模式进行选型")
        q_kw = m_h * (st_in.h - st_out.h) / 1000.0
        if q_kw <= 0.05:
            raise ValueError(f"热侧目标出口温度 {req.target_value:.2f}°C 必须低于进口温度 {st_in.T_C:.2f}°C")
        return q_kw

    if req.target_mode == "T_cold_out":
        st_in = _resolve_inlet_state(op.cold, eng)
        m_c = max(1e-5, unit_to_kgs(op.cold.flow_value, op.cold.flow_unit, st_in.rho))
        st_out = eng.state_TP(op.cold.fluid_id, float(req.target_value), op.cold.P_in_kPa)
        if st_out.phase == "two_phase":
            raise ValueError("冷侧目标出口温度落在两相区（T-P 无法唯一确定焓值），请改用「按目标换热量 Q_kW」模式进行选型")
        q_kw = m_c * (st_out.h - st_in.h) / 1000.0
        if q_kw <= 0.05:
            raise ValueError(f"冷侧目标出口温度 {req.target_value:.2f}°C 必须高于进口温度 {st_in.T_C:.2f}°C")
        return q_kw

    return max(0.1, float(req.target_value))


def size_single_plate(
    base_project: PHEProject,
    req: SizingRequest,
    engine: Optional[PropertyEngine] = None,
    plate_override: Optional[PlateGeometry] = None,
    exchanger_type_override: Optional[str] = None,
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
    Q_req = Q_target * (1.0 + max(0.0, float(req.safety_margin_pct)) / 100.0)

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

    cache: dict[int, SimulationResult] = {}

    def _eval_n(n_val: int, fast: bool = True) -> SimulationResult:
        if (not fast) or (n_val not in cache):
            p = copy.deepcopy(proj)
            p.assembly.n_total = n_val
            p.solver.n_segments = min(22, orig_nseg) if fast else orig_nseg
            res = solve_project(p, eng)
            if fast:
                cache[n_val] = res
            return res
        return cache[n_val]

    # Check upper bound first
    r_max = _eval_n(n_grid[-1], fast=True)
    if r_max.Q_total_kW < Q_req:
        r_final = _eval_n(n_grid[-1], fast=False)
        margin = 100.0 * (r_final.Q_total_kW - Q_target) / max(Q_target, 0.1)
        if not r_final.converged:
            status = "未收敛/夹点"
        elif not getattr(r_final, "property_domain_valid", True):
            status = "物性越界/压力无效"
        else:
            status = "面积不足" if r_final.Q_total_kW < Q_target else "余量不足"
        return SizingCandidate(
            plate=proj.plate, exchanger_type=proj.assembly.exchanger_type,
            feasible=False, status=status, n_total_opt=n_grid[-1],
            Q_target_kW=Q_target, Q_achieved_kW=r_final.Q_total_kW, margin_pct=margin,
            A_total_m2=r_final.A_total_m2, U_avg=r_final.U_avg,
            T_hot_out_C=r_final.T_hot_out_C, T_cold_out_C=r_final.T_cold_out_C,
            dP_hot_kPa=r_final.dp_hot.hydraulic_kPa, dP_cold_kPa=r_final.dp_cold.hydraulic_kPa,
            v_port_hot=r_final.v_port_hot, v_port_cold=r_final.v_port_cold,
            result=r_final,
        )

    # Phase 1: Binary search smallest index where converged Q >= Q_req
    lo_i, hi_i = 0, len(n_grid) - 1
    while lo_i < hi_i:
        mid = (lo_i + hi_i) // 2
        r_mid = _eval_n(n_grid[mid], fast=True)
        if r_mid.converged and getattr(r_mid, "property_domain_valid", True) and r_mid.Q_total_kW >= Q_req:
            hi_i = mid
        else:
            lo_i = mid + 1
    idx_q = lo_i

    # Phase 2: If pressure drop exceeds allowable limit, bisect upward to drop velocity/dP
    idx_opt = idx_q
    dp_ok = True
    if req.enforce_dp_limit:
        def _dp_passes(res: SimulationResult) -> bool:
            return (res.dp_hot.hydraulic_kPa <= req.dp_hot_max_kPa) and (res.dp_cold.hydraulic_kPa <= req.dp_cold_max_kPa)

        if not _dp_passes(_eval_n(n_grid[idx_q], fast=True)):
            if not _dp_passes(r_max):
                dp_ok = False
                idx_opt = len(n_grid) - 1
            else:
                lo_d, hi_d = idx_q, len(n_grid) - 1
                while lo_d < hi_d:
                    mid = (lo_d + hi_d) // 2
                    if _dp_passes(_eval_n(n_grid[mid], fast=True)):
                        hi_d = mid
                    else:
                        lo_d = mid + 1
                idx_opt = lo_d

    n_opt = n_grid[idx_opt]
    r_final = _eval_n(n_opt, fast=False)
    # Re-verify full-resolution result against Q_req; step up if fast-grid discretization slightly undershot
    while r_final.Q_total_kW < Q_req * 0.999 and idx_opt + 1 < len(n_grid):
        idx_opt += 1
        n_opt = n_grid[idx_opt]
        r_final = _eval_n(n_opt, fast=False)

    margin = 100.0 * (r_final.Q_total_kW - Q_target) / max(Q_target, 0.1)
    dp_actually_ok = (not req.enforce_dp_limit) or (
        r_final.dp_hot.hydraulic_kPa <= req.dp_hot_max_kPa * 1.005
        and r_final.dp_cold.hydraulic_kPa <= req.dp_cold_max_kPa * 1.005
    )
    conv_ok = bool(r_final.converged)
    prop_ok = bool(getattr(r_final, "property_domain_valid", True))
    q_meets_req = r_final.Q_total_kW >= Q_req * 0.999
    q_meets_tgt = r_final.Q_total_kW >= Q_target * 0.999
    feasible = conv_ok and prop_ok and dp_ok and dp_actually_ok and q_meets_req
    if feasible:
        status = "满足设计"
    elif not conv_ok:
        status = "未收敛/夹点"
    elif not prop_ok:
        status = "物性越界/压力无效"
    elif not dp_actually_ok:
        status = "压降超限"
    elif q_meets_tgt and not q_meets_req:
        status = "余量不足"
    else:
        status = "面积不足"

    return SizingCandidate(
        plate=proj.plate, exchanger_type=proj.assembly.exchanger_type,
        feasible=feasible, status=status, n_total_opt=n_opt,
        Q_target_kW=Q_target, Q_achieved_kW=r_final.Q_total_kW, margin_pct=margin,
        A_total_m2=r_final.A_total_m2, U_avg=r_final.U_avg,
        T_hot_out_C=r_final.T_hot_out_C, T_cold_out_C=r_final.T_cold_out_C,
        dP_hot_kPa=r_final.dp_hot.hydraulic_kPa, dP_cold_kPa=r_final.dp_cold.hydraulic_kPa,
        v_port_hot=r_final.v_port_hot, v_port_cold=r_final.v_port_cold,
        result=r_final,
    )


def screen_plate_library(
    base_project: PHEProject,
    entries: list[PlateLibraryEntry],
    req: SizingRequest,
    engine: Optional[PropertyEngine] = None,
    type_filter: str = "all",
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> list[SizingCandidate]:
    """Run automated sizing across multiple plates from the open library and rank feasible designs."""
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
            if entry.is_calibrated:
                entry.apply_calibration_to_solver(proj_entry.solver)
            cand = size_single_plate(
                proj_entry, sub_req, engine=eng,
                plate_override=entry.plate, exchanger_type_override=entry.exchanger_type,
            )
            cand.source_entry = copy.deepcopy(entry)
            candidates.append(cand)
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

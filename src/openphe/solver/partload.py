"""Part-load performance matrix (25% / 50% / 75% / 100% IPLV verification)."""

from __future__ import annotations

import copy
import csv
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from ..models.project import PHEProject
from ..properties.backend import PropertyEngine
from ..properties.catalog import AQUEOUS_SOLUTIONS, build_solution_id, parse_solution_id
from .segmented import SimulationResult, solve_project


def prepare_sweep_point(
    base_project: PHEProject,
    var_code: str,
    value: float,
    mesh_mode: str = "design",
) -> tuple[PHEProject, float]:
    """Validate and apply one parametric sweep point without silent out-of-range clamping or mesh downgrade (F06).

    Returns ``(project_copy, actual_value)`` where ``actual_value`` is the exact parameter applied
    to ``project_copy``. Raises ``ValueError`` when ``value`` is outside valid physical bounds.
    """
    if mesh_mode not in ("design", "fast"):
        raise ValueError(f"未知网格模式 '{mesh_mode}'，仅支持 'design' 或 'fast'")
    v_req = float(value)
    if not math.isfinite(v_req):
        raise ValueError(f"扫描参数值无效: {value}")

    proj = copy.deepcopy(base_project)
    if mesh_mode == "fast":
        proj.solver.n_segments = min(24, max(12, int(proj.solver.n_segments)))

    if var_code == "n_total":
        if v_req < 6.0 - 1e-9 or v_req > 1000.0 + 1e-9:
            raise ValueError(f"总板片数 N_total 扫描值 {v_req:g} 超出有效范围 [6, 1000]")
        n_int = int(round(v_req))
        if n_int < 6 or n_int > 1000:
            raise ValueError(f"总板片数 N_total 扫描值 {v_req:g} 超出有效范围 [6, 1000]")
        proj.assembly.n_total = n_int
        v_actual = float(n_int)
    elif var_code == "hot_flow":
        if v_req <= 0.0:
            raise ValueError(f"热侧流量扫描值 {v_req:g} 必须大于 0")
        proj.operating.hot.flow_value = v_req
        v_actual = v_req
    elif var_code == "cold_flow":
        if v_req <= 0.0:
            raise ValueError(f"冷侧流量扫描值 {v_req:g} 必须大于 0")
        proj.operating.cold.flow_value = v_req
        v_actual = v_req
    elif var_code == "beta":
        if v_req < 20.0 - 1e-9 or v_req > 72.0 + 1e-9:
            raise ValueError(f"波纹角 β 扫描值 {v_req:g}° 超出有效物理范围 [20°, 72°]")
        proj.plate.beta = v_req
        v_actual = v_req
    elif var_code == "T_hot_in":
        proj.operating.hot.T_in_C = v_req
        v_actual = v_req
    elif var_code in ("cold_conc", "hot_conc"):
        side_spec = proj.operating.cold if var_code == "cold_conc" else proj.operating.hot
        side_cn = "冷侧" if var_code == "cold_conc" else "热侧"
        parsed = parse_solution_id(side_spec.fluid_id)
        if parsed is None:
            raise ValueError(
                f"{side_cn}当前工质 {side_spec.fluid_id!r} 不是可调浓度水溶液，不能执行浓度扫描（请先选择丙二醇/乙二醇/盐水等水溶液介质）"
            )
        sk = parsed[0]
        sol_spec = AQUEOUS_SOLUTIONS[sk]
        if v_req < sol_spec.min_wt_pct - 1e-9 or v_req > sol_spec.max_wt_pct + 1e-9:
            raise ValueError(
                f"{side_cn} {sol_spec.label_cn} ({sk}) 浓度扫描值 {v_req:g}% 超出有效物性范围 [{sol_spec.min_wt_pct:g}%, {sol_spec.max_wt_pct:g}%]"
            )
        v_clamped = max(sol_spec.min_wt_pct, min(sol_spec.max_wt_pct, v_req))
        side_spec.fluid_id = build_solution_id(sk, v_clamped)
        side_spec.concentration_pct = v_clamped
        side_spec.conc_basis = "wt%"
        v_actual = v_clamped
    else:
        raise ValueError(f"未知扫描变量: {var_code}")

    return proj, v_actual


@dataclass
class PartLoadPoint:
    """Computed performance at a single part-load ratio."""

    load_pct: float
    Q_kW: float
    U_avg: float
    U_clean: float
    T_hot_out_C: float
    T_cold_out_C: float
    dP_hot_kPa: float
    dP_cold_kPa: float
    T_wall_min_C: float
    min_freeze_margin_K: Optional[float]
    charge_hot_kg: float
    charge_cold_kg: float
    maldist_max: float
    result: SimulationResult
    converged: bool = True
    design_limits_ok: bool = True
    dp_limits_ok: bool = True
    property_domain_valid: bool = True
    usable: bool = True
    n_segments: int = 0
    warnings: list[str] = field(default_factory=list)


def run_part_load_matrix(
    base_project: PHEProject,
    load_percents: tuple[float, ...] = (25.0, 50.0, 75.0, 100.0),
    control_mode: str = "both_variable",    # "both_variable" | "cold_variable" | "hot_variable"
    engine: Optional[PropertyEngine] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    mesh_mode: str = "design",              # "design" (exact base n_segments) | "fast" (<=24 for part-load)
) -> list[PartLoadPoint]:
    """Evaluate exchanger performance across part-load flow-ratio operating points (IPLV matrix).

    Note: ``load_percents`` scales mass flow rates (and distributor dP quadratically) relative to
    the base operating point. Non-positive percentages (<= 0%) are rejected instead of being
    silently clamped to 5%. In ``mesh_mode="design"`` (default), every load point preserves
    ``base_project.solver.n_segments`` verbatim; ``mesh_mode="fast"`` keeps 100% at the base
    discretization and caps part-load points at 24 segments.
    """
    if mesh_mode not in ("design", "fast"):
        raise ValueError(f"未知网格模式 '{mesh_mode}'，仅支持 'design' 或 'fast'")
    eng = engine or PropertyEngine(
        mode=base_project.solver.property_backend,
        refprop_path=base_project.solver.refprop_path,
    )
    out: list[PartLoadPoint] = []
    if control_mode not in ("both_variable", "hot_variable", "cold_variable"):
        raise ValueError("未知部分负荷控制模式")
    for pct in load_percents:
        if cancel_check is not None and cancel_check():
            raise InterruptedError("计算已取消")
        pct_val = float(pct)
        if not 0.0 < pct_val <= 150.0:
            raise ValueError(f"部分负荷流量比例必须在 (0%, 150%] 范围内（当前 {pct_val:.1f}%；0% 停机工况不可按 5% 替代）")
        frac = pct_val / 100.0
        proj = copy.deepcopy(base_project)
        # Preserve exact base discretization in design mode (and always at 100% design point)
        if mesh_mode == "fast" and abs(pct_val - 100.0) > 1e-6:
            proj.solver.n_segments = min(24, max(12, int(proj.solver.n_segments)))
        if control_mode in ("both_variable", "hot_variable"):
            proj.operating.hot.flow_value = proj.operating.hot.flow_value * frac
            proj.operating.hot.dP_distributor_kPa *= frac * frac
        if control_mode in ("both_variable", "cold_variable"):
            proj.operating.cold.flow_value = proj.operating.cold.flow_value * frac
            proj.operating.cold.dP_distributor_kPa *= frac * frac

        res = solve_project(proj, eng, cancel_check=cancel_check, verify_mesh=False)
        margins = [m for m in (res.freeze_margin_hot_K, res.freeze_margin_cold_K) if m is not None]
        min_frz = min(margins) if margins else None
        dp_ok = bool(res.dp_limits_ok)
        usable = bool(res.converged and res.design_limits_ok and res.property_domain_valid and dp_ok)
        out.append(PartLoadPoint(
            load_pct=pct_val,
            Q_kW=res.Q_total_kW,
            U_avg=res.U_avg,
            U_clean=res.U_clean,
            T_hot_out_C=res.T_hot_out_C,
            T_cold_out_C=res.T_cold_out_C,
            dP_hot_kPa=res.dp_hot.hydraulic_kPa,
            dP_cold_kPa=res.dp_cold.hydraulic_kPa,
            T_wall_min_C=res.T_wall_min_C,
            min_freeze_margin_K=min_frz,
            charge_hot_kg=res.charge_hot_kg,
            charge_cold_kg=res.charge_cold_kg,
            maldist_max=max(res.maldist_m2_hot, res.maldist_m2_cold),
            result=res,
            converged=res.converged,
            design_limits_ok=res.design_limits_ok,
            dp_limits_ok=dp_ok,
            property_domain_valid=res.property_domain_valid,
            usable=usable,
            n_segments=len(res.segments),
            warnings=list(res.warnings),
        ))
    return out


def export_part_load_csv(points: list[PartLoadPoint], filepath: str | Path) -> Path:
    """Export part-load matrix to UTF-8 BOM CSV."""
    out = Path(filepath)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([
            "负荷_%", "换热量Q_kW", "总传热系数U_Wm2K", "洁净U_Wm2K",
            "热侧出口T_C", "冷侧出口T_C", "热侧水力dP_kPa", "冷侧水力dP_kPa",
            "最低壁温_C", "防冻裕度_K", "热侧充注量_kg", "冷侧充注量_kg", "最大偏流m2",
            "分段数", "收敛状态", "设计限值", "压降限值", "物性域", "工程可用", "关键告警",
        ])
        for pt in points:
            frz = f"{pt.min_freeze_margin_K:.2f}" if pt.min_freeze_margin_K is not None else "-"
            w.writerow([
                f"{pt.load_pct:.0f}", f"{pt.Q_kW:.2f}", f"{pt.U_avg:.1f}", f"{pt.U_clean:.1f}",
                f"{pt.T_hot_out_C:.2f}", f"{pt.T_cold_out_C:.2f}",
                f"{pt.dP_hot_kPa:.2f}", f"{pt.dP_cold_kPa:.2f}",
                f"{pt.T_wall_min_C:.2f}", frz,
                f"{pt.charge_hot_kg:.3f}", f"{pt.charge_cold_kg:.3f}", f"{pt.maldist_max:.3f}",
                str(pt.n_segments),
                "已收敛" if pt.converged else "未收敛",
                "通过" if pt.design_limits_ok else "超限",
                "达标" if pt.dp_limits_ok else "超限",
                "正常" if pt.property_domain_valid else "越界",
                "可用" if pt.usable else "不可用",
                " | ".join(pt.warnings),
            ])
    return out

"""Part-load performance matrix (25% / 50% / 75% / 100% IPLV verification)."""

from __future__ import annotations

import copy
import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ..models.project import PHEProject
from ..properties.backend import PropertyEngine
from .segmented import SimulationResult, solve_project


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


def run_part_load_matrix(
    base_project: PHEProject,
    load_percents: tuple[float, ...] = (25.0, 50.0, 75.0, 100.0),
    control_mode: str = "both_variable",    # "both_variable" | "cold_variable" | "hot_variable"
    engine: Optional[PropertyEngine] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> list[PartLoadPoint]:
    """Evaluate exchanger performance across part-load flow-ratio operating points (IPLV matrix).

    Note: ``load_percents`` scales mass flow rates (and distributor dP quadratically) relative to
    the base operating point. Non-positive percentages (<= 0%) are rejected instead of being
    silently clamped to 5%, and 100% reuses ``base_project.solver.n_segments`` verbatim so it
    matches the design-point calculation identically.
    """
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
        # Preserve exact base discretization at 100% design point; use moderate grid for part-load sweep
        if abs(pct_val - 100.0) > 1e-6:
            proj.solver.n_segments = min(24, max(16, proj.solver.n_segments))
        if control_mode in ("both_variable", "hot_variable"):
            proj.operating.hot.flow_value = proj.operating.hot.flow_value * frac
            proj.operating.hot.dP_distributor_kPa *= frac * frac
        if control_mode in ("both_variable", "cold_variable"):
            proj.operating.cold.flow_value = proj.operating.cold.flow_value * frac
            proj.operating.cold.dP_distributor_kPa *= frac * frac

        res = solve_project(proj, eng, cancel_check=cancel_check)
        margins = [m for m in (res.freeze_margin_hot_K, res.freeze_margin_cold_K) if m is not None]
        min_frz = min(margins) if margins else None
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
            "最低壁温_C", "防冻裕度_K", "热侧充注量_kg", "冷侧充注量_kg", "最大偏流m2", "收敛状态",
        ])
        for pt in points:
            frz = f"{pt.min_freeze_margin_K:.2f}" if pt.min_freeze_margin_K is not None else "-"
            w.writerow([
                f"{pt.load_pct:.0f}", f"{pt.Q_kW:.2f}", f"{pt.U_avg:.1f}", f"{pt.U_clean:.1f}",
                f"{pt.T_hot_out_C:.2f}", f"{pt.T_cold_out_C:.2f}",
                f"{pt.dP_hot_kPa:.2f}", f"{pt.dP_cold_kPa:.2f}",
                f"{pt.T_wall_min_C:.2f}", frz,
                f"{pt.charge_hot_kg:.3f}", f"{pt.charge_cold_kg:.3f}", f"{pt.maldist_max:.3f}",
                "已收敛" if pt.converged else "未收敛",
            ])
    return out

"""Bounded, opt-in axial-grid sensitivity check for a single operating point.

Iteration convergence is not grid convergence. Compare independent uniform grids;
never change the input project, model coefficients, or the solver's validity flags.
The two successive comparisons are an engineering sensitivity check, not a proof
of discretization error or experimental accuracy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .segmented import SimulationResult


@dataclass
class MeshStep:
    coarse_n: int
    fine_n: int
    q_change_pct: float
    hydraulic_dp_change_pct: float
    net_dp_change_pct: float
    outlet_temperature_change_K: float
    min_wall_temperature_change_K: float
    zone_change_pp: float
    outlet_quality_change: float
    validity_ok: bool
    decision_unchanged: bool
    phases_unchanged: bool
    stable: bool
    phase_note: str = ""


@dataclass
class MeshVerification:
    status: str = "fixed"  # fixed | stable | limit | insufficient | invalid
    requested_n: int = 0
    actual_n: int = 0
    grids: list[int] = field(default_factory=list)
    steps: list[MeshStep] = field(default_factory=list)
    message: str = ""


def _rel_pct(a: float, b: float, floor: float) -> float:
    if not (math.isfinite(a) and math.isfinite(b)):
        return math.inf
    return 100.0 * abs(a - b) / max(abs(b), floor)


def _abs_delta(a: float, b: float) -> float:
    return abs(a - b) if math.isfinite(a) and math.isfinite(b) else math.inf


def phase_resolution(result: SimulationResult) -> tuple[tuple, str]:
    """Count distinct runs in axial order, including phases seen only at a face.

    A one-cell zone has no interior pair. Two cells is a minimum diagnostic
    guard, not a claim of spatial accuracy. Ignore supercritical transitions.
    """
    signatures, notes = [], []
    for side, label in (("hot", "热侧"), ("cold", "冷侧")):
        phases = [getattr(s, "phase_" + side, "") for s in result.segments]
        if not phases or not all(phases):
            continue
        faces = (getattr(result, "phase_" + side + "_channel_in", ""),
                 getattr(result, "phase_" + side + "_channel_out", ""))
        observed = set(phases).union(faces) - {""}
        if "two_phase" not in observed and not {"liquid", "vapor"} <= observed:
            continue
        runs = []
        for phase in phases:
            if not runs or runs[-1][0] != phase:
                runs.append([phase, 0])
            runs[-1][1] += 1
        signatures.append((side, faces, tuple(k for k, _ in runs)))
        for phase, name in (("liquid", "液相"), ("two_phase", "两相"), ("vapor", "汽相")):
            if phase not in observed and not (phase == "two_phase" and {"liquid", "vapor"} <= observed):
                continue
            count = min((n for k, n in runs if k == phase), default=0)
            if count < 2:
                notes.append(f"{label}{name}区仅 {count} 个连续单元")
    return tuple(signatures), "；".join(notes)


def phase_grid_note(coarse: SimulationResult, fine: SimulationResult) -> str:
    a, _ = phase_resolution(coarse)
    b, note = phase_resolution(fine)
    return note or ("流道相区序列发生变化" if a != b else "")


def compare_grids(coarse: SimulationResult, fine: SimulationResult) -> MeshStep:
    """Compare independent solutions, using the finer grid as the reference.

    For near-zero pressure losses use a 5 kPa normalizing floor, equivalent to
    a 0.05 kPa absolute tolerance at the 1% threshold. Signed net loss is
    evaluated separately from the nonnegative hydraulic loss.
    """
    q = _rel_pct(coarse.Q_total_kW, fine.Q_total_kW, 0.01)
    hyd = max(_rel_pct(a.hydraulic_kPa, b.hydraulic_kPa, 5.0)
              for a, b in ((coarse.dp_hot, fine.dp_hot), (coarse.dp_cold, fine.dp_cold)))
    net = max(_rel_pct(a.total_kPa, b.total_kPa, 5.0)
              for a, b in ((coarse.dp_hot, fine.dp_hot), (coarse.dp_cold, fine.dp_cold)))
    tout = max(_abs_delta(coarse.T_hot_out_C, fine.T_hot_out_C),
               _abs_delta(coarse.T_cold_out_C, fine.T_cold_out_C))
    wall = max(_abs_delta(coarse.T_wall_hot_min_C, fine.T_wall_hot_min_C),
               _abs_delta(coarse.T_wall_cold_min_C, fine.T_wall_cold_min_C))
    zone = max(_abs_delta(getattr(a, k), getattr(b, k))
               for a, b in ((coarse.zones_hot, fine.zones_hot), (coarse.zones_cold, fine.zones_cold))
               for k in ("subcooled_area_pct", "two_phase_area_pct", "superheated_area_pct"))
    quality = max(math.inf if not (math.isfinite(a) and math.isfinite(b)) else
                  _abs_delta(a, b) if (0.0 <= a <= 1.0 and 0.0 <= b <= 1.0) else 0.0
                  for a, b in ((coarse.x_hot_out, fine.x_hot_out), (coarse.x_cold_out, fine.x_cold_out)))
    valid = all(r.converged and r.property_domain_valid and r.pressure_converged
                and r.multipass_converged for r in (coarse, fine))
    decisions = (coarse.design_limits_ok, coarse.dp_limits_ok, coarse.regime_hot.dryout_risk,
                 coarse.regime_cold.dryout_risk) == (fine.design_limits_ok, fine.dp_limits_ok,
                                                    fine.regime_hot.dryout_risk, fine.regime_cold.dryout_risk)
    phases = (coarse.phase_hot_out, coarse.phase_cold_out) == (fine.phase_hot_out, fine.phase_cold_out)
    metrics = (q, hyd, net, tout, wall, zone, quality)
    phase_note = phase_grid_note(coarse, fine)
    stable = (valid and decisions and phases and not phase_note and all(math.isfinite(v) for v in metrics)
              and len(fine.segments) > len(coarse.segments)
              and q <= 0.5 and hyd <= 1.0 and net <= 1.0 and tout <= 0.10
              and wall <= 0.20 and zone <= 2.0 and quality <= 0.01)
    return MeshStep(len(coarse.segments), len(fine.segments), *metrics, valid, decisions, phases, stable, phase_note)


def next_grid(n: int) -> int:
    return min(120, max(n + 10, math.ceil(1.5 * n)))

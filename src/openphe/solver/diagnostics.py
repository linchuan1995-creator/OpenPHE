"""HTRI-grade engineering diagnostics: resistance breakdown, shear/erosion checks, and two-phase regime analysis.

All equations are clean-room implementations of published open-literature and industry standards:
- Thermal resistance decomposition: VDI Heat Atlas / Shah & Sekulic (2003)
- Wall shear stress anti-fouling criterion: Shah & Focke (1988) / Muller-Steinhagen (2000)
- Port/nozzle kinetic energy (rho * v^2) erosion/vibration limits: TEMA Standards (RCB-4.6)
- Two-phase flow boiling confinement & regime criteria: Amalfi, Vakili-Farahani & Thome (2016)
- Two-phase gravity vs shear-controlled condensation criterion: Longo, Righetti & Zilio (2015)
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

from ..properties.backend import SaturationState


@dataclass
class ThermalResistanceBreakdown:
    """Area-averaged thermal resistance shares (%) summing to 100%."""

    R_hot_pct: float = 0.0
    R_cold_pct: float = 0.0
    R_wall_pct: float = 0.0
    R_foul_hot_pct: float = 0.0
    R_foul_cold_pct: float = 0.0
    R_total_m2K_W: float = 0.0
    controlling_mechanism: str = ""


@dataclass
class MechanicalHydraulicDiagnostics:
    """Wall shear stress (fouling indicator) & port kinetic energy rho*v^2 (erosion/vibration)."""

    wall_shear_hot_Pa: float = 0.0
    wall_shear_cold_Pa: float = 0.0
    port_rho_v2_hot_Pa: float = 0.0
    port_rho_v2_cold_Pa: float = 0.0
    fouling_shear_status_hot: str = ""
    fouling_shear_status_cold: str = ""
    erosion_status_hot: str = ""
    erosion_status_cold: str = ""


@dataclass
class TwoPhaseRegimeSummary:
    """Dimensionless two-phase flow regime & dryout/flooding diagnostic summary for one side."""

    active: bool = False
    mode: str = ""                      # "evap" | "cond"
    Bo_avg: float = 0.0                 # Boiling number q / (G * h_fg)
    Xtt_avg: float = 0.0                # Lockhart-Martinelli parameter
    Bd_avg: float = 0.0                 # Bond number (rho_l - rho_g)*g*De^2 / sigma
    Re_eq_avg: float = 0.0              # Equivalent two-phase Reynolds number
    dominant_regime: str = "单相流"
    secondary_metric_label: str = ""
    dryout_risk: bool = False
    dryout_note: str = ""
    dryout_model_enabled: bool = True
    dryout_model_onset: float = 0.88
    dryout_model_triggered_segs: int = 0


def compute_resistance_breakdown(
    h_hot_avg: float,
    h_cold_avg: float,
    R_wall: float,
    R_foul_hot: float,
    R_foul_cold: float,
) -> ThermalResistanceBreakdown:
    """Compute percentage contribution of all 5 thermal resistances to overall 1/U."""
    r_h = 1.0 / max(h_hot_avg, 1.0)
    r_c = 1.0 / max(h_cold_avg, 1.0)
    r_w = max(0.0, R_wall)
    r_fh = max(0.0, R_foul_hot)
    r_fc = max(0.0, R_foul_cold)
    r_tot = max(r_h + r_c + r_w + r_fh + r_fc, 1e-9)

    p_h = 100.0 * r_h / r_tot
    p_c = 100.0 * r_c / r_tot
    p_w = 100.0 * r_w / r_tot
    p_fh = 100.0 * r_fh / r_tot
    p_fc = 100.0 * r_fc / r_tot

    items = [
        ("热侧对流传热主导", p_h),
        ("冷侧对流传热主导", p_c),
        ("板片导热热阻主导", p_w),
        ("热侧污垢热阻主导", p_fh),
        ("冷侧污垢热阻主导", p_fc),
    ]
    dom_name, dom_pct = max(items, key=lambda kv: kv[1])
    if (p_fh + p_fc) > 25.0 and dom_name not in ("热侧污垢热阻主导", "冷侧污垢热阻主导"):
        ctrl = f"{dom_name} ({dom_pct:.1f}%)，且总污垢占比达 {p_fh + p_fc:.1f}%"
    else:
        ctrl = f"{dom_name} ({dom_pct:.1f}%)"

    return ThermalResistanceBreakdown(
        R_hot_pct=p_h,
        R_cold_pct=p_c,
        R_wall_pct=p_w,
        R_foul_hot_pct=p_fh,
        R_foul_cold_pct=p_fc,
        R_total_m2K_W=r_tot,
        controlling_mechanism=ctrl,
    )


def compute_mechanical_hydraulics(
    dp_fric_hot_Pa: float,
    dp_fric_cold_Pa: float,
    De_hot_m: float,
    De_cold_m: float,
    L_path_hot_m: float,
    L_path_cold_m: float,
    rho_port_hot: float,
    v_port_hot: float,
    rho_port_cold: float,
    v_port_cold: float,
    phase_hot_in: str,
    phase_cold_in: str,
) -> MechanicalHydraulicDiagnostics:
    """Evaluate wall shear stress tau_w (Pa) and port kinetic energy rho*v^2 (Pa)."""
    tau_h = max(0.0, dp_fric_hot_Pa * De_hot_m / max(4.0 * L_path_hot_m, 1e-6))
    tau_c = max(0.0, dp_fric_cold_Pa * De_cold_m / max(4.0 * L_path_cold_m, 1e-6))
    rv2_h = max(0.0, rho_port_hot * v_port_hot * v_port_hot)
    rv2_c = max(0.0, rho_port_cold * v_port_cold * v_port_cold)

    def _shear_label(tau: float, phase: str) -> str:
        if phase != "liquid":
            return f"{tau:.1f} Pa (气/两相流)"
        if tau >= 50.0:
            return f"{tau:.1f} Pa (强自清洁)"
        if tau >= 20.0:
            return f"{tau:.1f} Pa (良好防垢)"
        if tau >= 10.0:
            return f"{tau:.1f} Pa (中等偏低)"
        return f"{tau:.1f} Pa (偏低·易结垢)"

    def _erosion_label(rv2: float, phase: str) -> str:
        lim = 15000.0 if phase == "two_phase" else 50000.0
        if rv2 > lim:
            return f"{rv2/1000.0:.1f} kPa (⚠超 TEMA 推荐 {lim/1000.0:.0f} kPa)"
        return f"{rv2/1000.0:.1f} kPa (✓安全 ≤{lim/1000.0:.0f} kPa)"

    return MechanicalHydraulicDiagnostics(
        wall_shear_hot_Pa=tau_h,
        wall_shear_cold_Pa=tau_c,
        port_rho_v2_hot_Pa=rv2_h,
        port_rho_v2_cold_Pa=rv2_c,
        fouling_shear_status_hot=_shear_label(tau_h, phase_hot_in),
        fouling_shear_status_cold=_shear_label(tau_c, phase_cold_in),
        erosion_status_hot=_erosion_label(rv2_h, phase_hot_in),
        erosion_status_cold=_erosion_label(rv2_c, phase_cold_in),
    )


def analyze_two_phase_regime(
    is_evap: bool,
    De_m: float,
    G_kg_m2s: float,
    samples: list[tuple[float, float, float, Optional[SaturationState]]],
    *,
    dryout_blend: bool = True,
    dryout_onset: float = 0.88,
) -> TwoPhaseRegimeSummary:
    """Analyze dimensionless flow-boiling or condensation regime across two-phase segments.

    ``samples`` is a list of ``(x, q_flux_W_m2, Re_eq, sat)`` for each segment that is two-phase.
    """
    valid = [(x, q, re_eq, sat) for (x, q, re_eq, sat) in samples if sat is not None]
    if not valid:
        return TwoPhaseRegimeSummary(
            active=False,
            dominant_regime="单相流",
            dryout_model_enabled=bool(dryout_blend),
            dryout_model_onset=float(dryout_onset),
            dryout_model_triggered_segs=0,
        )

    bo_vals: list[float] = []
    xtt_vals: list[float] = []
    bd_vals: list[float] = []
    reeq_vals: list[float] = []
    n_nucleate = 0
    n_shear = 0
    dryout_hits = 0
    dryout_model_hits = 0
    max_x_tp = 0.0
    trig_x = 0.0
    trig_q_kW = 0.0
    trig_bo = 0.0

    for x, q_W, re_eq, sat in valid:
        assert sat is not None
        x_raw = float(x)
        xc = max(0.02, min(0.98, x_raw))
        max_x_tp = max(max_x_tp, x_raw)
        bo = abs(q_W) / max(G_kg_m2s * sat.h_fg, 1.0)
        xtt = (((1.0 - xc) / xc) ** 0.9) * ((sat.rho_g / max(sat.rho_l, 1.0)) ** 0.5) * ((sat.mu_l / max(sat.mu_g, 1e-7)) ** 0.1)
        bd = max(0.0, (sat.rho_l - sat.rho_g) * 9.81 * (De_m * De_m) / max(sat.sigma, 1e-4))
        bo_vals.append(bo)
        xtt_vals.append(xtt)
        bd_vals.append(bd)
        reeq_vals.append(re_eq)

        if is_evap:
            if dryout_blend and x_raw > float(dryout_onset):
                dryout_model_hits += 1
            # Amalfi / Longo boiling mechanism indicator: high Bo + low vapor shear -> nucleate dominated
            if bo > 2.5e-4 and re_eq < 3500.0:
                n_nucleate += 1
            # Engineering dryout risk heuristic: high vapor quality (x > 0.78) combined with elevated heat flux / Bo
            if xc > 0.78 and (abs(q_W) > 28000.0 or bo > 1.4e-3):
                dryout_hits += 1
                # Record the actual worst triggering segment's own (x, q, Bo)
                if bo >= trig_bo:
                    trig_bo = bo
                    trig_x = xc
                    trig_q_kW = abs(q_W) / 1000.0
        else:
            # Longo et al. (2015) condensation transition criterion: Re_eq = 1600
            if re_eq >= 1600.0:
                n_shear += 1

    n = len(valid)
    bo_avg = sum(bo_vals) / n
    xtt_avg = sum(xtt_vals) / n
    bd_avg = sum(bd_vals) / n
    reeq_avg = sum(reeq_vals) / n

    if is_evap:
        nuc_pct = 100.0 * n_nucleate / n
        conf_tag = "微/窄通道限域 (Bd<4)" if bd_avg < 4.0 else "宏观通道 (Bd≥4)"
        if nuc_pct >= 65.0:
            dom = f"核态沸腾主导 · {conf_tag}"
        elif nuc_pct <= 25.0:
            dom = f"对流蒸发主导 · {conf_tag}"
        else:
            dom = f"核态/对流混合沸腾 · {conf_tag}"
        dry_flag = dryout_hits > 0
        dry_note = (
            f"高干度触发段 (x={trig_x:.2f}, q={trig_q_kW:.1f} kW/m², Bo={trig_bo:.2e}) 存在局部干涸 (Dryout) 风险，建议提高质量流速或降低热流密度"
            if dry_flag
            else f"无明显干涸风险 (两相区最大干度 x={max_x_tp:.2f}, Bo={bo_avg:.2e})"
        )
        return TwoPhaseRegimeSummary(
            active=True,
            mode="evap",
            Bo_avg=bo_avg,
            Xtt_avg=xtt_avg,
            Bd_avg=bd_avg,
            Re_eq_avg=reeq_avg,
            dominant_regime=dom,
            secondary_metric_label=f"核态区占比 {nuc_pct:.0f}% | Bo={bo_avg:.2e} | Bd={bd_avg:.2f}",
            dryout_risk=dry_flag,
            dryout_note=dry_note,
            dryout_model_enabled=bool(dryout_blend),
            dryout_model_onset=float(dryout_onset),
            dryout_model_triggered_segs=dryout_model_hits,
        )

    shear_pct = 100.0 * n_shear / n
    if shear_pct >= 65.0:
        dom = "剪切强制对流冷凝主导 (Re_eq≥1600)"
    elif shear_pct <= 25.0:
        dom = "重力膜状冷凝主导 (Re_eq<1600)"
    else:
        dom = "重力/剪切过渡冷凝"
    return TwoPhaseRegimeSummary(
        active=True,
        mode="cond",
        Bo_avg=bo_avg,
        Xtt_avg=xtt_avg,
        Bd_avg=bd_avg,
        Re_eq_avg=reeq_avg,
        dominant_regime=dom,
        secondary_metric_label=f"剪切区占比 {shear_pct:.0f}% | Re_eq={reeq_avg:.0f} | X_tt={xtt_avg:.2f}",
        dryout_risk=False,
        dryout_note="冷凝过程无干涸风险（按 Longo 2015 Re_eq=1600 判据区分重力/剪切区）",
        dryout_model_enabled=False,
        dryout_model_onset=float(dryout_onset),
        dryout_model_triggered_segs=0,
    )

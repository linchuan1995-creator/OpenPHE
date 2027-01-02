"""Longo diagnostics. Never feed a frozen-profile comparison back into sizing."""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import fmean

from ..properties.backend import FluidState, SaturationState


@dataclass(frozen=True)
class LongoComparison:
    summary: str
    regime: str = "unavailable"
    mean_quality: float | None = None
    re_eq: float | None = None
    cells: int = 0
    local_gravity_cells: int = 0
    h_projected: float | None = None
    h_plate: float | None = None
    h_solver: float | None = None
    superheated_inlet: bool = False


def _positive(*values: float) -> None:
    if not all(math.isfinite(v) and v > 0 for v in values):
        raise ValueError("Longo 对照参数必须为正有限值")


def webb_projected_htc(*, h_sat: float, re_g: float, pr_g: float, k_g: float,
                       dh_m: float, cp_g: float, latent_flux: float, h_fg: float,
                       superheat_K: float, film_K: float) -> float:
    """Eqs. 10–12, forced convection only. All area quantities are projected.

    Caller must independently supply latent-only flux (W/m²), not total flux.
    The segment solver lacks a separate interfacial mass balance.
    """
    _positive(h_sat, re_g, pr_g, k_g, dh_m, cp_g, h_fg, film_K)
    if not all(math.isfinite(v) and v >= 0 for v in (superheat_K, latent_flux)):
        raise ValueError("过热度和潜热热流密度须为非负有限值")
    h_sp = .2267 * k_g / dh_m * re_g**.631 * pr_g**(1/3)
    return h_sat + superheat_K / film_K * (h_sp + cp_g * latent_flux / h_fg)


def nucleate_term(*, phi: float, h0: float, p_reduced: float, q_W_m2: float,
                  ra_um: float = .4) -> float:
    """Sensitivity of the existing evaporation nucleate term, before max(h_cb,h_nb)."""
    _positive(phi, h0, q_W_m2, ra_um)
    if not 0 < p_reduced < 1:
        raise ValueError("约化压力须在 (0,1) 内")
    fp = 1.2 * p_reduced**.27 + (2.5 + 1/(1-p_reduced)) * p_reduced
    return .58 * phi * h0 * (ra_um/.4)**(2/15) * fp * (q_W_m2/20000)**.467


def local_re_eq(G: float, x: float, sat: SaturationState, dh_m: float) -> float:
    """Legacy switch, including its endpoint and low-flow clamps."""
    xc = max(.01, min(.99, x))
    ratio = math.sqrt(max(sat.rho_l / max(sat.rho_g, 1e-4), 1.))
    g_eq = max(G * (1-xc+xc*ratio), 1e-3)
    return max(g_eq * dh_m / max(sat.mu_l, 1e-7), 20.)


def _quality(state: FluidState) -> float:
    if state.phase == "vapor":
        return 1.
    if state.phase == "liquid":
        return 0.
    if state.phase == "two_phase" and 0 <= state.quality <= 1:
        return state.quality
    raise ValueError("流道端面相态不适用")


def compare_condensation(*, inlet: FluidState, outlet: FluidState, G: float,
                         dh_m: float, length_m: float, area_ratio: float,
                         samples: list[tuple[SaturationState, float, float, float]],
                         ) -> LongoComparison:
    """Frozen equal-area cells (sat, quality, T_sat-T_wall, solver HTC).

    Eqs. 4–9. Evaluate Re at the same mean quality in each pressure cell,
    then average for a single decision. Use mean film driving temperature
    for gravity, local qualities only for the forced-convection integral.
    """
    _positive(G, dh_m, length_m, area_ratio)
    xi, xo = _quality(inlet), _quality(outlet)
    if not samples or xi <= xo:
        raise ValueError("缺少有效冷凝区或干度未下降")
    xm = (xi + xo) / 2
    mean_re, local_re, forced, grav_coeff = [], [], [], []
    for sat, x, dt, h in samples:
        if sat is None or not 0 <= x <= 1:
            raise ValueError("冷凝段饱和物性或干度无效")
        _positive(dt, h, sat.rho_l, sat.rho_g, sat.mu_l, sat.k_l, sat.Pr_l, sat.h_g-sat.h_l)
        ratio = math.sqrt(sat.rho_l / sat.rho_g)
        re_lo = G * dh_m / sat.mu_l
        mean_re.append(re_lo * (1-xm+xm*ratio))
        re = re_lo * (1-x+x*ratio)
        local_re.append(local_re_eq(G, x, sat, dh_m))
        forced.append(1.875 * sat.k_l / dh_m * re**.445 * sat.Pr_l**(1/3))
        grav_coeff.append(sat.k_l**3 * sat.rho_l**2 * 9.81 * (sat.h_g-sat.h_l) / sat.mu_l)
    re_eq = fmean(mean_re)
    n_grav = sum(re < 1600 for re in local_re)
    if re_eq < 1600:
        regime, label = "gravity", "重力"
        dt_mean = fmean(v[2] for v in samples)
        h_plate = .943 * (fmean(grav_coeff) / (length_m * dt_mean))**.25
    else:
        regime, label = "forced", "强制对流"
        h_plate = fmean(forced)
    h_solver = fmean(v[3] for v in samples)
    summary = (f"整体{label} Re_eq={re_eq:.1f}，局部重力段 {n_grav}/{len(samples)}，"
               f"板面 h 对照/正算 {h_plate:.1f}/{h_solver:.1f} W/(m²·K)")
    superheated = inlet.phase == "vapor"
    if superheated:
        summary += "。过热入口仅对照饱和区，未计过热凝结"
    return LongoComparison(summary, regime, xm, re_eq, len(samples), n_grav,
                           h_plate*area_ratio, h_plate, h_solver, superheated)

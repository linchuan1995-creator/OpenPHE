"""Frozen profile diagnostics. These coefficients never enter the BVP or sizing."""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from statistics import fmean

from ..models.plate import PlateGeometry
from ..properties.backend import SaturationState
from .geometry import diameter_mm, flow_angle, formula_angle
from .two_phase import condensation_core, eval_condensation, eval_evaporation

BOILING = ("HanLeeKim2003", "Huang2012")
CONDENSING = ("HanLeeKimCond2003", "YanLioLin1999")


@dataclass(frozen=True)
class FilmComparison:
    correlation: str
    summary: str
    cells: int = 0
    h_formula: float | None = None
    h_engineering: float | None = None
    delta_pct: float | None = None


def boiling_formula(name: str, plate: PlateGeometry, sat: SaturationState, G: float,
                    x: float, q: float, side: str = "cold") -> float:
    """Unfloored algebra at physical q [W/m²]. Han angle convention is provisional."""
    latent = sat.h_g - sat.h_l
    if not (0 <= x <= 1 and math.isfinite(q) and q >= 0 and sat.rho_l > sat.rho_g and
            all(math.isfinite(v) and v > 0 for v in (G, latent, sat.rho_l, sat.rho_g, sat.k_l, sat.Pr_l))):
        raise ValueError("蒸发对照要求干度在 [0,1]、非负热流密度和有效饱和物性")
    if name == "Huang2012":
        temperature = sat.T_bub_C + 273.15
        if sat.sigma_estimated or not all(math.isfinite(v) and v > 0 for v in (sat.sigma, sat.cp_l, temperature)):
            raise ValueError("Huang 对照需要有效表面张力、比热与绝对温度")
        # Huang thesis Eq. 7.2 and Appendix G. Bubble departure length, not channel Dh.
        d = .0146 * 35 * math.sqrt(2 * sat.sigma / (9.81 * (sat.rho_l - sat.rho_g)))
        alpha = sat.k_l / (sat.rho_l * sat.cp_l)
        return (.00187 * sat.k_l / d * (q * d / (sat.k_l * temperature))**.56
                * (latent * d**2 / alpha**2)**.31 * sat.Pr_l**.33)
    if name != "HanLeeKim2003":
        raise ValueError("未知蒸发对照式")
    cg = plate.side_geometry(side)
    beta = flow_angle(plate, cg)
    dh_mm = diameter_mm(name, cg)
    if not 0 < beta < 90 or not all(math.isfinite(v) and v > 0 for v in (dh_mm, cg.pitch, sat.mu_l)):
        raise ValueError("Han 对照需要有效波纹角、节距、直径和液相黏度")
    # KU Leuven WP EN2013-09, Eqs. 11–16. Keep the project's horizontal-angle
    # interpretation for this comparison; no soft-plate roll-off or angle clamp.
    angle = math.radians(formula_angle(name, beta))
    ratio = cg.pitch / dh_mm
    dh = dh_mm * .001
    ge = G * (1 - x + x * math.sqrt(sat.rho_l / sat.rho_g))
    c = 2.81 * ratio**(-.041) * angle**(-2.83)
    n = .746 * ratio**(-.082) * angle**.61
    return c * (ge * dh / sat.mu_l)**n * (q / (ge * latent))**.3 * sat.Pr_l**.4 * sat.k_l / dh


def compare_films(name, plate, settings, side, cells) -> FilmComparison:
    """Replay (G, x, |q|, sat, film dT) on identical final two-phase cells."""
    cfg = replace(settings, calib_ht_scale=1., calib_ht_scale_hot=1., calib_ht_scale_cold=1.)
    formula, engineering = [], []
    for g, x, q, sat, film in cells:
        if sat is None:
            raise ValueError("两相段缺少饱和物性")
        if name in BOILING:
            raw = boiling_formula(name, plate, sat, g, x, q, side)
            adapted = eval_evaporation(name, plate, sat, g, x, q, cfg, side)
        elif name in CONDENSING:
            if not math.isfinite(film):
                raise ValueError("冷凝膜温差无效")
            raw = condensation_core(name + "Core", plate, sat, g, x, side)
            adapted = eval_condensation(name, plate, sat, g, x, cfg, side, film)
        else:
            raise ValueError("关联式未提供公式对照")
        if not all(math.isfinite(h) and h >= 0 for h in (raw, adapted)):
            raise ValueError("换热系数超出数值范围")
        formula.append(raw)
        engineering.append(adapted)
    if not formula:
        raise ValueError("无两相段")
    a, b = fmean(formula), fmean(engineering)
    delta = 100 * (b / a - 1) if a > 0 else None
    change = f"{delta:+.2f}%" if delta is not None else "基准为零"
    label = "转录式" if name == "HanLeeKim2003" else "公式"
    return FilmComparison(name, f"{name} 共 {len(formula)} 段，{label} {a:.1f}，工程版 {b:.1f} W/(m²·K)"
                          f"（{change}）", len(formula), a, b, delta)

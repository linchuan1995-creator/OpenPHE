"""Two-phase flow boiling, condensation, and two-phase pressure drop correlations.

Implemented purely from open heat-transfer literature:
- Evaporation:
  * Amalfi, Vakili-Farahani & Thome (2016) — Int. J. Refrigeration 61, 166-203
  * Han, Lee & Kim (2003) — Appl. Therm. Eng. 23, 1209-1225
  * Longo, Mancin, Righetti & Zilio (2015) — Int. J. Heat Mass Transfer 91, 144-149
  * Huang, Sheer & Bailey-McEwan (2012) — Int. J. Refrigeration 35, 325-335
- Condensation:
  * Longo, Righetti & Zilio (2015) — Int. J. Heat Mass Transfer 82, 530-536
  * Han, Lee & Kim (2003) — J. Korean Phys. Soc. 43, 66-73
  * Shah (1979) adapted for chevron plate channels
  * Yan, Lio & Lin (1999) — Int. J. Heat Mass Transfer 42, 993-1006
- Two-phase frictional pressure drop:
  * Amalfi, Vakili-Farahani & Thome (2016, Part 2) — Int. J. Refrigeration 61, 185-203
  * Friedel (1979) — European Two-Phase Flow Group Meeting
  * Lockhart-Martinelli (phase-specific plate gradients, assumed C=8)
  * Homogeneous model
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from functools import lru_cache
from statistics import fmean

from ..models.plate import PlateGeometry
from ..models.project import SolverSettings
from ..properties.backend import FluidState, SaturationState
from .geometry import area_ratio, diameter_mm, flow_angle, formula_angle, projected_to_plate
from .longo import local_re_eq, nucleate_term
from .single_phase import MARTIN_SMOOTH, eval_single_phase

EVAPORATION_CORRELATIONS: tuple[tuple[str, str], ...] = (
    ("Amalfi2016", "Amalfi, Vakili-Farahani & Thome (2016)（沸腾，按 Bd 分支）"),
    ("HanLeeKim2003", "Han, Lee & Kim (2003)（钎焊板换蒸发经典）"),
    ("Longo2015", "Longo et al. (2015)（核态+对流复合沸腾）"),
    ("Huang2012", "Huang, Sheer & Bailey-McEwan (2012)（R134a/R507A 核态沸腾）"),
)

CONDENSATION_CORRELATIONS: tuple[tuple[str, str], ...] = (
    ("LongoCond2015", "Longo, Righetti & Zilio (2015)（局部判据，附整体流型对照）"),
    ("HanLeeKimCond2003", "Han, Lee & Kim (2003)（工程版，旧角度与换热下限）"),
    ("Shah2016", "Shah (1979 圆管模型·板换适配，非2016原式)"),
    ("YanLioLin1999", "Yan, Lio & Lin (1999)（工程版，角度修正与换热下限）"),
    ("HanLeeKimCond2003Core", "Han 2003 冷凝（式 20–22 对照，仅诊断）"),
    ("YanLioLin1999Core", "Yan 1999 冷凝（固定板型公式对照，仅诊断）"),
)

TWO_PHASE_DP_CORRELATIONS: tuple[tuple[str, str], ...] = (
    ("Amalfi2016DP", "Amalfi et al. (2016 Part 2)（仅沸腾；冷凝用 MSH 对照）"),
    ("MSH1986", "Müller-Steinhagen & Heck (1986)（宽干度平滑两相摩擦压降）"),
    ("Friedel1979", "Friedel (1979) 两相摩擦倍增子"),
    ("LockhartMartinelli", "Lockhart-Martinelli（分相重算，工程假设 C=8）"),
    ("Homogeneous", "均相模型（逆黏度混合，板片摩擦重算）"),
)


def _liquid_only_state(sat: SaturationState) -> FluidState:
    return FluidState(
        T_C=sat.T_bub_C, P_kPa=sat.P_kPa, rho=sat.rho_l, h=sat.h_l,
        cp=sat.cp_l, k=sat.k_l, mu=sat.mu_l, Pr=sat.Pr_l,
        phase="liquid", quality=0.0, backend_used=sat.backend_used,
    )


def _vapor_only_state(sat: SaturationState) -> FluidState:
    return FluidState(
        T_C=sat.T_dew_C, P_kPa=sat.P_kPa, rho=sat.rho_g, h=sat.h_g,
        cp=sat.cp_g, k=sat.k_g, mu=sat.mu_g, Pr=sat.Pr_g,
        phase="vapor", quality=1.0, backend_used=sat.backend_used,
    )


def oil_correction_factors(
    oil_free: bool,
    oil_conc_pct: float,
    is_evap: bool,
    x: float,
) -> tuple[float, float]:
    """Return ``(htc_mult, dp_mult)`` for refrigerant-lubricant oil mixtures.

    - Oil-free compressors (magnetic-bearing / oil-free centrifugal / oil-free scroll):
      ``oil_free=True`` or ``oil_conc_pct <= 0`` -> exact ``(1.0, 1.0)`` (zero oil penalty).
    - Oil-lubricated compressors (0.5% ~ 5.0% POE/PAG oil):
      Applies an OpenPHE uncalibrated engineering trend heuristic (qualitative direction
      discussed in Shen & Groll 2005 critical review, HVAC&R Res. 11(3):341-369; NOT a
      published correlation from Shen & Groll 2005 or Longo 2012):
      * Evaporation: mild low-quality foaming offset, high-quality oil-rich viscosity
        degradation and higher frictional dP.
      * Condensation: oil film thermal resistance moderately reduces HTC & raises dP.
    """
    if oil_free or oil_conc_pct <= 1e-4:
        return 1.0, 1.0
    w = max(0.0, min(8.0, float(oil_conc_pct)))
    xc = max(0.0, min(1.0, float(x)))
    if is_evap:
        # Slight nucleate foaming at low oil & low quality, then viscosity-driven degradation at high quality
        foam = 0.03 * min(w, 1.0) * (1.0 - xc)
        degrad = 0.035 * w * (0.45 + 1.35 * (xc ** 1.5))
        htc_mult = max(0.55, min(1.06, 1.0 + foam - degrad))
        dp_mult = min(1.85, 1.0 + 0.065 * w * (0.7 + 1.4 * xc))
        return htc_mult, dp_mult
    # Condensation: thin oil film reduces HTC slightly and raises viscosity/dP
    htc_mult = max(0.68, 1.0 - 0.035 * w)
    dp_mult = min(1.50, 1.0 + 0.045 * w)
    return htc_mult, dp_mult


# Legacy Longo inputs, W/(m²·K). Only a subset matches VDI H2 Table 1.
# at p*_0 = 0.1, q_0 = 20,000 W/m², Ra_0 = 0.4 µm — used by Longo et al. (2015) BPHE boiling model.
_GORENFLO_H0_W_M2K: dict[str, float] = {
    "water": 5600.0,
    "r134a": 4500.0,
    "r410a": 5400.0,
    "r32": 6000.0,
    "r290": 4000.0,
    "r600": 3600.0,
    "r600a": 3400.0,
    "ammonia": 7000.0,
    "r717": 7000.0,
    "co2": 15000.0,
    "r744": 15000.0,
    "r1234yf": 4100.0,
    "r1234zee": 4200.0,
    "r1233zde": 3900.0,
    "r1336mzzz": 3500.0,
    "r152a": 4600.0,
    "r125": 4900.0,
    "r22": 3930.0,
    "r245fa": 3600.0,
    "r1270": 4200.0,
    "r407c": 4400.0,
    "r404a": 4700.0,
    "r507a": 4800.0,
    "r448a": 4600.0,
    "r449a": 4600.0,
    "r452a": 4500.0,
    "r452b": 5100.0,
    "r454a": 4600.0,
    "r454b": 5200.0,
    "r454c": 4400.0,
    "r513a": 4300.0,
}


# VDI H2 Table 1, experimental columns, pp. 767–768. Never substitute
# these pool-boiling values for a BPHE calibration automatically.
_VDI_H2_EXP = {
    "water": (5600, 5600),
    "r134a": (4500, 4200),
    "r32": (None, 5000),
    "co2": (5100, 5500),
    "r744": (5100, 5500),
    "r1234yf": (None, 3000),
}


def _fluid_key(fluid_id: str) -> str:
    return str(fluid_id or "").strip().lower().replace("(", "").replace(")", "")


def longo_reference_note(fluid_id: str, *, h0_mode: str = "legacy") -> str:
    """Report the selected nucleate-boiling input independently of h_cb."""
    key = _fluid_key(fluid_id)
    prefix = f"Longo2015 {fluid_id}"
    if (h0_mode or "legacy").strip().lower() == "heos_pf" and key == "r1234zee":
        est = r1234ze_reference()
        return f"{prefix} 核沸腾参考 h₀={est:.1f} W/(m²·K)（HEOS 流体参数估算值，非板换实测标定，仅供敏感性对照）"
    h0 = _GORENFLO_H0_W_M2K.get(key)
    if h0 is None:
        return f"{prefix} 未收录 h₀，核沸腾项使用 Cooper 回退估算"
    old, updated = _VDI_H2_EXP.get(key, (None, None))
    if h0 == updated:
        return ""
    prefix += f" 核沸腾参考 h₀={h0:g} W/(m²·K)"
    if updated is None:
        return f"{prefix}，来源未核验，选型前请用实测数据复核"
    status = "匹配 1991/1993 实验列" if h0 == old else "来源待核验"
    return f"{prefix}（{status}），VDI H2 表1 的 2009 实验列为 {updated} W/(m²·K)"


def _equiv_mass_flux(G: float, x: float, sat: SaturationState) -> float:
    xc = max(0.01, min(0.99, float(x)))
    return max(G * ((1.0 - xc) + xc * math.sqrt(max(sat.rho_l / max(sat.rho_g, 1e-4), 1.0))), 1e-3)


def _endpoint_htc(value, plate, sat, G, settings, side, x):
    """Interpolate only across the existing clipped quality intervals."""
    if .01 <= x <= .99:
        return value
    corr = settings.sp_corr_hot if side == "hot" else settings.sp_corr_cold
    state = _liquid_only_state(sat) if x < .01 else _vapor_only_state(sat)
    limit = eval_single_phase(corr, plate, state, G, settings, side=side).h
    weight = max(0., min(x, 1. - x)) / .01
    return limit + weight * (value - limit)


def surface_tension_issue(sat: SaturationState, htc: str, dp: str) -> str:
    """Screening policy only. Never clip the measured/calculated property."""
    amalfi = htc == "Amalfi2016" or dp == "Amalfi2016DP"
    if sat.sigma_estimated and (amalfi or htc == "Huang2012" or dp in ("Friedel1979", "Friedel")):
        return "表面张力缺失，使用 0.01 N/m 估值，仅供诊断"
    if amalfi and sat.sigma < 1e-4:
        return "Amalfi 低表面张力区（σ < 0.0001 N/m），近临界外推仅供诊断"
    return ""


def _longo_terms(phi, De_m, sat, Re_eq, q_eff, h0):
    h_cb = 0.122 * phi * (sat.k_l / De_m) * (Re_eq ** 0.8) * (sat.Pr_l ** (1.0 / 3.0))
    p_r = max(0.01, min(0.92, sat.P_kPa / max(sat.P_crit_kPa, 100.0)))
    if h0 is not None:
        # Gorenflo-type nucleate term used by this implementation:
        # h_nb = 0.58 * Phi * h_0 * (Ra/Ra_0)^(2/15) * F(p*) * (q/q_0)^0.467
        # Assumed Ra = reference roughness (0.4 µm), not a measured plate finish.
        h_nb = nucleate_term(phi=phi, h0=h0, p_reduced=p_r, q_W_m2=q_eff)
    else:
        # Fallback to Cooper (1984) pool boiling scaled by surface enlargement Phi
        log_pr = max(-math.log10(p_r), 0.05)
        molar_m = max(2.0, float(sat.molar_mass_g_mol))
        h_nb = phi * 55.0 * (p_r ** 0.12) * (log_pr ** (-0.55)) * (molar_m ** (-0.5)) * (q_eff ** 0.67)
    return h_cb, h_nb


def eval_evaporation(
    corr_name: str,
    plate: PlateGeometry,
    sat: SaturationState,
    G_kg_m2s: float,
    x: float,
    q_flux_W_m2: float,
    settings: SolverSettings,
    side: str = "cold",
    fluid_id: str = "",
) -> float:
    """Evaluate local flow-boiling heat transfer coefficient h_evap (W/(m²·K))."""
    cg = plate.side_geometry(side)
    beta_eff = flow_angle(plate, cg)
    dh_mm = diameter_mm(corr_name, cg)
    De_m = dh_mm * 1e-3
    xc = max(0.01, min(0.98, float(x)))
    q_eff = max(abs(q_flux_W_m2), 500.0)
    G_eq = _equiv_mass_flux(G_kg_m2s, xc, sat)
    Re_eq = max(G_eq * De_m / max(sat.mu_l, 1e-7), 50.0)
    Bo_eq = max(q_eff / max(G_eq * sat.h_fg, 1.0), 1e-6)

    name = (corr_name or "Amalfi2016").strip()
    if name == "Amalfi2016":
        # Amalfi, Vakili-Farahani & Thome (2016), Part 2, Eqs. (14)-(15), Dh=2b/Phi, axial flow area=bW
        if not (math.isfinite(sat.sigma) and sat.sigma > 0 and sat.rho_l > sat.rho_g > 0 and beta_eff > 0):
            raise ValueError("Amalfi 要求正表面张力、液相密度高于气相及正波纹角")
        beta_star = beta_eff / 70.0
        rho_star = sat.rho_l / sat.rho_g
        rho_m = 1.0 / (xc / max(sat.rho_g, 1e-4) + (1.0 - xc) / max(sat.rho_l, 1e-4))
        Bd = (sat.rho_l - sat.rho_g) * 9.81 * De_m**2 / sat.sigma
        Bo = max(q_eff / max(G_kg_m2s * sat.h_fg, 1.0), 1e-6)
        if Bd < 4.0:
            We_m = G_kg_m2s**2 * De_m / (rho_m * sat.sigma)
            Nu = 982.0 * (beta_star ** 1.101) * (We_m ** 0.315) * (Bo ** 0.320) * (rho_star ** (-0.224))
        else:
            Re_lo = max(G_kg_m2s * De_m / max(sat.mu_l, 1e-7), 10.0)
            Re_v = max(G_kg_m2s * xc * De_m / max(sat.mu_g, 1e-8), 10.0)
            Nu = (
                18.495
                * (beta_star ** 0.248)
                * (Re_v ** 0.135)
                * (Re_lo ** 0.351)
                * (Bd ** 0.235)
                * (Bo ** 0.198)
                * (rho_star ** (-0.223))
            )
        h_tp = Nu * sat.k_l / max(De_m, 1e-5)
    elif name == "Longo2015":
        # Longo, Mancin, Righetti & Zilio (2015), Int. J. Heat Mass Transfer 91, 144-149
        key = _fluid_key(fluid_id)
        h0_mode = (getattr(settings, "longo_h0_mode", "legacy") or "legacy").strip().lower()
        if h0_mode not in ("legacy", "heos_pf"):
            raise ValueError(f"未知 Longo h0 模式: {h0_mode}")
        if h0_mode == "heos_pf" and key == "r1234zee":
            h0_val = r1234ze_reference()
        else:
            h0_val = _GORENFLO_H0_W_M2K.get(key)
        area_basis = (getattr(settings, "longo_evap_area_basis", "plate") or "plate").strip().lower()
        if area_basis not in ("plate", "projected"):
            raise ValueError(f"未知 Longo 蒸发面积口径: {area_basis}")
        if area_basis == "projected":
            r_area = area_ratio(plate)
            q_in = max(abs(q_flux_W_m2) * r_area, 500.0)
            h_cb, h_nb = _longo_terms(cg.Phi, De_m, sat, Re_eq, q_in, h0_val)
            h_tp = projected_to_plate(plate, max(h_cb, h_nb))
        else:
            h_cb, h_nb = _longo_terms(cg.Phi, De_m, sat, Re_eq, q_eff, h0_val)
            h_tp = max(h_cb, h_nb)
    elif name == "Huang2012":
        # Huang, Sheer & Bailey-McEwan (2012), DOI 10.1016/j.ijrefrig.2011.11.002.
        # Author thesis Eq. 7.2: no chevron-angle multiplier.
        d_b = 0.0146 * 35.0 * math.sqrt(max(2.0 * sat.sigma / max(9.81 * (sat.rho_l - sat.rho_g), 1.0), 1e-9))
        alpha_l = max(sat.k_l / max(sat.rho_l * sat.cp_l, 1.0), 1e-10)
        h_tp = (
            1.87e-3
            * (sat.k_l / max(d_b, 1e-5))
            * ((q_eff * d_b / max(sat.k_l * (sat.T_bub_C + 273.15), 1e-3)) ** 0.56)
            * ((sat.h_fg * d_b * d_b / (alpha_l * alpha_l)) ** 0.31)
            * (sat.Pr_l ** 0.33)
        )
    elif name == "HanLeeKim2003":
        # Han, Lee & Kim (2003), Appl. Therm. Eng. 23, 1209-1225
        # Experimental matrix covers beta_flow in [45, 70] deg (theta = 90 - beta_flow in [20, 45] deg).
        # Outside beta_flow < 45 deg, clamp theta at 45 deg and apply monotonic soft-plate roll-off.
        beta_clamped = max(45.0, min(70.0, beta_eff))
        theta_rad = math.radians(formula_angle(name, beta_clamped))
        p_over_dh = max(cg.pitch / max(dh_mm, 0.5), 0.5)
        Ge1 = 2.81 * (p_over_dh ** (-0.041)) * (theta_rad ** (-2.83))
        Ge2 = 0.746 * (p_over_dh ** (-0.082)) * (theta_rad ** 0.61)
        Nu = Ge1 * (Re_eq ** Ge2) * (Bo_eq ** 0.3) * (sat.Pr_l ** 0.4)
        if beta_eff < 45.0:
            Nu *= (max(20.0, beta_eff) / 45.0) ** 0.35
        h_tp = Nu * sat.k_l / max(De_m, 1e-5)
    else:
        raise ValueError(f"未知蒸发关联式: {name}")

    dryout_en = bool(getattr(settings, "evap_dryout_blend", True))
    onset = float(getattr(settings, "evap_dryout_onset", 0.88))
    if not math.isfinite(onset) or not (0.50 <= onset <= 0.98):
        raise ValueError(f"evap_dryout_onset 必须在 [0.50, 0.98] 范围内，当前: {onset}")
    return _finish_evaporation(
        h_tp, plate, sat, G_kg_m2s, settings, side, x,
        dryout=dryout_en, dryout_onset=onset,
    )


def _finish_evaporation(h_tp, plate, sat, G_kg_m2s, settings, side, x, *, dryout=True, dryout_onset=0.88):
    # Numerical high-quality attenuation toward unscaled pure vapor convection (avoids double calib scaling!)
    # Note: turning dryout=False still retains upstream xc=[0.01, 0.98], [300, 65000] clamp, and x>0.99 endpoint blend.
    if dryout and x > dryout_onset:
        st_g = _vapor_only_state(sat)
        h_g = eval_single_phase(settings.sp_corr_hot if side == "hot" else settings.sp_corr_cold, plate, st_g, G_kg_m2s, settings, side=side, apply_calib=False).h
        span = max(1.0 - float(dryout_onset), 1e-6)
        w = min(1.0, max(0.0, (x - float(dryout_onset)) / span))
        h_tp = (1.0 - w) * h_tp + w * h_g

    h_tp *= max(0.2, min(5.0, float(settings.calib_ht_scale)))
    return _endpoint_htc(max(300.0, min(65000.0, h_tp)), plate, sat, G_kg_m2s, settings, side, x)


CONDENSATION_CORES = ("HanLeeKimCond2003Core", "YanLioLin1999Core")


def condensation_core(name: str, plate: PlateGeometry, sat: SaturationState,
                      G: float, x: float, side: str = "hot") -> float:
    """Local HTC comparison only, without correlation floors, oil or calibration.

    Use the OpenPHE side diameter for both comparisons. The endpoints give
    algebraic values of the two-phase equations, not single-phase predictions.
    """
    if name not in CONDENSATION_CORES:
        raise ValueError(f"未知冷凝对照式: {name}")
    cg = plate.side_geometry(side)
    dh_mm = diameter_mm(name, cg)
    diameter = dh_mm * 1e-3
    if not 0 <= x <= 1 or not all(math.isfinite(v) and v > 0 for v in
            (G, diameter, sat.rho_l, sat.rho_g, sat.mu_l, sat.Pr_l, sat.k_l)):
        raise ValueError("冷凝对照要求干度在 [0,1]，质量流速、直径和物性有限且为正")
    re_eq = G * (1 - x + x * math.sqrt(sat.rho_l / sat.rho_g)) * diameter / sat.mu_l
    if name == "HanLeeKimCond2003Core":
        # Han §II.1 measures beta from horizontal. Eqs.21–22 use pi/2-beta,
        # already the flow-axis angle in ChannelGeometry. Keep legacy ID intact.
        beta = flow_angle(plate, cg)
        if not 0 < beta < 90 or not math.isfinite(cg.pitch) or cg.pitch <= 0:
            raise ValueError("Han 冷凝对照要求有效波纹角与正波距")
        angle = math.radians(formula_angle(name, beta))
        ratio = cg.pitch / dh_mm
        coefficient = 11.22 * ratio**(-2.83) * angle**(-4.5)
        exponent = .35 * ratio**.23 * angle**1.48
    else:
        # Yan et al. fixed geometry. No empirical correction for other angles.
        coefficient, exponent = 4.118, .4
    return coefficient * re_eq**exponent * sat.Pr_l**(1/3) * sat.k_l / diameter


def eval_condensation(
    corr_name: str,
    plate: PlateGeometry,
    sat: SaturationState,
    G_kg_m2s: float,
    x: float,
    settings: SolverSettings,
    side: str = "hot",
    dT_film_K: float = 5.0,
) -> float:
    """Evaluate local two-phase condensation heat transfer coefficient h_cond (W/(m²·K))."""
    name = (corr_name or "LongoCond2015").strip()
    if name in CONDENSATION_CORES:
        return condensation_core(name, plate, sat, G_kg_m2s, x, side)
    cg = plate.side_geometry(side)
    beta_eff = flow_angle(plate, cg)
    dh_mm = diameter_mm(corr_name, cg)
    De_m = dh_mm * 1e-3
    xc = max(0.01, min(0.99, float(x)))
    p_r = max(0.01, min(0.92, sat.P_kPa / max(sat.P_crit_kPa, 100.0)))
    # Unscaled all-liquid h_lo so calib_ht_scale is applied EXACTLY ONCE at the end!
    # Longo uses no all-liquid floor. Avoid an unrelated mixed-channel solve.
    if name in ("HanLeeKimCond2003", "YanLioLin1999", "Shah2016", "Shah1979"):
        sp = settings.sp_corr_hot if side == "hot" else settings.sp_corr_cold
        st_l = _liquid_only_state(sat)
        base = MARTIN_SMOOTH if (sp or "").strip() == MARTIN_SMOOTH else "Martin1996"
        h_lo = eval_single_phase(base, plate, st_l, G_kg_m2s, settings, side=side, apply_calib=False).h

    g = 9.81
    L_m = max(plate.L_eff_mm * 1e-3, 0.1)
    dT_eff = max(0.5, min(40.0, abs(float(dT_film_K))))
    h_nusselt = 0.943 * (
        (sat.rho_l * max(sat.rho_l - sat.rho_g, 1.0) * g * sat.h_fg * (sat.k_l ** 3))
        / max(sat.mu_l * L_m * dT_eff, 1e-9)
    ) ** 0.25

    if name == "LongoCond2015":
        # Longo, Righetti & Zilio (2015), Int. J. Heat Mass Transfer 82, 530-536
        Re_eq = local_re_eq(G_kg_m2s, xc, sat, De_m)
        # Original Eqs. 6–8 use PROJECTED area coefficients. The segmented
        # solver uses A_plate_m2 (developed or catalog area) for both films.
        # Preserve h*A even with a catalog area override/asymmetric geometry.
        ratio_area = area_ratio(plate)
        if Re_eq < 1600.0:
            # Eq. 6 uses rho_l² (negligible vapor density approximation).
            h_grav = .943 * (sat.rho_l**2 * g * sat.h_fg * sat.k_l**3
                             / max(sat.mu_l * L_m * dT_eff, 1e-9))**.25
            h_projected = ratio_area * h_grav
        else:
            h_projected = 1.875 * ratio_area * (sat.k_l / max(De_m, 1e-5)) * (Re_eq ** 0.445) * (sat.Pr_l ** (1.0 / 3.0))
        h_tp = projected_to_plate(plate, h_projected)
    elif name == "HanLeeKimCond2003":
        # Han, Lee & Kim (2003), J. Korean Phys. Soc. 43(1), 66-73 (BPHE condensation, beta in [45, 70] deg)
        G_eq = _equiv_mass_flux(G_kg_m2s, xc, sat)
        Re_eq = max(G_eq * De_m / max(sat.mu_l, 1e-7), 50.0)
        beta_clamped = max(45.0, min(70.0, beta_eff))
        theta_rad = math.radians(formula_angle(name, beta_clamped))
        p_over_dh = max(cg.pitch / max(dh_mm, 0.5), 0.5)
        Ge1 = 11.22 * (p_over_dh ** (-2.83)) * (theta_rad ** (-4.5))
        Ge2 = 0.35 * (p_over_dh ** 0.23) * (theta_rad ** 1.48)
        Nu = Ge1 * (Re_eq ** Ge2) * (sat.Pr_l ** (1.0 / 3.0))
        if beta_eff < 45.0:
            Nu *= (max(20.0, beta_eff) / 45.0) ** 0.35
        h_tp = max(Nu * sat.k_l / max(De_m, 1e-5), h_lo)
    elif name == "YanLioLin1999":
        G_eq = _equiv_mass_flux(G_kg_m2s, xc, sat)
        Re_eq = max(G_eq * De_m / max(sat.mu_l, 1e-7), 50.0)
        beta_factor = (max(30.0, min(70.0, beta_eff)) / 60.0) ** 0.35
        Nu = 4.118 * beta_factor * (Re_eq ** 0.4) * (sat.Pr_l ** (1.0 / 3.0))
        h_tp = max(Nu * sat.k_l / max(De_m, 1e-5), h_lo)
    elif name in ("Shah2016", "Shah1979"):
        # Shah (1979) tube multiplier (legacy ID Shah2016) adapted to plate channels applied to unscaled all-liquid plate h_lo
        mult = ((1.0 - xc) ** 0.8) + (3.8 * (xc ** 0.76) * ((1.0 - xc) ** 0.04)) / (p_r ** 0.38)
        h_tp = h_lo * max(mult, 0.2)
    else:
        raise ValueError(f"未知冷凝关联式: {name}")

    # Other adapted models retain their engineering film floor. Longo uses
    # the original regime selection on the normalized area basis.
    if name != "LongoCond2015":
        h_tp = max(h_tp, h_nusselt)
    h_tp *= max(0.2, min(5.0, float(settings.calib_ht_scale)))
    return _endpoint_htc(max(400.0, min(65000.0, h_tp)), plate, sat, G_kg_m2s, settings, side, x)


def two_phase_dp_for_regime(corr_name: str, is_evap: bool) -> str:
    """Use a documented broad-regime fallback for the boiling-only Amalfi DP."""
    name = (corr_name or "Amalfi2016DP").strip()
    return "MSH1986" if name == "Amalfi2016DP" and not is_evap else name


def eval_two_phase_dp_multiplier(
    corr_name: str,
    plate: PlateGeometry,
    sat: SaturationState,
    G_kg_m2s: float,
    x: float,
    settings: SolverSettings,
    side: str = "hot",
) -> tuple[float, float]:
    """Return ``(phi_lo2, f_lo_darcy)`` so ``dP_fric_tp = phi_lo2 * f_lo * (dz/De) * G^2/(2*rho_l)``."""
    f_lo = _phase_friction(plate, _liquid_only_state(sat), G_kg_m2s, settings, side)
    effective = _effective_darcy(corr_name, plate, sat, G_kg_m2s, x, settings, side, f_lo)
    return effective / f_lo, f_lo


def _phase_friction(plate, state, G, settings, side):
    corr = settings.sp_corr_hot if side == "hot" else settings.sp_corr_cold
    return eval_single_phase(corr, plate, state, G, settings, side=side).f_darcy


def eval_two_phase_dp_gradient(
    corr_name: str,
    plate: PlateGeometry,
    sat: SaturationState,
    G_kg_m2s: float,
    x: float,
    settings: SolverSettings,
    side: str = "hot",
) -> float:
    """Local friction in Pa/m including calibration, before oil and local losses."""
    dh = diameter_mm(corr_name, plate.side_geometry(side)) * .001
    f = _effective_darcy(corr_name, plate, sat, G_kg_m2s, x, settings, side)
    return f * G_kg_m2s**2 / (2 * sat.rho_l * dh)


def _effective_darcy(corr_name, plate, sat, G_kg_m2s, x, settings, side, f_lo=None):
    """Liquid-density basis. Evaluate only physically required phase flows."""
    cg = plate.side_geometry(side)
    beta_eff = flow_angle(plate, cg)
    dh_mm = diameter_mm(corr_name, cg)
    De_m = dh_mm * 1e-3
    x_raw = float(x)
    if not math.isfinite(x_raw) or not math.isfinite(G_kg_m2s) or G_kg_m2s <= 0:
        raise ValueError("两相摩擦计算要求有限干度及正质量流速")
    name = (corr_name or "Amalfi2016DP").strip()
    if name not in ("Amalfi2016DP", "MSH1986", "Homogeneous", "LockhartMartinelli", "Friedel1979", "Friedel"):
        raise ValueError(f"未知两相压降关联式: {name}")

    xc = x_raw
    rho_ratio = sat.rho_l / max(sat.rho_g, 1e-4)

    def liquid():
        if f_lo is not None:
            return f_lo
        return _phase_friction(plate, _liquid_only_state(sat), G_kg_m2s, settings, side)

    def vapor():
        return _phase_friction(plate, _vapor_only_state(sat), G_kg_m2s, settings, side)

    if xc <= 0:
        return liquid()
    if xc >= 1:
        return vapor() * rho_ratio
    rho_h = 1.0 / (xc / max(sat.rho_g, 1e-4) + (1.0 - xc) / max(sat.rho_l, 1e-4))

    if name == "Amalfi2016DP":
        # Amalfi, Vakili-Farahani & Thome (2016, Part 2), Int. J. Refrigeration 61, 185-203, Eqs. (7)-(8)
        # f_tp (Fanning) = 15.698 * C * We_m^(-0.475) * Bd^0.255 * (rho_l/rho_g)^(-0.571)
        # With D_h = 2b/Phi and homogeneous density rho_h:
        #   dP_fric/dz = 2 * f_F * G^2 / (rho_h * D_h) = (4 * f_F) * G^2 / (2 * rho_h * D_h)  =>  f_Darcy = 4.0 * f_tp (R7-11)
        if not (math.isfinite(sat.sigma) and sat.sigma > 0 and sat.rho_l > sat.rho_g > 0 and beta_eff > 0):
            raise ValueError("Amalfi 要求正表面张力、液相密度高于气相及正波纹角")
        beta_star = beta_eff / 70.0
        We_m = G_kg_m2s**2 * De_m / (rho_h * sat.sigma)
        Bd = (sat.rho_l - sat.rho_g) * 9.81 * De_m**2 / sat.sigma
        C_tp = 2.125 * (beta_star ** 9.993) + 0.955
        f_tp = 15.698 * C_tp * (We_m ** (-0.475)) * (Bd ** 0.255) * (rho_ratio ** (-0.571))
        f_tp_darcy = 4.0 * f_tp * max(0.2, min(5.0, float(settings.calib_dp_scale)))
        core = f_tp_darcy * (sat.rho_l / rho_h)
        # Engineering blends only need the adjacent phase.
        if xc < .02:
            w = xc / .02
            return (1 - w) * liquid() + w * core
        if xc > .98:
            w = (1 - xc) / .02
            return (1 - w) * vapor() * rho_ratio + w * core
        return core

    if name == "Homogeneous":
        # Inverse-viscosity mixing with the same plate friction law and side.
        mu_h = 1.0 / (xc / sat.mu_g + (1.0 - xc) / sat.mu_l)
        mix = replace(_liquid_only_state(sat), rho=rho_h, mu=mu_h)
        f_h = _phase_friction(plate, mix, G_kg_m2s, settings, side)
        return f_h * (sat.rho_l / rho_h)
    elif name == "LockhartMartinelli":
        # Phase contributions on a common liquid-density basis.
        # C=8 remains an engineering assumption. Avoid singular X at the edges.
        fl = _phase_friction(plate, _liquid_only_state(sat), G_kg_m2s*(1-xc), settings, side)
        fg = _phase_friction(plate, _vapor_only_state(sat), G_kg_m2s*xc, settings, side)
        a = fl * (1-xc)**2
        b = fg * rho_ratio * xc**2
        return a + 8.0 * math.sqrt(a*b) + b

    # Only Friedel and MSH need both reference flows at total mass flux.
    f_lo = liquid()
    r_ba = vapor() * rho_ratio / f_lo
    if name == "MSH1986":
        # Müller-Steinhagen & Heck (1986), Chem. Eng. Process. 20, 297-308
        # Smooth interpolation between all-liquid (A) and all-vapor (B) frictional gradients:
        # (dP/dz)_tp / A = [1 + 2 * (B/A - 1) * x] * (1 - x)^(1/3) + (B/A) * x^3
        phi_lo2 = (1.0 + 2.0 * (r_ba - 1.0) * xc) * ((1.0 - xc) ** (1.0 / 3.0)) + r_ba * (xc ** 3)
        return phi_lo2 * f_lo
    mu_ratio = sat.mu_g / sat.mu_l
    if not (math.isfinite(sat.sigma) and sat.sigma > 0):
        raise ValueError("Friedel1979 要求正表面张力")
    if mu_ratio > 1.0:
        raise ValueError("Friedel1979 要求气相黏度不高于液相黏度")
    # Friedel (1979)
    E = ((1.0 - xc) ** 2) + (xc * xc) * r_ba
    F = (xc ** 0.78) * ((1.0 - xc) ** 0.224)
    H = (rho_ratio ** 0.91) * (mu_ratio ** 0.19) * ((1.0 - mu_ratio) ** 0.7)
    Fr_h = (G_kg_m2s * G_kg_m2s) / max(9.81 * De_m * rho_h * rho_h, 1e-6)
    We_l = (G_kg_m2s * G_kg_m2s * De_m) / (sat.sigma * rho_h)
    phi_lo2 = E + (3.24 * F * H) / max((Fr_h ** 0.045) * (We_l ** 0.035), 1e-4)
    return phi_lo2 * f_lo


@lru_cache(maxsize=1)
def r1234ze_reference() -> float:
    """Gorenflo fluid-parameter estimate in W/(m² K), not a measured BPHE value."""
    import CoolProp.CoolProp as cp

    # Separate HEOS state: never change the project's REFPROP fluid or warning log.
    state = cp.AbstractState("HEOS", "R1234ze(E)")
    state.update(cp.PQ_INPUTS, .1 * state.p_critical(), 0.)
    slope = state.first_saturation_deriv(cp.iP, cp.iT)  # Pa/K
    sigma = state.surface_tension()  # N/m
    if not (math.isfinite(slope) and slope > 0 and math.isfinite(sigma) and sigma > 0):
        raise ValueError("参考态物性无效")
    return 3580 * (slope / sigma * 1e-6)**.6


@dataclass(frozen=True)
class BoilingComparison:
    summary: str
    cells: int = 0
    nucleate_cells: int = 0
    high_quality_cells: int = 0
    h0_used: float | None = None
    h0_heos_estimate: float | None = None
    h_baseline: float | None = None
    h_reference: float | None = None
    h_projected_case: float | None = None
    h_no_dryout_blend: float | None = None


def _r1234ze_cases(plate, settings, side, flux, x, q, sat, h0, estimate):
    """Longo baseline, alternative h0, projected area, and no dryout blend."""
    cg = plate.side_geometry(side)
    dh = diameter_mm("Longo2015", cg) * 1e-3
    ratio_area = area_ratio(plate)
    re = max(_equiv_mass_flux(flux, max(.01, min(.98, x)), sat) * dh / max(sat.mu_l, 1e-7), 50.)
    cb, base = _longo_terms(cg.Phi, dh, sat, re, max(abs(q), 500.), h0)
    _, alt = _longo_terms(cg.Phi, dh, sat, re, max(abs(q), 500.), estimate)
    # If both q and h were projected, hold Q and hA fixed in conversion.
    _, proj = _longo_terms(cg.Phi, dh, sat, re, max(abs(q)*ratio_area, 500.), h0)
    args = (plate, sat, flux, settings, side, x)
    return base >= cb, (
        _finish_evaporation(max(cb, base), *args),
        _finish_evaporation(max(cb, alt), *args),
        _finish_evaporation(max(cb, proj) / ratio_area, *args),
        _finish_evaporation(max(cb, base), *args, dryout=False),
    )


def compare_r1234ze_boiling(plate, settings, side, cells) -> BoilingComparison:
    """Replay final equal-area (G,x,q,sat) cells before oil correction.

    Change one assumption at a time. Keep the x→1 endpoint interpolation in
    every case, including the one without the x>0.88 engineering blend.
    """
    h0 = _GORENFLO_H0_W_M2K["r1234zee"]
    estimate = r1234ze_reference()
    rows = []
    nb = high = 0
    for flux, x, q, sat in cells:
        if sat is None or not (0 <= x <= 1 and math.isfinite(q) and flux > 0):
            raise ValueError("两相段数据不完整")
        dominant, values = _r1234ze_cases(plate, settings, side, flux, x, q, sat, h0, estimate)
        nb += dominant
        high += x > .88
        rows.append(values)
    if not rows:
        raise ValueError("无两相段")
    baseline, ref, projected, unblended = map(fmean, zip(*rows))
    summary = (f"R1234ze(E) 核沸腾主导 {nb}/{len(rows)} 段，x>0.88 共 {high} 段。"
               f"平均 h={baseline:.1f} W/(m²·K)，h₀ {h0:g}→HEOS 估值 {estimate:.1f} 时"
               f" {100*(ref/baseline-1):+.2f}%，假设投影基准 {100*(projected/baseline-1):+.2f}%，"
               f"取消干涸过渡 {100*(unblended/baseline-1):+.2f}%")
    return BoilingComparison(summary, len(rows), nb, high, h0, estimate, baseline, ref, projected, unblended)

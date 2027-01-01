"""Single-phase chevron plate heat transfer and Darcy friction correlations.

Literature correlations and OpenPHE engineering options:
- Martin (1996) / VDI Heat Atlas Section N6 (Chem. Eng. Process. 35, 301-310)
- Martin1996Smooth (optional numerical blend, not the published switch)
- Muley & Manglik (1999) (ASME J. Heat Transfer 121, 110-117)
- Chisholm & Wanniarachchi (1992) (Compact Heat Exchangers)
- Kumar (1984) (Inst. Chem. Eng. Symp. Ser. 86, 1275-1288)
- CustomPowerLaw (user-calibrated Nu = C * Re^m * Pr^n, f_Darcy = K1 * Re^n1)

Every correlation returns ``(Nu, h_W_m2K, f_darcy)`` where ``f_darcy`` satisfies
``dP_fric = f_darcy * (L / De) * (rho * v^2 / 2)``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .geometry import diameter_mm, formula_angle
from ..models.plate import PlateGeometry
from ..models.project import SolverSettings
from ..properties.backend import FluidState

MARTIN_SMOOTH = "Martin1996Smooth"
MARTIN_BAND = (1800., 2200.)  # Numerical regularization, not a published transition range.

SINGLE_PHASE_CORRELATIONS: tuple[tuple[str, str], ...] = (
    ("Martin1996", "Martin (1996) / VDI Heat Atlas N6（推荐通用）"),
    (MARTIN_SMOOTH, "Martin 连续过渡（Re 1800–2200，工程修正）"),
    ("Dovic2009", "Dović, Palm & Švaić (2009)（单元流道几何广义模型）"),
    ("Wanniarachchi1995", "Wanniarachchi (1995)（宽Re层流-湍流渐近混合）"),
    ("MuleyManglik1999", "Muley & Manglik (1999)（对照角度 30°~60°）"),
    ("Kumar1984", "Kumar (1984)（经典分段幂律）"),
    ("ChisholmWanniarachchi1992", "Chisholm & Wanniarachchi (1992)"),
    ("CustomPowerLaw", "自定义标定幂律 (C·Re^m·Pr^n)"),
)


@dataclass
class SinglePhaseEval:
    Nu: float
    h: float            # W/(m²·K)
    f_darcy: float      # Darcy friction factor (-)
    Re: float


def _martin_branch(re: float, c_phi: float, s_phi: float, t_phi: float, laminar: bool) -> float:
    if laminar:
        xi0 = 64.0 / re
        xi1 = 597.0 / re + 3.85
    else:
        xi0 = (1.8 * math.log10(re) - 1.5) ** (-2.0)
        xi1 = 39.0 / (re ** 0.289)

    # Darcy friction factor (b = 0.18, c = 0.36, a = 3.8 in Martin 1996)
    term1 = c_phi / math.sqrt(max(0.18 * t_phi + 0.36 * s_phi + xi0 / max(c_phi, 1e-4), 1e-9))
    term2 = (1.0 - c_phi) / math.sqrt(max(3.8 * xi1, 1e-9))
    inv_sqrt_xi = term1 + term2
    return 1.0 / max(inv_sqrt_xi * inv_sqrt_xi, 1e-9)


def _martin_1996(Re: float, Pr: float, beta_deg: float, visc_ratio: float,
                 *, smooth: bool = False) -> tuple[float, float]:
    """Original Martin switch by default. Optional C1 blend of Darcy factors."""
    re = max(Re, 1.0)
    phi = math.radians(max(15.0, min(78.0, beta_deg)))
    c_phi, s_phi, t_phi = math.cos(phi), math.sin(phi), math.tan(phi)
    lo, hi = MARTIN_BAND
    if smooth and lo < re < hi:
        # Both branches at the SAME local Re. Recompute Nu from the blended
        # friction law to keep heat transfer and hydraulic resistance coupled.
        t = (re - lo) / (hi - lo)
        weight = t*t*(3.0 - 2.0*t)
        low = _martin_branch(re, c_phi, s_phi, t_phi, True)
        high = _martin_branch(re, c_phi, s_phi, t_phi, False)
        f_darcy = low + weight*(high - low)
    else:
        f_darcy = _martin_branch(re, c_phi, s_phi, t_phi, re < 2000.0)

    sin_2phi = max(math.sin(2.0 * phi), 0.15)
    Nu = 0.122 * (Pr ** (1.0 / 3.0)) * (visc_ratio ** (1.0 / 6.0)) * ((f_darcy * re * re * sin_2phi) ** 0.374)
    return max(Nu, 3.66), max(f_darcy, 0.01)


def _muley_manglik_1999(Re: float, Pr: float, beta_deg: float, Phi: float, visc_ratio: float) -> tuple[float, float]:
    """Muley & Manglik (1999) turbulent/transitional chevron plate correlation.

    Uses the original Muley & Manglik (1999) ASME J. Heat Transfer 121(1), Eq. (18)
    enlargement-factor polynomial ``20.78 - 50.94*Phi + 41.16*Phi^2 - 10.51*Phi^3``,
    which normalizes to ``C_Phi(1.29) = 1.0001`` at the authors' own test plates
    (Phi=1.29, consistent with ``f_p(1.29) = 0.974``) as reproduced independently from Eq. (16). The alternative coefficient
    -10.1507 changes the multiplier to approximately 1.773 at Phi=1.29;
    neither comparison establishes universal predictive accuracy.

    Note: Clamping ``beta in [30, 65]``, ``Phi in [1.0, 1.5]`` and the ``Re < 400``
    laminar blend are OpenPHE numerical extensions outside the original paper's
    turbulent validity window (Re >= 1000, 30 <= beta <= 60 deg, 1.0 <= Phi <= 1.5).
    """
    re = max(Re, 10.0)
    b = max(30.0, min(65.0, beta_deg))
    phi_clamped = max(1.0, min(1.5, Phi))

    c_beta = 0.2668 - 0.006967 * b + 7.244e-5 * b * b
    c_phi = 20.78 - 50.94 * phi_clamped + 41.16 * (phi_clamped ** 2) - 10.51 * (phi_clamped ** 3)
    m = 0.728 + 0.0543 * math.sin((math.pi * b / 45.0) + 3.7)
    Nu = max(c_beta, 0.05) * max(c_phi, 0.3) * (re ** m) * (Pr ** (1.0 / 3.0)) * (visc_ratio ** 0.14)

    # Fanning friction factor -> multiply by 4 for Darcy
    f_b = 2.917 - 0.1277 * b + 2.016e-3 * b * b
    f_p = 5.474 - 19.02 * phi_clamped + 18.93 * phi_clamped ** 2 - 5.341 * phi_clamped ** 3
    n_f = 0.2 + 0.0577 * math.sin((math.pi * b / 45.0) + 2.1)
    f_fanning = f_b * f_p * (re ** (-n_f))
    if re < 400.0:
        # Smoothly blend into laminar regime (OpenPHE low-Re extension)
        Nu_lam = 0.44 * ((b / 30.0) ** 0.38) * (re ** 0.5) * (Pr ** (1.0 / 3.0)) * (visc_ratio ** 0.14)
        w = re / 400.0
        Nu = w * Nu + (1.0 - w) * Nu_lam
        f_fanning = max(f_fanning, 24.0 / re)
    return max(Nu, 3.66), 4.0 * f_fanning


def _kumar_1984(Re: float, Pr: float, beta_deg: float, visc_ratio: float) -> tuple[float, float]:
    """Kumar (1984) exact piecewise power-law table (Kakaç & Liu Table 10.6 / ASHRAE).

    Note: Kumar (1984) defines chevron angle beta_K relative to the transverse/horizontal axis
    (beta_K = 90 - beta_flow): beta_K <= 30 deg is a hard plate (highest Nu & f), while
    beta_K >= 60 deg is a soft plate (lowest Nu & f). Friction factor f = Kp / Re^m is Fanning
    (converted to Darcy via 4 * f_Fanning).
    """
    re = max(Re, 1.0)
    beta_k = max(30.0, min(65.0, formula_angle("Kumar1984", float(beta_deg))))

    # Exact Kumar (1984) / Kakaç & Liu Table 10.6 rows by beta_K:
    # Nu regimes: list of (Re_max, Ch, n)
    # f_Fanning regimes: list of (Re_max, Kp, m)
    nu_rows: list[tuple[float, list[tuple[float, float, float]]]] = [
        (30.0, [(10.0, 0.718, 0.349), (1e9, 0.348, 0.663)]),
        (45.0, [(10.0, 0.718, 0.349), (100.0, 0.400, 0.598), (1e9, 0.300, 0.663)]),
        (50.0, [(20.0, 0.630, 0.333), (300.0, 0.291, 0.591), (1e9, 0.130, 0.732)]),
        (60.0, [(20.0, 0.562, 0.326), (400.0, 0.306, 0.529), (1e9, 0.108, 0.703)]),
        (65.0, [(20.0, 0.562, 0.326), (500.0, 0.331, 0.503), (1e9, 0.087, 0.718)]),
    ]
    f_rows: list[tuple[float, list[tuple[float, float, float]]]] = [
        (30.0, [(10.0, 50.0, 1.000), (100.0, 19.40, 0.589), (1e9, 2.990, 0.183)]),
        (45.0, [(15.0, 47.0, 1.000), (300.0, 18.29, 0.652), (1e9, 1.441, 0.206)]),
        (50.0, [(20.0, 34.0, 1.000), (300.0, 11.25, 0.631), (1e9, 0.772, 0.161)]),
        (60.0, [(40.0, 24.0, 1.000), (400.0, 3.24, 0.457), (1e9, 0.760, 0.215)]),
        (65.0, [(50.0, 24.0, 1.000), (500.0, 2.80, 0.451), (1e9, 0.639, 0.213)]),
    ]

    def _eval_piecewise_nu(regimes: list[tuple[float, float, float]]) -> float:
        for re_hi, ch, n in regimes:
            if re <= re_hi:
                return ch * (re ** n) * (Pr ** (1.0 / 3.0)) * (visc_ratio ** 0.17)
        _, ch, n = regimes[-1]
        return ch * (re ** n) * (Pr ** (1.0 / 3.0)) * (visc_ratio ** 0.17)

    def _eval_piecewise_f(regimes: list[tuple[float, float, float]]) -> float:
        for re_hi, kp, m in regimes:
            if re <= re_hi:
                return kp / (re ** m)
        _, kp, m = regimes[-1]
        return kp / (re ** m)

    # Interpolate Nu and f_Fanning smoothly between bracketing beta_K rows
    Nu = _eval_piecewise_nu(nu_rows[1][1])
    f_fanning = _eval_piecewise_f(f_rows[1][1])
    for i in range(len(nu_rows) - 1):
        b0, nu_reg0 = nu_rows[i]
        b1, nu_reg1 = nu_rows[i + 1]
        if b0 <= beta_k <= b1:
            t = (beta_k - b0) / max(b1 - b0, 1e-6)
            Nu = (1.0 - t) * _eval_piecewise_nu(nu_reg0) + t * _eval_piecewise_nu(nu_reg1)
            f_fanning = (1.0 - t) * _eval_piecewise_f(f_rows[i][1]) + t * _eval_piecewise_f(f_rows[i + 1][1])
            break
    return max(Nu, 3.66), max(4.0 * f_fanning, 0.02)


def _chisholm_wanniarachchi_1992(Re: float, Pr: float, beta_deg: float, Phi: float, visc_ratio: float) -> tuple[float, float]:
    """Chisholm & Wanniarachchi (1992) correlation (beta_deg measured from main flow axis).

    Nu = 0.72 * Re^0.59 * Pr^0.4 * Phi^0.41 * ((90 - beta_flow) / 30)^(-0.66) * (mu/mu_w)^0.14
    f_Darcy = 0.80 * Re^(-0.25) * Phi^1.25 * (beta_flow / 30)^3.6  (consistent with Wanniarachchi 1995)
    """
    re = max(Re, 5.0)
    beta_flow = max(25.0, min(68.0, float(beta_deg)))
    beta_t = max(22.0, min(65.0, 90.0 - beta_flow))
    Nu = 0.72 * (re ** 0.59) * (Pr ** 0.4) * (Phi ** 0.41) * ((beta_t / 30.0) ** (-0.66)) * (visc_ratio ** 0.14)
    f_darcy = 0.80 * (re ** (-0.25)) * (Phi ** 1.25) * ((beta_flow / 30.0) ** 3.6)
    # Continue the laminar branch to its intersection, avoiding a downward pressure step.
    f_darcy = max(f_darcy, 128.0 / re)
    return max(Nu, 3.66), max(f_darcy, 0.02)


def _wanniarachchi_1995(Re: float, Pr: float, beta_deg: float, Phi: float, visc_ratio: float) -> tuple[float, float]:
    """Wanniarachchi et al. (1995) asymptotic laminar+turbulent correlation (1 <= Re <= 1e4).

    ASME HTD-Vol. 314, 145-151. Original paper defines beta_t from the transverse axis
    (20 <= beta_t <= 62 deg, beta_t = 90 - beta_flow) and outputs the Fanning friction
    factor f_F = (f_l^3 + f_t^3)^(1/3), converted here to Darcy f_D = 4 * f_F.
    """
    re = max(Re, 1.0)
    beta_t = max(20.0, min(62.0, formula_angle("Wanniarachchi1995", beta_deg)))
    phi = max(1.0, min(1.6, Phi))

    m = 0.646 + 0.0011 * beta_t
    Nu_l = 3.65 * (beta_t ** (-0.455)) * (phi ** 0.661) * (re ** 0.339)
    Nu_t = 12.6 * (beta_t ** (-1.142)) * (phi ** (1.0 - m)) * (re ** m)
    Nu = ((Nu_l ** 3.0 + Nu_t ** 3.0) ** (1.0 / 3.0)) * (Pr ** (1.0 / 3.0)) * (visc_ratio ** 0.17)

    p = 0.00423 * beta_t + 0.0000223 * beta_t * beta_t
    f_l = 1774.0 * (beta_t ** (-1.026)) * (phi * phi) / re
    f_t = 46.6 * (beta_t ** (-1.08)) * (phi ** (1.0 + p)) * (re ** (-p))
    f_fanning = (f_l ** 3.0 + f_t ** 3.0) ** (1.0 / 3.0)
    f_darcy = 4.0 * f_fanning
    return max(Nu, 3.66), max(f_darcy, 0.02)


def _dovic_2009(Re: float, Pr: float, beta_deg: float, b_mm: float, pitch_mm: float, Phi: float, visc_ratio: float) -> tuple[float, float]:
    """Dović et al. (2009), DOI 10.1016/j.ijheatmasstransfer.2009.03.074.

    Eqs. (2)-(11), (17), (19), (23)-(24), (26)-(30): sine-duct apparent
    Fanning factor, then conversion to channel Nu and Darcy factor.
    beta is measured from the main flow axis; b is the full channel gap,
    lambda is the corrugation wavelength (not pitch projected on that axis).
    Original comparisons: Re 2-10000, beta 15-67 deg, b/lambda 0.26-0.40.
    The polynomial domain is 0 < b/lambda < 0.75; outside it reject rather
    than fabricate a pressure drop.
    """
    if not all(math.isfinite(v) and v > 0 for v in
               (Re, Pr, b_mm, pitch_mm, Phi, visc_ratio)) or not 0 < beta_deg < 90:
        raise ValueError("Dovic2009: 无效雷诺数、物性或几何")
    gamma = b_mm / pitch_mm
    if not 0 < gamma < .75:
        raise ValueError("Dovic2009: b/λ 超出原式多项式范围 (0, 0.75)，请选其他关联式")
    theta = math.radians(beta_deg)
    c = math.cos(theta)
    dh = 2. * b_mm / Phi
    dh_sine = pitch_mm * (.1429*gamma**3 - .6235*gamma**2 + 1.0871*gamma - .0014)
    if dh_sine <= 0:
        raise ValueError("Dovic2009: 正弦流道水力直径非正")
    # Eqs. 2, 3: the prevailing flow path changes at beta=60 deg.
    L_cell = pitch_mm / (math.sin(2.*theta) if beta_deg <= 60. else math.sin(theta))
    C = 2.6624*gamma**4 - 10.586*gamma**3 + 11.262*gamma**2 - .1036*gamma + 9.6
    Ke = -5.888*gamma**4 + 9.4613*gamma**3 - 4.248*gamma**2 - .1333*gamma + 2.648
    Kd = -1.7237*gamma**4 + 2.7669*gamma**3 - 1.2651*gamma**2 - .0097*gamma + 1.512
    B = 2.*(Ke-Kd)*dh_sine / (4.*L_cell)
    C1 = .25804 * (dh_sine/L_cell)**.375
    Re_sine = Re*dh_sine/(dh*c)
    f_app = C/Re_sine+B
    Nu_sine = C1*(C+Re_sine*B)**.375*Re_sine**.375*Pr**(1./3.)*visc_ratio**.14
    # Eqs. 19, 23, 24, and Fanning -> Darcy (factor 4, exactly once).
    factor = 1./(2.*c**3) if beta_deg <= 60. else 1./c**2
    return Nu_sine*dh/dh_sine, 4.*f_app*dh/dh_sine*factor


def _eval_sp_single_angle(
    name: str,
    Re: float,
    Pr: float,
    beta_deg: float,
    Phi: float,
    visc_ratio: float,
    settings: SolverSettings,
    b_mm: float = 2.0,
    pitch_mm: float = 7.0,
) -> tuple[float, float]:
    if name == "Dovic2009":
        return _dovic_2009(Re, Pr, beta_deg, b_mm, pitch_mm, Phi, visc_ratio)
    if name == "Wanniarachchi1995":
        return _wanniarachchi_1995(Re, Pr, beta_deg, Phi, visc_ratio)
    if name == "MuleyManglik1999":
        return _muley_manglik_1999(Re, Pr, beta_deg, Phi, visc_ratio)
    if name == "Kumar1984":
        return _kumar_1984(Re, Pr, beta_deg, visc_ratio)
    if name == "ChisholmWanniarachchi1992":
        return _chisholm_wanniarachchi_1992(Re, Pr, beta_deg, Phi, visc_ratio)
    if name == "CustomPowerLaw":
        Nu = max(3.66, settings.custom_C * (Re ** settings.custom_m) * (Pr ** settings.custom_n) * (visc_ratio ** 0.14))
        f_d = max(0.01, settings.custom_K1 * (Re ** settings.custom_n1))
        return Nu, f_d
    if name in ("Martin1996", MARTIN_SMOOTH):
        return _martin_1996(Re, Pr, beta_deg, visc_ratio, smooth=name == MARTIN_SMOOTH)
    raise ValueError(f"未知单相关联式: {name}")


def eval_single_phase(
    corr_name: str,
    plate: PlateGeometry,
    state: FluidState,
    G_kg_m2s: float,
    settings: SolverSettings,
    mu_wall: float | None = None,
    side: str = "hot",
    apply_calib: bool = True,
) -> SinglePhaseEval:
    """Evaluate single-phase Nusselt number, h (W/(m²·K)), and Darcy friction factor.

    Supports Thermal Mixing (H / M / L mixed plates) via parallel-channel flow-resistance
    and area-weighted heat-transfer averaging when ``plate.thermal_mixing`` is True.
    Set ``apply_calib=False`` when called internally by two-phase correlations that apply
    ``calib_ht_scale`` / ``calib_dp_scale`` once at the outer level.
    """
    cg = plate.side_geometry(side)
    De_m = diameter_mm(corr_name, cg) * 1e-3
    mu = max(state.mu, 1e-7)
    k = max(state.k, 1e-4)
    Pr = max(state.Pr, 0.5)
    Re = max(G_kg_m2s * De_m / mu, 1.0)
    visc_ratio = max(0.25, min(4.0, mu / max(mu_wall or mu, 1e-7)))
    name = (corr_name or "Martin1996").strip()

    if plate.thermal_mixing:
        fh, fm, fl = plate.normalized_mixing_fractions()
        bH = plate._normalize_beta_flow(plate.beta_H)
        bL = plate._normalize_beta_flow(plate.beta_L)
        if bH < bL:
            bH, bL = bL, bH
        bM = 0.5 * (bH + bL)
        active = [(frac, b_deg) for frac, b_deg in ((fh, bH), (fm, bM), (fl, bL)) if frac > 1e-6]
        if len(active) <= 1:
            b_only = active[0][1] if active else cg.beta
            Nu, f_d = _eval_sp_single_angle(name, Re, Pr, b_only, cg.Phi, visc_ratio, settings, cg.b_mm, cg.pitch)
        else:
            # Iteratively solve exact equal-dP parallel channel flow split:
            #   sum(frac_i * w_i) = 1   and   f_i(Re * w_i) * w_i^2 = f_eq  (for all i)
            w_list = [1.0] * len(active)
            nu_list = [3.66] * len(active)
            f_list = [1.0] * len(active)
            f_d = 1.0
            for _it in range(64):
                inv_sqrt_sum = 0.0
                for idx, (frac, b_deg) in enumerate(active):
                    re_i = max(Re * w_list[idx], 1.0)
                    nu_i, f_i = _eval_sp_single_angle(name, re_i, Pr, b_deg, cg.Phi, visc_ratio, settings, cg.b_mm, cg.pitch)
                    nu_list[idx] = nu_i
                    f_list[idx] = max(f_i, 0.01)
                    inv_sqrt_sum += frac / math.sqrt(f_list[idx])
                f_eq = 1.0 / max(inv_sqrt_sum * inv_sqrt_sum, 1e-8)
                dp_vals = [f_list[idx] * w_list[idx] * w_list[idx] for idx in range(len(active))]
                dp_min = max(min(dp_vals), 1e-12)
                dp_max = max(dp_vals)
                if _it > 0 and (dp_max - dp_min) / dp_min < 1e-4:
                    f_d = sum(active[idx][0] * dp_vals[idx] for idx in range(len(active)))
                    break
                w_new = [
                    0.7 * math.sqrt(f_eq / f_list[idx]) + 0.3 * w_list[idx]
                    for idx in range(len(active))
                ]
                w_mean = max(sum(active[idx][0] * w_new[idx] for idx in range(len(active))), 1e-9)
                previous_w = w_list
                w_list = [w / w_mean for w in w_new]
                f_d = sum(active[idx][0] * f_list[idx] * w_list[idx] * w_list[idx] for idx in range(len(active)))
            else:
                # Preserve the failure. A trial branch can straddle the Martin
                # discontinuity even when the bulk Re is well below 2000.
                detail = ""
                if name == "Martin1996":
                    for old, new, (_, angle) in zip(previous_w, w_list, active):
                        if (Re*old < 2000) != (Re*new < 2000):
                            detail = (f"，{angle:g}° 流道试算 Re={Re*old:.2f}→{Re*new:.2f}"
                                      " 跨越 Martin 分界 Re=2000")
                            break
                raise ValueError(f"H/M/L 流道分流未达到等压降精度（{name}，平均 Re={Re:.2f}{detail}）")
            Nu = sum(active[idx][0] * nu_list[idx] for idx in range(len(active)))
    else:
        Nu, f_d = _eval_sp_single_angle(name, Re, Pr, cg.beta, cg.Phi, visc_ratio, settings, cg.b_mm, cg.pitch)

    # Wall-viscosity friction correction per Shah & Sekulić (2003) / VDI Heat Atlas:
    # Heating (mu_w < mu => visc_ratio > 1) lowers wall shear & dP; cooling raises dP.
    if mu_wall is not None and abs(visc_ratio - 1.0) > 1e-4:
        # Exponent smoothly blends from -0.25 (laminar Re<=400) to -0.17 (turbulent Re>=1000)
        w_t = max(0.0, min(1.0, (Re - 400.0) / 600.0))
        exp_f = -(0.25 * (1.0 - w_t) + 0.17 * w_t)
        f_d = max(0.01, f_d * (visc_ratio ** exp_f))

    # Apply optional user bench-calibration multipliers (exactly once)
    if apply_calib:
        Nu *= max(0.2, min(5.0, float(settings.calib_ht_scale)))
        f_d *= max(0.2, min(5.0, float(settings.calib_dp_scale)))
    h = Nu * k / max(De_m, 1e-5)
    return SinglePhaseEval(Nu=Nu, h=h, f_darcy=f_d, Re=Re)

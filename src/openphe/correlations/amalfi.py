"""Amalfi et al. (2016) Part 2, Tables 3–5. Diagnostics only, no equation clipping."""
from __future__ import annotations

from collections import defaultdict
import math
from typing import Iterable

from ..properties.backend import SaturationState


# Check the independent groups used by each regression. Table entries are
# marginal extrema, not a jointly validated domain or a design constraint.
_RANGES = {
    "摩擦压降": {"Bd": (2.40, 49.1), "β*": (.429, .929), "ρ*": (19.1, 1350), "We_m": (.0267, 150)},
    "宏观沸腾": {"Bd": (4.33, 78.9), "β*": (.400, 1.), "ρ*": (19.1, 128),
                 "Re_v": (7.94, 34500), "Re_lo": (83.8, 5360), "Bo": (.000115, .00375)},
    "微观沸腾": {"Bd": (1.89, 3.76), "β*": (.429, .929), "ρ*": (77.5, 1350),
                 "We_m": (.0267, 41.5), "Bo": (.0000297, .00405)},
}


def extrapolation_notes(
    cells: Iterable[tuple[float, float, float, SaturationState | None]],
    dh_m: float, beta_deg: float, *, heat: bool, friction: bool,
) -> list[str]:
    """Audit physical (G, x, q in W/m², saturation) at final cell centres.

    Use the actual thermal load, before empirical floors and endpoint blends.
    Existing domain checks report missing saturation and surface tension.
    """
    outside = defaultdict(lambda: defaultdict(list))
    for flux, x, q, sat in cells:
        if sat is None or not (sat.sigma > 0 and sat.rho_l > sat.rho_g > 0 and flux > 0):
            continue
        bd = (sat.rho_l - sat.rho_g) * 9.81 * dh_m**2 / sat.sigma
        # Table rounding: at 30 degrees beta* = 0.428571..., reported as 0.429.
        values = {"Bd": bd, "β*": round(beta_deg / 70., 3), "ρ*": sat.rho_l / sat.rho_g}
        groups = []
        if friction:
            groups.append("摩擦压降")
        if heat:
            groups.append("微观沸腾" if bd < 4 else "宏观沸腾")
            values["Bo"] = abs(q) / (flux * sat.h_fg)
            if bd >= 4:
                values["Re_v"] = flux * x * dh_m / sat.mu_g if sat.mu_g > 0 else math.inf
                values["Re_lo"] = flux * dh_m / sat.mu_l if sat.mu_l > 0 else math.inf
        if friction or bd < 4:
            values["We_m"] = flux**2 * dh_m * (x / sat.rho_g + (1 - x) / sat.rho_l) / sat.sigma
        for group in groups:
            for name, (low, high) in _RANGES[group].items():
                if not low <= values[name] <= high:
                    outside[group][name].append(values[name])

    notes = []
    for group, violations in outside.items():
        parts = []
        for name, samples in violations.items():
            low, high = _RANGES[group][name]
            observed = f"{min(samples):.5g}"
            if max(samples) != min(samples):
                observed += f"~{max(samples):.5g}"
            parts.append(f"{name}={observed}（{len(samples)}段，参考 {low:g}~{high:g}）")
        notes.append(f"Amalfi {group}超出原文样本范围，存在外推风险：" + "；".join(parts))
    return notes

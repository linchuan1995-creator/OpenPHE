"""Offline full-condensation friction diagnostics, NOT a sizing correlation."""
import argparse
import csv
import math
from collections import defaultdict
from pathlib import Path
from statistics import fmean

import CoolProp

if __package__:
    from .check_zhang2018 import DATA, DP, geometry
else:
    from check_zhang2018 import DATA, DP, geometry

from openphe.correlations.geometry import gap_diameter
from openphe.correlations.two_phase import eval_two_phase_dp_multiplier
from openphe.models.project import SolverSettings
from openphe.properties.backend import PropertyEngine


def eq40(sat, g, dh):
    """Zhang et al., Eqs. 24, 32–33, 37, 39–40. Complete condensation only."""
    if sat.sigma_estimated or not all(math.isfinite(v) and v > 0 for v in
            (g, dh, sat.rho_l, sat.rho_g, sat.mu_l, sat.sigma, sat.Pr_l)):
        raise ValueError("Positive flux, diameter and direct saturation properties required")
    rho = 2 / (1/sat.rho_l + 1/sat.rho_g)
    req = .5*g*(1 + math.sqrt(sat.rho_l/sat.rho_g))*dh/sat.mu_l
    we = g*g*dh/(rho*sat.sigma)
    bond = 9.81*(sat.rho_l-sat.rho_g)*dh**2/sat.sigma
    f = .0146 * req**.9814 * we**(-1.0064)
    # Eq. 25 concerns the subcooled region. Test both normalizations for Eq. 40.
    darcy = f*g*g/(2*rho*dh*1000)
    bounds = (1207 <= req <= 4827 and 3.1 <= sat.Pr_l <= 6.5
              and 11.7 <= bond <= 28.3 and 1.8 <= we <= 68.2)
    return dict(Re_eq=req, We=we, Bond=bond, Pr_l=sat.Pr_l, in_table8=bounds,
                f40=f, Zhang_Fanning=4*darcy, Zhang_Darcy=darcy)


def integrate(gradient, n):
    """Mean per metre over z/L in [0,1], with x=1-z/L at constant properties."""
    if n < 1:
        raise ValueError("Positive cell count required")
    return fmean(gradient(1-(i+.5)/n) for i in range(n))


CROSS_MODELS = ("HL03_ZhangDh", "HL03_gapDh", "Khan12_mean",
                "Khan12_exit0", "Khan12_mirror1")


def evaporation_proxies(sat, g, dh, gap):
    """Diagnostic extrapolations only. Keep Zhang's inferred G fixed across diameters."""
    if not all(math.isfinite(v) and v > 0 for v in
               (sat.P_kPa, sat.P_crit_kPa, sat.rho_l, sat.rho_g, sat.mu_l, g, dh, gap)):
        raise ValueError("Positive saturation and geometry inputs required")
    pr = sat.P_kPa / sat.P_crit_kPa
    if not 0 < pr < 1 or sat.rho_l <= sat.rho_g:
        raise ValueError("Subcritical liquid/vapour pair required")

    def gradient(x, diameter, coefficient, exponent):
        geq = g*((1-x) + x*math.sqrt(sat.rho_l/sat.rho_g))
        req = geq*diameter/sat.mu_l
        f = coefficient*req**exponent
        vm = (1-x)/sat.rho_l + x/sat.rho_g
        return 2*f*g*g*vm/(1000*diameter)

    # Hsieh & Lin (2003), Eqs. 5 and 12–14. Not the 2002 boiling fit.
    # Khan et al. (2012), 60/60, Eqs. 12, 14, 17, 19 and 22.
    # x in Khan is evaporator exit quality. None of these is an in-domain case.
    gap_dh = gap_diameter(gap)
    k = 212*pr**.53
    return dict(P_reduced=pr, gap_Dh_mm=1000*gap_dh, evaporation_extrapolation=True,
                HL03_G_only=50 <= g <= 100, Khan12_G_only=8.5 <= g <= 27,
                HL03_ZhangDh=gradient(.5, dh, 23820, -1.12),
                HL03_gapDh=gradient(.5, gap_dh, 23820, -1.12),
                Khan12_mean=gradient(.5, dh, k, -.51),
                Khan12_exit0=gradient(0, dh, k, -.51),
                Khan12_mirror1=gradient(1, dh, k, -.51))


def predictions(row, sat, plate, settings, n):
    dh = plate.De_mm * .001
    g = 2*float(row["Re_l"])*sat.mu_l/dh
    out = eq40(sat, g, dh)
    out.update(evaporation_proxies(sat, g, dh, plate.b_mm*.001))
    out.update(G_kg_m2s=g, in_G_range=16 <= g <= 90)
    for model in ("Friedel1979", "MSH1986"):
        def gradient(x, name=model):
            mult, f = eval_two_phase_dp_multiplier(name, plate, sat, g, x, settings)
            return mult*f*g*g/(2*sat.rho_l*dh*1000)
        out[model+"_mid"] = gradient(.5)
        out[model+"_avg"] = integrate(gradient, n)
        out[model+"_fine"] = integrate(gradient, 2*n)
        out[model+"_peak"] = max(gradient(i/(4*n)) for i in range(4*n+1))
    return dict(**row, **out, cells_n=n, eligible_for_accuracy_claim=False)


def evaluate_dp(n=64):
    engine = PropertyEngine("coolprop")
    settings = SolverSettings(sp_corr_hot="Martin1996", enable_wall_viscosity=False)
    states, plate = {}, geometry()
    with DATA.open(encoding="utf8") as src:
        for row in csv.DictReader(src):
            if row["metric"] != DP:
                continue
            key = fluid, temp = row["fluid"], float(row["T_sat_C"])
            if key not in states:
                states[key] = engine.saturation_P(fluid, engine.saturation_pressure_at_T(fluid, temp))
            yield predictions(row, states[key], plate, settings, n)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.resolve() == DATA.resolve():
        parser.error("Choose a separate output")
    rows = list(evaluate_dp())
    groups = defaultdict(list)
    with args.output.open("w", encoding="utf-8", newline="") as dst:
        writer = csv.DictWriter(dst, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
            groups[row["fluid"], "all"].append(row)
            if row["in_G_range"] and row["in_table8"]:
                groups[row["fluid"], "G+Table8"].append(row)
    print("CoolProp", CoolProp.__version__, "MAPE/Bias %, kPa/m, linear x(z), frozen properties")
    print("HL03 and Khan12 are out-of-domain evaporation proxies, not sizing models")
    for key, group in groups.items():
        print(*key, len(group))
        for name in ("Zhang_Fanning", "Zhang_Darcy", "Friedel1979_mid", "Friedel1979_fine",
                     "MSH1986_mid", "MSH1986_fine", *CROSS_MODELS):
            errors = [100*(r[name]/float(r["value"])-1) for r in group]
            print(name, round(fmean(map(abs, errors)), 2), round(fmean(errors), 2))
    for name in ("Friedel1979", "MSH1986"):
        print(name, "sampled peak below observation",
              sum(r[name+"_peak"] < float(r["value"]) for r in rows), "/", len(rows))
        print(name, "max 64/128 change %", max(abs(r[name+"_avg"]/r[name+"_fine"]-1)*100
                                                for r in rows))


if __name__ == "__main__":
    main()

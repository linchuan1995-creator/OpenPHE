"""Reproduce Martin mixed-channel diagnostics. No changes to project defaults."""
import argparse
from collections import Counter

import CoolProp
from openphe.correlations.single_phase import MARTIN_SMOOTH, _martin_1996, eval_single_phase
from openphe.models.plate import PlateGeometry
from openphe.models.project import SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project


def condenser(n, model):
    p = make_template_project("condenser")
    p.solver.property_backend = "coolprop"
    p.solver.n_segments = n
    p.solver.sp_corr_cold = model
    p.plate.thermal_mixing = True
    p.plate.A_plate_override = p.plate.A_plate_m2 * 1.05
    return p


def scan_splits(engine):
    """Count failed equal-pressure iterations, not heat exchanger sizing failures."""
    st = engine.state_TP("Water", 20, 300)
    settings = SolverSettings()
    counts = Counter()
    for high, low in ((60, 30), (65, 25), (78, 15)):
        for h, m, l in ((.5, 0, .5), (.2, .5, .3), (.98, .01, .01), (.01, .01, .98)):
            plate = PlateGeometry(thermal_mixing=True, beta_H=high, beta_L=low,
                                  frac_H=h, frac_M=m, frac_L=l)
            for name in ("Martin1996", MARTIN_SMOOTH):
                for re in range(100, 5001, 10):
                    g = re*st.mu/(plate.De_mm*.001)
                    try:
                        eval_single_phase(name, plate, st, g, settings)
                    except ValueError as exc:
                        if "H/M/L" not in str(exc):
                            raise
                        counts[name, "fail"] += 1
                    else:
                        counts[name, "ok"] += 1
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bands", action="store_true",
                        help="also compare two alternative widths in this standalone process")
    args = parser.parse_args()
    print("CoolProp", CoolProp.__version__)
    engine = PropertyEngine("coolprop")
    print("Local split sweep:", scan_splits(engine))
    if args.bands:
        # Offline sensitivity only. Do not invoke in a server process.
        from unittest.mock import patch
        for bounds in ((1900., 2100.), (1600., 2400.)):
            with patch("openphe.correlations.single_phase.MARTIN_BAND", bounds):
                r = solve_project(condenser(48, MARTIN_SMOOTH), engine)
                print("Trial band, N=48", bounds, r.converged, r.Q_total_kW,
                      r.dp_cold.friction_kPa, scan_splits(engine))
    print("Side model, requested/actual N, converged, Q(kW), cold friction(kPa), "
          "energy residual(W), minimum cell dT(K), property domain, design limits")
    for model in ("Martin1996", MARTIN_SMOOTH):
        for n in (24, 48, 96, 120):
            try:
                r = solve_project(condenser(n, model), engine)
            except ValueError as exc:
                if model != "Martin1996" or "H/M/L" not in str(exc):
                    raise
                print(model, n, exc)
                continue
            print(model, n, len(r.segments), r.converged, round(r.Q_total_kW, 6),
                  round(r.dp_cold.friction_kPa, 6), round(r.energy_balance_err_W, 6),
                  round(min(s.T_hot_C-s.T_cold_C for s in r.segments), 6),
                  r.property_domain_valid, r.design_limits_ok)

    print("Angle, original jump in f (%), smooth jump (%), max change f and Nu (%)")
    for beta in (15, 30, 45, 60, 78):
        def calc(re, smooth):
            return _martin_1996(re, 7, beta, 1, smooth=smooth)
        jumps = [100*(calc(2000, b)[1]/calc(1999.999999, b)[1]-1) for b in (False, True)]
        pairs = [(calc(re, True), calc(re, False)) for re in range(1800, 2201)]
        print(beta, *[round(v, 8) for v in jumps],
              *[round(max(abs(a[j]/b[j]-1)*100 for a, b in pairs), 4) for j in (1, 0)])

    # These high Pr cases test numerical stability only, outside the reference range.
    plate = PlateGeometry(thermal_mixing=True)
    for fluid, temp in (("INCOMP::MPG-55%", -15), ("INCOMP::T66", 20)):
        st = engine.state_TP(fluid, temp, 300)
        for g in (1., 10., 100.):
            a, b = (eval_single_phase(name, plate, st, g, SolverSettings())
                    for name in ("Martin1996", MARTIN_SMOOTH))
            print(fluid, "G", g, "Pr", round(st.Pr, 2), "Re", round(a.Re, 4), "identical", a == b)


if __name__ == "__main__":
    main()

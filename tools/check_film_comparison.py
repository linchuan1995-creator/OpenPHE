"""Compare frozen film coefficients and separately solved condenser duties."""
import argparse

from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--segments", type=int, choices=(12, 40, 120), default=40)
    args = parser.parse_args()
    eng = PropertyEngine("coolprop")
    for name in ("HanLeeKim2003", "Huang2012", "HanLeeKimCond2003", "YanLioLin1999"):
        evap = name in ("HanLeeKim2003", "Huang2012")
        project = make_template_project("evaporator" if evap else "condenser")
        cfg = project.solver
        cfg.n_segments = args.segments
        cfg.property_backend = "coolprop"
        if evap:
            cfg.evap_corr = name
        else:
            cfg.cond_corr = name
        if name == "Huang2012":
            stream = project.operating.cold
            stream.fluid_id = "R134a"
            stream.P_in_kPa = eng.saturation_pressure_at_T(stream.fluid_id, 2.)
        baseline = solve_project(project, eng)
        print(baseline.film_comparison["cold" if evap else "hot"].summary)
        print(f"Q={baseline.Q_total_kW:.5f} kW, converged={baseline.converged}, "
              f"domain={baseline.property_domain_valid}")
        if not evap:
            cfg.cond_corr = name + "Core"
            check = solve_project(project, eng)
            print(f"{cfg.cond_corr} Q={check.Q_total_kW:.5f} kW, converged={check.converged}, "
                  f"domain={check.property_domain_valid}, design_limits_ok={check.design_limits_ok}")


if __name__ == "__main__":
    main()

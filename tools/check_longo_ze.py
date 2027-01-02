"""Standalone controlled reruns using formal SolverSettings options (no monkey-patching)."""
import argparse
import copy

import CoolProp

from openphe.correlations.two_phase import (
    _GORENFLO_H0_W_M2K, r1234ze_reference,
)
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver import segmented


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mesh-check", action="store_true",
                        help="rerun the wet-outlet 24-plate case with 120 segments")
    args = parser.parse_args()
    engine = PropertyEngine("coolprop")
    p = make_template_project("evaporator")
    p.solver.property_backend = "coolprop"
    p.solver.evap_corr = "Longo2015"
    cold = p.operating.cold
    cold.fluid_id = "R1234zeE"
    cold.P_in_kPa = engine.saturation_pressure_at_T(cold.fluid_id, 2.)
    h0 = _GORENFLO_H0_W_M2K["r1234zee"]
    estimate = r1234ze_reference()

    variants = (
        ("baseline", {}),
        ("HEOS_h0", {"longo_h0_mode": "heos_pf"}),
        ("projected", {"longo_evap_area_basis": "projected"}),
        ("no_blend", {"evap_dryout_blend": False}),
    )

    print("CoolProp", CoolProp.__version__, "h0", h0, "HEOS", estimate)
    print("N,Th_in_C,m_cold_kg_s,case,Q_kW,delta_Q_pct,T_out_C,phase,converged,domain")
    cases = [(46, 12, .25), (24, 8, .40), (46, 12, .10), (24, 18, .15)]
    p.solver.n_segments = 120 if args.mesh_check else 40
    for n, temp, mass in (cases[1:2] if args.mesh_check else cases):
        p.assembly.n_total = n
        p.operating.hot.T_in_C = temp
        cold.flow_value = mass
        baseline = segmented.solve_project(p, engine)
        print("#", baseline.longo_boiling["cold"].summary)
        for case, overrides in variants:
            if overrides:
                alt = copy.deepcopy(p)
                for k, v in overrides.items():
                    setattr(alt.solver, k, v)
                result = segmented.solve_project(alt, engine)
            else:
                result = baseline
            valid = result.converged and result.property_domain_valid
            if valid and baseline.converged and baseline.property_domain_valid and baseline.Q_total_kW:
                change = f"{100*(result.Q_total_kW/baseline.Q_total_kW-1):+.5f}"
            else:
                change = "N/A"
            print(f"{n},{temp},{mass},{case},{result.Q_total_kW:.6f},{change},"
                  f"{result.T_cold_out_C:.4f},{result.phase_cold_out},"
                  f"{result.converged},{result.property_domain_valid}")


if __name__ == "__main__":
    main()

"""Standalone controlled reruns. Never run the scoped solver patch in a server."""
import argparse
from unittest.mock import patch

import CoolProp

from openphe.correlations.two_phase import (
    _GORENFLO_H0_W_M2K, _r1234ze_cases, r1234ze_reference,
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

    def variant(index):
        def evaluate(corr, plate, sat, G, x, q, settings, side, fluid_id):
            if (corr, side, fluid_id) != ("Longo2015", "cold", "R1234zeE"):
                raise ValueError("This probe is restricted to the specified R1234ze(E) case")
            return _r1234ze_cases(plate, settings, side, G, x, q, sat, h0, estimate)[1][index]
        return evaluate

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
        for index, case in enumerate(("baseline", "HEOS_h0", "projected", "no_blend")):
            if index:
                with patch.object(segmented, "eval_evaporation", variant(index)):
                    result = segmented.solve_project(p, engine)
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

"""Standalone sensitivity probe. Run with uv run python tools/check_longo_h0.py.

No database writes. Experimental reference values and VDI estimates differ.
Run standalone only: the scoped replacement is local to this Python process.
"""
from unittest.mock import patch

import CoolProp
import CoolProp.CoolProp as cp

from openphe.correlations.longo import nucleate_term
from openphe.correlations.two_phase import _GORENFLO_H0_W_M2K, eval_evaporation
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project


def estimate(fluid):
    """VDI Heat Atlas H2 Eq. 8, pure fluid only. Return h0 [W/m²/K]."""
    state = cp.AbstractState("HEOS", fluid)
    if len(state.fluid_names()) != 1 or cp.get_fluid_param_string(fluid, "pure") != "true":
        raise ValueError("Only pure fluids are supported")
    state.update(cp.PQ_INPUTS, 0.1 * state.p_critical(), 0)
    slope = state.first_saturation_deriv(cp.iP, cp.iT)  # Pa/K
    sigma = state.surface_tension()  # N/m
    pf = slope / sigma * 1e-6  # 1/(micrometre K)
    return 3580 * pf ** 0.6


def main():
    print("CoolProp", CoolProp.__version__)
    print("Fluid,legacy_W_m2K,VDI_calculated_W_m2K")
    for name, key in [("R134a", "r134a"), ("CO2", "co2"), ("R32", "r32"),
                      ("R1234yf", "r1234yf"), ("R1234ze(E)", "r1234zee")]:
        print(f"{name},{_GORENFLO_H0_W_M2K[key]:.0f},{estimate(name):.2f}")

    engine = PropertyEngine("coolprop")
    p = make_template_project("evaporator")
    p.solver.property_backend = "coolprop"
    p.solver.evap_corr = "Longo2015"
    cold = p.operating.cold
    cold.fluid_id = "R1234zeE"
    cold.P_in_kPa = engine.saturation_pressure_at_T(cold.fluid_id, 2.0)
    print("Synthetic sensitivity only. No experiment. P_in_kPa =", cold.P_in_kPa)
    values = (_GORENFLO_H0_W_M2K["r1234zee"], estimate("R1234ze(E)"))
    sat = engine.saturation_P("R1234zeE", 233.0)
    print("Ra_um,h0_W_m2K,nucleate_only_W_m2K (q=20000 W/m2, 233 kPa)")
    for ra in (.1, .2, .4, .8, 1.6):
        for h0 in values:
            nb = nucleate_term(phi=p.plate.cold_channel.Phi, h0=h0,
                               p_reduced=sat.P_kPa/sat.P_crit_kPa, q_W_m2=20000, ra_um=ra)
            print(f"{ra},{h0:.2f},{nb:.3f}")
    print("G_kg_m2s,h0_W_m2K,local_h_W_m2K (x=0.2, q=20000 W/m2, 233 kPa)")
    for flux in (10, 50):
        for h0 in values:
            with patch.dict(_GORENFLO_H0_W_M2K, r1234zee=h0):
                h = eval_evaporation("Longo2015", p.plate, sat, flux, 0.2, 20000, p.solver,
                                     fluid_id=cold.fluid_id)
            print(f"{flux},{h0:.2f},{h:.6f}")
    print("plates,segments,h0_W_m2K,Q_kW,Tout_C,dP_kPa,converged,valid_domain")
    for plates, t_hot, mass_flow in [(46, 12.0, 0.25), (24, 8.0, 0.40)]:
        p.assembly.n_total = plates
        p.operating.hot.T_in_C = t_hot
        cold.flow_value = mass_flow
        for segments in (40, 120):
            p.solver.n_segments = segments
            for h0 in values:
                with patch.dict(_GORENFLO_H0_W_M2K, r1234zee=h0):
                    r = solve_project(p, engine)
                print(f"{plates},{len(r.segments)},{h0:.2f},{r.Q_total_kW:.6f},{r.T_cold_out_C:.5f},"
                      f"{r.dp_cold.total_kPa:.6f},{r.converged},{r.property_domain_valid}")


if __name__ == "__main__":
    main()

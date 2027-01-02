"""Reproduce pressure-step and phase-resolution checks using CoolProp only.

Run from the repository root with uv run python tools/check_pressure_mesh.py.
For before/after comparison use the same CoolProp build on both trees.
"""
from __future__ import annotations

from itertools import groupby
import sys

import CoolProp

from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project


def main():
    print("CoolProp", CoolProp.__version__, file=sys.stderr)
    engine = PropertyEngine("coolprop")
    evap = make_template_project("evaporator")
    evap.solver.evap_corr = "Longo2015"
    evap.assembly.n_total = 24
    evap.operating.hot.T_in_C = 8
    cold = evap.operating.cold
    cold.fluid_id = "R1234zeE"
    cold.P_in_kPa = engine.saturation_pressure_at_T(cold.fluid_id, 2.)
    cold.flow_value, cold.flow_unit = .40, "kg/s"

    cond = make_template_project("condenser")
    hot = cond.operating.hot
    hot.T_in_C = engine.saturation_P(hot.fluid_id, hot.P_in_kPa).T_dew_C + 1
    print("case,N,method,Q_kW,dp_hyd_kPa,energy_error_pct,converged,domain_valid,phase_in,phase_out,cell_runs")
    for name, project, side, grids in (
        ("R1234zeE", evap, "cold", (40, 60, 90, 120)),
        ("R410A", cond, "hot", (12, 22, 33, 50, 75, 113, 120)),
    ):
        project.solver.property_backend = "coolprop"
        for n in grids:
            project.solver.n_segments = n
            r = solve_project(project, engine, verify_mesh=False)
            dp = getattr(r, "dp_" + side).hydraulic_kPa
            phase_in = getattr(r, "phase_" + side + "_channel_in")
            phase_out = getattr(r, "phase_" + side + "_channel_out")
            phases = [getattr(cell, "phase_" + side) for cell in r.segments]
            if side == "cold":  # evaporator template uses counterflow
                phases.reverse()
            runs = "/".join(f"{phase}={len(list(cells))}" for phase, cells in groupby(phases))
            print(f"{name},{n},{r.solver_method},{r.Q_total_kW:.6f},{dp:.6f},"
                  f"{r.energy_balance_err_pct:.6g},{r.converged},{r.property_domain_valid},"
                  f"{phase_in},{phase_out},{runs}", flush=True)


if __name__ == "__main__":
    main()

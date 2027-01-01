"""R1234ze(E) diagnostic invariants. No fitted or fabricated experimental data."""
import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from openphe.correlations.two_phase import (
    compare_r1234ze_boiling, eval_evaporation, r1234ze_reference,
)
from openphe.io.export import export_result_excel, export_result_summary_csv
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project
from openphe.web.server import create_app


class LongoZe(unittest.TestCase):
    def setUp(self):
        self.e = PropertyEngine("coolprop")
        self.p = make_template_project("evaporator")
        self.p.solver.evap_corr = "Longo2015"
        self.p.solver.property_backend = "coolprop"
        c = self.p.operating.cold
        c.fluid_id = "R1234zeE"
        c.P_in_kPa = self.e.saturation_pressure_at_T(c.fluid_id, 2.)
        self.sat = self.e.saturation_P(c.fluid_id, c.P_in_kPa)

    def test_clapeyron_independent_estimate(self):
        s = self.e.saturation_P("R1234ze(E)", self.sat.P_crit_kPa * .1)
        self.assertFalse(s.sigma_estimated)
        slope = (s.h_g-s.h_l) / (s.T_bub_C+273.15) / (1/s.rho_g-1/s.rho_l)
        self.assertAlmostEqual(r1234ze_reference(), 3580*(1e-6*slope/s.sigma)**.6, places=3)
        self.assertAlmostEqual(r1234ze_reference(), 3885, delta=5)

    def test_local_replay(self):
        p = self.p
        for x in (0., .005, .45, .88, .94, .995, 1.):
            with self.subTest(x=x):
                actual = eval_evaporation("Longo2015", p.plate, self.sat, 30., x, 10000.,
                                          p.solver, fluid_id="R1234ze(E)")
                check = compare_r1234ze_boiling(p.plate, p.solver, "cold", [(30., x, 10000., self.sat)])
                self.assertAlmostEqual(check.h_baseline, actual, places=9)
                if x <= .88 or x == 1:
                    self.assertEqual(check.h_no_dryout_blend, actual)
                else:
                    self.assertGreater(check.h_no_dryout_blend, actual)

    def test_area_and_h0_independently(self):
        p = self.p
        check = compare_r1234ze_boiling(p.plate, p.solver, "cold", [(5., .2, 20000., self.sat)])
        self.assertEqual(check.nucleate_cells, 1)
        self.assertAlmostEqual(check.h_reference/check.h_baseline, r1234ze_reference()/4200.)
        self.assertAlmostEqual(check.h_projected_case/check.h_baseline, p.plate.Phi**(.467-1))
        check = compare_r1234ze_boiling(p.plate, p.solver, "cold", [(80., .6, 5000., self.sat)])
        self.assertEqual(check.nucleate_cells, 0)
        self.assertEqual(check.h_reference, check.h_baseline)
        self.assertAlmostEqual(check.h_projected_case/check.h_baseline, 1/p.plate.Phi)

    def test_diagnostics_not_in_solve_or_selection(self):
        r = solve_project(self.p, self.e)
        check = r.longo_boiling["cold"]
        self.assertEqual(check.cells, sum(s.phase_cold == "two_phase" for s in r.segments))
        self.assertGreater(check.high_quality_cells, 0)
        with patch("openphe.correlations.two_phase.r1234ze_reference", side_effect=ValueError("test")):
            alt = solve_project(self.p, self.e)
        self.assertIn("不可用", alt.longo_boiling["cold"].summary)
        self.assertEqual((r.Q_total_kW, r.dp_cold.total_kPa, r.design_limits_ok),
                         (alt.Q_total_kW, alt.dp_cold.total_kPa, alt.design_limits_ok))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            export_result_summary_csv(self.p, r, root / "a.csv")
            with (root / "a.csv").open(encoding="utf-8-sig") as f:
                rows = {(a,b): (v,u) for a,b,v,u in csv.reader(f)}
            self.assertEqual(rows["longo_boiling_cold","h0_used"], ("4200.0", "W/(m²·K)"))
            export_result_excel(self.p, r, root / "a.xlsx")
            book = load_workbook(root / "a.xlsx")
            self.assertIn(check.summary, [row[1] for row in book.worksheets[0].values])
            book.close()

    def test_api_and_alias(self):
        self.p.operating.cold.fluid_id = "R1234ze(E)"
        response = TestClient(create_app()).post("/api/solve", json=self.p.to_dict())
        self.assertEqual(response.status_code, 200, response.text[:250])
        self.assertEqual(response.json()["longo_boiling"]["cold"]["h0_used"], 4200.)
        self.p.solver.evap_corr = "Amalfi2016"
        self.assertFalse(solve_project(self.p, self.e).longo_boiling)

"""Engineering vs equation replay on identical two-phase cells."""
import csv
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from openphe.correlations.film_comparison import boiling_formula, compare_films
from openphe.correlations.two_phase import eval_evaporation
from openphe.correlations.validation import geometry_basis
from openphe.gui.results_panel import ResultsPanel
from openphe.io.export import export_result_excel, export_result_summary_csv
from openphe.models.plate import PlateGeometry
from openphe.models.project import SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project
from openphe.web.server import create_app


class FilmTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = PropertyEngine("coolprop")
        cls.sat = cls.eng.saturation_P("R410A", cls.eng.saturation_pressure_at_T("R410A", 10))
        cls.plate = PlateGeometry(beta=55., pitch=5.2, b_press=2.15, kb=1.)
        cls.cfg = SolverSettings(property_backend="coolprop")

    def test_han_convention_and_floors(self):
        args = (self.sat, 20., .5, 5500.)
        name = "HanLeeKim2003"
        ref = boiling_formula(name, self.plate, *args)
        self.assertAlmostEqual(ref, boiling_formula(name, replace(self.plate, beta=35.,
                                                                 angle_convention="horizontal"), *args))
        self.assertAlmostEqual(ref, eval_evaporation(name, self.plate, *args, self.cfg))
        self.assertAlmostEqual(boiling_formula(name, self.plate, self.sat, 20, .5, 55.) / ref, .01**.3)
        self.assertNotAlmostEqual(boiling_formula(name, replace(self.plate, beta=32.), *args),
                                  eval_evaporation(name, replace(self.plate, beta=32.), *args, self.cfg))

    def test_huang_thesis_and_length(self):
        sat = replace(self.sat, rho_l=1270., rho_g=18.59, cp_l=1362., k_l=.08876,
                      sigma=.01050, h_g=self.sat.h_l+193400., Pr_l=.0002467*1362/.08876,
                      T_bub_C=7.418, T_dew_C=7.418)
        for plate in (self.plate, replace(self.plate, b_press=3.1, beta=28.)):
            self.assertAlmostEqual(boiling_formula("Huang2012", plate, sat, 24.61, .3088, 6077),
                                   2161.516768, places=4)
        self.assertIn("d_b", geometry_basis("Huang2012", "evaporation")["solver_diameter"])
        self.assertEqual(geometry_basis("Friedel1979", "two_phase_dp")["solver_diameter"], "2b/Φ")
        with self.assertRaises(ValueError):
            boiling_formula("Huang2012", self.plate, replace(sat, sigma_estimated=True), 20., .5, 5000.)

    def test_zero_flux_no_percentage_and_no_calibration(self):
        for name in ("HanLeeKim2003", "Huang2012"):
            result = compare_films(name, self.plate, self.cfg, "cold", [(20., .2, 0., self.sat, 2.)])
            self.assertIsNone(result.delta_pct)
            self.assertEqual(result.h_formula, 0.)
            self.assertGreater(result.h_engineering, 0.)
        for name in ("HanLeeKim2003", "Huang2012", "HanLeeKimCond2003", "YanLioLin1999"):
            args = ("hot", [(20., .94, 4500., self.sat, 2.)])
            self.assertEqual(compare_films(name, self.plate, self.cfg, *args),
                             compare_films(name, self.plate, replace(self.cfg, calib_ht_scale=1.7), *args))

    def test_isolation_and_reports(self):
        p = make_template_project("condenser")
        p.solver.property_backend = "coolprop"
        p.solver.cond_corr = "HanLeeKimCond2003"
        r = solve_project(p, self.eng)
        check = r.film_comparison["hot"]
        self.assertEqual(check.cells, sum(s.phase_hot == "two_phase" for s in r.segments))
        self.assertGreater(check.delta_pct, 0)
        with patch("openphe.solver.segmented.compare_films", side_effect=ValueError("test")):
            other = solve_project(p, self.eng)
        self.assertIn("不可用", other.film_comparison["hot"].summary)
        self.assertEqual((r.Q_total_kW, r.dp_hot.total_kPa, r.design_limits_ok),
                         (other.Q_total_kW, other.dp_hot.total_kPa, other.design_limits_ok))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            export_result_summary_csv(p, r, path / "out.csv")
            with (path / "out.csv").open(encoding="utf-8-sig") as f:
                data = {(a,b): (v,u) for a,b,v,u in csv.reader(f)}
            self.assertEqual(data["film_comparison_hot","delta_pct"], (str(check.delta_pct), "%"))
            book = load_workbook(export_result_excel(p, r, path / "out.xlsx"))
            self.assertIn(check.summary, [row[1] for row in book.worksheets[0].values])
            book.close()
        app = QApplication.instance() or QApplication([])
        panel = ResultsPanel()
        self.addCleanup(panel.close)
        panel.show_result(p, r)
        t = panel.tbl_summary
        self.assertIn(check.summary, [t.item(i, 1).text() for i in range(t.rowCount()) if t.item(i, 1)])
        app.processEvents()

    def test_api_active_side_only(self):
        p = make_template_project("asym_evaporator")
        p.plate.beta_cold = 40.
        p.solver.property_backend = "coolprop"
        p.solver.evap_corr = "HanLeeKim2003"
        resp = TestClient(create_app()).post("/api/solve", json=p.to_dict())
        self.assertEqual(resp.status_code, 200, resp.text[:160])
        self.assertEqual(set(resp.json()["film_comparison"]), {"cold"})
        self.assertTrue(any("40.0°" in w and "外推" in w for w in resp.json()["warnings"]))

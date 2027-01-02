import csv
import math
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from openphe.correlations.longo import compare_condensation, nucleate_term, webb_projected_htc
from openphe.correlations.two_phase import eval_condensation
from openphe.io.export import export_result_excel, export_result_summary_csv
from openphe.models.plate import PlateGeometry
from openphe.models.project import SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project


class LongoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.e = PropertyEngine("coolprop")
        p = cls.e.saturation_pressure_at_T("R134a", 40)
        cls.s = cls.e.saturation_P("R134a", p)
        cls.inlet = cls.e.state_PQ("R134a", p, .8)
        cls.outlet = cls.e.state_PQ("R134a", p, .2)
        cls.pl = PlateGeometry(beta=65, b_press=2, pitch=8, kb=1,
                               L_eff_override=278, W_eff_override=72)
        cls.d = cls.pl.De_mm / 1000

    def flux(self, re):
        return re*self.s.mu_l/(self.d*(.5+.5*math.sqrt(self.s.rho_l/self.s.rho_g)))

    def check_profile(self, re, area_ratio=1.2, dt=(4., 6.)):
        return compare_condensation(
            inlet=self.inlet, outlet=self.outlet, G=self.flux(re), dh_m=self.d,
            length_m=.278, area_ratio=area_ratio,
            samples=[(self.s, .7, dt[0], 1200.), (self.s, .3, dt[1], 1400.)])

    def test_transition_and_gravity_mean(self):
        lo = self.check_profile(1599.99)
        hi = self.check_profile(1600.01)
        self.assertEqual((lo.regime, hi.regime), ("gravity", "forced"))
        self.assertEqual((lo.local_gravity_cells, hi.local_gravity_cells), (1, 1))
        self.assertAlmostEqual(lo.mean_quality, .5)
        self.assertAlmostEqual(lo.h_solver, 1300)
        s = self.s
        expected = .943*(s.k_l**3*s.rho_l**2*9.81*s.h_fg/(s.mu_l*5*.278))**.25
        self.assertAlmostEqual(lo.h_plate, expected)
        self.assertAlmostEqual(lo.h_plate, self.check_profile(1599.99, dt=(5., 5.)).h_plate)

    def test_local_switch_regression(self):
        for re, expected in ((1599.99, 1325.96), (1600.01, 1576.29)):
            h = eval_condensation("LongoCond2015", self.pl, self.s, self.flux(re), .5,
                                  SolverSettings(), dT_film_K=5)
            self.assertAlmostEqual(h, expected, delta=expected*.005)

    def test_forced_integral_and_area(self):
        s = self.s
        for ratio in (1.05, 1.29):
            check = self.check_profile(1650, area_ratio=ratio)
            values = []
            for x in (.7, .3):
                re = self.flux(1650)*(1-x+x*(s.rho_l/s.rho_g)**.5)*self.d/s.mu_l
                values.append(1.875*s.k_l/self.d*re**.445*s.Pr_l**(1/3))
            self.assertAlmostEqual(check.h_plate, sum(values)/2)
            self.assertAlmostEqual(check.h_projected*.4, check.h_plate*(.4*ratio))
        with self.assertRaises(ValueError):
            self.check_profile(1200, dt=(0., 5.))

    def test_webb_latent_flux_and_zero_superheat(self):
        kw = dict(h_sat=1500, re_g=5000, pr_g=.9, k_g=.015, dh_m=.003,
                  cp_g=1000, latent_flux=12000, h_fg=200000, superheat_K=0., film_K=5.)
        self.assertEqual(webb_projected_htc(**kw), 1500)
        kw["superheat_K"] = 10.
        expected = 1500+2*(.2267*5*5000**.631*.9**(1/3)+60)
        self.assertAlmostEqual(webb_projected_htc(**kw), expected)
        for key in ("film_K", "latent_flux", "superheat_K"):
            with self.assertRaises(ValueError):
                webb_projected_htc(**{**kw, key: -1.})

    def test_evap_sensitivity_only(self):
        kw = dict(phi=1.2, h0=4200, p_reduced=.15, q_W_m2=12000)
        base = nucleate_term(**kw)
        self.assertAlmostEqual(nucleate_term(**kw, ra_um=.8)/base, 2**(2/15))
        self.assertAlmostEqual(nucleate_term(**{**kw, "h0": 2100})/base, .5)
        with self.assertRaises(ValueError):
            nucleate_term(**kw, ra_um=0.)

    def test_api_and_exports(self):
        from fastapi.testclient import TestClient
        from openphe.web.server import create_app
        p = make_template_project("condenser")
        p.solver.property_backend = "coolprop"
        p.solver.n_segments = 12
        r = solve_project(p, self.e)
        check = r.longo_comparison["hot"]
        self.assertTrue(r.converged and check.superheated_inlet)
        self.assertEqual(check.regime, "forced")
        self.assertTrue(0 < check.local_gravity_cells < check.cells)
        self.assertIn("未计过热凝结", check.summary)
        with TestClient(create_app()) as client:
            result = client.post("/api/solve", json=p.to_dict()).json()
            self.assertEqual(result["longo_comparison"]["hot"]["summary"], check.summary)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            path = export_result_summary_csv(p, r, out/"s.csv")
            with path.open(encoding="utf-8-sig") as f:
                rows = {a[1]: a[2] for a in csv.reader(f) if a[0] == "longo_comparison_hot"}
            self.assertEqual(float(rows["h_plate"]), check.h_plate)
            book = load_workbook(export_result_excel(p, r, out/"s.xlsx"), read_only=True)
            try:
                self.assertIn(check.summary, [a[1] for a in book.worksheets[0].values if len(a)>1])
            finally:
                book.close()
        p.assembly.orientation = "horizontal"
        self.assertIsNone(solve_project(p, self.e).longo_comparison["hot"].h_plate)
        p.solver.cond_corr = "Shah2016"
        self.assertFalse(solve_project(p, self.e).longo_comparison)

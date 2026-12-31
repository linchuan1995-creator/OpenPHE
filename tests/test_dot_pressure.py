"""Formula checks independent of the solver's multiplier implementation."""
import unittest
from dataclasses import replace
from math import sqrt

from openphe.correlations.single_phase import eval_single_phase, _muley_manglik_1999
from openphe.correlations.two_phase import (
    _liquid_only_state, _vapor_only_state, eval_two_phase_dp_multiplier,
    surface_tension_issue, eval_evaporation,
)
from openphe.models.plate import PlateGeometry
from openphe.models.project import SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, size_single_plate


class PressureAudit(unittest.TestCase):
    def setUp(self):
        self.engine = PropertyEngine("coolprop")
        self.cfg = SolverSettings(enable_wall_viscosity=False)
        self.plate = PlateGeometry(beta=60, b_press=2, pitch=7, kb=1)
        self.sat = self.saturation("R134a", 10)
        self.D = self.plate.De_mm / 1000

    def saturation(self, fluid, t):
        return self.engine.saturation_P(fluid, self.engine.saturation_pressure_at_T(fluid, t))

    def gradient(self, model, G, x):
        m, f = eval_two_phase_dp_multiplier(model, self.plate, self.sat, G, x, self.cfg)
        return m*f*G**2/(2*self.sat.rho_l*self.D)

    def single(self, state, G):
        f = eval_single_phase("Martin1996", self.plate, state, G, self.cfg).f_darcy
        return f*G**2/(2*state.rho*self.D)

    def test_muley_polynomial(self):
        for phi, expected in [(1.02, .1448659568756321), (1.29, 1.404744610183964)]:
            self.assertAlmostEqual(_muley_manglik_1999(4000, 4.3, 45, phi, 1)[1], expected)

    def test_phase_gradients(self):
        lq, gas = _liquid_only_state(self.sat), _vapor_only_state(self.sat)
        for G in (10, 50, 100):
            for x in (.2, .5, .8):
                a, b = self.single(lq, G*(1-x)), self.single(gas, G*x)
                self.assertAlmostEqual(self.gradient("LockhartMartinelli", G, x), a+8*sqrt(a*b)+b)
                mix = replace(lq, rho=1/(x/gas.rho+(1-x)/lq.rho), mu=1/(x/gas.mu+(1-x)/lq.mu))
                self.assertAlmostEqual(self.gradient("Homogeneous", G, x), self.single(mix, G))

    def test_unblended_edges(self):
        s, G = self.sat, 50
        A = self.single(_liquid_only_state(s), G)
        B = self.single(_vapor_only_state(s), G)
        r, u = s.rho_l/s.rho_g, s.mu_g/s.mu_l
        for x in (0, .005, .01, .5, .99, .995, .999998, 1):
            rho = 1/(x/s.rho_g+(1-x)/s.rho_l)
            Fr, We = G**2/(9.81*self.D*rho**2), G**2*self.D/(s.sigma*rho)
            msh = (A+2*(B-A)*x)*(1-x)**(1/3)+B*x**3
            extra = 3.24*x**.78*(1-x)**.224*r**.91*u**.19*(1-u)**.7/(Fr**.045*We**.035)
            self.assertAlmostEqual(self.gradient("MSH1986", G, x), msh)
            self.assertAlmostEqual(self.gradient("Friedel1979", G, x), A*((1-x)**2+extra)+B*x*x)

    def test_scale_once(self):
        for name in ("LockhartMartinelli", "Homogeneous", "MSH1986", "Friedel1979", "Amalfi2016DP"):
            self.cfg.calib_dp_scale = 1
            dp = self.gradient(name, 50, .5)
            self.cfg.calib_dp_scale = 1.7
            self.assertAlmostEqual(self.gradient(name, 50, .5)/dp, 1.7)

    def test_co2_unclipped(self):
        s = self.saturation("CO2", 30.7)
        self.assertFalse(s.sigma_estimated)
        self.assertAlmostEqual(s.sigma/1.21525584e-5, 1, delta=.005)
        plate = replace(self.plate, pitch=8)
        h = eval_evaporation("Amalfi2016", plate, s, 50, .5, 5000, self.cfg, fluid_id="CO2")
        self.assertAlmostEqual(h, 64015, delta=320)
        m, f = eval_two_phase_dp_multiplier("Amalfi2016DP", plate, s, 50, .5, self.cfg)
        self.assertAlmostEqual(m*f*50**2/(2*s.rho_l*plate.De_mm*.001), 11281, delta=57)

    def test_only_dependent_models_flag_estimate(self):
        s = replace(self.sat, sigma_estimated=True)
        self.assertTrue(surface_tension_issue(s, "Huang2012", "MSH1986"))
        self.assertTrue(surface_tension_issue(s, "Longo2015", "Friedel1979"))
        self.assertFalse(surface_tension_issue(s, "Longo2015", "MSH1986"))

    def test_co2_screening(self):
        p = make_template_project("evaporator")
        p.operating.hot.T_in_C = 35
        p.operating.cold.fluid_id = "CO2"
        p.operating.cold.P_in_kPa = self.engine.saturation_pressure_at_T("CO2", 30.5)
        p.assembly.P_design_MPa = 10
        p.solver.n_segments = 12
        p.solver.property_backend = "coolprop"
        r = solve_project(p, self.engine)
        self.assertTrue(r.converged and r.property_domain_valid)
        self.assertFalse(r.design_limits_ok)
        self.assertIn("低表面张力", r.correlation_domain_note)
        req = SizingRequest(target_value=1, n_min=46, n_max=46, fixed_mesh=True)
        c = size_single_plate(p, req, self.engine)
        self.assertFalse(c.feasible)
        self.assertIn("低表面张力", c.reject_reason)
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from openpyxl import load_workbook
        from openphe.io.export import export_result_excel, export_result_summary_csv

        with TemporaryDirectory() as directory:
            path = Path(directory)
            csv_path = export_result_summary_csv(p, r, path / "summary.csv")
            self.assertIn(r.correlation_domain_note, csv_path.read_text(encoding="utf-8-sig"))
            book = load_workbook(export_result_excel(p, r, path / "result.xlsx"), read_only=True)
            try:
                summary = {row[0]: row[1] for row in book.worksheets[0].values if len(row) > 1}
                self.assertEqual(summary["关联式适用性"], r.correlation_domain_note)
            finally:
                book.close()

"""Comparison paths for condensation HTC. No claims of experimental accuracy."""
import math
import os
import unittest
from dataclasses import replace

from openphe.correlations.two_phase import condensation_core, eval_condensation
from openphe.correlations.validation import get_cached_validation_map
from openphe.models.plate import PlateGeometry
from openphe.models.project import SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import _local_htc_and_dp, solve_project

HAN = "HanLeeKimCond2003Core"
YAN = "YanLioLin1999Core"


class TestCondensationCore(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = PropertyEngine("coolprop")
        cls.s = cls.eng.saturation_P("R410A", cls.eng.saturation_pressure_at_T("R410A", 40))
        cls.pl = PlateGeometry(beta=45, pitch=7, b_press=2.15, kb=1)
        cls.cfg = SolverSettings(property_backend="coolprop")

    def test_han_angles_both_conventions(self):
        s = self.s
        for horizontal, pitch in ((45, 7), (35, 5.2), (20, 4.9)):
            flow = replace(self.pl, beta=90-horizontal, pitch=pitch)
            horiz = replace(flow, beta=horizontal, angle_convention="horizontal")
            dh = flow.De_mm / 1000
            theta = math.pi/2 - math.radians(horizontal)
            ratio = pitch / (dh*1000)
            ge1 = 11.22 / (ratio**2.83 * theta**4.5)
            ge2 = .35 * ratio**.23 * theta**1.48
            for G, x in ((14, .2), (20, .5), (34, .8)):
                re = G * dh / s.mu_l * (1-x+x*math.sqrt(s.rho_l/s.rho_g))
                ref = ge1 * re**ge2 * s.Pr_l**(1/3) * s.k_l / dh
                for plate in (flow, horiz):
                    self.assertAlmostEqual(condensation_core(HAN, plate, s, G, x), ref)

    def test_catalog_spacing_is_distinct_from_corrugation_pitch(self):
        # Synthetic geometry with Han's phi. Pitch p_co only enters Ge1 and Ge2.
        pl = replace(self.pl, comp_pitch_mm=2.55, delta=.4, kb=.85,
                     A_plate_override=self.pl.A_proj_m2*1.17)
        for pitch in (5.2, 7.):
            plate = replace(pl, pitch=pitch)
            self.assertAlmostEqual(plate.b_mm, 2.15)
            self.assertAlmostEqual(plate.De_mm, 2*2.15/1.17)
        self.assertNotEqual(condensation_core(HAN, pl, self.s, 20., .5),
                            condensation_core(HAN, replace(pl, pitch=5.2), self.s, 20., .5))

    def test_legacy_film_floor_preserved_and_core_unscaled(self):
        for dt, old in ((.5, 2205.2), (1., 1854.35), (5., 1240.08)):
            args = self.pl, self.s, 14., .2
            legacy = eval_condensation("HanLeeKimCond2003", *args, self.cfg, dT_film_K=dt)
            self.assertAlmostEqual(legacy, old, delta=old*.005)
            h = eval_condensation(HAN, *args, replace(self.cfg, calib_ht_scale=2.), dT_film_K=dt)
            self.assertAlmostEqual(h, 949.71, delta=5.)

    def test_yan_no_angle_factor_or_quality_floor(self):
        s = self.eng.saturation_P("R134a", self.eng.saturation_pressure_at_T("R134a", 40))
        for beta in (35, 60):
            pl = replace(self.pl, beta=beta, b_press=2)
            d = pl.De_mm / 1000
            for x in (0, .001, .5, .999, 1):
                re = 60*d/s.mu_l * (1-x+x*math.sqrt(s.rho_l/s.rho_g))
                ref = 4.118 * re**.4 * s.Pr_l**(1/3) * s.k_l/d
                self.assertAlmostEqual(eval_condensation(YAN, pl, s, 60, x, self.cfg), ref)

    def test_invalid_inputs(self):
        for g, x in ((0, .5), (math.inf, .5), (20, -.1), (20, 1.01), (20, math.nan)):
            with self.assertRaises(ValueError):
                condensation_core(HAN, self.pl, self.s, g, x)

    def test_htc_isolation_does_not_disable_hydraulic_calibration(self):
        p = make_template_project("condenser")
        p.solver.cond_corr = HAN
        side = p.operating.hot
        state = self.eng.state_PQ(side.fluid_id, side.P_in_kPa, .5)
        def local():
            return _local_htc_and_dp("hot", side, state, 20, .1, 5000, p, self.eng, {})
        h0, dp0, _ = local()
        p.solver.calib_ht_scale = 1.7
        p.solver.calib_dp_scale = 1.4
        self.assertAlmostEqual(local()[1]/dp0, 1.4)
        side.oil_free, side.oil_conc_pct = False, 3.
        self.assertAlmostEqual(local()[0], h0)

    def test_independent_statistics(self):
        stats = get_cached_validation_map(self.eng)
        for name in (HAN, YAN):
            core = stats[name, "condensation"]
            self.assertGreater(core.n_points, 0)
            self.assertFalse(core.eligible_for_accuracy_claim)
            self.assertNotEqual(core.mape_pct, stats[name[:-4], "condensation"].mape_pct)

    def test_inactive_comparison_does_not_block(self):
        p = make_template_project("glycol_chiller")
        p.solver.cond_corr = HAN
        r = solve_project(p, self.eng)
        self.assertTrue(r.design_limits_ok)
        self.assertFalse(r.correlation_domain_note)

    def test_qt_roundtrip_and_api_screening(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from openphe.gui.correlation_panel import CorrelationPanel
        from fastapi.testclient import TestClient
        from openphe.web.server import create_app

        app = QApplication.instance() or QApplication([])
        panel = CorrelationPanel()
        p = make_template_project("condenser")
        p.solver.n_segments = 12
        p.solver.property_backend = "coolprop"
        with TestClient(create_app()) as client:
            for name in (HAN, YAN):
                p.solver.cond_corr = name
                panel.load_project(p)
                self.assertEqual(panel.get_settings().cond_corr, name)
                result = client.post("/api/solve", json=p.to_dict()).json()
                self.assertTrue(result["converged"])
                self.assertFalse(result["design_limits_ok"])
                self.assertIn(name, result["correlation_domain_note"])
                response = client.post("/api/sizing", json=dict(
                    project=p.to_dict(), n_min=46, n_max=46, target_value=1))
                self.assertEqual(response.status_code, 200)
                candidate = response.json()["candidates"][0]
                self.assertFalse(candidate["feasible"])
                self.assertIn(name, candidate["reject_reason"])
        panel.close()
        app.processEvents()

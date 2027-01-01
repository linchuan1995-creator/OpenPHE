import math
import os
import unittest

from scipy.optimize import brentq

from openphe.correlations.single_phase import MARTIN_SMOOTH, _martin_1996, eval_single_phase
from openphe.models.plate import PlateGeometry
from openphe.models.project import SolverSettings
from openphe.properties.backend import PropertyEngine
from tools.check_martin_transition import condenser


class MartinTransition(unittest.TestCase):
    def test_curve_and_derivatives(self):
        for angle in (15, 30, 45, 60, 78):
            def pair(re, smooth=True):
                return _martin_1996(re, 7., angle, 1., smooth=smooth)
            for re in (1, 30, 1799, 1800, 2200, 2201, 50000):
                self.assertEqual(pair(re), pair(re, False))
            self.assertGreater(abs(pair(2000, False)[1]-pair(1999.999999, False)[1]), .0001)
            for re in (1800, 2000, 2200):
                step = .001
                for idx in (0, 1):
                    left = (pair(re)[idx]-pair(re-step)[idx])/step
                    right = (pair(re+step)[idx]-pair(re)[idx])/step
                    self.assertAlmostEqual(left, right, delta=1e-6)
            last = 0.
            for re in range(1750, 2251):
                nu, f = pair(re)
                self.assertGreater(f*re**2, last)
                last = f*re**2
                self.assertAlmostEqual(nu, .122*7**(1/3)*(last*math.sin(math.radians(2*angle)))**.374)

    def test_split_against_independent_pressure_root(self):
        state = PropertyEngine("coolprop").state_TP("Water", 20., 300.)
        for fractions in ((.5, 0., .5), (.2, .5, .3)):
            plate = PlateGeometry(thermal_mixing=True, frac_H=fractions[0],
                                  frac_M=fractions[1], frac_L=fractions[2])
            angles = (60, 45, 30)
            for re in (1452.5965736, 1800, 2000, 2200, 3200):
                # Invert each channel's pressure law, then solve total mass balance.
                def channel(w, angle):
                    return _martin_1996(max(re*w, 1), state.Pr, angle, 1., smooth=True)

                def weights(dp):
                    return [brentq(lambda w: w*w*channel(w, a)[1]-dp, 0., 100.) for a in angles]

                def mean(values):
                    return sum(v*f for v, f in zip(values, fractions))

                dp = brentq(lambda d: mean(weights(d))-1, .001, 100.)
                ws = weights(dp)
                self.assertAlmostEqual(mean(ws), 1., places=9)
                nu = mean([channel(w, a)[0] for w, a in zip(ws, angles)])
                flux = re*state.mu/(plate.De_mm*.001)
                calc = eval_single_phase(MARTIN_SMOOTH, plate, state, flux, SolverSettings())
                self.assertAlmostEqual(calc.f_darcy/dp, 1., delta=1e-4)
                self.assertAlmostEqual(calc.Nu/nu, 1., delta=1e-4)

    def test_viscous_low_flow(self):
        engine = PropertyEngine("coolprop")
        plate = PlateGeometry(thermal_mixing=True)
        for fluid, temp in (("INCOMP::MPG-55%", -15.), ("INCOMP::T66", 20.)):
            st = engine.state_TP(fluid, temp, 300.)
            self.assertTrue(st.valid_domain)
            for g in (1., 10., 100.):
                old, new = (eval_single_phase(m, plate, st, g, SolverSettings())
                            for m in ("Martin1996", MARTIN_SMOOTH))
                self.assertEqual(old, new)
                self.assertLess(new.Re, 10.)

    def test_condensation_floor_and_side_isolation(self):
        from openphe.correlations.two_phase import eval_condensation
        sat = PropertyEngine("coolprop").saturation_P("R134a", 1000.)
        plate = PlateGeometry(thermal_mixing=True)
        flux = 1452.5965736 * sat.mu_l / (plate.De_mm*.001)
        cfg = SolverSettings(sp_corr_hot=MARTIN_SMOOTH, sp_corr_cold="Martin1996")
        self.assertGreater(eval_condensation("Shah1979", plate, sat, flux, .5, cfg, "hot"), 0)
        with self.assertRaisesRegex(ValueError, "H/M/L"):
            eval_condensation("Shah1979", plate, sat, flux, .5, cfg, "cold")
        # No Martin floor in Longo. An unused trial must not block this model.
        self.assertGreater(eval_condensation("LongoCond2015", plate, sat, flux, .5, cfg, "cold"), 0)

    def test_zero_margin_uses_refined_grid(self):
        from openphe.solver.sizing import SizingRequest, size_single_plate
        p = condenser(24, MARTIN_SMOOTH)
        req = SizingRequest(target_value=72., n_min=46, n_max=46,
                            safety_margin_pct=0., strict_minimum=True)
        candidate = size_single_plate(p, req, PropertyEngine("coolprop"))
        self.assertFalse(candidate.feasible)
        self.assertGreaterEqual(candidate.actual_n_segments, 48)
        self.assertLess(candidate.Q_achieved_kW, 72.)
        self.assertEqual(candidate.status, "面积不足")
        self.assertEqual(p.solver.n_segments, 24)

    def test_qt_and_web_condenser(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from fastapi.testclient import TestClient
        from openphe.gui.correlation_panel import CorrelationPanel
        from openphe.web.server import create_app

        app = QApplication.instance() or QApplication([])
        panel = CorrelationPanel()
        self.addCleanup(panel.close)
        p = condenser(24, MARTIN_SMOOTH)
        panel.load_project(p)
        sv = panel.get_settings()
        self.assertEqual(sv.sp_corr_hot, "Martin1996")
        self.assertEqual(sv.sp_corr_cold, MARTIN_SMOOTH)
        app.processEvents()
        with TestClient(create_app()) as client:
            choices = client.get("/api/meta").json()["correlations"]["single_phase"]
            self.assertIn(MARTIN_SMOOTH, dict(choices))
            response = client.post("/api/solve", json=p.to_dict())
            self.assertEqual(response.status_code, 200, response.text[:200])
            r = response.json()
            self.assertTrue(r["converged"] and r["property_domain_valid"])
            self.assertTrue(any(MARTIN_SMOOTH in w for w in r["warnings"]))
            self.assertLess(abs(r["energy_balance_err_pct"]), .05)
            self.assertAlmostEqual(r["Q_total_kW"], 72.31618, delta=.1)
            self.assertEqual(r["validation_audit"]["sp_cold"]["corr"], MARTIN_SMOOTH)

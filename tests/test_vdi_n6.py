"""VDI Heat Atlas N6, §5, printed p. 1520. Theory check, not experimental data."""
import unittest

from scipy.optimize import brentq

from openphe.models.plate import PlateGeometry
from openphe.correlations.single_phase import _martin_1996


class TestVDIN6(unittest.TestCase):
    def test_ideal_corrugation(self):
        g = PlateGeometry(b_press=4.0, pitch=12.6, kb=1.0).hot_channel
        self.assertAlmostEqual(g.amplitude_mm, 2.0)
        self.assertAlmostEqual(g.X, 0.9973, delta=0.0001)
        self.assertAlmostEqual(g.Phi, 1.218, delta=0.0005)
        self.assertAlmostEqual(g.De_mm, 6.568, delta=0.002)

    def test_water_at_fixed_pressure_gradient(self):
        # Use the published rounded Hg and dh to isolate correlation errors.
        for angle, re_ref, u_ref in [(30, 5649, 3440), (45, 3951, 3596), (60, 2610, 3440)]:
            with self.subTest(angle=angle):
                def residual(re):
                    _, darcy = _martin_1996(re, 4.341, angle, 1.0)
                    return darcy * re**2 / 2 - 6.592e6

                re = brentq(residual, 2200, 7000)
                nu, _ = _martin_1996(re, 4.341, angle, 1.0)
                h = nu * 0.629 / 0.006568
                u = 1 / (2 / h + 0.00075 / 15)
                self.assertAlmostEqual(re, re_ref, delta=1)
                self.assertAlmostEqual(u, u_ref, delta=2)
                if angle != 45:
                    self.assertAlmostEqual(nu, 86.76, delta=0.04)
                    self.assertAlmostEqual(h, 8309, delta=4)

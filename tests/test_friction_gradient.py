"""Mixed channels must only solve the phase flows needed for local friction."""
import unittest

from openphe.correlations import eval_two_phase_dp_gradient as gradient
from openphe.models.plate import PlateGeometry
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import _local_htc_and_dp


class FrictionGradient(unittest.TestCase):
    def setUp(self):
        self.engine = PropertyEngine("coolprop")
        self.p = make_template_project("evaporator")
        self.p.plate = PlateGeometry(thermal_mixing=True)
        self.p.solver.tp_dp_corr = "Amalfi2016DP"
        self.cold = self.p.operating.cold
        self.cold.oil_free = True
        fluid = self.cold.fluid_id = "R1234ze(E)"
        P = self.engine.saturation_pressure_at_T(fluid, 5)
        self.sat = self.engine.saturation_P(fluid, P)
        self.state = self.engine.state_PQ(fluid, P, .5)

    def test_segment_does_not_require_fictitious_flows(self):
        for mu in (self.sat.mu_l, self.sat.mu_g):
            G = 1443*mu/(self.p.plate.De_mm*.001)
            args = self.p.plate, self.sat, G, .5, self.p.solver, "cold"
            for name in ("MSH1986", "Friedel1979"):
                with self.assertRaisesRegex(ValueError, "H/M/L"):
                    gradient(name, *args)
            expected = gradient("Amalfi2016DP", *args)
            self.assertGreater(expected, 0)
            self.p.solver.calib_dp_scale = 1.7
            _, dp, _ = _local_htc_and_dp("cold", self.cold, self.state, G, .25,
                                          10000, self.p, self.engine, {})
            self.assertAlmostEqual(dp, expected*.25*1.7)
            self.p.solver.calib_dp_scale = 1.

    def test_amalfi_blend_requires_only_adjacent_phase(self):
        for mu, good, bad in ((self.sat.mu_l, .99, .01), (self.sat.mu_g, .01, .99)):
            G = 1443*mu/(self.p.plate.De_mm*.001)
            args = "Amalfi2016DP", self.p.plate, self.sat, G
            for x in (good, round(good), .02, .98):
                self.assertGreater(gradient(*args, x, self.p.solver), 0)
            for x in (bad, round(bad)):
                with self.assertRaisesRegex(ValueError, "H/M/L"):
                    gradient(*args, x, self.p.solver)

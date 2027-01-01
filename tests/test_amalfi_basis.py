"""Independent checks of the characteristic length and published ranges."""
from dataclasses import replace
import unittest

from openphe.correlations.amalfi import extrapolation_notes
from openphe.correlations.two_phase import eval_evaporation, eval_two_phase_dp_multiplier
from openphe.correlations.validation import geometry_basis
from openphe.models.plate import PlateGeometry
from openphe.models.project import SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project


class AmalfiBasis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = PropertyEngine("coolprop")
        fluid = "R1234ze(E)"
        cls.sat = cls.eng.saturation_P(fluid, cls.eng.saturation_pressure_at_T(fluid, 5.))

    def test_local_r1234ze(self):
        sat = self.sat
        settings = SolverSettings(property_backend="coolprop")
        width, length, gap, phi = .495, .570, .00201, 1.24
        plate = PlateGeometry(beta=60., b_press=2.01, kb=.9, delta=.4,
                              L_eff_override=570., W_eff_override=495.,
                              channel_volume_ml=567.1215, A_plate_override=width*length*phi)
        # Recover G from mass flow, independently of the solver's flow area.
        mass = .0497475
        G = mass / plate.A_channel_m2
        self.assertAlmostEqual(G, 50.)
        dh = 2 * gap / phi
        self.assertAlmostEqual(plate.De_mm, dh * 1000)
        ratio = sat.rho_l / sat.rho_g
        bd = 9.81 * dh**2 * (sat.rho_l - sat.rho_g) / sat.sigma
        self.assertGreater(bd, 4)
        we = 50**2 * dh * (.5/sat.rho_g + .5/sat.rho_l) / sat.sigma
        # Part 2 (7,8), followed directly by Part 1 (18), without Darcy conversion.
        ff = (2.125 * (6/7)**9.993 + .955) * 15.698 * we**(-.475) * bd**.255 / ratio**.571
        gradient = 2 * ff * we * sat.sigma / dh**2
        m, f = eval_two_phase_dp_multiplier("Amalfi2016DP", plate, sat, G, .5, settings)
        self.assertAlmostEqual(m*f*G**2 / (2*sat.rho_l*dh), gradient, places=7)
        bo = 10000 / (50 * (sat.h_g - sat.h_l))
        nu = (18.495 * (6/7)**.248 * (25*dh/sat.mu_g)**.135 *
              (50*dh/sat.mu_l)**.351 * bd**.235 * bo**.198 / ratio**.223)
        h = eval_evaporation("Amalfi2016", plate, sat, G, .5, 10000., settings)
        self.assertAlmostEqual(h, nu * sat.k_l / dh, places=7)
        self.assertEqual(geometry_basis("Amalfi2016", "evaporation")["original_area"], "待核")
        self.assertEqual(geometry_basis("Amalfi2016DP", "two_phase_dp")["original_diameter"], "2b/Φ")

    def test_gap_between_empirical_ranges(self):
        dh = .003
        for bd, branch in [(3.9, "微观"), (4.1, "宏观")]:
            sat = replace(self.sat, sigma=9.81 * dh**2 * (self.sat.rho_l-self.sat.rho_g) / bd)
            notes = extrapolation_notes([(50., .5, 10000., sat)], dh, 30., heat=True, friction=True)
            self.assertEqual(len(notes), 1)
            self.assertIn(branch, notes[0])
            self.assertIn("Bd=", notes[0])
            self.assertNotIn("β*", notes[0])

    def test_only_selected_models(self):
        cells = [(50., .5, 0., self.sat)] * 2
        notes = extrapolation_notes(cells, .003, 70., heat=False, friction=True)
        self.assertEqual(len(notes), 1)
        self.assertIn("摩擦压降", notes[0])
        self.assertIn("2段", notes[0])
        self.assertNotIn("Bo=", notes[0])
        notes = extrapolation_notes(cells, .003, 70., heat=True, friction=False)
        self.assertIn("Bo=", notes[0])
        self.assertNotIn("β*", notes[0])

    def test_final_cells_only(self):
        p = make_template_project("evaporator")
        p.solver.property_backend = "coolprop"
        p.solver.tp_dp_corr = "Amalfi2016DP"
        p.plate.beta = 25.
        r = solve_project(p, self.eng)
        n = sum(s.phase_cold == "two_phase" for s in r.segments)
        self.assertGreater(n, 0)
        notes = [w for w in r.warnings if "Amalfi" in w and "β*" in w]
        self.assertEqual(len(notes), 2)
        self.assertTrue(all(f"（{n}段" in w for w in notes))
        p.plate.beta = 65.
        r = solve_project(p, self.eng)
        self.assertFalse(any("Amalfi" in w and "β*" in w for w in r.warnings))

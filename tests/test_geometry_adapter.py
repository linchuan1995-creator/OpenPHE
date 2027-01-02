import unittest

from openphe.correlations.geometry import (
    area_ratio, diameter_mm, flow_angle, formula_angle, projected_to_plate, resolved_basis,
)
from openphe.models.plate import PlateGeometry
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project


class GeometryAdapter(unittest.TestCase):
    def test_gap_and_hydraulic_are_distinct(self):
        plate = PlateGeometry(asymmetric=True, b_press=2, kb=.9, b_press_cold=3,
                              kb_cold=.8, pitch_cold=8)
        for side, gap in (("hot", 1.8), ("cold", 2.4)):
            channel = plate.side_geometry(side)
            self.assertAlmostEqual(diameter_mm("HL03_gapDh", channel), 2*gap)
            for corr in ("Martin1996", "Amalfi2016DP", "Longo2015", "HL03_ZhangDh"):
                self.assertAlmostEqual(diameter_mm(corr, channel), 2*gap/channel.Phi)
            basis = resolved_basis(plate, side, "Huang2012", "evaporation")
            self.assertIn("d_b", basis["solver_diameter"])
            self.assertAlmostEqual(basis["channel_diameter_mm"], channel.De_mm)

    def test_angle_converted_once(self):
        for convention, beta in (("horizontal", 25), ("flow_axis", 65)):
            plate = PlateGeometry(angle_convention=convention, beta=beta)
            flow = flow_angle(plate, plate.cold_channel)
            for name in ("Kumar1984", "Wanniarachchi1995", "HanLeeKim2003", "HanLeeKimCond2003"):
                self.assertEqual(formula_angle(name, flow), 25)
            self.assertEqual(formula_angle("HanLeeKimCond2003Core", flow), 65)
            self.assertEqual(formula_angle("Martin1996", flow), 65)

    def test_area_conservation(self):
        plate = PlateGeometry(asymmetric=True, b_press_cold=3, A_plate_override=.174)
        for value in (0., 3400., -21000.):
            converted = projected_to_plate(plate, value)
            self.assertAlmostEqual(converted*plate.A_plate_m2, value*plate.A_proj_m2)
            self.assertAlmostEqual(converted*area_ratio(plate), value)
        plate.thermal_mixing = True
        self.assertIn("H/M/L", resolved_basis(plate, "cold", "Kumar1984", "single_phase_dp")["applied"])

    def test_mixed_condenser_transition_not_silently_accepted(self):
        p = make_template_project("condenser")
        p.solver.property_backend = "coolprop"
        p.solver.n_segments = 24
        p.plate.thermal_mixing = True
        p.plate.A_plate_override = p.plate.A_plate_m2 * 1.05
        try:
            result = solve_project(p, PropertyEngine("coolprop"))
        except ValueError as exc:
            self.assertIn("Martin 分界 Re=2000", str(exc))
        else:
            # A different property version can move the trial off the jump.
            self.assertTrue(result.converged)
            self.assertLess(abs(result.energy_balance_err_pct), .1)

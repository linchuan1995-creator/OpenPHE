import tempfile
import unittest
from pathlib import Path

from openphe.correlations.two_phase import longo_reference_note
from openphe.io.export import export_result_summary_csv
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project
from openphe.web.server import _derived_geometry


class ReferenceTests(unittest.TestCase):
    def test_input_status(self):
        self.assertEqual(longo_reference_note("Water"), "")
        self.assertIn("1991/1993", longo_reference_note("R134a"))
        for fid in ["R744", "CO2"]:
            self.assertIn("5500", longo_reference_note(fid))
        for fid in ["R1234ze(E)", "R1234zeE"]:
            self.assertIn("4200", longo_reference_note(fid))
            self.assertIn("未核验", longo_reference_note(fid))
        self.assertIn("Cooper", longo_reference_note("unknown"))

    def test_longo_only_warning_and_export(self):
        p = make_template_project("evaporator")
        eng = PropertyEngine("coolprop")
        p.solver.property_backend = "coolprop"
        p.solver.evap_corr = "Longo2015"
        result = solve_project(p, eng)
        notes = [w for w in result.warnings if "h₀=" in w]
        self.assertEqual(len(notes), 1)
        self.assertIn("冷侧Longo2015 R410A", notes[0])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "summary.csv"
            export_result_summary_csv(p, result, path)
            self.assertIn(notes[0], path.read_text(encoding="utf-8-sig"))
        p.solver.evap_corr = "Amalfi2016"
        self.assertFalse(any("h₀=" in w for w in solve_project(p, eng).warnings))

    def test_pitch_limit(self):
        plate = make_template_project("evaporator").plate
        plate.delta = 0.4
        for pitch in (-1, 0.55, float("nan"), float("inf")):
            plate.comp_pitch_mm = pitch
            self.assertTrue(any("压紧板节距" in msg for msg in plate.hard_errors()))
        for pitch in (0, 0.6, 2.5):
            plate.comp_pitch_mm = pitch
            self.assertFalse(any("压紧板节距" in msg for msg in plate.validate() + plate.hard_errors()))

    def test_asymmetric_sources(self):
        p = make_template_project("evaporator")
        p.plate.asymmetric = True
        p.plate.comp_pitch_mm = 2.5
        p.plate.delta = 0.4
        p.plate.b_press_cold = 2.0
        p.plate.kb_cold = 0.9
        data = _derived_geometry(p)
        self.assertEqual((data["b_hot_mm"], data["b_cold_mm"]), (2.1, 1.8))
        self.assertIn("comp_pitch", data["b_hot_source"])
        self.assertIn("kb", data["b_cold_source"])

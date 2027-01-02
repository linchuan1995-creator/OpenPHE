"""Geometric invariants, serialization and end-to-end gap selection."""
from dataclasses import replace
import csv
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from openpyxl import load_workbook
from fastapi.testclient import TestClient
from PySide6.QtWidgets import QApplication

from openphe.correlations.single_phase import SINGLE_PHASE_CORRELATIONS
from openphe.correlations.two_phase import (
    EVAPORATION_CORRELATIONS, CONDENSATION_CORRELATIONS, TWO_PHASE_DP_CORRELATIONS,
)
from openphe.correlations.validation import _ORIGINAL_BASES, geometry_basis
from openphe.io.export import export_result_excel, export_result_summary_csv
from openphe.gui.structure_panel import StructurePanel
from openphe.models.plate import PlateGeometry
from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
from openphe.models.project import make_template_project, PHEProject
from openphe.solver.segmented import solve_project
from openphe.web.server import create_app


class VolumeGeometryTests(unittest.TestCase):
    def setUp(self):
        self.p = PlateGeometry(name="vol-ref", L_p=800., W_p=560., L_eff_override=570.,
                               W_eff_override=495., delta=.4, channel_volume_ml=567.1215)

    def test_volume_is_not_developed_area(self):
        for kb in (.88, 1.0):
            p = replace(self.p, kb=kb, A_plate_override=.28215 * 1.24)
            self.assertAlmostEqual(p.b_mm, 2.01)
            self.assertAlmostEqual(p.De_mm, 4.02 / 1.24)
            self.assertAlmostEqual(p.hot_channel.active_volume_ml, 567.1215)
            self.assertAlmostEqual(p.A_channel_m2, 2.01 * 495e-6)

    def test_asymmetric(self):
        p = replace(self.p, asymmetric=True, D_port_cold=42.)
        self.assertAlmostEqual(p.b_cold_mm, 2.01)
        p.kb_cold = .91
        self.assertAlmostEqual(p.b_cold_mm, p.b_press * .91)
        p.channel_volume_cold_ml = 282.15
        self.assertAlmostEqual(p.b_cold_mm, 1.)
        p.channel_volume_ml = 0
        p.comp_pitch_mm = 2.8
        self.assertAlmostEqual(p.b_mm, 2.4)
        self.assertAlmostEqual(p.b_cold_mm, 1.)

    def test_conflicts_and_limits(self):
        for p in [replace(self.p, comp_pitch_mm=2.41), replace(self.p, channel_volume_cold_ml=300),
                  *(replace(self.p, channel_volume_ml=v) for v in
                    (-1, .01, float("nan"), float("inf"), "2", True))]:
            self.assertTrue(p.hard_errors())
            with self.assertRaisesRegex(ValueError, "容积"):
                solve_project(PHEProject(plate=p))

    def test_legacy_digest(self):
        entry = PlateLibraryEntry(plate=PlateGeometry(), exchanger_type="BPHE")
        digest = entry.geometry_digest()
        self.assertEqual(digest, "ca1e836c08e5c7b81d0fa3604a827a7e565d95fe36d6c93593e7ac610b42a0d6")
        entry.plate.channel_volume_ml = 200.
        self.assertNotEqual(digest, entry.geometry_digest())

    def test_csv_json_qt(self):
        app = QApplication.instance() or QApplication([])
        p = replace(self.p, asymmetric=True, channel_volume_cold_ml=282.15)
        proj = PHEProject.from_dict(PHEProject(plate=p).to_dict())
        self.assertEqual(proj.plate, p)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib = PlateLibrary(root / "a.json")
            lib.entries = [PlateLibraryEntry(plate=p, exchanger_type="BPHE")]
            lib.export_csv(root / "p.csv")
            dest = PlateLibrary(root / "b.json")
            self.assertEqual(dest.import_csv(root / "p.csv"), 1)
            saved = next(e.plate for e in dest.entries if e.plate.name == p.name)
            self.assertAlmostEqual(saved.b_mm, 2.01)
            self.assertAlmostEqual(saved.b_cold_mm, 1.)
            panel = StructurePanel(dest)
            panel.load_project(proj)
            self.assertAlmostEqual(panel.get_plate().b_mm, 2.01)
            self.assertAlmostEqual(panel.get_plate().b_cold_mm, 1.)
            self.assertIn("channel_volume", panel.lbl_plate_derived.text())
            self.assertEqual(panel.get_plate(), p)
            panel.apply_library_entry(PlateLibraryEntry(plate=p, exchanger_type="brazed",
                                                       n_min=30, n_max=60, P_design_MPa=1.6))
            self.assertEqual(panel.get_assembly().library_P_design_MPa, 1.6)
            panel.close()
            app.processEvents()

    def test_solver_and_api(self):
        proj = make_template_project("glycol_chiller")
        proj.solver.property_backend = "coolprop"
        proj.plate = self.p
        client = TestClient(create_app())
        result = client.post("/api/solve", json=proj.to_dict())
        self.assertEqual(result.status_code, 200, result.text[:200])
        d = result.json()
        self.assertEqual(d["derived_geometry"]["active_volume_hot_ml"], 567.1215)
        self.assertIn("流道 Dh=", d["reference_rows"][0]["geometry_basis"]["applied"])
        proj.plate.comp_pitch_mm = 2.41
        self.assertEqual(client.post("/api/solve", json=proj.to_dict()).status_code, 400)
        proj.plate.channel_volume_ml = 0
        ref = solve_project(proj)
        self.assertTrue(ref.converged and d["converged"])
        self.assertAlmostEqual(d["Q_total_kW"], ref.Q_total_kW, places=6)
        self.assertAlmostEqual(d["dp_hot"]["total_kPa"], ref.dp_hot.total_kPa, places=6)

    def test_exports(self):
        proj = make_template_project("glycol_chiller")
        proj.solver.property_backend = "coolprop"
        proj.plate = self.p
        res = solve_project(proj)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            export_result_excel(proj, res, path / "export.xlsx")
            book = load_workbook(path / "export.xlsx")
            rows = list(book.worksheets[0].values)
            self.assertTrue(any("567.121500" in str(row[1]) for row in rows))
            self.assertTrue(any(row[0] == "原文几何" for row in rows))
            self.assertTrue(any(row[0] == "计算几何" and "流道 Dh=" in row[4] for row in rows))
            book.close()
            export_result_summary_csv(proj, res, path / "summary.csv")
            with (path / "summary.csv").open(encoding="utf-8-sig") as f:
                data = {(a,b): v for a,b,v,_ in csv.reader(f)}
            self.assertEqual(float(data["geometry", "active_volume_hot_ml"]), 567.1215)
            self.assertEqual(data["reference_hot_single_phase_htc", "solver_diameter"], "2b/Φ")
            self.assertAlmostEqual(float(data["reference_hot_single_phase_htc", "channel_diameter_mm"]),
                                   proj.plate.hot_channel.De_mm)

    def test_basis_coverage(self):
        groups = (SINGLE_PHASE_CORRELATIONS, EVAPORATION_CORRELATIONS,
                  CONDENSATION_CORRELATIONS, TWO_PHASE_DP_CORRELATIONS)
        self.assertEqual(set(_ORIGINAL_BASES), {key for group in groups for key, _ in group})
        # Verified from open-access Longo et al. (2016) Purdue IRACC Paper 2166 Eqs. 1-4 (2015 IJHMT PDF paywalled)
        self.assertEqual(geometry_basis("Longo2015", "evaporation")["original_area"], "投影面积 (2016 IRACC)")
        self.assertEqual(geometry_basis("LongoCond2015", "condensation")["original_area"], "投影面积")
        self.assertEqual(geometry_basis("Martin1996", "single_phase_dp")["original_area"], "不适用")

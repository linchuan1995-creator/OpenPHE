"""Grid convergence is separate from residual, validity, and experiment agreement."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import csv
import math
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openphe.models.project import PHEProject, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.mesh import compare_grids
from openphe.solver.segmented import solve_project
from openphe.io.export import export_result_summary_csv, export_result_excel


class MeshVerificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = PropertyEngine("coolprop")
        cls.p = make_template_project("glycol_chiller")
        cls.p.solver.property_backend = "coolprop"
        cls.p.solver.n_segments = 40
        cls.base = solve_project(cls.p, cls.eng)

    def _fake(self, p, *args, **kwargs):
        n = p.solver.n_segments
        return replace(self.base, segments=[None] * n, warnings=[], converged=True,
                       property_domain_valid=True, pressure_converged=True,
                       multipass_converged=True)

    def test_legacy_fixed_and_round_trip(self):
        self.assertEqual(self.base.mesh_verification.status, "fixed")
        self.assertEqual(self.base.mesh_verification.grids, [40])
        p = PHEProject.from_dict(self.p.to_dict())
        self.assertFalse(p.solver.auto_mesh_refine)
        p.solver.auto_mesh_refine = True
        self.assertTrue(PHEProject.from_dict(p.to_dict()).solver.auto_mesh_refine)
        invalid = p.to_dict()
        invalid["solver"]["auto_mesh_refine"] = "false"
        with self.assertRaises(ValueError):
            PHEProject.from_dict(invalid)

    def test_two_stable_comparisons_and_unchanged_input(self):
        p = PHEProject.from_dict(self.p.to_dict())
        p.solver.auto_mesh_refine = True
        with patch("openphe.solver.segmented._solve_project_fixed", side_effect=self._fake) as solve:
            r = solve_project(p, self.eng)
            self.assertEqual(solve.call_count, 3)
        self.assertEqual(r.mesh_verification.status, "stable")
        self.assertEqual(r.mesh_verification.grids, [40, 60, 90])
        self.assertEqual(p.solver.n_segments, 40)
        self.assertTrue(p.solver.auto_mesh_refine)
        # Repeated-solve callers can explicitly retain a fixed grid.
        with patch("openphe.solver.segmented._solve_project_fixed", side_effect=self._fake) as solve:
            fixed = solve_project(p, self.eng, verify_mesh=False)
            self.assertEqual(solve.call_count, 1)
            self.assertEqual(fixed.mesh_verification.status, "fixed")

    def test_mesh_limit_is_not_solver_failure(self):
        p = PHEProject.from_dict(self.p.to_dict())
        p.solver.auto_mesh_refine = True
        def f(p, *args, **kwargs):
            r = self._fake(p, *args, **kwargs)
            return replace(r, Q_total_W=r.Q_total_W * (1 + p.solver.n_segments / 1000))
        with patch("openphe.solver.segmented._solve_project_fixed", side_effect=f):
            r = solve_project(p, self.eng)
        self.assertTrue(r.converged)
        self.assertEqual(r.mesh_verification.status, "limit")
        self.assertEqual(r.mesh_verification.actual_n, 120)
        self.assertIn("网格敏感告警", " ".join(r.warnings))

    def test_cap_and_cancellation(self):
        p = PHEProject.from_dict(self.p.to_dict())
        p.solver.auto_mesh_refine = True
        p.solver.n_segments = 120
        with patch("openphe.solver.segmented._solve_project_fixed", side_effect=self._fake):
            r = solve_project(p, self.eng)
        self.assertEqual(r.mesh_verification.status, "insufficient")
        self.assertEqual(r.mesh_verification.grids, [120])
        p.solver.n_segments = 40
        with patch("openphe.solver.segmented._solve_project_fixed", side_effect=self._fake):
            with self.assertRaises(InterruptedError):
                solve_project(p, self.eng, cancel_check=lambda: True)

    def test_invalid_and_discrete_decisions_never_pass(self):
        a = replace(self.base, segments=[None] * 40, converged=True, pressure_converged=True,
                    multipass_converged=True, property_domain_valid=True)
        b = replace(a, segments=[None] * 60)
        self.assertTrue(compare_grids(a, b).stable)
        for bad in (replace(b, property_domain_valid=False),
                    replace(b, design_limits_ok=not b.design_limits_ok),
                    replace(b, dp_limits_ok=not b.dp_limits_ok),
                    replace(b, phase_cold_out="two_phase"),
                    replace(b, regime_cold=replace(b.regime_cold, dryout_risk=not b.regime_cold.dryout_risk)),
                    replace(b, T_cold_out_C=math.nan),
                    replace(b, T_wall_hot_min_C=b.T_wall_hot_min_C + 0.5)):
            self.assertFalse(compare_grids(a, bad).stable)

    def test_sizing_cap_warning_uses_same_threshold(self):
        from openphe.solver.sizing import SizingRequest, size_single_plate
        p = PHEProject.from_dict(self.p.to_dict())
        request = SizingRequest(target_value=1.0, safety_margin_pct=0.0,
                                n_min=50, n_max=50, enforce_dp_limit=False)
        def changed(p, *args, **kwargs):
            r = self._fake(p, *args, **kwargs)
            return replace(r, Q_total_W=100000.0 * (1 + p.solver.n_segments / 1000),
                           design_limits_ok=True, P_hot_in_kPa=300.0,
                           dp_hot=replace(r.dp_hot, friction_kPa=100.0))
        with patch("openphe.solver.sizing.solve_project", side_effect=changed):
            c = size_single_plate(p, request, self.eng)
        self.assertTrue(c.feasible)
        self.assertEqual(c.actual_n_segments, 120)
        self.assertIn("未满足网格或余量阈值", c.mesh_warning)

    def test_r1234zee_real_grid_sensitivity_and_exports(self):
        p = make_template_project("evaporator")
        p.solver.property_backend = "coolprop"
        p.solver.evap_corr = "Longo2015"
        p.solver.n_segments = 40
        p.operating.cold.fluid_id = "R1234zeE"
        p.operating.cold.P_in_kPa = self.eng.saturation_pressure_at_T("R1234zeE", 2.0)
        p.assembly.n_total = 24
        p.operating.hot.T_in_C = 8.0
        p.operating.cold.flow_value = 0.40
        original = p.to_dict()
        p.solver.auto_mesh_refine = True
        r = solve_project(p, self.eng)
        self.assertTrue(r.converged and r.property_domain_valid)
        self.assertEqual(r.mesh_verification.grids, [40, 60, 90, 120])
        self.assertGreater(r.mesh_verification.steps[0].q_change_pct, 0.5)
        self.assertEqual(r.mesh_verification.status, "stable")
        self.assertTrue(all(s.stable for s in r.mesh_verification.steps[-2:]))
        self.assertAlmostEqual(r.Q_total_kW, 40.23, delta=0.12)
        self.assertEqual(p.solver.n_segments, original["solver"]["n_segments"])
        with TemporaryDirectory() as d:
            fp = export_result_summary_csv(p, r, Path(d) / "summary.csv")
            with fp.open(encoding="utf-8-sig") as f:
                rows = {row["key"]: row["value"] for row in csv.DictReader(f) if row["section"] == "mesh"}
            self.assertEqual(rows["status"], "stable")
            self.assertEqual(rows["grids"], "40 -> 60 -> 90 -> 120")
            from openpyxl import load_workbook
            wb = load_workbook(export_result_excel(p, r, Path(d) / "mesh.xlsx"))
            try:
                self.assertTrue(any(row[0] == "网格加密复核" and row[1] == "stable" for row in wb.worksheets[0].values))
            finally:
                wb.close()

    def test_qt_and_http_single_point(self):
        from PySide6.QtWidgets import QApplication
        from openphe.gui.correlation_panel import CorrelationPanel
        from fastapi.testclient import TestClient
        from openphe.web.server import create_app
        app = QApplication.instance() or QApplication([])
        panel = CorrelationPanel()
        self.addCleanup(panel.close)
        p = PHEProject.from_dict(self.p.to_dict())
        p.solver.auto_mesh_refine = True
        panel.load_project(p)
        self.assertTrue(panel.get_settings("coolprop").auto_mesh_refine)
        # Use a small, fast mock only for API serialization; the real solver is
        # exercised independently in the refrigerant case above.
        # Fake rows need serializable actual segments for the API serializer.
        def real_rows(p, *args, **kwargs):
            r = self._fake(p, *args, **kwargs)
            return replace(r, segments=[self.base.segments[0]] * p.solver.n_segments)
        with patch("openphe.solver.segmented._solve_project_fixed", side_effect=real_rows):
            with TestClient(create_app()) as client:
                result = client.post("/api/solve", json=p.to_dict())
                self.assertEqual(result.status_code, 200, result.text[:250])
                m = result.json()["mesh_verification"]
                self.assertEqual(m["status"], "stable")
                self.assertEqual(m["grids"], [40, 60, 90])
                self.assertEqual(len(result.json()["segments"]), 90)


if __name__ == "__main__":
    unittest.main()

"""Regression tests for P0-A, P0-B, and P0-C R1234ze(E) evaporation & sizing updates."""
from __future__ import annotations

import csv
import math
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from openphe.correlations.geometry import area_ratio, geometry_basis, projected_to_plate
from openphe.correlations.two_phase import (
    compare_r1234ze_boiling,
    eval_evaporation,
    oil_correction_factors,
    r1234ze_reference,
)
from openphe.gui.correlation_panel import CorrelationPanel
from openphe.io.export import export_result_excel, export_result_summary_csv
from openphe.models.plate import PlateGeometry
from openphe.models.project import PHEProject, SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, size_single_plate
from openphe.web.server import create_app


class TestZeEvaporationP0(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.eng = PropertyEngine("coolprop")
        cls.p_sat_2 = cls.eng.saturation_pressure_at_T("R1234ze(E)", 2.0)
        cls.sat_2 = cls.eng.saturation_P("R1234ze(E)", cls.p_sat_2)

    def _make_base_ze(self) -> PHEProject:
        p = make_template_project("evaporator")
        p.solver.property_backend = "coolprop"
        p.solver.evap_corr = "Longo2015"
        p.solver.n_segments = 24
        p.operating.cold.fluid_id = "R1234ze(E)"
        p.operating.cold.P_in_kPa = self.p_sat_2
        return p

    # --- P0-A: Literature consistency, Longo area/h0 options, and oil heuristic ---

    def test_longo_formal_options_match_local_diagnostic_replay(self) -> None:
        p = self._make_base_ze()
        for G, x, q in ((10.0, 0.25, 15000.0), (50.0, 0.60, 8000.0), (30.0, 0.94, 10000.0)):
            diag = compare_r1234ze_boiling(p.plate, p.solver, "cold", [(G, x, q, self.sat_2)])
            h_base = eval_evaporation("Longo2015", p.plate, self.sat_2, G, x, q, p.solver, side="cold", fluid_id="R1234ze(E)")
            self.assertAlmostEqual(h_base, diag.h_baseline, places=9)

            sv_heos = SolverSettings(property_backend="coolprop", evap_corr="Longo2015", longo_h0_mode="heos_pf")
            h_heos = eval_evaporation("Longo2015", p.plate, self.sat_2, G, x, q, sv_heos, side="cold", fluid_id="R1234ze(E)")
            self.assertAlmostEqual(h_heos, diag.h_reference, places=9)

            sv_proj = SolverSettings(property_backend="coolprop", evap_corr="Longo2015", longo_evap_area_basis="projected")
            h_proj = eval_evaporation("Longo2015", p.plate, self.sat_2, G, x, q, sv_proj, side="cold", fluid_id="R1234ze(E)")
            self.assertAlmostEqual(h_proj, diag.h_projected_case, places=9)

            sv_off = SolverSettings(property_backend="coolprop", evap_corr="Longo2015", evap_dryout_blend=False)
            h_off = eval_evaporation("Longo2015", p.plate, self.sat_2, G, x, q, sv_off, side="cold", fluid_id="R1234ze(E)")
            self.assertAlmostEqual(h_off, diag.h_no_dryout_blend, places=9)

    def test_longo_projected_conserves_hA_and_qA(self) -> None:
        plate = PlateGeometry(b_press=2.0, pitch=7.0, A_plate_override=0.140)
        r = area_ratio(plate)
        self.assertGreater(r, 1.05)
        sv_plate = SolverSettings(property_backend="coolprop", evap_corr="Longo2015", longo_evap_area_basis="plate")
        sv_proj = SolverSettings(property_backend="coolprop", evap_corr="Longo2015", longo_evap_area_basis="projected")
        # Nucleate-dominated point: h_nb ~ q^0.467, so h_proj_on_plate / h_plate = r^(0.467 - 1)
        h_pl = eval_evaporation("Longo2015", plate, self.sat_2, 8.0, 0.25, 18000.0, sv_plate, side="cold", fluid_id="R1234ze(E)")
        h_pr = eval_evaporation("Longo2015", plate, self.sat_2, 8.0, 0.25, 18000.0, sv_proj, side="cold", fluid_id="R1234ze(E)")
        self.assertAlmostEqual(h_pr / h_pl, r ** (0.467 - 1.0), places=6)
        # Convective-dominated point: h_cb independent of q, so h_proj_on_plate / h_plate = 1/r
        h_pl_c = eval_evaporation("Longo2015", plate, self.sat_2, 95.0, 0.65, 4000.0, sv_plate, side="cold", fluid_id="R1234ze(E)")
        h_pr_c = eval_evaporation("Longo2015", plate, self.sat_2, 95.0, 0.65, 4000.0, sv_proj, side="cold", fluid_id="R1234ze(E)")
        self.assertAlmostEqual(h_pr_c / h_pl_c, projected_to_plate(plate, 1.0), places=6)

    def test_geometry_metadata_and_oil_invariants(self) -> None:
        gb = geometry_basis("Longo2015", "evaporation")
        self.assertEqual(gb["solver_area"], "A_plate")
        self.assertIn("2016 IRACC", gb["original_area"])
        self.assertEqual(oil_correction_factors(True, 3.0, is_evap=True, x=0.9), (1.0, 1.0))
        self.assertEqual(oil_correction_factors(False, 0.0, is_evap=True, x=0.9), (1.0, 1.0))
        h_m, dp_m = oil_correction_factors(False, 2.0, is_evap=True, x=0.9)
        self.assertTrue(0.55 <= h_m < 1.0)
        self.assertTrue(1.0 < dp_m <= 1.85)

    # --- P0-B: Validation, dryout onset monotonicity, solver separation & roundtrips ---

    def test_solver_settings_validation_and_legacy_defaults(self) -> None:
        # Legacy dict without new keys restores exact historical defaults
        sv_old = SolverSettings.from_dict({"evap_corr": "Longo2015", "n_segments": 40})
        self.assertTrue(sv_old.evap_dryout_blend)
        self.assertEqual(sv_old.evap_dryout_onset, 0.88)
        self.assertEqual(sv_old.longo_evap_area_basis, "plate")
        self.assertEqual(sv_old.longo_h0_mode, "legacy")

        for bad in (
            {"evap_dryout_blend": "false"},
            {"evap_dryout_onset": True},
            {"evap_dryout_onset": 0.45},
            {"evap_dryout_onset": 0.99},
            {"evap_dryout_onset": float("nan")},
            {"longo_evap_area_basis": "nominal"},
            {"longo_h0_mode": "cooper"},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    SolverSettings.from_dict(bad)

    def test_dryout_onset_monotonicity_and_endpoint_still_active_when_off(self) -> None:
        p = self._make_base_ze()
        G, q = 35.0, 12000.0
        def _h(blend: bool, onset: float, x: float) -> float:
            sv = SolverSettings(property_backend="coolprop", evap_corr="Longo2015", evap_dryout_blend=blend, evap_dryout_onset=onset)
            return eval_evaporation("Longo2015", p.plate, self.sat_2, G, x, q, sv, side="cold", fluid_id="R1234ze(E)")

        # Below lowest onset (0.80): all identical
        self.assertEqual(_h(True, 0.80, 0.75), _h(False, 0.88, 0.75))
        # At x = 0.90: onset 0.80 < 0.88 < 0.95 == off
        h80 = _h(True, 0.80, 0.90)
        h88 = _h(True, 0.88, 0.90)
        h95 = _h(True, 0.95, 0.90)
        hoff = _h(False, 0.88, 0.90)
        self.assertLess(h80, h88)
        self.assertLess(h88, h95)
        self.assertEqual(h95, hoff)
        # At x = 0.995 with dryout=False, endpoint linear transition toward vapor still lowers h vs x=0.98
        self.assertLess(_h(False, 0.88, 0.995), _h(False, 0.88, 0.98))

    def test_coupled_solve_warnings_and_full_client_roundtrip(self) -> None:
        p = self._make_base_ze()
        p.solver.evap_dryout_blend = False
        p.solver.evap_dryout_onset = 0.80
        p.solver.longo_evap_area_basis = "projected"
        p.solver.longo_h0_mode = "heos_pf"

        # 1. Project dict roundtrip
        p2 = PHEProject.from_dict(p.to_dict())
        self.assertFalse(p2.solver.evap_dryout_blend)
        self.assertAlmostEqual(p2.solver.evap_dryout_onset, 0.80)
        self.assertEqual(p2.solver.longo_evap_area_basis, "projected")
        self.assertEqual(p2.solver.longo_h0_mode, "heos_pf")

        # 2. Qt CorrelationPanel roundtrip
        app = QApplication.instance() or QApplication([])
        panel = CorrelationPanel()
        self.addCleanup(panel.close)
        panel.load_project(p)
        sv_qt = panel.get_settings("coolprop")
        self.assertFalse(sv_qt.evap_dryout_blend)
        self.assertAlmostEqual(sv_qt.evap_dryout_onset, 0.80)
        self.assertEqual(sv_qt.longo_evap_area_basis, "projected")
        self.assertEqual(sv_qt.longo_h0_mode, "heos_pf")
        app.processEvents()

        # 3. Coupled solve diagnostics & warnings
        res = solve_project(p, self.eng, verify_mesh=False)
        self.assertTrue(res.converged)
        self.assertFalse(res.regime_cold.dryout_model_enabled)
        self.assertEqual(res.regime_cold.dryout_model_triggered_segs, 0)
        joined_w = "\n".join(res.warnings)
        self.assertIn("投影面积口径", joined_w)
        self.assertIn("HEOS 流体参数估算值", joined_w)
        self.assertIn("关闭高干度向汽相对流线性过渡", joined_w)

        # 4. Web API /api/solve and /api/size roundtrip (no monkey-patching)
        with TestClient(create_app()) as client:
            resp = client.post("/api/solve", json=p.to_dict())
            self.assertEqual(resp.status_code, 200, resp.text[:250])
            body = resp.json()
            self.assertAlmostEqual(body["Q_total_kW"], res.Q_total_kW, places=5)
            self.assertEqual(body["regime_cold"]["dryout_model_triggered_segs"], 0)
            self.assertFalse(body["regime_cold"]["dryout_model_enabled"])

        # 5. Export Excel and Summary CSV
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            csv_path = export_result_summary_csv(p, res, root / "summary.csv")
            with csv_path.open(encoding="utf-8-sig") as f:
                rows = {(a, b): v for a, b, v, _ in csv.reader(f)}
            self.assertEqual(rows[("meta", "evap_dryout_blend")], "False")
            self.assertEqual(rows[("meta", "evap_dryout_onset")], "0.8000")
            self.assertEqual(rows[("meta", "longo_evap_area_basis")], "projected")
            self.assertEqual(rows[("meta", "longo_h0_mode")], "heos_pf")
            self.assertEqual(rows[("status", "dryout_model_triggered_segs_cold")], "0")

            xlsx_path = export_result_excel(p, res, root / "report.xlsx")
            wb = load_workbook(xlsx_path)
            try:
                labels = [r[0] for r in wb.worksheets[0].values]
                self.assertIn("蒸发数值假设与 Longo 口径", labels)
            finally:
                wb.close()

    # --- P0-C: Large 570x495 mm geometry ambiguity, exact dew-point SH, and independent mesh ---

    def test_large_evaporator_geometry_variants_and_independent_mesh(self) -> None:
        from tools.study_r1234ze_evaporator import (
            make_large_evap_project,
            make_large_plate,
            outlet_superheat_at_actual_p,
        )

        ga = make_large_plate("net_2.01")
        gb = make_large_plate("press_2.01_kb0.92")
        self.assertAlmostEqual(ga.cold_channel.b_mm, 2.01, places=5)
        self.assertAlmostEqual(ga.cold_channel.Phi, 1.24, places=5)
        self.assertAlmostEqual(ga.cold_channel.De_mm, 3.241935, places=4)
        self.assertAlmostEqual(ga.cold_channel.active_volume_ml, 567.1215, places=3)
        self.assertEqual(ga.cold_channel.b_source, "channel_volume_ml / A_proj")

        self.assertAlmostEqual(gb.cold_channel.b_mm, 1.8492, places=5)
        self.assertAlmostEqual(gb.cold_channel.Phi, 1.24, places=4)
        self.assertEqual(gb.cold_channel.b_source, "b_press * kb")

        # Wet outlet must never report positive superheat
        p_wet = make_large_evap_project("t_wet", n_total=40, m_cold_kgs=1.60, n_segments=20, eng=self.eng)
        r_wet = solve_project(p_wet, self.eng, verify_mesh=False)
        self.assertEqual(r_wet.phase_cold_out, "two_phase")
        _, sh_wet = outlet_superheat_at_actual_p(r_wet, self.eng)
        self.assertIsNone(sh_wet)

        # Independent fixed meshes must preserve requested_n == actual_n
        p_40 = make_large_evap_project("t_m40", n_total=60, m_cold_kgs=1.05, n_segments=40, eng=self.eng)
        p_80 = make_large_evap_project("t_m80", n_total=60, m_cold_kgs=1.05, n_segments=80, eng=self.eng)
        r_40 = solve_project(p_40, self.eng, verify_mesh=False)
        r_80 = solve_project(p_80, self.eng, verify_mesh=False)
        self.assertEqual((r_40.mesh_verification.requested_n, r_40.mesh_verification.actual_n), (40, 40))
        self.assertEqual((r_80.mesh_verification.requested_n, r_80.mesh_verification.actual_n), (80, 80))
        # Vapor outlet reports exact T_cold_out - T_dew(P_cold_out)
        t_dew, sh_vap = outlet_superheat_at_actual_p(r_40, self.eng)
        self.assertEqual(r_40.phase_cold_out, "vapor")
        self.assertIsNotNone(sh_vap)
        self.assertAlmostEqual(sh_vap, r_40.T_cold_out_C - t_dew, places=6)

    def test_sizing_respects_longo_area_basis_option(self) -> None:
        from tools.study_r1234ze_evaporator import make_large_evap_project

        req = SizingRequest(
            target_mode="Q_kW",
            target_value=152.5,
            safety_margin_pct=0.0,
            n_min=44,
            n_max=100,
            n_step=2,
            enforce_dp_limit=True,
            dp_hot_max_kPa=120.0,
            dp_cold_max_kPa=50.0,
            strict_minimum=False,
            fixed_mesh=True,
        )
        p_pl = make_large_evap_project("sz_pl", n_total=44, m_cold_kgs=1.05, longo_evap_area_basis="plate", n_segments=24, eng=self.eng)
        p_pr = make_large_evap_project("sz_pr", n_total=44, m_cold_kgs=1.05, longo_evap_area_basis="projected", n_segments=24, eng=self.eng)
        c_pl = size_single_plate(p_pl, req, engine=self.eng)
        c_pr = size_single_plate(p_pr, req, engine=self.eng)
        self.assertTrue(c_pl.feasible and c_pr.feasible)
        # Projected basis lowers local boiling HTC -> requires strictly more plates for same duty
        self.assertGreater(c_pr.n_total_opt, c_pl.n_total_opt)


if __name__ == "__main__":
    unittest.main()

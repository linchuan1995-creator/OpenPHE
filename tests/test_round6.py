"""Round-6 Independent Engineering Sizing Audit Regression Suite (R6-01 through R6-11)."""

from __future__ import annotations

import copy
import csv
import math
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fastapi.testclient import TestClient
from openpyxl import Workbook
from PySide6.QtWidgets import QApplication, QMessageBox

from openphe.gui.structure_panel import StructurePanel
from openphe.io.export import export_result_summary_csv
from openphe.models.plate import PlateGeometry
from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.calibration import load_calibration_points_with_report
from openphe.solver.partload import prepare_sweep_point, run_part_load_matrix
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, screen_plate_library, size_single_plate
from openphe.web import server as web_server


class Round6AuditTests(unittest.TestCase):
    """Comprehensive regressions for all 11 findings from the v0.1.7 Round-6 audit."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.eng = PropertyEngine("coolprop")

    def _make_rated_a6_library(self, lib_path: Path) -> tuple[PlateLibrary, PlateLibraryEntry]:
        lib = PlateLibrary(lib_path)
        a6 = PlateLibraryEntry(
            plate=PlateGeometry(name="A6", L_p=526.0, W_p=246.0),
            exchanger_type="brazed",
            duty_tags="审核额定工况",
            n_min=30,
            n_max=60,
            P_design_MPa=1.6,
            notes="厂家核定限值",
            is_builtin=False,
        )
        lib.upsert(a6)
        return lib, a6

    def _assert_a6_ratings_enforced_from_disk(self, lib_path: Path) -> None:
        reloaded = PlateLibrary(lib_path)
        a6 = next(e for e in reloaded.entries if e.plate.name == "A6" and e.exchanger_type == "brazed")
        self.assertEqual(a6.n_min, 30)
        self.assertEqual(a6.n_max, 60)
        self.assertAlmostEqual(a6.P_design_MPa, 1.6, places=6)
        self.assertEqual(a6.duty_tags, "审核额定工况")
        self.assertEqual(a6.notes, "厂家核定限值")

        # 20 plates / 300 kPa must be rejected (outside [30, 60])
        base_20 = make_template_project("glycol_chiller")
        base_20.solver.property_backend = "coolprop"
        base_20.solver.n_segments = 12
        req_20 = SizingRequest(target_mode="Q_kW", target_value=1.0, safety_margin_pct=0.0, n_min=20, n_max=20, n_step=2, enforce_dp_limit=False)
        c20 = screen_plate_library(base_20, [a6], req_20, engine=self.eng)[0]
        self.assertFalse(c20.feasible)

        # 50 plates / 2200 kPa must be rejected (> 1.6 MPa)
        base_hp = make_template_project("glycol_chiller")
        base_hp.solver.property_backend = "coolprop"
        base_hp.solver.n_segments = 12
        base_hp.operating.hot.P_in_kPa = 2200.0
        base_hp.operating.cold.P_in_kPa = 2200.0
        req_50 = SizingRequest(target_mode="Q_kW", target_value=1.0, safety_margin_pct=0.0, n_min=50, n_max=50, n_step=2, enforce_dp_limit=False)
        c50_hp = screen_plate_library(base_hp, [a6], req_50, engine=self.eng)[0]
        self.assertFalse(c50_hp.feasible)

    # ------------------------------------------------------------------
    # R6-01 (P0): Qt quick-save & sparse CSV import must preserve existing ratings
    # ------------------------------------------------------------------
    def test_r6_01_qt_quicksave_and_csv_import_preserve_ratings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1) Qt quick-save with project P_design=3.0 MPa must NOT widen A6 ratings
            p_qt = Path(td) / "lib_qt.json"
            lib_qt, _ = self._make_rated_a6_library(p_qt)
            panel = StructurePanel(lib_qt)
            proj = make_template_project("glycol_chiller")
            proj.plate.name = "A6"
            proj.assembly.exchanger_type = "brazed"
            proj.assembly.P_design_MPa = 3.0
            proj.assembly.n_total = 50
            panel.load_project(proj)
            with patch.object(QMessageBox, "information"), patch.object(QMessageBox, "warning"):
                panel._quick_save_to_library()
            self._assert_a6_ratings_enforced_from_disk(p_qt)

            # 2) Sparse CSV import (only name,exchanger_type,L_p,W_p) must NOT reset ratings to 10-200 / 3.0 MPa
            p_csv_lib = Path(td) / "lib_csv.json"
            lib_csv, _ = self._make_rated_a6_library(p_csv_lib)
            csv_file = Path(td) / "sparse.csv"
            csv_file.write_text("name,exchanger_type,L_p,W_p\nA6,brazed,526,246\n", encoding="utf-8")
            n_imp = lib_csv.import_csv(csv_file)
            self.assertEqual(n_imp, 1)
            self._assert_a6_ratings_enforced_from_disk(p_csv_lib)

    # ------------------------------------------------------------------
    # R6-02 (P0): Web /api/plates/upsert must reject non-bool update_ratings="false" with 422
    # ------------------------------------------------------------------
    def test_r6_02_web_upsert_rejects_string_false_update_ratings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "lib_web.json"
            self._make_rated_a6_library(lib_path)
            with patch.object(web_server, "PlateLibrary", lambda: PlateLibrary(lib_path)):
                client = TestClient(web_server.create_app())
                payload = {
                    "plate": PlateGeometry(name="A6", L_p=526.0, W_p=246.0).to_dict(),
                    "exchanger_type": "brazed",
                    "P_design_MPa": 3.0,
                    "update_ratings": "false",
                }
                r_bad = client.post("/api/plates/upsert", json=payload)
                self.assertEqual(r_bad.status_code, 422, r_bad.text)
                self._assert_a6_ratings_enforced_from_disk(lib_path)

                # Strict boolean false succeeds and preserves 1.6 MPa
                payload["update_ratings"] = False
                r_ok = client.post("/api/plates/upsert", json=payload)
                self.assertEqual(r_ok.status_code, 200, r_ok.text)
                self.assertTrue(r_ok.json()["preserved_ratings"])
                self.assertAlmostEqual(r_ok.json()["P_design_MPa"], 1.6, places=6)
                self._assert_a6_ratings_enforced_from_disk(lib_path)

    # ------------------------------------------------------------------
    # R6-03 (P1): Exact-saturation pure-fluid TP inlet must be rejected, not nudged to vapor
    # ------------------------------------------------------------------
    def test_r6_03_exact_saturation_tp_inlet_rejected(self) -> None:
        base = make_template_project("condenser")
        base.solver.property_backend = "coolprop"
        base.operating.hot.fluid_id = "R134a"
        base.operating.hot.P_in_kPa = 1000.0
        base.operating.hot.use_inlet_quality = False
        sat = self.eng.saturation_P("R134a", 1000.0)
        t_sat = sat.T_bub_C

        # Exact saturation TP must raise ValueError (both direct backend & solver/sizing)
        with self.assertRaises(ValueError):
            self.eng.state_TP("R134a", t_sat, 1000.0)
        p_sat = copy.deepcopy(base)
        p_sat.operating.hot.T_in_C = t_sat
        with self.assertRaises(ValueError):
            solve_project(p_sat, self.eng)
        req = SizingRequest(target_mode="Q_kW", target_value=30.0, safety_margin_pct=0.0, n_min=46, n_max=46, n_step=2)
        with self.assertRaises(ValueError):
            size_single_plate(p_sat, req, engine=self.eng)

        # +/- 0.001 K clear single-phase inlets must still solve normally
        p_sub = copy.deepcopy(base)
        p_sub.operating.hot.T_in_C = t_sat - 0.001
        r_sub = solve_project(p_sub, self.eng)
        self.assertEqual(r_sub.phase_hot_in, "liquid")

        p_sup = copy.deepcopy(base)
        p_sup.operating.hot.T_in_C = t_sat + 0.001
        r_sup = solve_project(p_sup, self.eng)
        self.assertEqual(r_sup.phase_hot_in, "vapor")

    # ------------------------------------------------------------------
    # R6-04 (P1): Concentration sweep must reject non-solutions & out-of-range values
    # ------------------------------------------------------------------
    def test_r6_04_conc_sweep_rejects_non_solution_and_out_of_range(self) -> None:
        p_mpg = make_template_project("glycol_chiller")
        p_mpg.solver.property_backend = "coolprop"
        # MPG max is 60 wt% -> 85% must raise ValueError
        with self.assertRaises(ValueError):
            prepare_sweep_point(p_mpg, "cold_conc", 85.0)
        # Valid 55% works consistently
        p_ok, x_act = prepare_sweep_point(p_mpg, "cold_conc", 55.0)
        self.assertEqual(x_act, 55.0)
        self.assertEqual(p_ok.operating.cold.fluid_id, "INCOMP::MPG-55%")

        # Pure water & R410A must NOT silently become MPG
        for tpl in ("gasketed_water", "evaporator"):
            p_non = make_template_project(tpl)
            with self.assertRaises(ValueError):
                prepare_sweep_point(p_non, "cold_conc", 30.0)

        client = TestClient(web_server.create_app())
        r_bad = client.post(
            "/api/sweep",
            json={"project": p_mpg.to_dict(), "var_code": "cold_conc", "start": 60.0, "end": 85.0, "n_points": 2},
        )
        self.assertEqual(r_bad.status_code, 400, r_bad.text)

    # ------------------------------------------------------------------
    # R6-05 (P1): Exceeding allowable dP must set dp_limits_ok=False and usable=False
    # ------------------------------------------------------------------
    def test_r6_05_sweep_and_partload_mark_dp_exceedance_unusable(self) -> None:
        p = make_template_project("glycol_chiller")
        p.solver.property_backend = "coolprop"
        p.solver.n_segments = 16
        p.operating.hot.dP_allow_kPa = 1.0  # actual ~7.7 kPa at 100%

        pts = run_part_load_matrix(p, (25.0, 50.0, 75.0, 100.0), engine=self.eng)
        self.assertTrue(pts[0].dp_limits_ok)   # 25% ~0.67 kPa <= 1 kPa
        self.assertTrue(pts[0].usable)
        for pt in pts[1:]:
            self.assertFalse(pt.dp_limits_ok)
            self.assertFalse(pt.usable)

        client = TestClient(web_server.create_app())
        r_sw = client.post(
            "/api/sweep",
            json={"project": p.to_dict(), "var_code": "n_total", "start": 50.0, "end": 50.0, "n_points": 2},
        )
        self.assertEqual(r_sw.status_code, 200, r_sw.text)
        row = r_sw.json()["rows"][0]
        self.assertFalse(row["dp_limits_ok"])
        self.assertFalse(row["usable"])

    # ------------------------------------------------------------------
    # R6-06 (P1): Calibration import rejects duplicate headers and mW/mPa prefix confusion
    # ------------------------------------------------------------------
    def test_r6_06_calibration_rejects_duplicate_columns_and_milli_units(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1) CSV duplicate q_meas,q_meas
            f_dup = Path(td) / "dup.csv"
            f_dup.write_text(
                "T_hot_in_C,T_cold_in_C,m_hot,m_cold,q_meas,q_meas\n"
                "35,5,3.0,3.0,1,2\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_calibration_points_with_report(f_dup)

            # 2) XLSX duplicate q_meas,q_meas
            f_xdup = Path(td) / "dup.xlsx"
            wb = Workbook()
            ws = wb.active
            ws.append(["T_hot_in_C", "T_cold_in_C", "m_hot", "m_cold", "q_meas", "q_meas"])
            ws.append([35, 5, 3.0, 3.0, 150, 12])
            wb.save(f_xdup)
            with self.assertRaises(ValueError):
                load_calibration_points_with_report(f_xdup)

            # 3) CSV q_meas_mW must be rejected (NOT treated as MW * 1000 kW)
            f_mw = Path(td) / "mw.csv"
            f_mw.write_text(
                "T_hot_in_C,T_cold_in_C,m_hot,m_cold,q_meas_mW\n"
                "35,5,3.0,3.0,150000\n",
                encoding="utf-8",
            )
            rep_mw = load_calibration_points_with_report(f_mw)
            self.assertEqual(len(rep_mw.points), 0)
            self.assertTrue(rep_mw.error_rows)

            # 4) XLSX dp_hot_mPa must be rejected (NOT treated as MPa * 1000 kPa)
            f_mpa = Path(td) / "mpa.xlsx"
            wb2 = Workbook()
            ws2 = wb2.active
            ws2.append(["T_hot_in_C", "T_cold_in_C", "m_hot", "m_cold", "q_meas", "dp_hot_mPa"])
            ws2.append([35, 5, 3.0, 3.0, 150, 12])
            wb2.save(f_mpa)
            rep_mpa = load_calibration_points_with_report(f_mpa)
            self.assertEqual(len(rep_mpa.points), 0)
            self.assertTrue(rep_mpa.error_rows)

            # 5) Valid uppercase MW and MPa still convert properly
            f_ok = Path(td) / "valid_si.csv"
            f_ok.write_text(
                "T_hot_in_C,T_cold_in_C,m_hot,m_cold,q_meas_MW,dp_hot_MPa\n"
                "35,5,3.0,3.0,0.15,0.012\n",
                encoding="utf-8",
            )
            rep_ok = load_calibration_points_with_report(f_ok)
            self.assertEqual(len(rep_ok.points), 1)
            self.assertAlmostEqual(rep_ok.points[0].Q_meas_kW, 150.0, places=4)
            self.assertAlmostEqual(rep_ok.points[0].dP_hot_meas_kPa, 12.0, places=4)

    # ------------------------------------------------------------------
    # R6-07 (P1): Web /api/sizing must forward dryout risk and solver warnings
    # ------------------------------------------------------------------
    def test_r6_07_web_sizing_forwards_dryout_and_warnings(self) -> None:
        p = make_template_project("evaporator")
        p.solver.property_backend = "coolprop"
        p.solver.n_segments = 24
        p.operating.cold.flow_value = 0.1
        p.operating.cold.flow_unit = "kg/s"
        client = TestClient(web_server.create_app())
        r = client.post(
            "/api/sizing",
            json={
                "project": p.to_dict(),
                "mode": "single",
                "target_mode": "Q_kW",
                "target_value": 5.0,
                "safety_margin_pct": 0.0,
                "n_min": 40,
                "n_max": 40,
                "n_step": 2,
                "enforce_dp_limit": False,
            },
        )
        self.assertEqual(r.status_code, 200, r.text)
        cand = r.json()["candidates"][0]
        self.assertTrue(cand["dryout_risk"])
        self.assertTrue(bool(cand["dryout_note"]))
        self.assertTrue(any("干涸" in w for w in cand["warnings"]))

    # ------------------------------------------------------------------
    # R6-08 (P2): True channel exit face state + separated distributor inlet state
    # ------------------------------------------------------------------
    def test_r6_08_channel_exit_face_and_distributor_inlet_consistency(self) -> None:
        # 1) All local K = 0: channel exit face pressure must match nozzle outlet pressure (no half-cell gap!)
        p0 = make_template_project("evaporator")
        p0.solver.property_backend = "coolprop"
        p0.assembly.n_total = 12
        p0.solver.n_segments = 24
        p0.operating.hot.flow_value = 2.0
        p0.operating.cold.flow_value = 0.72
        p0.operating.cold.local_loss_k = [0.0, 0.0, 0.0, 0.0, 0.0]
        r0 = solve_project(p0, self.eng)
        self.assertAlmostEqual(r0.P_cold_channel_out_kPa, r0.P_cold_out_kPa, delta=0.25)
        self.assertAlmostEqual(r0.h_cold_channel_out_J_kg, r0.h_cold_out_J_kg, delta=1.0)
        self.assertEqual(r0.phase_cold_channel_out, r0.phase_cold_out)

        # 2) Non-zero distributor dP = 25 kPa: nozzle inlet (853 kPa) & channel inlet (828 kPa) both self-consistent
        p_dist = make_template_project("evaporator")
        p_dist.solver.property_backend = "coolprop"
        p_dist.solver.n_segments = 20
        p_dist.operating.cold.dP_distributor_kPa = 25.0
        r_d = solve_project(p_dist, self.eng)
        self.assertAlmostEqual(r_d.P_cold_in_kPa, 853.0, places=3)
        self.assertAlmostEqual(r_d.P_cold_channel_in_kPa, 828.0, places=3)
        st_noz_chk = self.eng.state_HP(p_dist.operating.cold.fluid_id, r_d.h_cold_in_J_kg, r_d.P_cold_in_kPa)
        self.assertAlmostEqual(r_d.T_cold_in_C, st_noz_chk.T_C, delta=1e-3)
        st_ch_chk = self.eng.state_HP(p_dist.operating.cold.fluid_id, r_d.h_cold_channel_in_J_kg, r_d.P_cold_channel_in_kPa)
        self.assertAlmostEqual(r_d.T_cold_channel_in_C, st_ch_chk.T_C, delta=1e-3)

        # Summary CSV exports all 5-tuples for channel_inlet and channel_exit
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "summary.csv"
            export_result_summary_csv(p_dist, r_d, fp)
            with fp.open(encoding="utf-8-sig") as f_sum:
                rows = {(row[0], row[1]): row[2] for row in list(csv.reader(f_sum))[1:]}
            for sec, pref in (
                ("cold_channel_inlet", "channel_in"),
                ("cold_channel_exit", "channel_out"),
            ):
                self.assertIn((sec, f"P_{pref}_kPa"), rows)
                self.assertIn((sec, f"T_{pref}_C"), rows)
                self.assertIn((sec, f"h_{pref}_J_kg"), rows)
                self.assertIn((sec, f"x_{pref}"), rows)
                self.assertIn((sec, f"phase_{pref}"), rows)

    # ------------------------------------------------------------------
    # R6-09 (P2): Low-dP zero-margin boundary must not silently flip between 12 and 120 segs
    # ------------------------------------------------------------------
    def test_r6_09_low_dp_zero_margin_boundary_refines_consistently(self) -> None:
        p_base = make_template_project("glycol_chiller")
        p_base.plate.area_model = "core_rect"
        p_base.solver.property_backend = "coolprop"
        req = SizingRequest(
            target_mode="Q_kW", target_value=196.850, safety_margin_pct=0.0,
            n_min=50, n_max=50, n_step=2, strict_minimum=True,
            dp_hot_max_kPa=50.0, dp_cold_max_kPa=50.0, enforce_dp_limit=True,
        )
        p12 = copy.deepcopy(p_base)
        p12.solver.n_segments = 12
        c12 = size_single_plate(p12, req, engine=self.eng)

        p120 = copy.deepcopy(p_base)
        p120.solver.n_segments = 120
        c120 = size_single_plate(p120, req, engine=self.eng)

        self.assertEqual(c12.feasible, c120.feasible)
        self.assertFalse(c12.feasible)
        self.assertGreaterEqual(c12.actual_n_segments, 48)

    # ------------------------------------------------------------------
    # R6-10 (P2): Target T == Tsat(P_in) valid at P_out < P_in; rejected exact sat has NaN target/margin
    # ------------------------------------------------------------------
    def test_r6_10_outlet_target_evaluated_at_actual_p_out_and_nan_on_rejection(self) -> None:
        base = make_template_project("condenser")
        base.solver.property_backend = "coolprop"
        base.operating.hot.fluid_id = "R134a"
        base.assembly.n_total = 46
        base.operating.hot.P_in_kPa = 1000.0
        res_base = solve_project(base, self.eng)

        # 1) T_target == Tsat(P_in=1000 kPa) is superheated vapor at P_out (~996.5 kPa) -> must NOT prematurely error!
        t_sat_in = self.eng.saturation_P("R134a", 1000.0).T_bub_C
        req_in = SizingRequest(
            target_mode="T_hot_out", target_value=t_sat_in, safety_margin_pct=0.0,
            n_min=46, n_max=46, n_step=2, enforce_dp_limit=False,
        )
        c_in = size_single_plate(copy.deepcopy(base), req_in, engine=self.eng)
        self.assertTrue(c_in.feasible)
        self.assertTrue(c_in.target_valid)

        # 2) T_target == Tsat(P_out) -> rejected with target_valid=False and NaN target/margin (None in Web JSON)
        t_sat_out = self.eng.saturation_P("R134a", res_base.P_hot_out_kPa).T_bub_C
        req_out = SizingRequest(
            target_mode="T_hot_out", target_value=t_sat_out, safety_margin_pct=10.0,
            n_min=46, n_max=46, n_step=2, enforce_dp_limit=False,
        )
        c_out = size_single_plate(copy.deepcopy(base), req_out, engine=self.eng)
        self.assertFalse(c_out.feasible)
        self.assertFalse(c_out.target_valid)
        self.assertTrue(math.isnan(c_out.Q_target_kW))
        self.assertTrue(math.isnan(c_out.margin_pct))

        client = TestClient(web_server.create_app())
        rw = client.post(
            "/api/sizing",
            json={
                "project": base.to_dict(),
                "mode": "single",
                "target_mode": "T_hot_out",
                "target_value": t_sat_out,
                "safety_margin_pct": 10.0,
                "n_min": 46,
                "n_max": 46,
                "n_step": 2,
                "enforce_dp_limit": False,
            },
        )
        self.assertEqual(rw.status_code, 200, rw.text)
        cw = rw.json()["candidates"][0]
        self.assertFalse(cw["target_valid"])
        self.assertIsNone(cw["Q_target_kW"])
        self.assertIsNone(cw["margin_pct"])

    # ------------------------------------------------------------------
    # R6-11 (P3): Dedicated parallel-multipass rejection reason & untruncated warnings
    # ------------------------------------------------------------------
    def test_r6_11_dedicated_inversion_reject_reason_and_full_warnings(self) -> None:
        p = make_template_project("glycol_chiller")
        p.solver.property_backend = "coolprop"
        p.solver.n_segments = 12
        p.passes.arrangement = "parallel"
        p.passes.n_pass_hot = 2
        p.passes.n_pass_cold = 1
        p.operating.hot.flow_value = 4.0
        p.operating.cold.flow_value = 4.0
        req = SizingRequest(target_mode="Q_kW", target_value=50.0, safety_margin_pct=0.0, n_min=50, n_max=50, n_step=2, enforce_dp_limit=False)
        c = size_single_plate(p, req, engine=self.eng)
        self.assertFalse(c.feasible)
        self.assertTrue(c.multipass_network_converged)
        self.assertFalse(c.multipass_inversion_ok)
        self.assertIn("并流多流程", c.status)
        self.assertIn("单程", c.reject_reason)

        # Web /api/sweep must NOT truncate >3 warnings
        p_w = make_template_project("glycol_chiller")
        p_w.solver.property_backend = "coolprop"
        p_w.solver.n_segments = 12
        p_w.assembly.P_design_MPa = 0.2
        p_w.assembly.T_design_C = 20.0
        p_w.operating.hot.dP_allow_kPa = 1.0
        p_w.operating.cold.dP_allow_kPa = 1.0
        r_direct = solve_project(p_w, self.eng)
        self.assertGreaterEqual(len(r_direct.warnings), 4)
        client = TestClient(web_server.create_app())
        rw = client.post(
            "/api/sweep",
            json={"project": p_w.to_dict(), "var_code": "n_total", "start": 50.0, "end": 50.0, "n_points": 2},
        )
        self.assertEqual(rw.status_code, 200, rw.text)
        self.assertEqual(len(rw.json()["rows"][0]["warnings"]), len(r_direct.warnings))


if __name__ == "__main__":
    unittest.main()

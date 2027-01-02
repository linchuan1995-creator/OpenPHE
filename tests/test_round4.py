"""Regression test suite for Round 4 (v0.1.5 -> v0.1.6) audit findings (P0-1, P1-1..P1-7, P2-1..P2-7)."""

from __future__ import annotations

import copy
import math
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from PySide6.QtWidgets import QApplication, QMessageBox

from openphe.gui.main_window import MainWindow
from openphe.models.assembly import AssemblyConfig, PassConfig, resolve_flow_directions
from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine, _RefpropDriver
from openphe.solver.calibration import (
    CalibrationPoint,
    export_calibration_report_csv,
    load_calibration_points_from_file,
    load_calibration_points_with_report,
    run_calibration,
)
from openphe.solver.multipass import build_multipass_topology
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, screen_plate_library, size_single_plate
from openphe.web import __main__ as web_main
from openphe.web import server


def _ensure_qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class TestRoundFour(unittest.TestCase):
    def setUp(self) -> None:
        self.eng = PropertyEngine("coolprop")
        self.base_proj = make_template_project("glycol_chiller")
        self.base_proj.solver.property_backend = "coolprop"
        self.base_proj.solver.n_segments = 12

    # --- P0-1: Calibration persistence cannot cross plates or overwrite P_design / n_min / n_max ---
    def test_p0_1_calibration_save_cannot_cross_plate_or_overwrite_rating(self) -> None:
        _ensure_qapp()
        with tempfile.TemporaryDirectory(prefix="openphe_p01_") as td:
            lib_path = Path(td) / "plate_library.json"
            lib = PlateLibrary(lib_path)

            plate_a = copy.deepcopy(self.base_proj.plate)
            plate_a.name = "AuditPlate-A"
            entry_a = PlateLibraryEntry(
                plate=plate_a, exchanger_type="brazed", P_design_MPa=3.0, n_min=10, n_max=160,
            )
            plate_b = copy.deepcopy(self.base_proj.plate)
            plate_b.name = "AuditPlate-B"
            plate_b.L_p = plate_a.L_p + 20.0
            entry_b = PlateLibraryEntry(
                plate=plate_b, exchanger_type="brazed", P_design_MPa=1.6, n_min=30, n_max=60,
            )
            lib.upsert(entry_a)
            lib.upsert(entry_b)

            proj_a = copy.deepcopy(self.base_proj)
            proj_a.plate = copy.deepcopy(plate_a)
            proj_a.assembly.P_design_MPa = 3.0

            proj_b = copy.deepcopy(self.base_proj)
            proj_b.plate = copy.deepcopy(plate_b)
            proj_b.assembly.P_design_MPa = 3.0  # intentionally higher than B's approved 1.6 MPa

            pt_a = CalibrationPoint(
                label="P1", hot_flow=12.0, hot_unit="m³/h", cold_flow=12.0, cold_unit="m³/h",
                T_hot_in_C=35.0, T_cold_in_C=5.0, Q_meas_kW=220.0,
            )
            fit_a = run_calibration(proj_a, [pt_a], self.eng, fit_mode="scale")
            self.assertTrue(fit_a.success, fit_a.message)

            win = MainWindow()
            try:
                win.calib_panel._library = lib
                win.load_project(proj_a)
                win.calib_panel._display_fit_result(fit_a)
                self.assertTrue(win.calib_panel.btn_save_lib.isEnabled())

                # Switching to plate B must immediately invalidate A's fit and disable saving
                win.load_project(proj_b)
                self.assertFalse(win.calib_panel.btn_save_lib.isEnabled())
                self.assertIsNone(win.calib_panel._last_fit)

                # Even if someone forces a stale save call with A's context while B is active, it must be rejected
                with (
                    patch.object(QMessageBox, "warning"),
                    patch.object(QMessageBox, "information"),
                ):
                    win.calib_panel._last_fit = fit_a
                    win.calib_panel._fit_context = {
                        "plate_name": plate_a.name,
                        "exchanger_type": "brazed",
                        "geometry_digest": entry_a.geometry_digest(),
                        "sp_corr_hot": proj_a.solver.sp_corr_hot,
                        "sp_corr_cold": proj_a.solver.sp_corr_cold,
                    }
                    win.calib_panel._save_fit_to_library()

                lib_check = PlateLibrary(lib_path)
                b_after_cross = next(e for e in lib_check.entries if e.plate.name == "AuditPlate-B")
                self.assertEqual(b_after_cross.P_design_MPa, 1.6)
                self.assertEqual((b_after_cross.n_min, b_after_cross.n_max), (30, 60))
                self.assertEqual(b_after_cross.calib_mode, "generic")

                # Legitimate calibration save on B updates ONLY calibration fields, NEVER P_design or n_min/n_max
                fit_b = run_calibration(proj_b, [pt_a], self.eng, fit_mode="scale")
                self.assertTrue(fit_b.success, fit_b.message)
                win.calib_panel._display_fit_result(fit_b)
                with (
                    patch.object(QMessageBox, "warning"),
                    patch.object(QMessageBox, "information"),
                ):
                    win.calib_panel._save_fit_to_library()

                lib_final = PlateLibrary(lib_path)
                b_final = next(e for e in lib_final.entries if e.plate.name == "AuditPlate-B")
                self.assertEqual(b_final.P_design_MPa, 1.6)
                self.assertEqual((b_final.n_min, b_final.n_max), (30, 60))
                self.assertEqual(b_final.calib_mode, "scale")
                self.assertAlmostEqual(b_final.calib_ht_scale, fit_b.calib_ht_scale, places=5)

                # High-pressure sizing (2.2 MPa > 1.6 MPa) MUST still reject B!
                proj_hp = copy.deepcopy(proj_b)
                proj_hp.operating.hot.P_in_kPa = 2200.0
                req = SizingRequest(n_min=50, n_max=50, target_value=20.0, enforce_dp_limit=False)
                cands = screen_plate_library(proj_hp, [b_final], req, self.eng)
                self.assertFalse(cands[0].feasible)
            finally:
                win.close()

    # --- P1-1: Qt project roundtrip preserves calib_source_plate and global user snapshot ---
    def test_p1_1_qt_roundtrip_preserves_calib_source_and_global_snapshot(self) -> None:
        _ensure_qapp()
        plate_a = copy.deepcopy(self.base_proj.plate)
        plate_a.name = "QtCalib-A"
        entry_a = PlateLibraryEntry(
            plate=plate_a, exchanger_type="brazed", calib_mode="scale",
            calib_ht_scale=2.0, calib_dp_scale=1.5, n_min=30, n_max=30,
        )
        plate_b = copy.deepcopy(self.base_proj.plate)
        plate_b.name = "QtGeneric-B"
        entry_b = PlateLibraryEntry(
            plate=plate_b, exchanger_type="brazed", calib_mode="generic", n_min=30, n_max=30,
        )

        p_global = copy.deepcopy(self.base_proj)
        p_global.solver.calib_ht_scale = 1.2
        p_global.solver.calib_dp_scale = 1.1
        p_global.solver.calib_source_plate = ""

        # Reference sizing for generic B under user's global 1.2/1.1 calibration
        req = SizingRequest(target_mode="Q_kW", target_value=10.0, safety_margin_pct=0.0, n_min=30, n_max=30, enforce_dp_limit=False)
        p_ref_b = copy.deepcopy(p_global)
        p_ref_b.plate = copy.deepcopy(plate_b)
        ref_b = size_single_plate(p_ref_b, req, self.eng)

        win = MainWindow()
        try:
            win.load_project(p_global)
            # Load calibrated library plate A onto MainWindow
            win._on_plate_calibration_loaded(entry_a)
            collected = win.collect_project()
            self.assertEqual(collected.solver.calib_ht_scale, 2.0)
            self.assertEqual(collected.solver.calib_source_plate, "brazed:QtCalib-A")
            self.assertAlmostEqual(collected.solver.calib_base_snapshot.get("calib_ht_scale", 0.0), 1.2, places=6)

            # Roundtrip load -> collect preserves provenance
            win.load_project(collected)
            collected2 = win.collect_project()
            self.assertEqual(collected2.solver.calib_source_plate, "brazed:QtCalib-A")

            # Screening generic B from collected Qt project restores global 1.2 (NOT 2.0!)
            cands = screen_plate_library(collected2, [entry_b], req, self.eng)
            self.assertAlmostEqual(cands[0].Q_achieved_kW, ref_b.Q_achieved_kW, places=5)

            # Explicit manual user edit converts back to global user calibration
            win.corr_panel.sp_ht_scale.setValue(1.35)
            collected_manual = win.collect_project()
            self.assertEqual(collected_manual.solver.calib_source_plate, "")
        finally:
            win.close()

    # --- P1-2: Even-pass cold flow direction unified across resolve_flow_directions & multipass network ---
    def test_p1_2_even_pass_cold_flow_matches_multipass_network(self) -> None:
        for arr in ("counter", "parallel"):
            for nh, nc in ((1, 1), (2, 1), (1, 2), (2, 2), (3, 2), (4, 2)):
                asm = AssemblyConfig(n_total=50, orientation="vertical", hot_flow_dir="down", cold_flow_dir="up")
                ps = PassConfig(n_pass_hot=nh, n_pass_cold=nc, arrangement=arr)
                fd = resolve_flow_directions(asm, ps, nh, nc)
                topo = build_multipass_topology(
                    25, 24, nh, nc, arr,
                    hot_pass_signs=fd["hot_pass_signs"],
                    cold_pass_signs=fd["cold_pass_signs"],
                )
                # Verify every block's is_counterflow agrees identically with resolve_flow_directions pass signs
                for blk in topo.blocks:
                    expected_cf = (fd["hot_pass_signs"][blk.hot_pass] * fd["cold_pass_signs"][blk.cold_pass]) < 0
                    self.assertEqual(
                        blk.is_counterflow,
                        expected_cf,
                        f"Mismatch on {arr} {nh}/{nc} block ({blk.hot_pass},{blk.cold_pass})",
                    )
                if arr == "counter" and (nh, nc) == (2, 2):
                    # 2/2 vertical counterflow (25 hot, 24 cold): 47 of 48 plates are true counterflow
                    n_cf = sum(b.n_plates for b in topo.blocks if b.is_counterflow)
                    self.assertEqual(n_cf, 47)
                    self.assertEqual(fd["cold_pass_signs"], [-1.0, 1.0])

    # --- P1-3: Terminal nozzle outlet state matches (h_out, P_out_nozzle) flash ---
    def test_p1_3_terminal_outlet_state_matches_nozzle_outlet_pressure_and_enthalpy(self) -> None:
        p0 = make_template_project("evaporator")
        p0.solver.property_backend = "coolprop"
        p0.assembly.n_total = 12
        p0.solver.n_segments = 12
        p0.operating.hot.flow_value = 2.0
        p0.operating.hot.flow_unit = "m³/h"
        p0.operating.cold.flow_value = 0.72
        p0.operating.cold.flow_unit = "kg/s"
        p0.operating.cold.local_loss_k = [0.0, 0.0, 0.0, 0.0, 0.0]

        p3 = copy.deepcopy(p0)
        p3.operating.cold.local_loss_k = [0.0, 0.0, 0.0, 0.0, 3.0]

        r0 = solve_project(p0, self.eng)
        r3 = solve_project(p3, self.eng)
        self.assertTrue(r0.converged and r3.converged)

        # Adding outlet K=3 drops nozzle outlet pressure AND updates terminal temperature & vapor quality
        self.assertLess(r3.P_cold_out_kPa, r0.P_cold_out_kPa - 2.0)
        self.assertNotAlmostEqual(r3.T_cold_out_C, r0.T_cold_out_C, places=2)
        self.assertNotAlmostEqual(r3.x_cold_out, r0.x_cold_out, places=4)

        # Independent HP flash at (h_in + Q/m_dot, P_cold_out_kPa) must match reported T_cold_out_C & x_cold_out
        h_expected = r3.h_cold_in_J_kg + r3.Q_total_W / r3.m_dot_cold_kgs
        st_check = self.eng.state_HP(p3.operating.cold.fluid_id, h_expected, r3.P_cold_out_kPa)
        self.assertAlmostEqual(r3.T_cold_out_C, st_check.T_C, delta=0.02)
        self.assertAlmostEqual(r3.x_cold_out, st_check.quality, delta=1e-3)

    # --- P1-4: Adaptive high-dP mesh check removes 47 vs 48 segment threshold flip ---
    def test_p1_4_adaptive_mesh_refinement_eliminates_47_vs_48_flip(self) -> None:
        base = make_template_project("evaporator")
        base.plate.area_model = "core_rect"
        base.solver.property_backend = "coolprop"
        base.assembly.n_total = 12
        base.operating.hot.flow_value = 2.0
        base.operating.hot.flow_unit = "m³/h"
        base.operating.cold.flow_value = 0.72
        base.operating.cold.flow_unit = "kg/s"

        req = SizingRequest(
            target_mode="Q_kW",
            target_value=18.65,
            safety_margin_pct=0.0,
            n_min=12,
            n_max=12,
            n_step=1,
            enforce_dp_limit=False,
            strict_minimum=True,
        )
        verdicts: dict[int, bool] = {}
        for nseg in (12, 47, 48, 120):
            p = copy.deepcopy(base)
            p.solver.n_segments = nseg
            cand = size_single_plate(p, req, self.eng)
            verdicts[nseg] = cand.feasible
        self.assertEqual(
            len(set(verdicts.values())),
            1,
            f"Feasibility flipped across segment counts: {verdicts}",
        )
        self.assertFalse(verdicts[48])

    # --- P1-5: Adopted sizing snapshot preserves refined n_segments with zero re-solve drift ---
    def test_p1_5_adopted_candidate_preserves_refined_n_segments_zero_drift(self) -> None:
        p = make_template_project("evaporator")
        p.solver.property_backend = "coolprop"
        p.assembly.n_total = 12
        p.solver.n_segments = 12
        p.operating.hot.flow_value = 2.0
        p.operating.hot.flow_unit = "m³/h"
        p.operating.cold.flow_value = 0.72
        p.operating.cold.flow_unit = "kg/s"

        client = TestClient(server.create_app())
        resp = client.post(
            "/api/sizing",
            json={
                "project": p.to_dict(),
                "mode": "single",
                "target_mode": "Q_kW",
                "target_value": 10.0,
                "safety_margin_pct": 0.0,
                "n_min": 12,
                "n_max": 12,
                "n_step": 1,
                "enforce_dp_limit": False,
            },
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        cand = resp.json()["candidates"][0]
        self.assertTrue(cand["feasible"])
        self.assertEqual(cand["requested_n_segments"], 12)
        self.assertGreaterEqual(cand["actual_n_segments"], 48)
        self.assertEqual(cand["adopted_project"]["solver"]["n_segments"], cand["actual_n_segments"])

        # Re-solving adopted_project reproduces exact candidate duty (no 3.3% coarse-mesh drift)
        resp_re = client.post("/api/solve", json=cand["adopted_project"])
        self.assertEqual(resp_re.status_code, 200, resp_re.text)
        q_re = resp_re.json()["Q_total_kW"]
        self.assertAlmostEqual(q_re, cand["Q_achieved_kW"], delta=0.02)

    # --- P1-6: Calibration CSV import strictly rejects unknown units and malformed values ---
    def test_p1_6_calibration_csv_rejects_unknown_units_and_bad_values(self) -> None:
        with tempfile.TemporaryDirectory(prefix="openphe_p16_") as td:
            csv_path = Path(td) / "bad_calib.csv"
            csv_path.write_text(
                "label,hot_flow,hot_unit,cold_flow,cold_unit,t_hot_in,t_cold_in,q_meas\n"
                "P1,12,kg/min,12,kg/s,bad,5,200\n"
                "P2,0,kg/s,10,kg/s,35,5,150\n",
                encoding="utf-8",
            )
            report = load_calibration_points_with_report(csv_path)
            self.assertEqual(len(report.points), 0)
            self.assertEqual(len(report.error_rows), 2)
            self.assertIn("kg/min", report.error_rows[0])
            self.assertIn("bad", report.error_rows[0])

            with self.assertRaises(ValueError):
                load_calibration_points_from_file(csv_path)

    # --- P1-7: Underdetermined calibration rejected & missing metrics reported as N/A ---
    def test_p1_7_underdetermined_calibration_rejected_and_missing_metric_na(self) -> None:
        # Case A: dP-only observation must keep calib_ht_scale fixed and report Q_mape as NaN / N/A
        pt_dp_only = CalibrationPoint(
            label="DP1", hot_flow=10.0, hot_unit="m³/h", cold_flow=10.0, cold_unit="m³/h",
            T_hot_in_C=35.0, T_cold_in_C=5.0, Q_meas_kW=0.0, dP_hot_meas_kPa=12.0, dP_cold_meas_kPa=0.0,
        )
        p_lo = copy.deepcopy(self.base_proj)
        p_lo.solver.calib_ht_scale = 0.6
        p_hi = copy.deepcopy(self.base_proj)
        p_hi.solver.calib_ht_scale = 1.6

        res_lo = run_calibration(p_lo, [pt_dp_only], self.eng, fit_mode="scale")
        res_hi = run_calibration(p_hi, [pt_dp_only], self.eng, fit_mode="scale")
        self.assertTrue(res_lo.success and res_hi.success)
        self.assertAlmostEqual(res_lo.calib_ht_scale, 0.6, places=6)
        self.assertAlmostEqual(res_hi.calib_ht_scale, 1.6, places=6)
        self.assertFalse(res_lo.has_Q_obs)
        self.assertTrue(math.isnan(res_lo.Q_mape_pct))
        self.assertIn("N/A", res_lo.message)

        with tempfile.TemporaryDirectory(prefix="openphe_p17_") as td:
            rep_csv = Path(td) / "rep.csv"
            export_calibration_report_csv(res_lo, rep_csv)
            txt = rep_csv.read_text(encoding="utf-8-sig")
            self.assertIn("N/A", txt)

        # Case B: 2 distinct flow rows, only 1 has Q > 0 -> power_law (C, m) MUST be rejected as underdetermined
        pts_under = [
            CalibrationPoint("P1", 8.0, "m³/h", 8.0, "m³/h", 35.0, 5.0, Q_meas_kW=140.0),
            CalibrationPoint("P2", 14.0, "m³/h", 14.0, "m³/h", 35.0, 5.0, Q_meas_kW=0.0),
        ]
        res_under = run_calibration(self.base_proj, pts_under, self.eng, fit_mode="power_law")
        self.assertFalse(res_under.success)
        self.assertFalse(res_under.identifiable)

    # --- P2-1: Zero-duty energy balance consistent (no 100% spurious warning) ---
    def test_p2_1_zero_duty_energy_balance_consistent_no_spurious_warning(self) -> None:
        p = copy.deepcopy(self.base_proj)
        p.assembly.n_total = 12
        p.operating.hot.fluid_id = "Water"
        p.operating.cold.fluid_id = "Water"
        p.operating.hot.T_in_C = 5.0
        p.operating.cold.T_in_C = 5.0
        p.operating.hot.P_in_kPa = 300.0
        p.operating.cold.P_in_kPa = 300.0
        p.operating.hot.flow_value = 3.0
        p.operating.cold.flow_value = 3.0
        p.operating.hot.local_loss_k = [5.0, 5.0, 1.0, 1.0, 1.0]
        p.solver.n_segments = 12

        res = solve_project(p, self.eng)
        self.assertTrue(res.converged, res.warnings)
        self.assertTrue(res.pressure_converged)
        self.assertEqual(res.energy_balance_err_pct, 0.0)
        self.assertLess(res.energy_balance_err_W, 0.5)
        self.assertFalse(any("能量平衡偏差" in w for w in res.warnings), res.warnings)

    # --- P2-2: Small-grid exhaustive fallback uses final resolution (no coarse-grid miss) ---
    def test_p2_2_small_grid_exhaustive_uses_final_resolution(self) -> None:
        p = copy.deepcopy(self.base_proj)
        p.solver.n_segments = 40
        base = solve_project(p, self.eng)
        req = SizingRequest(
            target_mode="Q_kW",
            target_value=100.0,
            safety_margin_pct=0.0,
            n_min=20,
            n_max=36,
            n_step=2,
            strict_minimum=False,
            enforce_dp_limit=False,
        )

        def fake_solve(proj, *args, **kwargs):
            # Only N=34 at final resolution (>= 40 segments) meets target; all coarse 22-seg solves fail
            q_w = 101000.0 if (proj.assembly.n_total == 34 and proj.solver.n_segments >= 40) else 99000.0
            return replace(base, Q_total_W=q_w)

        with patch("openphe.solver.sizing.solve_project", side_effect=fake_solve):
            cand = size_single_plate(p, req, self.eng)

        self.assertTrue(cand.feasible, cand.status)
        self.assertEqual(cand.n_total_opt, 34)

    # --- P2-3: Zero-margin outlet-temperature target passes with non-negative margin ---
    def test_p2_3_zero_margin_temperature_target_non_negative_margin(self) -> None:
        for tpl in ("glycol_chiller", "condenser"):
            p = make_template_project(tpl)
            p.solver.property_backend = "coolprop"
            p.solver.n_segments = 16
            p.assembly.n_total = 50
            fwd = solve_project(p, self.eng)
            self.assertTrue(fwd.converged)

            for mode, t_val in (("T_cold_out", fwd.T_cold_out_C), ("T_hot_out", fwd.T_hot_out_C)):
                req = SizingRequest(
                    target_mode=mode,
                    target_value=t_val,
                    safety_margin_pct=0.0,
                    n_min=50,
                    n_max=50,
                    n_step=2,
                    enforce_dp_limit=False,
                )
                cand = size_single_plate(p, req, self.eng)
                self.assertTrue(cand.feasible, f"{tpl} {mode}: {cand.status}")
                self.assertGreaterEqual(cand.margin_pct, 0.0, f"{tpl} {mode} showed negative margin {cand.margin_pct}")

    # --- P2-4: 3D nozzle coordinates never overlap for any pass / layout combination ---
    def test_p2_4_3d_nozzles_never_overlap_for_even_passes(self) -> None:
        # 1. Python resolve_flow_directions guarantees 4 distinct (side, port, face) coordinates
        for arr in ("counter", "parallel"):
            for layout in ("U", "Z"):
                for nh, nc in ((1, 1), (2, 1), (1, 2), (2, 2), (3, 2), (4, 2)):
                    asm = AssemblyConfig(n_total=50, orientation="vertical", hot_flow_dir="down")
                    ps = PassConfig(n_pass_hot=nh, n_pass_cold=nc, arrangement=arr, nozzle_layout=layout)
                    fd = resolve_flow_directions(asm, ps, nh, nc)
                    coords = {
                        ("H", fd["hot_in_port"], fd["hot_in_face"]),
                        ("H", fd["hot_out_port"], fd["hot_out_face"]),
                        ("C", fd["cold_in_port"], fd["cold_in_face"]),
                        ("C", fd["cold_out_port"], fd["cold_out_face"]),
                    }
                    self.assertEqual(len(coords), 4, f"Overlapping ports for {arr} {layout} {nh}/{nc}: {fd}")

        # 2. Execute actual viewer3d.js nozzle logic via Node.js to confirm 4 distinct 3D positions
        viewer_path = Path(__file__).resolve().parents[1] / "src" / "openphe" / "web" / "static" / "viewer3d.js"
        js_src = viewer_path.read_text(encoding="utf-8")
        start = js_src.index("const isZ = (this.project.passes.nozzle_layout")
        end = js_src.index("nozzles.forEach((n) => {", start)
        snippet = js_src[start:end]
        node_script = f"""
const W = 1, H = 2, zStart = -1, zEnd = 1, coverThick = 0.1;
for (const arr of ['counter', 'parallel']) {{
  for (const layout of ['U', 'Z']) {{
    for (const [nph_v, npc_v] of [[1,1],[2,1],[1,2],[2,2],[3,2],[4,2]]) {{
      const self = {{ project: {{ passes: {{ arrangement: arr, nozzle_layout: layout, n_pass_hot: nph_v, n_pass_cold: npc_v }} }} }};
      const a = {{ orientation: 'vertical', hot_flow_dir: 'down', cold_flow_dir: 'up' }};
      const fn = new Function('self','W','H','zStart','zEnd','coverThick','a', `{snippet.replace("this.", "self.")} return nozzles;`);
      const noz = fn.call(null, self, W, H, zStart, zEnd, coverThick, a);
      const keys = new Set(noz.map(n => `${{n.x.toFixed(4)}},${{n.y.toFixed(4)}},${{n.z0.toFixed(4)}},${{n.z1.toFixed(4)}}`));
      if (keys.size !== 4) {{
        console.error('OVERLAP', arr, layout, nph_v, npc_v, noz);
        process.exit(1);
      }}
    }}
  }}
}}
console.log('NOZZLES_4_DISTINCT_OK');
"""
        import shutil

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        proc = subprocess.run([node_bin, "-e", node_script], capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, f"Node nozzle check failed:\n{proc.stdout}\n{proc.stderr}")
        self.assertIn("NOZZLES_4_DISTINCT_OK", proc.stdout)

    # --- P2-5: Direct SETFLUIDSdll / SETMIXTUREdll paths clear _active_fluid on error/exception ---
    def test_p2_5_direct_dll_calls_clear_active_fluid_on_error(self) -> None:
        drv = object.__new__(_RefpropDriver)
        drv.rp_dir = ""
        drv.units = 21
        drv._lock = threading.RLock()
        drv._active_fluid = "A"
        drv._z_cache = {}
        drv.rp = SimpleNamespace(
            SETFLUIDSdll=lambda comps: 1,
            XMOLEdll=lambda m: SimpleNamespace(xmol=[0.911, 0.089]),
            SETMIXTUREdll=lambda name: (_ for _ in ()).throw(RuntimeError("mix crash")),
        )

        with self.assertRaises(RuntimeError):
            drv._resolve_fluid_and_z("R515B")
        self.assertEqual(drv._active_fluid, "")

        drv._active_fluid = "A"
        with self.assertRaises(RuntimeError):
            drv._resolve_fluid_and_z("R407C.MIX")
        self.assertEqual(drv._active_fluid, "")

    # --- P2-6: Web CLI proxy_headers explicitly off by default & loopback default when enabled ---
    def test_p2_6_web_cli_proxy_headers_explicit_defaults(self) -> None:
        captured: list[dict] = []

        def fake_run(app, **kwargs):
            captured.append(kwargs)

        with (
            patch.object(web_main, "create_app", return_value=object()),
            patch.object(web_main.uvicorn, "run", side_effect=fake_run),
        ):
            with patch.object(sys, "argv", ["openphe-web", "--no-browser"]):
                web_main.main()
            with patch.object(sys, "argv", ["openphe-web", "--no-browser", "--proxy-headers"]):
                web_main.main()
            with patch.object(sys, "argv", ["openphe-web", "--no-browser", "--proxy-headers", "--forwarded-allow-ips=*"]):
                web_main.main()

        self.assertIs(captured[0]["proxy_headers"], False)
        self.assertNotIn("forwarded_allow_ips", captured[0])
        self.assertIs(captured[1]["proxy_headers"], True)
        self.assertEqual(captured[1]["forwarded_allow_ips"], "127.0.0.1,::1")
        self.assertIs(captured[2]["proxy_headers"], True)
        self.assertEqual(captured[2]["forwarded_allow_ips"], "*")

    # --- P2-7: --gui-smoke-coolprop MUST fail if async worker is stubbed to a no-op ---
    def test_p2_7_gui_smoke_fails_when_async_worker_is_noop(self) -> None:
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["OPENPHE_DISABLE_REFPROP"] = "1"
        src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
        env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        code = (
            "import sys; "
            "from openphe.gui.main_window import MainWindow; "
            "MainWindow.run_simulation_async = lambda self: None; "
            "sys.argv = ['openphe', '--gui-smoke-coolprop']; "
            "from openphe.main import main; "
            "raise SystemExit(main())"
        )
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(proc.returncode, 0, f"Smoke test falsely passed with no-op async worker:\n{proc.stdout}")
        self.assertNotIn("GUI_SMOKE_COOLPROP_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()

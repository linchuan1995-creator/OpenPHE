"""Round 7 audit regression tests (R7-01 through R7-12 + p/b/kb geometry decoupling)."""

from __future__ import annotations

import copy
import csv
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastapi.testclient import TestClient
from PySide6.QtWidgets import QApplication, QMessageBox

from openphe.correlations.two_phase import eval_two_phase_dp_multiplier
from openphe.gui.plate_library_dialog import PlateLibraryDialog
from openphe.gui.sizing_panel import SizingPanel
from openphe.gui.structure_panel import StructurePanel
from openphe.io.export import export_result_summary_csv
from openphe.models.plate import PlateGeometry
from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, screen_plate_library, size_single_plate
from openphe.web import server as web_server


def _find_entry(lib: PlateLibrary, name: str, exchanger_type: str) -> PlateLibraryEntry | None:
    return next(
        (e for e in lib.entries if e.plate.name == name and e.exchanger_type == exchanger_type),
        None,
    )


def _make_a6_entry(
    *,
    P_design_MPa: float = 1.6,
    n_min: int = 30,
    n_max: int = 60,
    calibrated: bool = True,
) -> PlateLibraryEntry:
    plate = PlateGeometry(
        name="A6",
        L_p=526.0,
        W_p=246.0,
        b_press=2.7,
        pitch=7.5,
        beta=61.0,
        delta=0.45,
        D_port=49.0,
        kb=0.92,
    )
    return PlateLibraryEntry(
        plate=plate,
        exchanger_type="gasketed",
        P_design_MPa=P_design_MPa,
        n_min=n_min,
        n_max=n_max,
        duty_tags="pilot",
        notes="A6-rated",
        calib_mode="scale" if calibrated else "generic",
        calib_ht_scale=1.12 if calibrated else 1.0,
        calib_dp_scale=0.95 if calibrated else 1.0,
        calib_mape_pct=2.1 if calibrated else 0.0,
    )


class TestRoundSeven(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.eng = PropertyEngine("coolprop")

    # ------------------------------------------------------------------
    # R7-01 (P0): Stale Qt dialog clear_calibration must not revert tightened disk ratings
    # ------------------------------------------------------------------
    def test_r7_01_clear_calibration_only_preserves_disk_ratings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "plates.json"
            lib_a = PlateLibrary(lib_path)
            lib_a.load()
            lib_a.upsert(_make_a6_entry(P_design_MPa=1.6, n_min=30, n_max=60, calibrated=True))

            # Open stale Qt dialog holding 1.6 MPa, 30-60 in memory
            dlg = PlateLibraryDialog(lib_a)
            row_idx = next(i for i, e in enumerate(dlg._filtered) if e.plate.name == "A6")
            dlg.tbl.selectRow(row_idx)

            # Second independent instance legitimately tightens ratings to 1.0 MPa, 40-60
            lib_b = PlateLibrary(lib_path)
            lib_b.load()
            lib_b.upsert(
                _make_a6_entry(P_design_MPa=1.0, n_min=40, n_max=60, calibrated=True),
            )

            # Confirm clear on stale dialog (stub QMessageBox.question -> Yes)
            orig_question = QMessageBox.question
            QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
            try:
                dlg._clear_selected_calibration()
            finally:
                QMessageBox.question = orig_question
            dlg.close()

            # Verify disk preserved tightened 1.0 MPa / 40-60 while clearing calibration to generic
            lib_chk = PlateLibrary(lib_path)
            lib_chk.load()
            a6 = _find_entry(lib_chk, "A6", "gasketed")
            self.assertIsNotNone(a6)
            assert a6 is not None
            self.assertAlmostEqual(a6.P_design_MPa, 1.0, places=6)
            self.assertEqual((a6.n_min, a6.n_max), (40, 60))
            self.assertEqual(a6.calib_mode, "generic")
            self.assertFalse(a6.is_calibrated)

            # Verify screening at 50 plates / 1300 kPa still rejects (> 1.0 MPa rating)
            proj = make_template_project("glycol_chiller")
            proj.solver.property_backend = "coolprop"
            proj.solver.n_segments = 16
            proj.assembly.exchanger_type = "gasketed"
            proj.assembly.P_design_MPa = 2.0
            proj.operating.hot.P_in_kPa = 1300.0
            proj.operating.cold.P_in_kPa = 1300.0
            req = SizingRequest(target_mode="Q_kW", target_value=50.0, safety_margin_pct=0.0, n_min=50, n_max=50, n_step=2, enforce_dp_limit=False)
            cands = screen_plate_library(proj, [a6], req, engine=self.eng, type_filter="gasketed")
            self.assertEqual(len(cands), 1)
            self.assertFalse(cands[0].feasible)

    # ------------------------------------------------------------------
    # R7-02 (P0): CSV import with update_ratings=True must reject unparseable ratings cleanly
    # ------------------------------------------------------------------
    def test_r7_02_csv_import_rejects_unparseable_ratings_without_disk_change(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "plates.json"
            lib = PlateLibrary(lib_path)
            lib.load()
            lib.upsert(_make_a6_entry(P_design_MPa=1.6, n_min=30, n_max=60))
            before_bytes = lib_path.read_bytes()

            for bad_val in ("1.6MPa", "bad"):
                csv_path = Path(td) / f"bad_{bad_val}.csv"
                csv_path.write_text(
                    f"name,exchanger_type,L_p,W_p,P_design_MPa\nA6,gasketed,526,246,{bad_val}\n",
                    encoding="utf-8",
                )
                with self.assertRaises(ValueError):
                    lib.import_csv(csv_path, update_ratings=True)
                self.assertEqual(lib_path.read_bytes(), before_bytes)

            lib_reload = PlateLibrary(lib_path)
            lib_reload.load()
            a6 = _find_entry(lib_reload, "A6", "gasketed")
            assert a6 is not None
            self.assertAlmostEqual(a6.P_design_MPa, 1.6, places=6)

            # 50 plates, 2200 kPa still rejected
            proj = make_template_project("glycol_chiller")
            proj.solver.property_backend = "coolprop"
            proj.solver.n_segments = 16
            proj.assembly.exchanger_type = "gasketed"
            proj.assembly.P_design_MPa = 3.0
            proj.operating.hot.P_in_kPa = 2200.0
            proj.operating.cold.P_in_kPa = 2200.0
            req = SizingRequest(target_mode="Q_kW", target_value=50.0, safety_margin_pct=0.0, n_min=50, n_max=50, n_step=2, enforce_dp_limit=False)
            cands = screen_plate_library(proj, [a6], req, engine=self.eng, type_filter="gasketed")
            self.assertFalse(cands[0].feasible)

    # ------------------------------------------------------------------
    # R7-03 (P1): Single-plate sizing (core + Web) & library screening share approved n_min/n_max
    # ------------------------------------------------------------------
    def test_r7_03_single_plate_and_library_enforce_same_approved_ratings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "plates.json"
            lib = PlateLibrary(lib_path)
            lib.load()
            a6 = _make_a6_entry(P_design_MPa=1.6, n_min=30, n_max=60, calibrated=False)
            lib.upsert(a6)

            # Load library entry via real Qt StructurePanel -> collect project
            sp = StructurePanel()
            sp.apply_library_entry(a6, from_library=True)
            proj = make_template_project("glycol_chiller")
            proj.solver.property_backend = "coolprop"
            proj.solver.n_segments = 16
            proj.plate = sp.get_plate()
            proj.assembly = sp.get_assembly()
            sp.close()

            self.assertEqual(proj.assembly.library_source_plate, "gasketed:A6")
            self.assertEqual((proj.assembly.library_n_min, proj.assembly.library_n_max), (30, 60))

            with patch.object(web_server, "PlateLibrary", lambda: PlateLibrary(lib_path)):
                client = TestClient(web_server.create_app())
                for n_fixed in (20, 62):
                    req = SizingRequest(
                        target_mode="Q_kW", target_value=5.0, safety_margin_pct=0.0,
                        n_min=n_fixed, n_max=n_fixed, n_step=2, enforce_dp_limit=False,
                    )
                    c_single = size_single_plate(proj, req, engine=self.eng)
                    c_lib = screen_plate_library(proj, [a6], req, engine=self.eng, type_filter="gasketed")[0]
                    self.assertFalse(c_single.feasible, msg=f"Single plate must reject out-of-range N={n_fixed}")
                    self.assertEqual(c_single.status, "片数区间不相交")
                    self.assertFalse(c_lib.feasible)
                    self.assertEqual(c_lib.status, "片数区间不相交")

                    resp = client.post(
                        "/api/sizing",
                        json={
                            "project": proj.to_dict(),
                            "mode": "single",
                            "target_mode": "Q_kW",
                            "target_value": 5.0,
                            "safety_margin_pct": 0.0,
                            "n_min": n_fixed,
                            "n_max": n_fixed,
                            "n_step": 2,
                            "enforce_dp_limit": False,
                        },
                    )
                    self.assertEqual(resp.status_code, 200, resp.text)
                    w_cand = resp.json()["candidates"][0]
                    self.assertFalse(w_cand["feasible"])
                    self.assertEqual(w_cand["status"], "片数区间不相交")

            # Customizing geometry breaks library binding and restores free design exploration
            proj_custom = copy.deepcopy(proj)
            proj_custom.plate.L_p = 540.0
            c_custom = size_single_plate(
                proj_custom,
                SizingRequest(target_mode="Q_kW", target_value=5.0, safety_margin_pct=0.0, n_min=20, n_max=20, n_step=2, enforce_dp_limit=False),
                engine=self.eng,
            )
            self.assertTrue(c_custom.feasible)

    # ------------------------------------------------------------------
    # R7-04 (P2): Inverted n_min > n_max or non-positive P_design_MPa rejected before disk commit
    # ------------------------------------------------------------------
    def test_r7_04_inverted_or_invalid_ratings_rejected_by_web_and_csv(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "plates.json"
            lib = PlateLibrary(lib_path)
            lib.load()
            a6 = _make_a6_entry(P_design_MPa=1.6, n_min=30, n_max=60)
            lib.upsert(a6)
            before_bytes = lib_path.read_bytes()

            with patch.object(web_server, "PlateLibrary", lambda: PlateLibrary(lib_path)):
                client = TestClient(web_server.create_app())
                # Web POST /api/plates/upsert with inverted 65-30
                r_inv = client.post(
                    "/api/plates/upsert",
                    json={
                        "plate": a6.plate.to_dict(),
                        "exchanger_type": "gasketed",
                        "P_design_MPa": 1.6,
                        "n_min": 65,
                        "n_max": 30,
                        "update_ratings": True,
                    },
                )
                self.assertEqual(r_inv.status_code, 400, r_inv.text)
                self.assertEqual(lib_path.read_bytes(), before_bytes)

            # CSV import with inverted 65-30 and non-positive pressure
            csv_inv = Path(td) / "inv.csv"
            csv_inv.write_text(
                "name,exchanger_type,L_p,W_p,n_min,n_max,P_design_MPa\nA6,gasketed,526,246,65,30,1.6\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                lib.import_csv(csv_inv, update_ratings=True)
            self.assertEqual(lib_path.read_bytes(), before_bytes)

            csv_neg = Path(td) / "neg_p.csv"
            csv_neg.write_text(
                "name,exchanger_type,L_p,W_p,P_design_MPa\nA6,gasketed,526,246,-0.5\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                lib.import_csv(csv_neg, update_ratings=True)
            self.assertEqual(lib_path.read_bytes(), before_bytes)

    # ------------------------------------------------------------------
    # R7-05 (P1): 4-column sparse CSV incremental merge preserves omitted geometry
    # ------------------------------------------------------------------
    def test_r7_05_sparse_csv_incremental_merge_preserves_omitted_geometry(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "plates.json"
            lib = PlateLibrary(lib_path)
            lib.load()
            a6 = _make_a6_entry(P_design_MPa=1.6, n_min=30, n_max=60, calibrated=True)
            lib.upsert(a6)

            proj_before = make_template_project("glycol_chiller")
            proj_before.solver.property_backend = "coolprop"
            proj_before.solver.n_segments = 16
            proj_before.plate = copy.deepcopy(a6.plate)
            q_before = solve_project(proj_before, self.eng).Q_total_kW

            csv_4col = Path(td) / "sparse4.csv"
            csv_4col.write_text("name,exchanger_type,L_p,W_p\nA6,gasketed,526,246\n", encoding="utf-8")
            n_imp = lib.import_csv(csv_4col)
            self.assertEqual(n_imp, 1)

            a6_after = _find_entry(lib, "A6", "gasketed")
            assert a6_after is not None
            self.assertAlmostEqual(a6_after.plate.beta, 61.0, places=6)
            self.assertAlmostEqual(a6_after.plate.D_port, 49.0, places=6)
            self.assertAlmostEqual(a6_after.plate.b_press, 2.7, places=6)
            self.assertAlmostEqual(a6_after.P_design_MPa, 1.6, places=6)
            self.assertEqual((a6_after.n_min, a6_after.n_max), (30, 60))

            proj_after = copy.deepcopy(proj_before)
            proj_after.plate = copy.deepcopy(a6_after.plate)
            q_after = solve_project(proj_after, self.eng).Q_total_kW
            self.assertAlmostEqual(q_after, q_before, delta=1e-6)

    # ------------------------------------------------------------------
    # R7-06 (P1): Unified inlet measurement location (nozzle / post_distributor / first_cell_face)
    # ------------------------------------------------------------------
    def test_r7_06_unified_inlet_state_locations_and_saturation_rejection(self) -> None:
        # 1) Exact saturation temperature at nozzle pressure 1000 kPa must STILL reject even with dP_dist = 25 or 100 kPa
        sat_1000 = self.eng.saturation_P("R134a", 1000.0)
        t_sat = 0.5 * (sat_1000.T_bub_C + sat_1000.T_dew_C)
        for dp_d in (0.0, 25.0, 100.0):
            p_sat = make_template_project("condenser")
            p_sat.solver.property_backend = "coolprop"
            p_sat.solver.n_segments = 16
            p_sat.operating.hot.fluid_id = "R134a"
            p_sat.operating.hot.P_in_kPa = 1000.0
            p_sat.operating.hot.T_in_C = t_sat
            p_sat.operating.hot.use_inlet_quality = False
            p_sat.operating.hot.dP_distributor_kPa = dp_d
            p_sat.operating.hot.inlet_state_location = "nozzle"
            with self.assertRaises(ValueError, msg=f"Must reject saturation ambiguity at nozzle for dP_dist={dp_d}"):
                solve_project(p_sat, self.eng)

        # 2) R410A x_in=0.22, P_in=853 kPa, dP_dist=25 kPa -> compare nozzle vs post_distributor
        p_noz = make_template_project("evaporator")
        p_noz.solver.property_backend = "coolprop"
        p_noz.solver.n_segments = 20
        p_noz.operating.cold.dP_distributor_kPa = 25.0
        p_noz.operating.cold.inlet_state_location = "nozzle"
        r_noz = solve_project(p_noz, self.eng)
        st_pq_853 = self.eng.state_PQ("R410A", 853.0, 0.22)
        self.assertAlmostEqual(r_noz.h_cold_in_J_kg, st_pq_853.h, delta=1.0)
        self.assertAlmostEqual(r_noz.h_cold_channel_in_J_kg, st_pq_853.h, delta=1.0)
        self.assertAlmostEqual(r_noz.h_cold_first_cell_in_J_kg, st_pq_853.h, delta=1.0)
        self.assertAlmostEqual(r_noz.x_cold_in, 0.22, delta=1e-4)
        self.assertGreater(r_noz.x_cold_channel_in, 0.224)

        p_post = copy.deepcopy(p_noz)
        p_post.operating.cold.inlet_state_location = "post_distributor"
        r_post = solve_project(p_post, self.eng)
        st_pq_828 = self.eng.state_PQ("R410A", 828.0, 0.22)
        self.assertAlmostEqual(r_post.h_cold_in_J_kg, st_pq_828.h, delta=1.0)
        self.assertAlmostEqual(r_post.x_cold_channel_in, 0.22, delta=1e-4)

        # 3) K = [5, 5, 0, 0, 0] at 0.72 kg/s (matching R7-06 ports probe): first_cell_in reflects inlet port + distribution loss
        p_k = make_template_project("evaporator")
        p_k.solver.property_backend = "coolprop"
        p_k.solver.n_segments = 20
        p_k.operating.cold.flow_value = 0.72
        p_k.operating.cold.dP_distributor_kPa = 0.0
        p_k.operating.cold.local_loss_k = [5.0, 5.0, 0.0, 0.0, 0.0]
        p_k.operating.cold.inlet_state_location = "first_cell_face"
        r_k = solve_project(p_k, self.eng)
        self.assertAlmostEqual(r_k.P_cold_channel_in_kPa, 853.0, places=3)
        self.assertLess(r_k.P_cold_first_cell_in_kPa, 850.0)
        self.assertAlmostEqual(r_k.x_cold_first_cell_in, 0.22, delta=2e-4)
        self.assertAlmostEqual(r_k.h_cold_first_cell_in_J_kg, r_k.h_cold_in_J_kg, delta=1.0)

        # Summary CSV exports inlet_state_location and first_cell_inlet 5-tuple
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "summary_r7_06.csv"
            export_result_summary_csv(p_k, r_k, fp)
            with fp.open(encoding="utf-8-sig") as f:
                rows = {(row[0], row[1]): row[2] for row in list(csv.reader(f))[1:]}
            self.assertEqual(rows[("cold_inlet", "inlet_state_location")], "first_cell_face")
            for key in ("P_first_cell_in_kPa", "T_first_cell_in_C", "h_first_cell_in_J_kg", "x_first_cell_in", "phase_first_cell_in"):
                self.assertIn(("cold_first_cell_inlet", key), rows)

    # ------------------------------------------------------------------
    # R7-07 (P2): Low-dP boundary sensitivity guard works at 12, 48, and 120 segs + zero-margin T_hot_out
    # ------------------------------------------------------------------
    def test_r7_07_low_dp_boundary_refines_across_12_48_120_and_zero_margin_temp(self) -> None:
        base = make_template_project("glycol_chiller")
        base.solver.property_backend = "coolprop"
        base.assembly.n_total = 50

        # Compute exact midpoints between 48/120 segs (Q) and 12/120 segs (T_hot_out)
        p12 = copy.deepcopy(base); p12.solver.n_segments = 12
        p48 = copy.deepcopy(base); p48.solver.n_segments = 48
        p120 = copy.deepcopy(base); p120.solver.n_segments = 120
        r12 = solve_project(p12, self.eng)
        r48 = solve_project(p48, self.eng)
        r120 = solve_project(p120, self.eng)

        q_mid = 0.5 * (r48.Q_total_kW + r120.Q_total_kW)
        t_mid = 0.5 * (r12.T_hot_out_C + r120.T_hot_out_C)

        for nseg in (12, 48, 120):
            p = copy.deepcopy(base)
            p.solver.n_segments = nseg
            c_q = size_single_plate(
                p,
                SizingRequest(target_mode="Q_kW", target_value=q_mid, safety_margin_pct=0.0, n_min=50, n_max=50, n_step=2, strict_minimum=True),
                engine=self.eng,
            )
            self.assertFalse(c_q.feasible, msg=f"Q_mid must be rejected consistently at nseg={nseg}")

            c_t = size_single_plate(
                p,
                SizingRequest(target_mode="T_hot_out", target_value=t_mid, safety_margin_pct=0.0, n_min=50, n_max=50, n_step=2, strict_minimum=True),
                engine=self.eng,
            )
            self.assertFalse(c_t.feasible, msg=f"T_hot_out mid must be rejected consistently at nseg={nseg}")

        # fixed_mesh=True isolates same-grid regression without adaptive refinement
        c_fixed = size_single_plate(
            p12,
            SizingRequest(target_mode="T_hot_out", target_value=t_mid, safety_margin_pct=0.0, n_min=50, n_max=50, n_step=2, strict_minimum=True, fixed_mesh=True),
            engine=self.eng,
        )
        self.assertEqual(c_fixed.actual_n_segments, 12)
        self.assertTrue(c_fixed.feasible)

    # ------------------------------------------------------------------
    # R7-08 (P1) & R7-09 (P3): Qt SizingPanel dryout/NaN formatting & summary CSV dryout/warnings
    # ------------------------------------------------------------------
    def test_r7_08_and_r7_09_qt_sizing_panel_dryout_nan_and_summary_csv(self) -> None:
        # R7-08: dryout case (40 plates, 5 kW, 0.1 kg/s R410A)
        p_dry = make_template_project("evaporator")
        p_dry.solver.property_backend = "coolprop"
        p_dry.solver.n_segments = 20
        p_dry.assembly.n_total = 40
        p_dry.operating.cold.flow_value = 0.1
        c_dry = size_single_plate(
            p_dry,
            SizingRequest(target_mode="Q_kW", target_value=5.0, safety_margin_pct=0.0, n_min=40, n_max=40, n_step=2, enforce_dp_limit=False),
            engine=self.eng,
        )
        self.assertTrue(c_dry.feasible)
        self.assertTrue(c_dry.dryout_risk)

        with tempfile.TemporaryDirectory() as td_lib:
            lib_tmp = PlateLibrary(Path(td_lib) / "lib.json")
            lib_tmp.load()
            panel = SizingPanel(get_project=lambda: p_dry, get_engine=lambda: self.eng, library=lib_tmp)
        panel._populate([c_dry])
        status_item = panel.tbl.item(0, 0)
        assert status_item is not None
        self.assertIn("干涸", status_item.text())
        for col in range(12):
            cell = panel.tbl.item(0, col)
            assert cell is not None
            self.assertIn("干涸", cell.toolTip(), msg=f"Column {col} missing dryout tooltip")

        # Summary CSV must contain dryout_risk and warnings
        assert c_dry.result is not None
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "dryout_summary.csv"
            export_result_summary_csv(p_dry, c_dry.result, fp)
            with fp.open(encoding="utf-8-sig") as f:
                rows = {(row[0], row[1]): row[2] for row in list(csv.reader(f))[1:]}
            self.assertEqual(rows[("status", "dryout_risk_cold")], "True")
            self.assertEqual(rows[("status", "dryout_risk")], "True")
            self.assertTrue(bool(rows[("status", "dryout_note_cold")]))
            self.assertGreaterEqual(int(rows[("status", "warning_count")]), 1)
            self.assertIn("干涸", rows[("status", "warnings")])

        # R7-09: invalid outlet saturation temperature target -> NO "nan" in Qt panel
        p_sat = make_template_project("condenser")
        p_sat.solver.property_backend = "coolprop"
        p_sat.solver.n_segments = 16
        p_sat.operating.hot.fluid_id = "R134a"
        p_sat.operating.hot.P_in_kPa = 1000.0
        p_sat.operating.hot.T_in_C = 55.0
        p_sat.operating.hot.use_inlet_quality = False
        r_ref = solve_project(p_sat, self.eng)
        sat_out = self.eng.saturation_P("R134a", r_ref.P_hot_out_kPa)
        t_sat_out = 0.5 * (sat_out.T_bub_C + sat_out.T_dew_C)
        c_nan = size_single_plate(
            p_sat,
            SizingRequest(target_mode="T_hot_out", target_value=t_sat_out, safety_margin_pct=0.0, n_min=p_sat.assembly.n_total, n_max=p_sat.assembly.n_total, n_step=2, enforce_dp_limit=False),
            engine=self.eng,
        )
        self.assertFalse(c_nan.feasible)
        self.assertFalse(c_nan.target_valid)

        panel._populate([c_nan])
        self.assertNotIn("nan", panel.lbl_summary.text().lower())
        for col in range(12):
            cell = panel.tbl.item(0, col)
            assert cell is not None
            self.assertNotIn("nan", cell.text().lower(), msg=f"Column {col} printed NaN: {cell.text()}")
        panel.close()

    # ------------------------------------------------------------------
    # R7-11 (P1): Amalfi2016DP uses Darcy f_D = 4 * f_F with D_h = 2b/Phi and emits caveat warning
    # ------------------------------------------------------------------
    def test_r7_11_amalfi_dp_darcy_4f_factor_and_unverified_warning(self) -> None:
        p = make_template_project("evaporator")
        p.solver.property_backend = "coolprop"
        p.solver.n_segments = 40
        p.solver.tp_dp_corr = "Amalfi2016DP"
        p.operating.cold.fluid_id = "R1234ze(E)"
        p.operating.cold.P_in_kPa = 300.0
        sat = self.eng.saturation_P("R1234ze(E)", 300.0)
        cg = p.plate.cold_channel
        D_h = cg.De_mm * 1e-3
        G = 50.0

        # Independent hand calculation of Amalfi Part 2 Eq. (7)-(8) with f_D = 4 * f_F
        beta_star = max(0.30, min(1.05, cg.beta / 70.0))
        C_tp = 2.125 * (beta_star ** 9.993) + 0.955
        Bd = (sat.rho_l - sat.rho_g) * 9.81 * D_h * D_h / sat.sigma
        rho_ratio = sat.rho_l / sat.rho_g
        for x in (0.1, 0.5, 0.9):
            rho_h = 1.0 / (x / sat.rho_g + (1.0 - x) / sat.rho_l)
            We_m = (G * G * D_h) / (rho_h * sat.sigma)
            f_fanning = 15.698 * C_tp * (We_m ** (-0.475)) * (Bd ** 0.255) * (rho_ratio ** (-0.571))
            expected_grad_kPa_m = (4.0 * f_fanning) * (G * G / (2.0 * rho_h * D_h)) / 1000.0

            phi_lo2, f_lo = eval_two_phase_dp_multiplier("Amalfi2016DP", p.plate, sat, G, x, p.solver)
            actual_grad_kPa_m = phi_lo2 * f_lo * (G * G / (2.0 * sat.rho_l * D_h)) / 1000.0
            self.assertAlmostEqual(actual_grad_kPa_m, expected_grad_kPa_m, delta=0.05)

        res = solve_project(p, self.eng)
        self.assertTrue(res.converged)
        self.assertGreater(res.dp_cold.friction_kPa, 6.0)
        self.assertTrue(any("Amalfi2016DP" in w and "复核" in w for w in res.warnings))

    # ------------------------------------------------------------------
    # R7-12 (P2): Web 3D single plate responds to all geometric inputs & preserves exact ridge angle
    # ------------------------------------------------------------------
    def test_r7_12_web_3d_single_plate_true_mm_geometry_and_ridge_angle(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = r"""
import { PHEViewer } from './src/openphe/web/static/viewer3d.js';
function draw(changes={}, view={yaw:-0.62, pitch:0.38}) {
  const v = Object.create(PHEViewer.prototype), faces=[];
  Object.assign(v,{w:900,h:700,zoom:1,yaw:view.yaw,pitch:view.pitch,colorMode:'structure',
    hudEl:{},project:{plate:{L_p:526,W_p:246,b_press:2,pitch:7.5,beta:60,D_port:54,...changes}}});
  v._drawPoly=(pts,...style)=>faces.push([pts.map(p=>[p.x,p.y]),...style]);
  v._renderPlate3D();
  return {faces,hud:v.hudEl.textContent};
}
const pairs = [
  [{pitch:6},{pitch:12}],
  [{D_port:40},{D_port:80}],
  [{b_press:3.5},{b_press:4.5}],
  [{b_press:2},{b_press:3}],
  [{beta:30},{beta:60}],
  [{W_p:150},{W_p:160}],
];
const summary = [];
for (const [a,b] of pairs) {
  const A = draw(a), B = draw(b);
  const diff = A.faces.filter((f,i)=>JSON.stringify(f)!==JSON.stringify(B.faces[i])).length;
  summary.push({a, b, lenA: A.faces.length, lenB: B.faces.length, diff, hudChanged: A.hud !== B.hud});
}
const p40 = draw({D_port:40}, {yaw:0, pitch:0}).faces.slice(-4)[0][0];
const p80 = draw({D_port:80}, {yaw:0, pitch:0}).faces.slice(-4)[0][0];
const spanX = (pts) => Math.max(...pts.map(p=>p[0])) - Math.min(...pts.map(p=>p[0]));
const portRatio = spanX(p80) / spanX(p40);
const v = Object.create(PHEViewer.prototype);
const angles = {};
for (const deg of [30, 45, 60]) {
  const geom = {L_mm:526, W_mm:246, b_press_mm:2.0, pitch_mm:7.5, betaRad:deg*Math.PI/180, w_edge_mm:3.5, r_port_mm:27, py_mm:210};
  const eps = 1e-3;
  const gx = (v._plateSurfaceHeightMm(40+eps, 10, geom) - v._plateSurfaceHeightMm(40-eps, 10, geom)) / (2*eps);
  const gy = (v._plateSurfaceHeightMm(40, 10+eps, geom) - v._plateSurfaceHeightMm(40, 10-eps, geom)) / (2*eps);
  angles[deg] = Math.atan2(Math.abs(gy), Math.abs(gx)) * 180 / Math.PI;
}
console.log(JSON.stringify({summary, portRatio, angles}));
"""
        proc = subprocess.run(
            [node, "--input-type=module", "-e", script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip())
        for item in data["summary"]:
            self.assertGreater(item["diff"], 0, msg=f"3D geometry unchanged for {item}")
            self.assertTrue(item["hudChanged"], msg=f"HUD unchanged for {item}")
        self.assertAlmostEqual(data["portRatio"], 2.0, places=3)
        for deg in ("30", "45", "60"):
            self.assertAlmostEqual(data["angles"][deg], float(deg), delta=0.05)

    # ------------------------------------------------------------------
    # R7 Geometry Audit: Compressed pitch p decouples Phi & De from kb
    # ------------------------------------------------------------------
    def test_r7_geometry_comp_pitch_decoupled_from_kb(self) -> None:
        pl_100 = PlateGeometry(
            L_p=526.0, W_p=246.0, b_press=2.01, pitch=7.50, delta=0.30,
            comp_pitch_mm=2.31, kb=1.00,
        )
        pl_092 = PlateGeometry(
            L_p=526.0, W_p=246.0, b_press=2.01, pitch=7.50, delta=0.30,
            comp_pitch_mm=2.31, kb=0.92,
        )
        self.assertAlmostEqual(pl_100.hot_channel.b_mm, 2.01, places=6)
        self.assertAlmostEqual(pl_092.hot_channel.b_mm, 2.01, places=6)
        self.assertAlmostEqual(pl_100.hot_channel.Phi, pl_092.hot_channel.Phi, places=8)
        self.assertAlmostEqual(pl_100.hot_channel.De_mm, pl_092.hot_channel.De_mm, places=8)
        self.assertEqual(pl_092.hot_channel.b_source, "comp_pitch (p - delta)")

        # Summary CSV exposes b, Phi, De, and derivation sources
        proj = make_template_project("glycol_chiller")
        proj.solver.property_backend = "coolprop"
        proj.solver.n_segments = 12
        proj.plate = pl_092
        res = solve_project(proj, self.eng)
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "geom_summary.csv"
            export_result_summary_csv(proj, res, fp)
            with fp.open(encoding="utf-8-sig") as f:
                rows = {(row[0], row[1]): row[2] for row in list(csv.reader(f))[1:]}
            self.assertEqual(rows[("geometry", "b_source_hot")], "comp_pitch (p - delta)")
            self.assertAlmostEqual(float(rows[("geometry", "b_hot_mm")]), 2.01, places=4)
            self.assertAlmostEqual(float(rows[("geometry", "De_hot_mm")]), pl_100.hot_channel.De_mm, places=4)


if __name__ == "__main__":
    unittest.main()

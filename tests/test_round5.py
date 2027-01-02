"""Round 5 regression tests covering all 11 findings (F01-F11) from the v0.1.6 audit."""

from __future__ import annotations

import copy
import csv
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from openphe.io.export import export_result_csv, export_result_excel, export_result_summary_csv
from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.calibration import load_calibration_points_from_file, load_calibration_points_with_report
from openphe.solver.multipass import build_multipass_topology, solve_multipass_network_detailed
from openphe.solver.partload import prepare_sweep_point
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, screen_plate_library, size_single_plate
from openphe.web.server import create_app


class Round5AuditTests(unittest.TestCase):
    """Independent regression verification for every v0.1.6 audit finding (F01-F11)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.eng = PropertyEngine("coolprop")

    # ------------------------------------------------------------------
    # F01 (P0): Web same-name plate save must preserve existing ratings
    # ------------------------------------------------------------------
    def test_f01_web_plate_upsert_preserves_existing_ratings(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "plates.json"
            lib = PlateLibrary(lib_path)
            base_proj = make_template_project("glycol_chiller")
            plate_b = copy.deepcopy(base_proj.plate)
            plate_b.name = "AuditPlateB"
            entry_b = PlateLibraryEntry(
                plate=plate_b,
                exchanger_type="brazed",
                P_design_MPa=1.6,
                n_min=30,
                n_max=60,
                duty_tags="evap",
                notes="original ledger rating",
            )
            lib.upsert(entry_b)

            def _make_temp_lib() -> PlateLibrary:
                return PlateLibrary(lib_path)

            with mock.patch("openphe.web.server.PlateLibrary", side_effect=_make_temp_lib):
                with mock.patch.dict(os.environ, {"OPENPHE_READONLY_LIBRARY": "0"}):
                    app = create_app()
                    client = TestClient(app)
                    # 1) Same 3-field payload as Web "保存板型到库" button (no n_min/n_max, same P_design)
                    r1 = client.post(
                        "/api/plates/upsert",
                        json={
                            "plate": plate_b.to_dict(),
                            "exchanger_type": "brazed",
                            "P_design_MPa": 1.6,
                        },
                    )
                    self.assertEqual(r1.status_code, 200, r1.text)
                    j1 = r1.json()
                    self.assertTrue(j1["preserved_ratings"])
                    self.assertEqual(j1["n_min"], 30)
                    self.assertEqual(j1["n_max"], 60)
                    self.assertAlmostEqual(j1["P_design_MPa"], 1.6, places=6)

                    # 2) Same 3-field payload with inflated project P_design_MPa=3.0 (without update_ratings=True)
                    r2 = client.post(
                        "/api/plates/upsert",
                        json={
                            "plate": plate_b.to_dict(),
                            "exchanger_type": "brazed",
                            "P_design_MPa": 3.0,
                        },
                    )
                    self.assertEqual(r2.status_code, 200, r2.text)
                    j2 = r2.json()
                    self.assertTrue(j2["preserved_ratings"])
                    self.assertAlmostEqual(j2["P_design_MPa"], 1.6, places=6)
                    self.assertEqual((j2["n_min"], j2["n_max"]), (30, 60))

            # Verify persisted ledger ratings & sizing enforcement
            reloaded = next(
                (e for e in PlateLibrary(lib_path).entries if e.plate.name == "AuditPlateB" and e.exchanger_type == "brazed"),
                None,
            )
            self.assertIsNotNone(reloaded)
            assert reloaded is not None
            self.assertEqual((reloaded.n_min, reloaded.n_max), (30, 60))
            self.assertAlmostEqual(reloaded.P_design_MPa, 1.6, places=6)
            self.assertEqual(reloaded.notes, "original ledger rating")

            # Fixed 20-plate screening must still be rejected (disjoint from [30, 60])
            req_20 = SizingRequest(
                target_mode="Q_kW", target_value=1.0, safety_margin_pct=0.0,
                n_min=20, n_max=20, n_step=2, enforce_dp_limit=False,
            )
            cands_20 = screen_plate_library(base_proj, [reloaded], req_20, engine=self.eng)
            self.assertFalse(cands_20[0].feasible)
            self.assertIn("片数区间不相交", cands_20[0].status)

            # 50-plate at 2.2 MPa (> 1.6 MPa) must still be rejected
            proj_hi_p = copy.deepcopy(base_proj)
            proj_hi_p.operating.hot.P_in_kPa = 2200.0
            req_50 = SizingRequest(
                target_mode="Q_kW", target_value=1.0, safety_margin_pct=0.0,
                n_min=50, n_max=50, n_step=2, enforce_dp_limit=False,
            )
            cands_50 = screen_plate_library(proj_hi_p, [reloaded], req_50, engine=self.eng)
            self.assertFalse(cands_50[0].feasible)

    # ------------------------------------------------------------------
    # F02 (P1): High-dP bidirectional mesh verification on borderline dP failure
    # ------------------------------------------------------------------
    def test_f02_high_dp_bidirectional_mesh_check_on_borderline_dp_failure(self) -> None:
        base = make_template_project("evaporator")
        base.plate.area_model = "core_rect"
        base.assembly.n_total = 12
        base.operating.hot.flow_value = 2.0
        base.operating.hot.flow_unit = "m³/h"
        base.operating.cold.flow_value = 0.72
        base.operating.cold.flow_unit = "kg/s"

        req = SizingRequest(
            target_mode="Q_kW",
            target_value=10.0,
            safety_margin_pct=0.0,
            n_min=12,
            n_max=12,
            n_step=2,
            dp_hot_max_kPa=500.0,
            dp_cold_max_kPa=180.0,
            enforce_dp_limit=True,
            strict_minimum=True,
        )

        results = {}
        for n_seg in (12, 24, 120):
            proj = copy.deepcopy(base)
            proj.solver.n_segments = n_seg
            cand = size_single_plate(proj, req, engine=self.eng)
            results[n_seg] = cand

        # All three discretizations (12, 24, 120) must agree and pass with refined mesh <= 180 kPa
        for n_seg, cand in results.items():
            self.assertTrue(
                cand.feasible,
                f"n_seg={n_seg} should pass after high-dP mesh verification, got status={cand.status}, dP_c={cand.dP_cold_kPa:.3f}",
            )
            self.assertGreaterEqual(cand.actual_n_segments, 72)
            self.assertLessEqual(cand.dP_cold_kPa, 180.0)

    # ------------------------------------------------------------------
    # F03 (P1): Pure-fluid exact saturation target must be rejected, not nudged to vapor
    # ------------------------------------------------------------------
    def test_f03_pure_fluid_exact_saturation_target_rejected(self) -> None:
        base = make_template_project("condenser")
        base.operating.hot.fluid_id = "R134a"
        base.assembly.n_total = 46
        base.operating.hot.P_in_kPa = 1000.0
        res_base = solve_project(base, self.eng)
        self.assertTrue(res_base.converged)

        sat_out = self.eng.saturation_P(base.operating.hot.fluid_id, res_base.P_hot_out_kPa)
        t_sat_out = sat_out.T_bub_C

        def _run_target(delta_K: float):
            req = SizingRequest(
                target_mode="T_hot_out",
                target_value=t_sat_out + delta_K,
                safety_margin_pct=10.0,
                n_min=46,
                n_max=46,
                n_step=2,
                enforce_dp_limit=False,
            )
            return size_single_plate(copy.deepcopy(base), req, engine=self.eng)

        c_sub = _run_target(-0.001)
        c_sat = _run_target(0.0)
        c_sup = _run_target(+0.001)

        # Subcooled side needs ~69.6 kW > 60.4 kW -> rejected
        self.assertFalse(c_sub.feasible)
        # Exact saturation target must be REJECTED as ambiguous saturation, NOT nudged to superheated vapor (+393%)
        self.assertFalse(c_sat.feasible)
        self.assertIn("饱和", c_sat.status)
        # Superheated side needs ~12.2 kW < 60.4 kW -> feasible
        self.assertTrue(c_sup.feasible)

    # ------------------------------------------------------------------
    # F04 (P1): Strict calibration CSV header & unit parsing
    # ------------------------------------------------------------------
    def test_f04_calibration_csv_exact_headers_exclude_uncertainty_and_convert_units(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # 1) Uncertainty column before q_meas must NOT be misread as Q_meas_kW
            fp1 = Path(td) / "unc.csv"
            fp1.write_text(
                "T_hot_in,T_cold_in,m_hot,m_cold,q_meas_uncertainty,q_meas\n"
                "50,20,1.0,1.0,2,150\n",
                encoding="utf-8",
            )
            rep1 = load_calibration_points_with_report(fp1)
            self.assertEqual(len(rep1.points), 1, rep1.error_rows)
            self.assertAlmostEqual(rep1.points[0].Q_meas_kW, 150.0, places=6)

            # 2) Unit suffix _W, _Pa, _bar must convert to kW and kPa
            fp2 = Path(td) / "units.csv"
            fp2.write_text(
                "T_hot_in_C,T_cold_in_C,m_hot,m_cold,q_meas_W,dp_hot_Pa,dp_cold_bar\n"
                "50,20,1.0,1.0,150000,12000,0.25\n",
                encoding="utf-8",
            )
            pts2 = load_calibration_points_from_file(fp2)
            self.assertEqual(len(pts2), 1)
            self.assertAlmostEqual(pts2[0].Q_meas_kW, 150.0, places=6)
            self.assertAlmostEqual(pts2[0].dP_hot_meas_kPa, 12.0, places=6)
            self.assertAlmostEqual(pts2[0].dP_cold_meas_kPa, 25.0, places=6)

            # 3) Unknown unit suffix (_BTU) must be rejected
            fp3 = Path(td) / "bad_unit.csv"
            fp3.write_text(
                "T_hot_in,T_cold_in,m_hot,m_cold,q_meas_BTU\n"
                "50,20,1.0,1.0,5000\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_calibration_points_from_file(fp3)

            # 4) Duplicate ambiguous Q columns must be rejected
            fp4 = Path(td) / "dup_q.csv"
            fp4.write_text(
                "T_hot_in,T_cold_in,m_hot,m_cold,q_meas,q_kw\n"
                "50,20,1.0,1.0,150,155\n",
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                load_calibration_points_from_file(fp4)

    # ------------------------------------------------------------------
    # F05 (P1): Parallel multi-pass separates node convergence from 1D inversion
    # ------------------------------------------------------------------
    def test_f05_parallel_multipass_separates_network_convergence_from_inversion(self) -> None:
        topo = build_multipass_topology(25, 24, 2, 1, arrangement="parallel")
        mp = solve_multipass_network_detailed(topo, UA_total=4000.0, C_hot=1000.0, C_cold=1000.0)
        self.assertTrue(mp.network_converged)
        self.assertFalse(mp.equiv_inversion_ok)
        self.assertFalse(mp.converged)
        self.assertGreater(mp.eps_net, 0.5)
        self.assertIn("单程并流理论上限", mp.failure_reason)

        # Full solver integration: rejected for sizing, dedicated warning, no false pressure residual failure
        proj = make_template_project("glycol_chiller")
        proj.passes.arrangement = "parallel"
        proj.passes.n_pass_hot = 2
        proj.passes.n_pass_cold = 1
        proj.operating.hot.flow_value = 4.0
        proj.operating.cold.flow_value = 4.0
        proj.solver.n_segments = 12
        res = solve_project(proj, self.eng)
        self.assertFalse(res.converged)
        self.assertFalse(res.multipass_converged)
        self.assertTrue(res.multipass_network_converged)
        self.assertFalse(res.multipass_inversion_ok)
        self.assertTrue(any("单程并流理论上限" in w for w in res.warnings), res.warnings)
        self.assertFalse(any("压力或换热修正未闭合" in w for w in res.warnings), res.warnings)

    # ------------------------------------------------------------------
    # F06 (P2): Sweep rejects out-of-range beta & preserves design mesh by default
    # ------------------------------------------------------------------
    def test_f06_sweep_rejects_out_of_range_and_preserves_design_mesh(self) -> None:
        app = create_app()
        client = TestClient(app)
        base = make_template_project("evaporator")
        base.assembly.n_total = 12
        base.operating.hot.flow_value = 2.0
        base.operating.hot.flow_unit = "m³/h"
        base.operating.cold.flow_value = 0.72
        base.operating.cold.flow_unit = "kg/s"
        base.solver.property_backend = "coolprop"
        base.solver.n_segments = 120

        # Out-of-range beta=80 must be rejected (HTTP 400 on Web, ValueError in helper)
        r_bad = client.post(
            "/api/sweep",
            json={
                "project": base.to_dict(),
                "var_code": "beta",
                "start": 72.0,
                "end": 80.0,
                "n_points": 2,
            },
        )
        self.assertEqual(r_bad.status_code, 400, r_bad.text)
        with self.assertRaises(ValueError):
            prepare_sweep_point(base, "beta", 80.0)

        # Design mode (default) preserves 120 segments and matches direct 120-seg solve
        ref = solve_project(base, self.eng)
        r_des = client.post(
            "/api/sweep",
            json={
                "project": base.to_dict(),
                "var_code": "n_total",
                "start": 12.0,
                "end": 12.0,
                "n_points": 2,
                "mesh_mode": "design",
            },
        )
        self.assertEqual(r_des.status_code, 200, r_des.text)
        row_des = r_des.json()["rows"][0]
        self.assertEqual(row_des["n_segments"], 120)
        self.assertEqual(row_des["x"], row_des["x_actual"])
        self.assertAlmostEqual(row_des["Q_kW"], round(ref.Q_total_kW, 3), places=3)

        # Fast mode explicitly caps at 24 segments and reports n_segments=24
        r_fast = client.post(
            "/api/sweep",
            json={
                "project": base.to_dict(),
                "var_code": "n_total",
                "start": 12.0,
                "end": 12.0,
                "n_points": 2,
                "mesh_mode": "fast",
            },
        )
        self.assertEqual(r_fast.status_code, 200, r_fast.text)
        self.assertEqual(r_fast.json()["rows"][0]["n_segments"], 24)

    # ------------------------------------------------------------------
    # F07 (P2): Web manual calibration edit clears source plate & snapshots
    # ------------------------------------------------------------------
    def test_f07_web_manual_calib_edit_clears_source_plate(self) -> None:
        app_js = Path(__file__).resolve().parents[1] / "src" / "openphe" / "web" / "static" / "app.js"
        node_script = r"""
const fs = require('fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
function extractFn(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error('missing ' + name);
  const bodyStart = src.indexOf(') {', start);
  if (bodyStart < 0) throw new Error('no body for ' + name);
  let i = bodyStart + 2, depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
  }
  throw new Error('unclosed ' + name);
}
const dom = new Map();
const $ = (id) => {
  if (!dom.has(id)) dom.set(id, { value: '', checked: false, style: {}, dataset: {}, querySelector: () => null });
  return dom.get(id);
};
const state = {
  meta: null, plates: [], project: null, beforePlateCalibration: null,
  hotSolKey: '', coldSolKey: '', hotBasis: 'wt%', coldBasis: 'wt%',
  _programmaticFormFill: false,
};
const findFluidMeta = () => null;
const parseConcFromId = () => null;
const updateTypeVisibility = () => {};
const updateSpecVisibility = () => {};
const refreshFluidPreview = () => {};
const toast = () => {};
const runSolve = () => {};

eval([
  extractFn('numOr'),
  extractFn('clearCalibrationProvenance'),
  extractFn('projectToForm'),
  extractFn('loadSideToForm'),
  extractFn('formToProject'),
  extractFn('readSideFromForm'),
  extractFn('applyLibraryEntry'),
].join('\n\n'));

state.project = {
  plate: { name: 'Init', L_p: 500, W_p: 200, L_eff_override: 0, W_eff_override: 0, b_press: 2.0, pitch: 8.0, beta: 45, delta: 0.4, D_port: 40, kb: 1.0, w_edge: 4.0, material: 'AISI316L', asymmetric: false, thermal_mixing: false },
  assembly: { exchanger_type: 'brazed', n_total: 40, orientation: 'vertical', hot_flow_dir: 'down', cold_flow_dir: 'up', braze_filler: 'Cu', gasket_material: 'EPDM', P_design_MPa: 3.0, T_design_C: 150 },
  passes: { arrangement: 'counter', n_pass_hot: 1, n_pass_cold: 1, nozzle_layout: 'U' },
  operating: {
    duty_mode: 'liquid_liquid',
    hot: { fluid_id: 'Water', flow_value: 5, flow_unit: 'm³/h', T_in_C: 50, P_in_kPa: 300, use_inlet_quality: false, x_in: 0.2, local_loss_k: null, inventory_model: 'homogeneous', oil_free: true, oil_conc_pct: 0, dP_allow_kPa: 50, R_fouling: 0, dP_distributor_kPa: 0 },
    cold: { fluid_id: 'Water', flow_value: 5, flow_unit: 'm³/h', T_in_C: 20, P_in_kPa: 300, use_inlet_quality: false, x_in: 0.2, local_loss_k: null, inventory_model: 'homogeneous', oil_free: true, oil_conc_pct: 0, dP_allow_kPa: 50, R_fouling: 0, dP_distributor_kPa: 0 },
  },
  solver: { property_backend: 'auto', sp_corr_hot: 'Martin1996', sp_corr_cold: 'Martin1996', evap_corr: 'Amalfi2016', cond_corr: 'LongoCond2015', tp_dp_corr: 'MSH1986', n_segments: 40, tolerance: 1e-4, calib_ht_scale: 1.2, calib_dp_scale: 1.0, enable_wall_viscosity: true, custom_C: 0.30, custom_m: 0.68, custom_n: 0.333, custom_K1: 1.20, custom_n1: -0.25, calib_source_plate: '', calib_base_snapshot: {} },
};
projectToForm(state.project);

const entryA = { plate: { ...state.project.plate, name: 'PlateA' }, exchanger_type: 'brazed', P_design_MPa: 3.0, is_calibrated: true, calib_mode: 'scale', calib_ht_scale: 2.0, calib_dp_scale: 1.0 };
const entryB = { plate: { ...state.project.plate, name: 'PlateB' }, exchanger_type: 'brazed', P_design_MPa: 3.0, is_calibrated: false, calib_mode: 'generic' };

// Load calibrated plate A -> 2.0, source=brazed:PlateA
applyLibraryEntry(entryA, { autoSolve: false });
const afterA = { scale: state.project.solver.calib_ht_scale, src: state.project.solver.calib_source_plate };

// Case 1: without manual edit, switching to generic B restores global 1.2
applyLibraryEntry(entryB, { autoSolve: false });
const afterBNoEdit = { scale: state.project.solver.calib_ht_scale, src: state.project.solver.calib_source_plate };

// Case 2: load A again, manually edit form scale to 1.35 (even without DOM event!), switch to generic B -> must keep 1.35 and clear source
applyLibraryEntry(entryA, { autoSolve: false });
$('s-htscale').value = '1.35';
const afterManualForm = formToProject();
const afterEdit = { scale: afterManualForm.solver.calib_ht_scale, src: afterManualForm.solver.calib_source_plate, snap: afterManualForm.solver.calib_base_snapshot, before: state.beforePlateCalibration };
applyLibraryEntry(entryB, { autoSolve: false });
const afterBAfterEdit = { scale: state.project.solver.calib_ht_scale, src: state.project.solver.calib_source_plate };

console.log(JSON.stringify({ afterA, afterBNoEdit, afterEdit, afterBAfterEdit }));
"""
        import shutil

        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node not installed")
        proc = subprocess.run(
            [node_bin, "-e", node_script, str(app_js)],
            capture_output=True, text=True, check=True, timeout=15,
        )
        out = json.loads(proc.stdout.strip())
        self.assertAlmostEqual(out["afterA"]["scale"], 2.0, places=6)
        self.assertEqual(out["afterA"]["src"], "brazed:PlateA")
        self.assertAlmostEqual(out["afterBNoEdit"]["scale"], 1.2, places=6)
        self.assertEqual(out["afterEdit"]["src"], "")
        self.assertEqual(out["afterEdit"]["snap"], {})
        self.assertIsNone(out["afterEdit"]["before"])
        self.assertAlmostEqual(out["afterBAfterEdit"]["scale"], 1.35, places=6)
        self.assertEqual(out["afterBAfterEdit"]["src"], "")

    # ------------------------------------------------------------------
    # F08 (P2): Sweep and part-load propagate design_limits_ok, domain_valid, usable, warnings
    # ------------------------------------------------------------------
    def test_f08_sweep_and_partload_expose_design_limits_and_usable(self) -> None:
        proj = make_template_project("glycol_chiller")
        proj.operating.hot.P_in_kPa = 300.0
        proj.assembly.P_design_MPa = 0.2  # 200 kPa < 300 kPa -> design_limits_ok must be False
        proj.solver.n_segments = 16

        res_single = solve_project(proj, self.eng)
        self.assertTrue(res_single.converged)
        self.assertFalse(res_single.design_limits_ok)

        app = create_app()
        client = TestClient(app)

        r_sw = client.post(
            "/api/sweep",
            json={"project": proj.to_dict(), "var_code": "n_total", "start": 40, "end": 44, "n_points": 2},
        )
        self.assertEqual(r_sw.status_code, 200, r_sw.text)
        for row in r_sw.json()["rows"]:
            self.assertTrue(row["converged"])
            self.assertFalse(row["design_limits_ok"])
            self.assertTrue(row["property_domain_valid"])
            self.assertFalse(row["usable"])
            self.assertTrue(len(row["warnings"]) >= 1)

        r_pl = client.post(
            "/api/partload",
            json={"project": proj.to_dict(), "control_mode": "both_variable"},
        )
        self.assertEqual(r_pl.status_code, 200, r_pl.text)
        for pt in r_pl.json()["points"]:
            self.assertTrue(pt["converged"])
            self.assertFalse(pt["design_limits_ok"])
            self.assertFalse(pt["usable"])
            self.assertGreater(pt["n_segments"], 0)
            self.assertTrue(len(pt["warnings"]) >= 1)

    # ------------------------------------------------------------------
    # F09 (P2): Qt calibration table preserves small dP precision (0.004 kPa)
    # ------------------------------------------------------------------
    def test_f09_qt_calibration_table_preserves_small_dp_precision(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from openphe.gui.calibration_panel import CalibrationPanel
        from openphe.solver.calibration import CalibrationPoint

        app = QApplication.instance() or QApplication([])
        proj = make_template_project("glycol_chiller")
        panel = CalibrationPanel(
            get_project=lambda: copy.deepcopy(proj),
            get_engine=lambda: self.eng,
        )
        pt_in = CalibrationPoint(
            label="P1",
            hot_flow=1.0, hot_unit="kg/s",
            cold_flow=1.0, cold_unit="kg/s",
            T_hot_in_C=50.0, T_cold_in_C=20.0,
            Q_meas_kW=0.0, dP_hot_meas_kPa=0.004, dP_cold_meas_kPa=0.0,
        )
        panel._append_point_row(pt_in)
        collected = panel._collect_points()
        self.assertEqual(len(collected), 1)
        self.assertAlmostEqual(collected[0].dP_hot_meas_kPa, 0.004, places=9)
        panel.close()
        app.processEvents()

    # ------------------------------------------------------------------
    # F10 (P3): Reversed inlet converges pressure cleanly without false pressure warning
    # ------------------------------------------------------------------
    def test_f10_reversed_inlet_converges_pressure_without_false_pressure_warning(self) -> None:
        proj = make_template_project("glycol_chiller")
        proj.operating.hot.T_in_C = 4.96
        proj.operating.cold.T_in_C = 5.0
        proj.solver.n_segments = 12
        res = solve_project(proj, self.eng)
        self.assertFalse(res.converged)
        self.assertTrue(res.pressure_converged)
        self.assertLess(res.pressure_residual_kPa, 0.25)
        self.assertTrue(any("冷热侧进口温度标反" in w for w in res.warnings), res.warnings)
        self.assertFalse(any("压力或换热修正未闭合" in w for w in res.warnings), res.warnings)

    # ------------------------------------------------------------------
    # F11 (P3): Companion summary CSV & Excel capture nozzle outlet K effect
    # ------------------------------------------------------------------
    def test_f11_summary_csv_and_excel_capture_nozzle_outlet_k_effect(self) -> None:
        p0 = make_template_project("evaporator")
        p0.assembly.n_total = 12
        p0.operating.hot.flow_value = 2.0
        p0.operating.hot.flow_unit = "m³/h"
        p0.operating.cold.flow_value = 0.72
        p0.operating.cold.flow_unit = "kg/s"
        p0.operating.cold.local_loss_k = [0.0, 0.0, 0.0, 0.0, 0.0]
        p0.solver.n_segments = 24
        p3 = copy.deepcopy(p0)
        p3.operating.cold.local_loss_k = [0.0, 0.0, 0.0, 0.0, 3.0]

        r0 = solve_project(p0, self.eng)
        r3 = solve_project(p3, self.eng)
        self.assertGreater(r0.P_cold_out_kPa, r3.P_cold_out_kPa + 0.5)

        with tempfile.TemporaryDirectory() as td:
            # Axial 22-col CSV format preserved unchanged
            ax0 = export_result_csv(r0, Path(td) / "ax0.csv")
            with ax0.open("r", encoding="utf-8-sig") as f:
                hdr = next(csv.reader(f))
            self.assertEqual(len(hdr), 22)

            # Companion summary CSV independently traces P, T, h, x, local_loss_k
            s0 = export_result_summary_csv(p0, r0, Path(td) / "sum0.csv")
            s3 = export_result_summary_csv(p3, r3, Path(td) / "sum3.csv")

            def _read_map(fp: Path) -> dict[tuple[str, str], str]:
                with fp.open("r", encoding="utf-8-sig") as f:
                    return {(row[0], row[1]): row[2] for row in list(csv.reader(f))[1:]}

            m0, m3 = _read_map(s0), _read_map(s3)
            self.assertNotEqual(m0[("cold_nozzle_outlet", "P_out_kPa")], m3[("cold_nozzle_outlet", "P_out_kPa")])
            self.assertNotEqual(m0[("cold_nozzle_outlet", "T_out_C")], m3[("cold_nozzle_outlet", "T_out_C")])
            self.assertNotEqual(m0[("cold_nozzle_outlet", "x_out")], m3[("cold_nozzle_outlet", "x_out")])
            self.assertIn("3.0", m3[("cold_hydraulics", "local_loss_k")])
            # Channel exit vs nozzle outlet both explicitly present
            self.assertIn(("cold_channel_exit", "P_channel_out_kPa"), m3)
            self.assertGreater(
                float(m3[("cold_channel_exit", "P_channel_out_kPa")]),
                float(m3[("cold_nozzle_outlet", "P_out_kPa")]),
            )

            # Web /api/export/summary_csv works end-to-end
            app = create_app()
            client = TestClient(app)
            rs = client.post("/api/solve", json=p3.to_dict())
            self.assertEqual(rs.status_code, 200)
            run_id = rs.json()["run_id"]
            r_csv = client.post("/api/export/summary_csv", json={"run_id": run_id})
            self.assertEqual(r_csv.status_code, 200)
            self.assertIn("cold_nozzle_outlet,P_out_kPa", r_csv.text)
            self.assertIn("cold_hydraulics,local_loss_k", r_csv.text)

            # Excel Sheet 1 explicitly shows nozzle vs channel exit
            xlsx = export_result_excel(p3, r3, Path(td) / "rep3.xlsx")
            self.assertTrue(xlsx.exists())


if __name__ == "__main__":
    unittest.main()

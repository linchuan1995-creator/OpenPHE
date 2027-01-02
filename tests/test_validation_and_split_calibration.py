"""Regression tests for P0 A/B/C/D validation provenance & P1 split hot/cold calibration."""
from __future__ import annotations

import copy
import csv
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from openphe.correlations import validation as v
from openphe.io.export import export_result_excel, export_result_summary_csv
from openphe.models.project import PHEProject, SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.calibration import CalibrationPoint, run_calibration
from openphe.solver.segmented import solve_project
from openphe.web import server


class TestValidationEvidenceTiersAndSplitCalibration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.eng = PropertyEngine("coolprop")

    def test_abcd_provenance_and_calibration_validation_split_isolation(self) -> None:
        """Group A/B/C/D are never pooled together; sharing sample IDs across calibration & validation raises."""
        with tempfile.TemporaryDirectory() as td:
            fp = Path(td) / "abcd_mix.csv"
            fp.write_text(
                "id,regime,fluid,beta,b_press,pitch,L_eff_mm,T_C,P_kPa,Re,Nu_exp,f_darcy_exp,"
                "evidence_group,usage_role,figure_or_table,raw_x,raw_y,units,area_basis,dp_tap_location,exp_uncertainty_pct\n"
                "EXP-1,single_phase,Water,45,2,8,278,40,300,2000,50,1.0,A,validation,Table 2,2000,50,dimless,developed,core,5.0\n"
                "COM-1,single_phase,Water,45,2,8,278,40,300,2000,52,1.05,C,validation,Sheet-1,2000,52,dimless,developed,port,0.0\n"
                "CAL-1,single_phase,Water,45,2,8,278,40,300,2500,60,0.95,B,calibration,Fig 4,2500,60,dimless,developed,core,6.0\n",
                encoding="utf-8",
            )
            ds = v.load_custom_benchmark_csv(fp)
            self.assertEqual(len(ds), 3)
            stats = v.run_experimental_validation(self.eng, ds)
            m_htc = [s for s in stats if s.corr_id == "Martin1996" and s.category == "single_phase_htc"]
            self.assertEqual(len(m_htc), 3)
            by_grp = {(s.evidence_group, s.usage_role): s for s in m_htc}
            self.assertIn(("A", "validation"), by_grp)
            self.assertIn(("C", "validation"), by_grp)
            self.assertIn(("B", "calibration"), by_grp)
            self.assertIn("商业对标", by_grp[("C", "validation")].status_badge)
            self.assertIn("校准样本", by_grp[("B", "calibration")].status_badge)
            self.assertFalse(any(s.eligible_for_accuracy_claim for s in m_htc))
            pt_a = by_grp[("A", "validation")].point_results[0]
            self.assertEqual(pt_a.figure_or_table, "Table 2")
            self.assertEqual(pt_a.dp_tap_location, "core")
            self.assertEqual(pt_a.exp_uncertainty_pct, 5.0)
            self.assertIsNotNone(by_grp[("A", "validation")].max_abs_err_pct)

            # Leakage check: passing validation ID in calibration_point_ids MUST raise ValueError
            with self.assertRaisesRegex(ValueError, "禁止共用样本"):
                v.run_experimental_validation(self.eng, ds, calibration_point_ids={"EXP-1"})

            # Export CSV keeps 16 legacy columns + 3 appended provenance columns
            out_csv = v.export_validation_report_csv(m_htc, Path(td) / "report.csv")
            with out_csv.open(encoding="utf-8-sig") as f:
                rows = list(csv.reader(f))
            self.assertEqual(rows[0][16:19], ["最大绝对偏差_%", "证据分组", "样本用途"])

    def test_legacy_global_and_split_side_calibration_compatibility(self) -> None:
        """Legacy global scales stay identical; split side scales affect ONLY their respective side."""
        p_base = make_template_project("glycol_chiller")
        p_base.solver.property_backend = "coolprop"
        p_base.solver.n_segments = 16
        r_base = solve_project(p_base, self.eng, verify_mesh=False)

        # Legacy global ht/dp scales match equal hot & cold side scales
        p_glob = copy.deepcopy(p_base)
        p_glob.solver.calib_ht_scale = 1.25
        p_glob.solver.calib_dp_scale = 1.30
        r_glob = solve_project(p_glob, self.eng, verify_mesh=False)

        p_side_eq = copy.deepcopy(p_base)
        p_side_eq.solver.calib_ht_scale_hot = 1.25
        p_side_eq.solver.calib_ht_scale_cold = 1.25
        p_side_eq.solver.calib_dp_scale_hot = 1.30
        p_side_eq.solver.calib_dp_scale_cold = 1.30
        r_side_eq = solve_project(p_side_eq, self.eng, verify_mesh=False)
        self.assertAlmostEqual(r_glob.Q_total_kW, r_side_eq.Q_total_kW, places=6)
        self.assertAlmostEqual(r_glob.dp_hot.hydraulic_kPa, r_side_eq.dp_hot.hydraulic_kPa, places=6)
        self.assertAlmostEqual(r_glob.dp_cold.hydraulic_kPa, r_side_eq.dp_cold.hydraulic_kPa, places=6)

        # Hot-only dP scale changes hot dP while leaving cold dP nearly invariant
        p_dph = copy.deepcopy(p_base)
        p_dph.solver.calib_dp_scale_hot = 1.60
        r_dph = solve_project(p_dph, self.eng, verify_mesh=False)
        self.assertGreater(r_dph.dp_hot.hydraulic_kPa, r_base.dp_hot.hydraulic_kPa * 1.40)
        self.assertAlmostEqual(r_dph.dp_cold.hydraulic_kPa, r_base.dp_cold.hydraulic_kPa, places=3)

        # Cold-only dP scale changes cold dP while leaving hot dP nearly invariant
        p_dpc = copy.deepcopy(p_base)
        p_dpc.solver.calib_dp_scale_cold = 0.70
        r_dpc = solve_project(p_dpc, self.eng, verify_mesh=False)
        self.assertLess(r_dpc.dp_cold.hydraulic_kPa, r_base.dp_cold.hydraulic_kPa * 0.80)
        self.assertAlmostEqual(r_dpc.dp_hot.hydraulic_kPa, r_base.dp_hot.hydraulic_kPa, places=3)

        # Invalid side scales rejected by SolverSettings.from_dict
        for bad in (0.0, -1.0, float("nan"), True):
            with self.assertRaises(ValueError):
                SolverSettings.from_dict({"calib_ht_scale_hot": bad})

    def test_split_calibration_identifiability_and_dp_recovery(self) -> None:
        """scale_split refuses unidentifiable overall-Q-only points; scale_dp_split recovers distinct hot/cold dP scales."""
        base = make_template_project("glycol_chiller")
        base.solver.property_backend = "coolprop"
        base.solver.n_segments = 16

        # Synthetic truth with distinct hot/cold dP scales (1.35 hot, 0.75 cold) and global ht=1.15
        truth = copy.deepcopy(base)
        truth.solver.calib_ht_scale = 1.15
        truth.solver.calib_dp_scale_hot = 1.35
        truth.solver.calib_dp_scale_cold = 0.75

        pts_const_ratio = []
        for idx, scale_f in enumerate((0.8, 1.0, 1.2), start=1):
            p = copy.deepcopy(truth)
            p.operating.hot.flow_value = base.operating.hot.flow_value * scale_f
            p.operating.cold.flow_value = base.operating.cold.flow_value * scale_f
            r = solve_project(p, self.eng, verify_mesh=False)
            pts_const_ratio.append(CalibrationPoint(
                label=f"P{idx}",
                hot_flow=p.operating.hot.flow_value,
                hot_unit=p.operating.hot.flow_unit,
                cold_flow=p.operating.cold.flow_value,
                cold_unit=p.operating.cold.flow_unit,
                T_hot_in_C=p.operating.hot.T_in_C,
                T_cold_in_C=p.operating.cold.T_in_C,
                Q_meas_kW=r.Q_total_kW,
                dP_hot_meas_kPa=r.dp_hot.hydraulic_kPa,
                dP_cold_meas_kPa=r.dp_cold.hydraulic_kPa,
            ))

        # 1. Constant flow-ratio overall-Q points CANNOT uniquely identify hot/cold h separately!
        res_unid = run_calibration(base, pts_const_ratio, engine=self.eng, fit_mode="scale_split")
        self.assertFalse(res_unid.identifiable)
        self.assertFalse(res_unid.success)
        self.assertTrue(res_unid.identifiability_warnings)
        self.assertIn("无法唯一辨识", res_unid.message)

        # 2. scale_dp_split IS identifiable and accurately recovers global ht + distinct hot/cold dP scales!
        res_dp = run_calibration(base, pts_const_ratio, engine=self.eng, fit_mode="scale_dp_split")
        self.assertTrue(res_dp.success, res_dp.message)
        self.assertTrue(res_dp.identifiable)
        self.assertAlmostEqual(res_dp.calib_ht_scale, 1.15, delta=0.03)
        self.assertAlmostEqual(res_dp.calib_dp_scale_hot, 1.35, delta=0.03)
        self.assertAlmostEqual(res_dp.calib_dp_scale_cold, 0.75, delta=0.03)

    def test_split_scales_json_qt_api_and_export_roundtrip(self) -> None:
        """All 4 side-specific calibration scales roundtrip cleanly across JSON, Qt, API, Excel, and CSV."""
        proj = make_template_project("glycol_chiller")
        proj.solver.property_backend = "coolprop"
        proj.solver.n_segments = 16
        proj.solver.calib_ht_scale_hot = 1.12
        proj.solver.calib_ht_scale_cold = 0.91
        proj.solver.calib_dp_scale_hot = 1.24
        proj.solver.calib_dp_scale_cold = 0.83

        # JSON roundtrip
        rt = PHEProject.from_dict(proj.to_dict())
        self.assertAlmostEqual(rt.solver.calib_ht_scale_hot, 1.12)
        self.assertAlmostEqual(rt.solver.calib_ht_scale_cold, 0.91)
        self.assertAlmostEqual(rt.solver.calib_dp_scale_hot, 1.24)
        self.assertAlmostEqual(rt.solver.calib_dp_scale_cold, 0.83)

        # Qt CorrelationPanel roundtrip
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from openphe.gui.correlation_panel import CorrelationPanel

        _app = QApplication.instance() or QApplication([])
        panel = CorrelationPanel()
        panel.load_project(proj)
        sv_qt = panel.get_settings("coolprop")
        self.assertAlmostEqual(sv_qt.calib_ht_scale_hot, 1.12)
        self.assertAlmostEqual(sv_qt.calib_ht_scale_cold, 0.91)
        self.assertAlmostEqual(sv_qt.calib_dp_scale_hot, 1.24)
        self.assertAlmostEqual(sv_qt.calib_dp_scale_cold, 0.83)

        # Web API /api/solve + Excel + CSV export
        with TestClient(server.create_app()) as client:
            r_api = client.post("/api/solve", json={"project": proj.to_dict()})
            self.assertEqual(r_api.status_code, 200)
        res = solve_project(proj, self.eng, verify_mesh=False)
        with tempfile.TemporaryDirectory() as td:
            csv_p = export_result_summary_csv(proj, res, Path(td) / "sum.csv")
            csv_txt = csv_p.read_text(encoding="utf-8-sig")
            self.assertIn("calib_ht_scale_hot_eff,1.1200", csv_txt)
            self.assertIn("calib_dp_scale_cold_eff,0.8300", csv_txt)
            xlsx_p = export_result_excel(proj, res, Path(td) / "out.xlsx")
            self.assertTrue(xlsx_p.is_file())


if __name__ == "__main__":
    unittest.main()

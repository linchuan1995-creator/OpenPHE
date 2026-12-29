"""End-to-end automated verification suite for OpenPHE (properties, solver, calibration, export, and PySide6 GUI)."""

from __future__ import annotations

import copy
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import load_workbook

from openphe.io.export import export_result_csv, export_result_excel
from openphe.models.fluid_case import kgs_to_unit, unit_to_kgs
from openphe.models.plate import PlateGeometry
from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
from openphe.models.project import PHEProject, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.properties.catalog import build_solution_id, vol_to_wt_pct
from openphe.solver.calibration import (
    CalibrationPoint,
    export_calibration_report_csv,
    export_calibration_template_csv,
    load_calibration_points_from_file,
    run_calibration,
)
from openphe.solver.partload import export_part_load_csv, run_part_load_matrix
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, screen_plate_library, size_single_plate


class TestPropertyEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.eng = PropertyEngine("auto")

    def test_refprop_detected_and_phases_accurate(self) -> None:
        if not self.eng.refprop_available:
            self.skipTest("NIST REFPROP not installed on this host")
        st_w = self.eng.state_TP("Water", 60.0, 400.0)
        self.assertIn("REFPROP", st_w.backend_used)
        self.assertEqual(st_w.phase, "liquid")

        st_v = self.eng.state_TP("R410A", 72.0, 2730.0)
        self.assertIn("REFPROP", st_v.backend_used)
        self.assertEqual(st_v.phase, "vapor")

        st_sc = self.eng.state_TP("CO2", 50.0, 10000.0)
        self.assertIn("REFPROP", st_sc.backend_used)
        self.assertEqual(st_sc.phase, "supercritical")

        sat_407 = self.eng.saturation_P("R407C", 650.0)
        self.assertGreater(sat_407.glide_K, 4.0)
        self.assertGreater(sat_407.molar_mass_g_mol, 80.0)
        st_2p = self.eng.state_HP("R407C", sat_407.h_l + 0.4 * sat_407.h_fg, 650.0)
        self.assertEqual(st_2p.phase, "two_phase")
        self.assertTrue(0.30 < st_2p.quality < 0.50)

    def test_p0_refprop_mix_survives_engine_recreation_and_forced_mode(self) -> None:
        """P0-1 regression: switching auto -> coolprop -> auto -> refprop must NOT break .MIX blends (error 813)."""
        # Verify CoolProp supercritical detection regardless of REFPROP
        eng_cp = PropertyEngine("coolprop")
        st_sc_cp = eng_cp.state_TP("CO2", 50.0, 10000.0)
        self.assertEqual(st_sc_cp.phase, "supercritical")

        # Strict refprop mode with bad path must raise instead of silent fallback
        eng_bad = PropertyEngine("refprop", refprop_path=r"C:\NonExistent_REFPROP_Dir_12345")
        self.assertFalse(eng_bad.refprop_available)
        self.assertTrue(bool(eng_bad.refprop_error))
        with self.assertRaises(RuntimeError):
            eng_bad.state_TP("Water", 50.0, 300.0)

        if not self.eng.refprop_available:
            self.skipTest("NIST REFPROP not installed on this host")

        eng_auto2 = PropertyEngine("auto")
        eng_forced = PropertyEngine("refprop")
        for eng_cur in (eng_auto2, eng_forced):
            for mix_id, p_kpa in (("R410A", 853.0), ("R407C", 650.0)):
                sat = eng_cur.saturation_P(mix_id, p_kpa)
                self.assertIn("REFPROP", sat.backend_used)
                self.assertGreater(sat.h_fg, 100e3)
                st_pq = eng_cur.state_PQ(mix_id, p_kpa, 0.25)
                self.assertIn("REFPROP", st_pq.backend_used)
                self.assertEqual(st_pq.phase, "two_phase")

        p_ev = make_template_project("evaporator")
        r_forced = solve_project(p_ev, eng_forced)
        self.assertTrue(r_forced.converged)
        self.assertIn("REFPROP", r_forced.backend_cold)
        self.assertGreater(r_forced.Q_total_kW, 25.0)

    def test_custom_aqueous_solutions_and_vol_to_wt(self) -> None:
        wt = vol_to_wt_pct("MPG", 40.0)
        self.assertAlmostEqual(wt, 40.9, delta=0.3)
        fid = build_solution_id("MPG", 35.5)
        st = self.eng.state_TP(fid, 5.0, 300.0)
        self.assertEqual(st.backend_used, "CoolProp INCOMP")
        self.assertTrue(1020.0 < st.rho < 1055.0)
        # Roundtrip HP inversion
        st_hp = self.eng.state_HP(fid, st.h, 300.0, T_guess_C=15.0)
        self.assertAlmostEqual(st_hp.T_C, 5.0, delta=0.05)

        for sk, pct in (("MEG", 42.0), ("MNA", 18.0), ("MCA", 25.0), ("MEA", 30.0)):
            s = self.eng.state_TP(build_solution_id(sk, pct), 0.0, 300.0)
            self.assertGreater(s.rho, 900.0)
            self.assertGreater(s.cp, 2000.0)

    def test_refrigeration_cycle_helper(self) -> None:
        cyc = self.eng.compute_vapor_compression_cycle("R410A", 2.0, 45.0, 5.0, 5.0, 30.0)
        expected_backend = "REFPROP" if self.eng.refprop_available else "CoolProp"
        self.assertIn(expected_backend, str(cyc["backend"]))
        self.assertTrue(0.15 < float(cyc["x_evap_in"]) < 0.40)
        self.assertTrue(65.0 < float(cyc["T_cond_in_C"]) < 95.0)
        self.assertTrue(2.5 < float(cyc["COP_cool"]) < 5.0)


class TestSegmentedSolverAndExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.eng = PropertyEngine("auto")

    def test_all_four_duty_templates(self) -> None:
        expected_backend = "REFPROP" if self.eng.refprop_available else "CoolProp"
        # 1. Glycol chiller (BPHE)
        p_gly = make_template_project("glycol_chiller")
        r_gly = solve_project(p_gly, self.eng)
        self.assertTrue(r_gly.converged)
        self.assertLess(r_gly.energy_balance_err_pct, 0.5)
        self.assertIn(expected_backend, r_gly.backend_hot)
        self.assertEqual(r_gly.backend_cold, "CoolProp INCOMP")
        self.assertGreater(r_gly.Q_total_kW, 50.0)
        self.assertGreater(r_gly.dp_hot.hydraulic_kPa, 1.0)
        self.assertGreater(r_gly.dp_cold.hydraulic_kPa, 1.0)
        self.assertFalse(any("回退" in w or "TPFLSH" in w for w in r_gly.warnings), f"Unexpected fallback warnings: {r_gly.warnings}")

        # 2. Evaporator (BPHE, two-phase boiling + superheated exit)
        p_ev = make_template_project("evaporator")
        r_ev = solve_project(p_ev, self.eng)
        self.assertTrue(r_ev.converged)
        self.assertLess(r_ev.energy_balance_err_pct, 0.5)
        self.assertIn(expected_backend, r_ev.backend_cold)
        self.assertEqual(r_ev.phase_cold_in, "two_phase")
        self.assertEqual(r_ev.phase_cold_out, "vapor")
        self.assertGreater(r_ev.zones_cold.two_phase_area_pct, 30.0)
        self.assertGreater(r_ev.zones_cold.superheated_area_pct, 5.0)

        # 3. Condenser (BPHE, 3-zone desuperheating -> condensing -> subcooling)
        p_cd = make_template_project("condenser")
        r_cd = solve_project(p_cd, self.eng)
        self.assertTrue(r_cd.converged)
        self.assertLess(r_cd.energy_balance_err_pct, 0.5)
        self.assertIn(expected_backend, r_cd.backend_hot)
        self.assertEqual(r_cd.phase_hot_in, "vapor")
        self.assertEqual(r_cd.phase_hot_out, "liquid")
        self.assertGreater(r_cd.zones_hot.superheated_area_pct, 5.0)
        self.assertGreater(r_cd.zones_hot.two_phase_area_pct, 15.0)
        self.assertGreater(r_cd.zones_hot.subcooled_area_pct, 10.0)

        # 4. Gasketed Water-Water (GPHE) + multi-pass & parallel check
        p_gp = make_template_project("gasketed_water")
        r_gp = solve_project(p_gp, self.eng)
        self.assertTrue(r_gp.converged)
        self.assertLess(r_gp.energy_balance_err_pct, 0.5)
        self.assertGreater(r_gp.Q_total_kW, 200.0)

        p_par = copy.deepcopy(p_gp)
        p_par.passes.arrangement = "parallel"
        r_par = solve_project(p_par, self.eng)
        self.assertLess(r_par.Q_total_kW, r_gp.Q_total_kW)

    def test_calibration_and_excel_csv_export(self) -> None:
        base = make_template_project("glycol_chiller")
        base.solver.n_segments = 20

        # Synthesize 2 experimental points with known scale factors (ht=1.25, dp=0.85)
        synth_pts: list[CalibrationPoint] = []
        for idx, (fh, fc) in enumerate(((10.0, 10.0), (15.0, 14.0)), start=1):
            p_true = copy.deepcopy(base)
            p_true.operating.hot.flow_value = fh
            p_true.operating.cold.flow_value = fc
            p_true.solver.calib_ht_scale = 1.25
            p_true.solver.calib_dp_scale = 0.85
            r_true = solve_project(p_true, self.eng)
            synth_pts.append(CalibrationPoint(
                label=f"T{idx}",
                hot_flow=fh, hot_unit="m³/h",
                cold_flow=fc, cold_unit="m³/h",
                T_hot_in_C=35.0, T_cold_in_C=5.0,
                Q_meas_kW=r_true.Q_total_kW,
                dP_hot_meas_kPa=r_true.dp_hot.hydraulic_kPa,
                dP_cold_meas_kPa=r_true.dp_cold.hydraulic_kPa,
            ))

        cal = run_calibration(base, synth_pts, self.eng)
        self.assertTrue(cal.success)
        self.assertAlmostEqual(cal.calib_ht_scale, 1.25, delta=0.05)
        self.assertAlmostEqual(cal.calib_dp_scale, 0.85, delta=0.05)
        self.assertLess(cal.Q_mape_pct, 1.0)

        # Verify Excel + CSV + JSON project save/load
        res = solve_project(base, self.eng)
        with tempfile.TemporaryDirectory() as td:
            xlsx = Path(td) / "report.xlsx"
            csv_p = Path(td) / "profile.csv"
            proj_p = Path(td) / "case.ophe"
            export_result_excel(base, res, xlsx)
            export_result_csv(res, csv_p)
            base.save(proj_p)

            wb = load_workbook(xlsx)
            self.assertEqual(wb.sheetnames, ["设计计算书", "沿程分段分布", "实验验证基准 (MAPE_Bias)"])
            self.assertGreater(wb["沿程分段分布"].max_row, 15)
            self.assertGreater(csv_p.stat().st_size, 400)
            loaded = PHEProject.load(proj_p)
            self.assertEqual(loaded.name, base.name)

    def test_open_plate_library_crud_and_csv(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "plates.json"
            lib = PlateLibrary(lib_path)
            self.assertGreaterEqual(len(lib.entries), 9)

            custom = PlateLibraryEntry(
                plate=PlateGeometry(name="MyCustom-BPHE-400", L_p=400.0, W_p=180.0, b_press=2.1, pitch=7.2, beta=52.0),
                exchanger_type="brazed", duty_tags="自定义测试", n_min=10, n_max=100, P_design_MPa=4.0,
            )
            lib.upsert(custom)
            reloaded = PlateLibrary(lib_path)
            self.assertTrue(any(e.plate.name == "MyCustom-BPHE-400" for e in reloaded.entries))

            csv_out = Path(td) / "plates.csv"
            reloaded.export_csv(csv_out)
            self.assertTrue(reloaded.delete_by_name("MyCustom-BPHE-400"))
            self.assertFalse(any(e.plate.name == "MyCustom-BPHE-400" for e in reloaded.entries))

            n_imp = reloaded.import_csv(csv_out)
            self.assertGreaterEqual(n_imp, 10)
            self.assertTrue(any(e.plate.name == "MyCustom-BPHE-400" for e in reloaded.entries))

    def test_sizing_inverse_and_library_screening(self) -> None:
        base = make_template_project("glycol_chiller")
        # 1. Target Q_kW with 10% safety margin & dP <= 35 kPa
        req = SizingRequest(
            target_mode="Q_kW", target_value=180.0, safety_margin_pct=10.0,
            n_min=16, n_max=140, n_step=2, enforce_dp_limit=True,
            dp_hot_max_kPa=35.0, dp_cold_max_kPa=35.0,
        )
        cand = size_single_plate(base, req, self.eng)
        self.assertTrue(cand.feasible)
        self.assertGreaterEqual(cand.Q_achieved_kW, 180.0 * 1.09)
        self.assertLessEqual(cand.dP_hot_kPa, 35.5)
        self.assertLessEqual(cand.dP_cold_kPa, 35.5)

        # 2. Target hot outlet temperature mode (35°C -> 22°C)
        req_t = SizingRequest(target_mode="T_hot_out", target_value=22.0, safety_margin_pct=5.0, n_min=16, n_max=120, n_step=2)
        cand_t = size_single_plate(base, req_t, self.eng)
        self.assertTrue(cand_t.feasible)
        self.assertLessEqual(cand_t.T_hot_out_C, 22.0)

        # 3. Screen all BPHE templates from open library
        with tempfile.TemporaryDirectory() as td:
            lib = PlateLibrary(Path(td) / "lib.json")
            ranked = screen_plate_library(base, lib.entries, req, self.eng, type_filter="brazed")
            self.assertGreaterEqual(len(ranked), 4)
            feasible_cands = [c for c in ranked if c.feasible]
            self.assertGreaterEqual(len(feasible_cands), 2)
            # Feasible candidates must be sorted ascending by total area
            areas = [c.A_total_m2 for c in feasible_cands]
            self.assertEqual(areas, sorted(areas))

    def test_batch_csv_import_and_power_law_calibration(self) -> None:
        base = make_template_project("glycol_chiller")
        base.solver.n_segments = 18

        # Synthesize 3 points from CustomPowerLaw (C=0.36, m=0.66, K1=1.4, n1=-0.22)
        true_rows = []
        for idx, (fh, fc) in enumerate(((8.0, 8.0), (12.0, 12.0), (16.0, 15.0)), start=1):
            p = copy.deepcopy(base)
            p.operating.hot.flow_value = fh
            p.operating.cold.flow_value = fc
            p.solver.sp_corr_hot = "CustomPowerLaw"
            p.solver.sp_corr_cold = "CustomPowerLaw"
            p.solver.custom_C = 0.36
            p.solver.custom_m = 0.66
            p.solver.custom_K1 = 1.40
            p.solver.custom_n1 = -0.22
            r = solve_project(p, self.eng)
            true_rows.append((f"B{idx}", fh, "m³/h", fc, "m³/h", 35.0, 5.0, r.Q_total_kW, r.dp_hot.hydraulic_kPa, r.dp_cold.hydraulic_kPa))

        with tempfile.TemporaryDirectory() as td:
            tpl_csv = Path(td) / "tpl.csv"
            export_calibration_template_csv(tpl_csv)
            tpl_pts = load_calibration_points_from_file(tpl_csv)
            self.assertEqual(len(tpl_pts), 2)

            batch_csv = Path(td) / "bench.csv"
            import csv as _csv
            with batch_csv.open("w", newline="", encoding="utf-8-sig") as f:
                w = _csv.writer(f)
                w.writerow(["测点", "热侧流量", "热侧单位", "冷侧流量", "冷侧单位", "热侧进口温度_C", "冷侧进口温度_C", "实测换热量_kW", "实测热侧压降_kPa", "实测冷侧压降_kPa"])
                for row in true_rows:
                    w.writerow(row)

            loaded_pts = load_calibration_points_from_file(batch_csv)
            self.assertEqual(len(loaded_pts), 3)

            cal_pl = run_calibration(base, loaded_pts, self.eng, fit_mode="power_law")
            self.assertTrue(cal_pl.success)
            self.assertLess(cal_pl.Q_mape_pct, 1.5)
            self.assertLess(cal_pl.dP_mape_pct, 2.5)

            rep_csv = Path(td) / "cal_report.csv"
            export_calibration_report_csv(cal_pl, rep_csv)
            self.assertGreater(rep_csv.stat().st_size, 120)

    def test_asymmetric_channel_physics_and_export(self) -> None:
        # Compare symmetric vs asymmetric evaporator under identical operating conditions
        p_asym = make_template_project("asym_evaporator")
        p_sym = copy.deepcopy(p_asym)
        p_sym.plate.asymmetric = False
        p_sym.plate.b_press = 2.0
        p_sym.plate.beta = 45.0
        p_sym.plate.D_port = 54.0

        r_sym = solve_project(p_sym, self.eng)
        r_asym = solve_project(p_asym, self.eng)

        self.assertTrue(r_asym.converged)
        self.assertLess(r_asym.energy_balance_err_pct, 0.5)
        # Wider hot channel (2.60 vs 2.00 mm) must significantly cut hot-side hydraulic dP
        self.assertLess(r_asym.dp_hot.hydraulic_kPa, r_sym.dp_hot.hydraulic_kPa * 0.75)
        # Narrower cold channel (1.45 vs 2.00 mm) must raise cold mass flux G_cold & boiling HTC
        self.assertGreater(r_asym.G_cold, r_sym.G_cold * 1.25)
        self.assertGreater(r_asym.h_cold_avg, r_sym.h_cold_avg * 1.15)
        # Smaller cold port (36 vs 54 mm) must give higher cold port velocity
        self.assertGreater(r_asym.v_port_cold, r_sym.v_port_cold * 1.8)

        with tempfile.TemporaryDirectory() as td:
            xlsx = Path(td) / "asym_report.xlsx"
            export_result_excel(p_asym, r_asym, xlsx)
            wb = load_workbook(xlsx)
            self.assertIn("非对称通道", str(wb["设计计算书"]["E4"].value))

    def test_new_literature_correlations(self) -> None:
        # Wanniarachchi (1995) single-phase glycol
        p_gly = make_template_project("glycol_chiller")
        p_gly.solver.sp_corr_hot = "Wanniarachchi1995"
        p_gly.solver.sp_corr_cold = "Wanniarachchi1995"
        r_w = solve_project(p_gly, self.eng)
        self.assertTrue(r_w.converged)
        self.assertGreater(r_w.Q_total_kW, 100.0)

        # Amalfi (2016) universal boiling in evaporator
        p_ev = make_template_project("evaporator")
        p_ev.solver.evap_corr = "Amalfi2016"
        r_am = solve_project(p_ev, self.eng)
        self.assertTrue(r_am.converged)
        self.assertGreater(r_am.Q_total_kW, 25.0)

        # Longo (2015) condensation in condenser
        p_cd = make_template_project("condenser")
        p_cd.solver.cond_corr = "LongoCond2015"
        r_lc = solve_project(p_cd, self.eng)
        self.assertTrue(r_lc.converged)
        self.assertGreater(r_lc.Q_total_kW, 40.0)

    def test_all_ten_advanced_engineering_features(self) -> None:
        # 1. Wall viscosity correction (mu/mu_w) on thermal oil vs water
        p_oil = make_template_project("glycol_chiller")
        p_oil.operating.hot.fluid_id = "INCOMP::T66"
        p_oil.operating.hot.T_in_C = 140.0
        p_oil.operating.cold.fluid_id = "Water"
        p_oil.operating.cold.T_in_C = 30.0
        p_oil.solver.enable_wall_viscosity = True
        r_visc_on = solve_project(p_oil, self.eng)
        p_oil.solver.enable_wall_viscosity = False
        r_visc_off = solve_project(p_oil, self.eng)
        self.assertNotAlmostEqual(r_visc_on.h_hot_avg, r_visc_off.h_hot_avg, delta=5.0)

        # 2. Freeze-risk check: water chilled by -3°C R410A must trigger freeze warning
        p_frz = make_template_project("evaporator")
        p_frz.operating.hot.fluid_id = "Water"
        p_frz.operating.hot.T_in_C = 7.0
        p_frz.operating.cold.P_in_kPa = self.eng.saturation_pressure_at_T("R410A", -3.0)
        r_frz = solve_project(p_frz, self.eng)
        self.assertIsNotNone(r_frz.freeze_margin_hot_K)
        self.assertLess(float(r_frz.freeze_margin_hot_K), 2.5)
        self.assertTrue(any("结冰" in w or "防冻" in w for w in r_frz.warnings))

        # 3 & 4 & 6 & 8 & 10: Charge/weight, Lv/Lh, Distributor dP, TXV subcooled liquid, Horizontal, Oil-Free vs Oil
        p_ev_of = make_template_project("evaporator")
        p_ev_of.plate.L_v_port = 450.0
        p_ev_of.plate.L_h_port = 140.0
        p_ev_of.operating.cold.use_inlet_quality = False
        p_ev_of.operating.cold.use_subcooled_liq_inlet = True
        p_ev_of.operating.cold.T_liq_before_txv_C = 40.0
        p_ev_of.operating.cold.dP_distributor_kPa = 25.0
        p_ev_of.operating.cold.oil_free = True
        p_ev_of.operating.cold.oil_conc_pct = 0.0
        p_ev_of.assembly.orientation = "horizontal"
        r_of = solve_project(p_ev_of, self.eng)
        self.assertTrue(r_of.converged)
        self.assertAlmostEqual(r_of.dp_cold.distributor_kPa, 25.0, delta=0.01)
        # Core hydraulic_kPa excludes distributor (friction + port only); with_distributor_kPa includes distributor
        self.assertAlmostEqual(r_of.dp_cold.hydraulic_kPa, r_of.dp_cold.friction_kPa + r_of.dp_cold.port_kPa, delta=0.01)
        self.assertAlmostEqual(r_of.dp_cold.with_distributor_kPa, r_of.dp_cold.hydraulic_kPa + 25.0, delta=0.01)
        self.assertAlmostEqual(r_of.dp_cold.gravity_kPa, 0.0, delta=0.001)
        self.assertTrue(0.15 < r_of.x_cold_in < 0.40)
        self.assertGreater(r_of.U_clean, r_of.U_avg)
        self.assertGreater(r_of.vol_internal_cold_L, 0.5)
        self.assertGreater(r_of.charge_cold_kg, 0.05)
        self.assertGreater(r_of.weight_wet_kg, r_of.weight_dry_kg)

        # Oil-lubricated (3.0% POE oil) vs Oil-free (0%)
        p_ev_oil = copy.deepcopy(p_ev_of)
        p_ev_oil.operating.cold.oil_free = False
        p_ev_oil.operating.cold.oil_conc_pct = 3.0
        r_oil = solve_project(p_ev_oil, self.eng)
        self.assertLess(r_oil.h_cold_avg, r_of.h_cold_avg)
        self.assertGreater(r_oil.dp_cold.friction_kPa, r_of.dp_cold.friction_kPa)

        # 5. Maldistribution m^2 warning when port is undersized on large plate count
        p_mal = make_template_project("glycol_chiller")
        p_mal.assembly.n_total = 140
        p_mal.plate.D_port = 24.0
        r_mal = solve_project(p_mal, self.eng)
        self.assertGreater(r_mal.maldist_m2_hot, 0.35)
        self.assertTrue(any("偏流" in w for w in r_mal.warnings))

        # 7. Thermal Mixing H/M/L (50% H + 50% L lies strictly between 30° L and 60° H)
        p_L = make_template_project("glycol_chiller")
        p_L.plate.beta = 30.0
        p_H = copy.deepcopy(p_L)
        p_H.plate.beta = 60.0
        p_mix = copy.deepcopy(p_L)
        p_mix.plate.thermal_mixing = True
        p_mix.plate.beta_H = 60.0
        p_mix.plate.beta_L = 30.0
        p_mix.plate.frac_H = 0.5
        p_mix.plate.frac_M = 0.0
        p_mix.plate.frac_L = 0.5
        r_L = solve_project(p_L, self.eng)
        r_H = solve_project(p_H, self.eng)
        r_mix = solve_project(p_mix, self.eng)
        self.assertTrue(r_L.U_avg < r_mix.U_avg < r_H.U_avg)
        self.assertTrue(r_L.dp_hot.friction_kPa < r_mix.dp_hot.friction_kPa < r_H.dp_hot.friction_kPa)

        # 9. Part-load IPLV Matrix (25% / 50% / 75% / 100%)
        pl_pts = run_part_load_matrix(make_template_project("glycol_chiller"), (25.0, 50.0, 75.0, 100.0), "both_variable", self.eng)
        self.assertEqual(len(pl_pts), 4)
        self.assertLess(pl_pts[0].Q_kW, pl_pts[-1].Q_kW)
        with tempfile.TemporaryDirectory() as td:
            csv_pl = Path(td) / "iplv.csv"
            export_part_load_csv(pl_pts, csv_pl)
            self.assertGreater(csv_pl.stat().st_size, 150)

    def test_p0_and_p1_audit_regressions(self) -> None:
        """Comprehensive regressions for P0-2, P0-3, P0-4, P1-6, P1-7, P1-8, P1-9, P1-10, P1-12, P1-13."""
        # P0-2: Vertical single-phase static head AND signed total_kPa on downward condenser
        p_gp = make_template_project("gasketed_water")
        r_gp = solve_project(p_gp, self.eng)
        self.assertLess(r_gp.dp_hot.gravity_kPa, -4.0)    # hot downward -> static head recovery
        self.assertGreater(r_gp.dp_cold.gravity_kPa, 4.0)  # cold upward -> static head loss
        self.assertFalse(r_gp.is_two_phase_case)

        p_cd = make_template_project("condenser")
        r_cd = solve_project(p_cd, self.eng)
        self.assertTrue(r_cd.is_two_phase_case)
        self.assertLess(r_cd.dp_hot.gravity_kPa, -0.5)
        expected_tot = (
            r_cd.dp_hot.friction_kPa
            + r_cd.dp_hot.port_kPa
            + r_cd.dp_hot.distributor_kPa
            + r_cd.dp_hot.accel_kPa
            + r_cd.dp_hot.gravity_kPa
        )
        self.assertAlmostEqual(r_cd.dp_hot.total_kPa, expected_tot, delta=0.01)
        self.assertAlmostEqual(r_cd.P_hot_out_kPa, r_cd.P_hot_in_kPa - r_cd.dp_hot.total_kPa, delta=0.05)

        # P0-3 & P1-10: Corrupted plate library JSON backed up without overwrite, persistent builtin delete, full CSV roundtrip
        with tempfile.TemporaryDirectory() as td:
            bad_path = Path(td) / "plates.json"
            bad_raw = "{broken json, trailing comma,}"
            bad_path.write_text(bad_raw, encoding="utf-8")
            lib_bad = PlateLibrary(bad_path)
            self.assertTrue(bool(lib_bad.load_warning))
            self.assertEqual(bad_path.read_text(encoding="utf-8"), bad_raw)
            backups = list(Path(td).glob("plates.corrupt.*.json"))
            self.assertEqual(len(backups), 1)

            good_path = Path(td) / "good_plates.json"
            lib = PlateLibrary(good_path)
            self.assertTrue(lib.delete_by_name("Open-BPHE-S200 (紧凑小板)", "brazed"))
            lib_reloaded = PlateLibrary(good_path)
            self.assertFalse(any(e.plate.name == "Open-BPHE-S200 (紧凑小板)" for e in lib_reloaded.entries))

            rich_entry = PlateLibraryEntry(
                plate=PlateGeometry(
                    name="Rich-Mix-450", L_p=520.0, W_p=210.0, L_v_port=450.0, L_h_port=140.0,
                    b_press=2.0, pitch=7.0, beta=45.0,
                    thermal_mixing=True, beta_H=62.0, beta_L=28.0, frac_H=0.4, frac_M=0.3, frac_L=0.3,
                ),
                exchanger_type="brazed", duty_tags="混装测试",
            )
            lib_reloaded.upsert(rich_entry)
            csv_p = Path(td) / "rich.csv"
            lib_reloaded.export_csv(csv_p)
            lib_imp = PlateLibrary(Path(td) / "imp.json")
            lib_imp.import_csv(csv_p)
            got = next(e for e in lib_imp.entries if e.plate.name == "Rich-Mix-450")
            self.assertAlmostEqual(got.plate.L_v_port, 450.0, delta=0.1)
            self.assertAlmostEqual(got.plate.L_h_port, 140.0, delta=0.1)
            self.assertTrue(got.plate.thermal_mixing)
            self.assertAlmostEqual(got.plate.beta_H, 62.0, delta=0.1)
            self.assertAlmostEqual(got.plate.frac_H, 0.4, delta=0.01)

        # P0-4 & P1-12: Sizing enforces Q_req = Q_target * (1 + margin) and reports failed plates
        p_gly = make_template_project("glycol_chiller")
        req_margin = SizingRequest(
            target_mode="Q_kW", target_value=200.0, safety_margin_pct=10.0,
            n_min=16, n_max=160, n_step=2, enforce_dp_limit=True,
            dp_hot_max_kPa=40.0, dp_cold_max_kPa=40.0,
        )
        cand_m = size_single_plate(p_gly, req_margin, self.eng)
        if cand_m.feasible:
            self.assertGreaterEqual(cand_m.Q_achieved_kW, 200.0 * 1.10 * 0.999)

        from unittest.mock import patch
        broken_entry = PlateLibraryEntry(
            plate=PlateGeometry(name="Broken-Zero", L_p=200.0, W_p=80.0, b_press=1.8, pitch=6.5),
            exchanger_type="brazed",
        )
        with patch("openphe.solver.sizing.size_single_plate", side_effect=RuntimeError("mock flash failure")):
            screened = screen_plate_library(p_gly, [broken_entry], req_margin, self.eng, type_filter="brazed")
        self.assertEqual(len(screened), 1)
        self.assertFalse(screened[0].feasible)
        self.assertIn("失败", screened[0].status)
        self.assertIn("mock flash failure", screened[0].status)

        # P1-7: Two-phase acceleration dP is computed even when both inlet & outlet are two_phase
        p_ev_2p = make_template_project("evaporator")
        p_ev_2p.assembly.n_total = 10
        r_ev_2p = solve_project(p_ev_2p, self.eng)
        self.assertEqual(r_ev_2p.phase_cold_in, "two_phase")
        self.assertEqual(r_ev_2p.phase_cold_out, "two_phase")
        self.assertGreater(r_ev_2p.dp_cold.accel_kPa, 0.001)

        # P1-8: U vs Z nozzle layout changes port dP & design P/T/gasket checks emit warnings
        p_u = make_template_project("gasketed_water")
        p_u.passes.nozzle_layout = "U"
        p_z = copy.deepcopy(p_u)
        p_z.passes.nozzle_layout = "Z"
        r_u = solve_project(p_u, self.eng)
        r_z = solve_project(p_z, self.eng)
        self.assertLess(r_z.dp_hot.port_kPa, r_u.dp_hot.port_kPa)

        p_lim = copy.deepcopy(p_u)
        p_lim.assembly.P_design_MPa = 0.25   # below 0.40 MPa operating pressure
        p_lim.assembly.T_design_C = 55.0     # below 70°C operating temperature
        r_lim = solve_project(p_lim, self.eng)
        self.assertTrue(any("设计压力" in w for w in r_lim.warnings))
        self.assertTrue(any("设计温度" in w for w in r_lim.warnings))

        # P1-9: Longo2015 uses real fluid molar mass (R32 M≈52 vs R1234yf M≈114)
        from openphe.correlations.two_phase import eval_evaporation
        sat_32 = self.eng.saturation_P("R32", self.eng.saturation_pressure_at_T("R32", 5.0))
        sat_yf = self.eng.saturation_P("R1234yf", self.eng.saturation_pressure_at_T("R1234yf", 5.0))
        self.assertLess(sat_32.molar_mass_g_mol, 60.0)
        self.assertGreater(sat_yf.molar_mass_g_mol, 105.0)
        h_32 = eval_evaporation("Longo2015", p_ev_2p.plate, sat_32, 45.0, 0.5, 25000.0, p_ev_2p.solver, side="cold")
        h_yf = eval_evaporation("Longo2015", p_ev_2p.plate, sat_yf, 45.0, 0.5, 25000.0, p_ev_2p.solver, side="cold")
        self.assertGreater(h_32, h_yf * 1.2)

        # Audit Excel export includes correlations & warnings section
        with tempfile.TemporaryDirectory() as td:
            audit_xlsx = Path(td) / "audit.xlsx"
            export_result_excel(p_lim, r_lim, audit_xlsx)
            wb = load_workbook(audit_xlsx)
            all_text = "\n".join(str(cell.value or "") for row in wb["设计计算书"].iter_rows() for cell in row)
            self.assertIn("采用文献关联式", all_text)
            self.assertIn("Martin1996", all_text)
            self.assertIn("设计压力", all_text)

    def test_htri_multipass_endplate_maldist_diagnostics(self) -> None:
        """Verify HTRI-grade multi-pass network, end-plate effect, maldistribution penalty, resistance breakdown, shear/erosion, and two-phase regime."""
        # 1. Multi-pass network: 2/1 asymmetric has ~50% co-current area and lower F_mp than 2/2 symmetric counter-flow
        p_21 = make_template_project("gasketed_water")
        p_21.passes.n_pass_hot = 2
        p_21.passes.n_pass_cold = 1
        r_21 = solve_project(p_21, self.eng)
        self.assertTrue(r_21.converged)
        self.assertTrue(35.0 < r_21.counterflow_area_pct < 65.0)
        self.assertLess(r_21.F_multipass, 0.98)
        self.assertEqual(len(r_21.pass_temps_hot_C), 3)

        p_22 = copy.deepcopy(p_21)
        p_22.passes.n_pass_cold = 2
        r_22 = solve_project(p_22, self.eng)
        self.assertGreater(r_22.counterflow_area_pct, 88.0)
        self.assertGreater(r_22.F_multipass, r_21.F_multipass)

        # 2. Finite-plate end-channel effect: small pack < large pack
        p_small = make_template_project("glycol_chiller")
        p_small.assembly.n_total = 12
        r_small = solve_project(p_small, self.eng)
        p_large = copy.deepcopy(p_small)
        p_large.assembly.n_total = 100
        r_large = solve_project(p_large, self.eng)
        self.assertLess(r_small.end_plate_factor, 0.985)
        self.assertLess(r_small.end_plate_factor, r_large.end_plate_factor - 0.02)
        self.assertAlmostEqual(r_large.end_plate_factor, 1.0, delta=0.005)

        # 3. Bassiouny-Martin maldistribution thermal penalty + TEMA port rho*v^2 erosion warning
        p_bad_port = make_template_project("glycol_chiller")
        p_bad_port.assembly.n_total = 140
        p_bad_port.plate.D_port = 22.0
        r_bad = solve_project(p_bad_port, self.eng)
        self.assertGreater(r_bad.maldist_penalty_pct, 0.5)
        self.assertGreater(r_bad.mech_hydraulics.port_rho_v2_hot_Pa, 50000.0)
        self.assertTrue(any("TEMA" in w or "ρv²" in w for w in r_bad.warnings))

        # 4. Thermal resistance breakdown sums to 100% + wall shear stress check
        rb = r_22.resistance
        tot_pct = rb.R_hot_pct + rb.R_cold_pct + rb.R_wall_pct + rb.R_foul_hot_pct + rb.R_foul_cold_pct
        self.assertAlmostEqual(tot_pct, 100.0, delta=0.1)
        self.assertTrue(bool(rb.controlling_mechanism))
        self.assertGreater(r_22.mech_hydraulics.wall_shear_hot_Pa, 1.0)
        self.assertGreater(r_22.A_clean_required_m2, 0.1)

        # Low-flow fouled liquid must trigger low wall-shear fouling warning
        p_low_shear = make_template_project("gasketed_water")
        p_low_shear.operating.hot.flow_value = 3.0
        p_low_shear.operating.hot.R_fouling = 0.0001
        r_ls = solve_project(p_low_shear, self.eng)
        self.assertLess(r_ls.mech_hydraulics.wall_shear_hot_Pa, 10.0)
        self.assertTrue(any("剪切应力" in w for w in r_ls.warnings))

        # 5. Two-phase regime diagnostics on evaporator and condenser
        r_ev = solve_project(make_template_project("evaporator"), self.eng)
        self.assertTrue(r_ev.regime_cold.active)
        self.assertGreater(r_ev.regime_cold.Bo_avg, 0.0)
        self.assertGreater(r_ev.regime_cold.Bd_avg, 0.0)
        self.assertTrue(bool(r_ev.regime_cold.dominant_regime))

        r_cd = solve_project(make_template_project("condenser"), self.eng)
        self.assertTrue(r_cd.regime_hot.active)
        self.assertGreater(r_cd.regime_hot.Re_eq_avg, 100.0)
        self.assertIn("冷凝", r_cd.regime_hot.dominant_regime)

        # 6. Audit Excel export includes resistance breakdown, shear, and two-phase regime
        with tempfile.TemporaryDirectory() as td:
            xlsx = Path(td) / "htri_audit.xlsx"
            export_result_excel(make_template_project("evaporator"), r_ev, xlsx)
            wb = load_workbook(xlsx)
            txt = "\n".join(str(cell.value or "") for row in wb["设计计算书"].iter_rows() for cell in row)
            self.assertIn("分项热阻占比", txt)
            self.assertIn("壁面剪切应力", txt)
            self.assertIn("两相流型", txt)

    def test_engine_upgrade_correlations_catalog_and_plate_calib(self) -> None:
        """Verify no double calib scaling, two-phase thermal mixing, 4 new correlations, new fluids, catalog direct mode, angle convention, hard guards, and per-plate calibration."""
        from openphe.correlations.two_phase import eval_condensation, eval_evaporation
        from openphe.models.project import SolverSettings

        # 1. No double calib_ht_scale^2 bug in Shah2016 condensation and dryout evaporation
        p_ev = make_template_project("evaporator")
        sat_410 = self.eng.saturation_P("R410A", 850.0)
        s1 = SolverSettings(calib_ht_scale=1.0)
        s15 = SolverSettings(calib_ht_scale=1.5)
        h_shah_1 = eval_condensation("Shah2016", p_ev.plate, sat_410, 60.0, 0.5, s1, side="hot")
        h_shah_15 = eval_condensation("Shah2016", p_ev.plate, sat_410, 60.0, 0.5, s15, side="hot")
        self.assertAlmostEqual(h_shah_15 / h_shah_1, 1.5, delta=0.02)

        h_dry_1 = eval_evaporation("Amalfi2016", p_ev.plate, sat_410, 50.0, 0.95, 18000.0, s1, side="cold")
        h_dry_15 = eval_evaporation("Amalfi2016", p_ev.plate, sat_410, 50.0, 0.95, 18000.0, s15, side="cold")
        self.assertAlmostEqual(h_dry_15 / h_dry_1, 1.5, delta=0.02)

        # 2. Thermal mixing H/M/L works in two-phase Amalfi2016
        pl_h = copy.deepcopy(p_ev.plate)
        pl_h.thermal_mixing = True
        pl_h.beta_H, pl_h.beta_L = 62.0, 28.0
        pl_h.frac_H, pl_h.frac_M, pl_h.frac_L = 1.0, 0.0, 0.0
        pl_l = copy.deepcopy(pl_h)
        pl_l.frac_H, pl_l.frac_M, pl_l.frac_L = 0.0, 0.0, 1.0
        h_mix_h = eval_evaporation("Amalfi2016", pl_h, sat_410, 45.0, 0.4, 20000.0, s1, side="cold")
        h_mix_l = eval_evaporation("Amalfi2016", pl_l, sat_410, 45.0, 0.4, 20000.0, s1, side="cold")
        self.assertGreater(h_mix_h, h_mix_l * 1.2)

        # 3. Four new literature correlations: Dovic2009, Huang2012, HanLeeKimCond2003, Amalfi2016DP
        p_dov = make_template_project("glycol_chiller")
        p_dov.solver.sp_corr_hot = "Dovic2009"
        p_dov.solver.sp_corr_cold = "Dovic2009"
        r_dov = solve_project(p_dov, self.eng)
        self.assertTrue(r_dov.converged)
        self.assertGreater(r_dov.Q_total_kW, 80.0)

        p_h12 = make_template_project("evaporator")
        p_h12.solver.evap_corr = "Huang2012"
        p_h12.solver.tp_dp_corr = "Amalfi2016DP"
        r_h12 = solve_project(p_h12, self.eng)
        self.assertTrue(r_h12.converged)
        self.assertGreater(r_h12.Q_total_kW, 25.0)
        self.assertGreater(r_h12.dp_cold.friction_kPa, 0.5)

        p_hlkc = make_template_project("condenser")
        p_hlkc.solver.cond_corr = "HanLeeKimCond2003"
        p_hlkc.solver.tp_dp_corr = "Amalfi2016DP"
        r_hlkc = solve_project(p_hlkc, self.eng)
        self.assertTrue(r_hlkc.converged)
        self.assertGreater(r_hlkc.Q_total_kW, 35.0)

        # 4. New fluids in catalog (HFOs, hydrocarbons, seawater, LiBr, thermal oil)
        for fid, t_c, p_kpa in (
            ("R1233zdE", 35.0, 500.0),
            ("R1336mzzZ", 60.0, 600.0),
            ("R600", 30.0, 500.0),
            ("R152a", 30.0, 1000.0),
            ("INCOMP::TVP1", 120.0, 400.0),
            (build_solution_id("MITSW", 3.5), 25.0, 300.0),
            (build_solution_id("LiBr", 50.0), 40.0, 300.0),
            (build_solution_id("PK2", 30.0), 10.0, 300.0),
        ):
            st = self.eng.state_TP(fid, t_c, p_kpa)
            self.assertGreater(st.rho, 100.0)
            self.assertGreater(st.cp, 500.0)

        # 5. Catalog Direct Mode (comp_pitch_mm) + Horizontal angle convention + Hard geometric guards
        pl_cat = PlateGeometry(
            name="CatDirect-M6", L_p=780.0, W_p=250.0, L_v_port=640.0, L_h_port=140.0,
            D_port=60.0, delta=0.50, comp_pitch_mm=3.50, A_plate_override=0.165,
            beta=30.0, angle_convention="horizontal",
        )
        self.assertAlmostEqual(pl_cat.b_mm, 3.00, delta=0.01)
        self.assertAlmostEqual(pl_cat.hot_channel.beta, 60.0, delta=0.01)
        self.assertGreater(pl_cat.Phi, 1.05)

        pl_bad = PlateGeometry(
            name="SR23HV-Bad", L_p=4000.0, W_p=1100.0, L_h_port=632.0, D_port=646.0,
            beta=0.0, A_plate_override=40.0,
        )
        warns = pl_bad.validate()
        self.assertTrue(any("相撞" in w or "干涉" in w for w in warns))
        self.assertTrue(any("波纹角" in w for w in warns))
        self.assertTrue(any("比值异常" in w for w in warns))

        # 6. Built-in 14 templates + British/horizontal CSV import + Per-plate calibration in screen_plate_library
        with tempfile.TemporaryDirectory() as td:
            lib = PlateLibrary(Path(td) / "lib.json")
            self.assertGreaterEqual(len(lib.entries), 14)

            brit_csv = Path(td) / "british_plate.csv"
            brit_csv.write_text(
                "name,exchanger_type,unit_system,angle_convention,L_p,W_p,comp_pitch_mm,delta,D_port,L_v_port,L_h_port,A_plate_override,beta\n"
                "BritTest-50,gasketed,British,horizontal,40.0,14.0,0.140,0.0236,3.5,32.0,9.0,3.2,30.0\n",
                encoding="utf-8-sig",
            )
            self.assertEqual(lib.import_csv(brit_csv), 1)
            brit_e = next(e for e in lib.entries if e.plate.name == "BritTest-50")
            self.assertAlmostEqual(brit_e.plate.L_p, 40.0 * 25.4, delta=0.5)
            self.assertAlmostEqual(brit_e.plate.A_plate_m2, 3.2 * 0.09290304, delta=0.005)
            self.assertAlmostEqual(brit_e.plate.hot_channel.beta, 60.0, delta=0.1)

            # Compare uncalibrated vs calibrated entry in screen_plate_library
            base_p = make_template_project("glycol_chiller")
            e_gen = PlateLibraryEntry(plate=copy.deepcopy(base_p.plate), exchanger_type="brazed", n_min=16, n_max=120)
            e_gen.plate.name = "Plate-Generic"
            e_cal = PlateLibraryEntry(
                plate=copy.deepcopy(base_p.plate), exchanger_type="brazed", n_min=16, n_max=120,
                calib_mode="scale", calib_ht_scale=1.35, calib_dp_scale=0.90, calib_mape_pct=1.2,
            )
            e_cal.plate.name = "Plate-Calibrated"
            req = SizingRequest(target_mode="Q_kW", target_value=180.0, safety_margin_pct=5.0, n_min=16, n_max=120, n_step=2)
            cands = screen_plate_library(base_p, [e_gen, e_cal], req, self.eng, type_filter="brazed")
            by_n = {c.plate.name: c for c in cands}
            self.assertLess(by_n["Plate-Calibrated"].n_total_opt, by_n["Plate-Generic"].n_total_opt)


class TestPySide6HeadlessGUI(unittest.TestCase):
    def test_mainwindow_workflows(self) -> None:
        from PySide6.QtWidgets import QApplication
        from openphe.gui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        try:
            # 1. Verify property backend status badge visible (works with or without REFPROP)
            self.assertTrue(
                ("REFPROP" in win.lbl_rp_status.text()) or ("CoolProp" in win.lbl_rp_status.text()),
                msg=f"Unexpected backend badge: {win.lbl_rp_status.text()}",
            )

            # 2. Verify BPHE hides gasket fields & GPHE shows gasket fields
            win.struct_panel.tabs.setCurrentIndex(1)
            win.load_template("glycol_chiller")
            self.assertTrue(win.struct_panel.cmb_gmat.isHidden())
            self.assertFalse(win.struct_panel.cmb_braze.isHidden())
            self.assertIn("钎焊封边", win.struct_panel.lbl_edge_title.text())

            win.load_template("gasketed_water")
            self.assertFalse(win.struct_panel.cmb_gmat.isHidden())
            self.assertTrue(win.struct_panel.cmb_braze.isHidden())
            self.assertIn("垫片槽宽", win.struct_panel.lbl_edge_title.text())

            # 3. Verify custom concentration & multi-unit flow roundtrip
            win.load_template("glycol_chiller")
            ce = win.fluid_panel.cold_editor
            ce.cmb_basis.setCurrentIndex(1)   # vol%
            ce.sp_conc.setValue(38.0)
            spec = ce.get_spec()
            self.assertTrue(spec.fluid_id.startswith("INCOMP::MPG-"))

            rho = ce._current_rho()
            orig_m3h = ce.sp_flow.value()
            orig_kgs = unit_to_kgs(orig_m3h, "m³/h", rho)
            ce.cmb_unit.setCurrentText("L/min")
            ce.cmb_unit.setCurrentText("kg/h")
            ce.cmb_unit.setCurrentText("kg/s")
            self.assertAlmostEqual(ce.sp_flow.value(), orig_kgs, delta=0.02)
            ce.cmb_unit.setCurrentText("m³/h")
            self.assertAlmostEqual(ce.sp_flow.value(), orig_m3h, delta=0.05)

            # 4. Run synchronous solve & verify KPIs, HTRI diagnostic tab, and 2D/3D preview redraw
            res = win.run_simulation_sync()
            self.assertTrue(res.converged)
            self.assertIn("kW", win.results_panel._kpis["Q"].text())
            self.assertEqual(win.results_panel.tabs.count(), 6)
            win.results_panel.tabs.setCurrentIndex(1)       # HTRI thermal resistance & shear diagnostics tab
            win.preview_panel.cmb_view.setCurrentIndex(1)   # 2D plate view
            win.preview_panel.cmb_view.setCurrentIndex(0)   # 3D assembly view

            # 5. Verify Sizing panel async worker + synchronous apply
            win.sizing_panel.sp_target.setValue(180.0)
            win.sizing_panel._run_single_async()
            self.assertIsNotNone(win.sizing_panel._worker)
            win.sizing_panel._worker.wait(25000)
            app.processEvents()
            self.assertEqual(win.sizing_panel.tbl.rowCount(), 1)
            win.sizing_panel._apply_selected()
            self.assertGreaterEqual(win.struct_panel.sp_ntotal.value(), 10)

            # 6. Verify Calibration panel mixed-unit CSV batch import preserves per-row units (P1-11)
            with tempfile.TemporaryDirectory() as td:
                csv_f = Path(td) / "pts.csv"
                export_calibration_template_csv(csv_f)
                n_loaded = win.calib_panel.import_points_from_path(str(csv_f))
                self.assertEqual(n_loaded, 2)

                win.calib_panel.tbl_in.setRowCount(0)
                mix_csv = Path(td) / "mixed_units.csv"
                mix_csv.write_text(
                    "测点,热侧流量,热侧单位,冷侧流量,冷侧单位,热侧进口温度_C,冷侧进口温度_C,实测换热量_kW,实测热侧压降_kPa,实测冷侧压降_kPa\n"
                    "M1,10.0,m³/h,10.0,m³/h,35.0,5.0,175.0,6.2,10.8\n"
                    "M2,200.0,L/min,3.5,kg/s,35.0,5.0,210.0,9.5,14.2\n",
                    encoding="utf-8-sig",
                )
                n_mix = win.calib_panel.import_points_from_path(str(mix_csv))
                self.assertEqual(n_mix, 2)
                pts_got = win.calib_panel._collect_points()
                self.assertEqual(pts_got[0].hot_unit, "m³/h")
                self.assertEqual(pts_got[1].hot_unit, "L/min")
                self.assertEqual(pts_got[1].cold_unit, "kg/s")

            # 6b. Verify SolverSettings full roundtrip through CorrelationPanel (P1-5)
            p_rt = make_template_project("glycol_chiller")
            p_rt.solver.max_iter = 33
            p_rt.solver.tolerance = 0.0003
            p_rt.solver.refprop_path = ""
            win.load_project(p_rt)
            p_collected = win.collect_project()
            self.assertEqual(p_collected.solver.max_iter, 33)
            self.assertAlmostEqual(p_collected.solver.tolerance, 0.0003, delta=1e-7)

            # 6c. Verify apply_library_entry loads L_v_port / L_h_port / thermal_mixing (P1-10)
            entry_port = PlateLibraryEntry(
                plate=PlateGeometry(
                    name="PortTest-500", L_p=520.0, W_p=200.0, L_v_port=455.0, L_h_port=135.0,
                    thermal_mixing=True, beta_H=63.0, beta_L=27.0, frac_H=0.5, frac_M=0.0, frac_L=0.5,
                ),
                exchanger_type="brazed",
            )
            win.struct_panel.apply_library_entry(entry_port)
            p_after_lib = win.struct_panel.get_plate()
            self.assertAlmostEqual(p_after_lib.L_v_port, 455.0, delta=0.1)
            self.assertAlmostEqual(p_after_lib.L_h_port, 135.0, delta=0.1)
            self.assertTrue(p_after_lib.thermal_mixing)
            self.assertAlmostEqual(p_after_lib.beta_H, 63.0, delta=0.1)

            # 7. Verify PlateLibraryDialog instantiation & asymmetric template UI toggle
            from openphe.gui.plate_library_dialog import PlateLibraryDialog
            dlg = PlateLibraryDialog(win._library, parent=win)
            self.assertGreaterEqual(dlg.tbl.rowCount(), 11)
            dlg.close()

            win.load_template("asym_evaporator")
            self.assertTrue(win.struct_panel.chk_asym.isChecked())
            self.assertFalse(win.struct_panel.grp_asym.isHidden())
            self.assertIn("非对称通道", win.struct_panel.lbl_plate_derived.text())
            res_asym = win.run_simulation_sync()
            self.assertTrue(res_asym.converged)
            # Test all 4 studio preview modes + quick-jump bar + 3D sinusoidal plate (metallic & thermal)
            self.assertEqual(win.right_tabs.count(), 7)
            win.struct_panel.quickViewRequested.emit("plate_3d")
            self.assertIs(win.right_tabs.currentWidget(), win.plate_preview)
            win.plate_preview.cmb_color.setCurrentIndex(1)  # 3D corrugated plate thermal heatmap
            win.plate_preview.cmb_color.setCurrentIndex(0)  # 3D corrugated plate brushed steel
            win.struct_panel.quickViewRequested.emit("plate_2d")
            win.struct_panel.quickViewRequested.emit("flow_pass")
            win.struct_panel.quickViewRequested.emit("assembly_3d")
            self.assertIs(win.right_tabs.currentWidget(), win.preview_panel)
            win.preview_panel.cmb_color.setCurrentIndex(1)  # 3D hot thermal coloring
            win.preview_panel.sld_explode.setValue(60)      # 3D exploded + thermal
            win.preview_panel._set_camera(0.0, 0.0)         # side camera
            win.preview_panel.sld_explode.setValue(0)
            win.preview_panel.cmb_color.setCurrentIndex(0)
            win.struct_panel.chk_asym.setChecked(False)
            self.assertTrue(win.struct_panel.grp_asym.isHidden())
            # 8. Regression checks: R1234zeE cycle helper, salt wt%-only lock, oil-free toggle, IPLV & LiteratureDialog
            win.fluid_panel.cmb_cyc_ref.setCurrentIndex(win.fluid_panel.cmb_cyc_ref.findData("R1234zeE"))
            cyc = win.fluid_panel._calc_cycle()
            self.assertIsNotNone(cyc)
            ce.cmb_fluid.setCurrentIndex(ce.cmb_fluid.findData("SOL::MNA"))
            self.assertFalse(ce.cmb_basis.isEnabled())
            self.assertEqual(ce.cmb_basis.currentIndex(), 0)
            # Oil-free default & switch to lubricated
            self.assertEqual(ce.cmb_oil_mode.currentData(), "oil_free")
            self.assertFalse(ce.sp_oil_pct.isEnabled())
            ce.cmb_oil_mode.setCurrentIndex(1)
            self.assertTrue(ce.sp_oil_pct.isEnabled())
            ce.cmb_oil_mode.setCurrentIndex(0)
            self.assertEqual(ce.sp_oil_pct.value(), 0.0)
            # Thermal mixing, duty-mode UI sync & Part-load matrix UI
            win.struct_panel.chk_mix.setChecked(True)
            self.assertFalse(win.struct_panel.grp_mix.isHidden())
            win.struct_panel.chk_mix.setChecked(False)
            win.load_template("glycol_chiller")
            self.assertTrue(win.fluid_panel.cold_editor.sp_dp_dist.isHidden())
            win.fluid_panel.cmb_duty.setCurrentIndex(win.fluid_panel.cmb_duty.findData("evaporator"))
            self.assertFalse(win.fluid_panel.cold_editor.sp_dp_dist.isHidden())
            self.assertIn("制冷剂", win.fluid_panel.lbl_duty_hint.text())
            win.fluid_panel.cmb_duty.setCurrentIndex(win.fluid_panel.cmb_duty.findData("liquid_liquid"))
            self.assertTrue(win.fluid_panel.cold_editor.sp_dp_dist.isHidden())
            win.sweep_panel._run_partload()
            self.assertEqual(win.sweep_panel.tbl_pl.rowCount(), 4)
            from openphe.gui.literature_dialog import LiteratureDialog
            ldlg = LiteratureDialog(win)
            self.assertGreaterEqual(ldlg.tbl.rowCount(), 10)
            ldlg.close()
            app.processEvents()
        finally:
            win.close()

    def test_explicit_effective_length_and_width(self) -> None:
        """Explicit L_eff_override and W_eff_override control effective channel geometry, area, CSV, and warnings."""
        auto_plate = PlateGeometry(L_p=526.0, W_p=246.0, D_port=54.0, w_edge=3.5, b_press=2.2, kb=0.92)
        self.assertAlmostEqual(auto_plate.W_eff_mm, 239.0, places=3)
        self.assertAlmostEqual(auto_plate.L_eff_mm, 526.0 - 1.8 * 54.0, places=3)

        custom = PlateGeometry(
            name="CustomEffPlate",
            L_p=526.0,
            W_p=246.0,
            D_port=54.0,
            w_edge=3.5,
            b_press=2.2,
            kb=0.92,
            L_eff_override=400.0,
            W_eff_override=210.0,
        )
        self.assertAlmostEqual(custom.L_eff_mm, 400.0, places=3)
        self.assertAlmostEqual(custom.W_eff_mm, 210.0, places=3)
        self.assertAlmostEqual(custom.hot_channel.W_eff_mm, 210.0, places=3)
        self.assertAlmostEqual(custom.hot_channel.L_eff_mm, 400.0, places=3)
        self.assertAlmostEqual(custom.A_channel_m2, (2.2 * 0.92 * 210.0) * 1e-6, places=9)
        self.assertAlmostEqual(custom.A_proj_m2, 400.0 * 210.0 * 1e-6, places=9)

        # Round-trip dict & CSV
        reloaded = PlateGeometry.from_dict(custom.to_dict())
        self.assertAlmostEqual(reloaded.L_eff_override, 400.0, places=3)
        self.assertAlmostEqual(reloaded.W_eff_override, 210.0, places=3)

        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "lib.json"
            csv_path = Path(td) / "lib.csv"
            lib = PlateLibrary(lib_path)
            lib.upsert(PlateLibraryEntry(plate=custom, exchanger_type="brazed"))
            lib.export_csv(csv_path)
            lib2 = PlateLibrary(Path(td) / "lib2.json")
            lib2.import_csv(csv_path)
            matched = [e for e in lib2.entries if e.plate.name == "CustomEffPlate"]
            self.assertEqual(len(matched), 1)
            self.assertAlmostEqual(matched[0].plate.L_eff_override, 400.0, places=3)
            self.assertAlmostEqual(matched[0].plate.W_eff_override, 210.0, places=3)

        # Sanity validation when specified effective dims exceed outer plate dims
        oversized = PlateGeometry(L_p=500.0, W_p=200.0, L_eff_override=550.0, W_eff_override=230.0)
        warns = oversized.validate()
        self.assertTrue(any("指定有效长度" in w for w in warns))
        self.assertTrue(any("指定有效宽度" in w for w in warns))

    def test_audit_batch1_and_batch2_fixes(self) -> None:
        """Regression checks for audit findings #02, #03, #04, #05, #10, #15, #17."""
        from openphe.correlations.single_phase import _eval_sp_single_angle, _muley_manglik_1999
        from openphe.correlations.two_phase import (
            eval_condensation,
            eval_evaporation,
            eval_two_phase_dp_multiplier,
        )
        from openphe.models.fluid_case import unit_to_kgs
        from openphe.models.project import SolverSettings
        from openphe.solver.segmented import _resolve_inlet_state

        # #15: Muley-Manglik (1999) Eq. (11) normalized at Phi=1.29 & unknown correlation rejection
        nu_mm, _ = _muley_manglik_1999(4000.0, 4.3, 45.0, 1.29, 1.0)
        self.assertAlmostEqual(nu_mm, 86.50, delta=0.5)
        with self.assertRaises(ValueError):
            _eval_sp_single_angle("UnknownSPCorr", 2000.0, 4.3, 45.0, 1.2, 1.0, SolverSettings())

        # #10: bundle_length_mm continuity & asymmetric port-only comp_pitch_mm inheritance
        proj = make_template_project("glycol_chiller")
        self.assertAlmostEqual(
            proj.assembly.bundle_length_mm(1.8, 0.45),
            proj.assembly.bundle_length_mm(1.8, 0.45, 1.8),
            places=6,
        )
        g_asym = copy.deepcopy(proj.plate)
        g_asym.comp_pitch_mm = 3.0
        g_asym.delta = 0.4
        g_asym.asymmetric = True
        g_asym.D_port_cold = 40.0
        self.assertAlmostEqual(g_asym.b_mm, 2.6, places=6)
        self.assertAlmostEqual(g_asym.b_cold_mm, 2.6, places=6)

        # #17 & #15: Two-phase dp multiplier exact pure-liquid limit + unknown correlation rejection
        eng = PropertyEngine("coolprop")
        sat = eng.saturation_P("R134a", 400.0)
        for name in ("MSH1986", "Friedel1979", "Amalfi2016DP", "Homogeneous"):
            phi0, _ = eval_two_phase_dp_multiplier(name, proj.plate, sat, 50.0, 0.0, proj.solver)
            self.assertAlmostEqual(phi0, 1.0, places=6, msg=f"{name} failed x=0 limit")
        with self.assertRaises(ValueError):
            eval_evaporation("UnknownEvap", proj.plate, sat, 50.0, 0.5, 10000.0, proj.solver)
        with self.assertRaises(ValueError):
            eval_condensation("UnknownCond", proj.plate, sat, 50.0, 0.5, proj.solver)
        with self.assertRaises(ValueError):
            eval_two_phase_dp_multiplier("UnknownDP", proj.plate, sat, 50.0, 0.5, proj.solver)

        # #03: Extrapolated frozen incompressible state must set valid_domain=False
        st_frz = eng.state_HP("INCOMP::MPG-35%", -400000.0, 300.0)
        self.assertFalse(st_frz.valid_domain)
        self.assertTrue(bool(st_frz.domain_note))

        # #04: Unachievable inlet pressure (distributor dP > P_in) must raise ValueError
        bad_stream = copy.deepcopy(proj.operating.cold)
        bad_stream.P_in_kPa = 100.0
        bad_stream.dP_distributor_kPa = 110.0
        with self.assertRaises(ValueError):
            _resolve_inlet_state(bad_stream, eng)

        # #05: ASCII flow unit normalization and unknown unit rejection
        self.assertAlmostEqual(unit_to_kgs(3.6, "m3/h", 1000.0), 1.0, places=6)
        with self.assertRaises(ValueError):
            unit_to_kgs(10.0, "unknown_unit", 1000.0)

        # #02a: Disjoint plate ranges must NOT fall back to manufacturer bounds
        cands = screen_plate_library(
            proj,
            [PlateLibraryEntry(plate=proj.plate, exchanger_type="brazed", n_min=40, n_max=42)],
            SizingRequest(target_mode="Q_kW", target_value=1.0, n_min=10, n_max=20, enforce_dp_limit=False),
            eng,
        )
        self.assertFalse(cands[0].feasible)
        self.assertEqual(cands[0].status, "片数区间不相交")

        # #02b: Hard geometric interference (overlapping ports) must block sizing feasibility
        bad_geo = copy.deepcopy(proj)
        bad_geo.plate.L_h_port = 50.0
        bad_geo.plate.D_port = 54.0
        cand_bad = size_single_plate(
            bad_geo,
            SizingRequest(target_mode="Q_kW", target_value=1.0, n_min=50, n_max=50, enforce_dp_limit=False),
            eng,
        )
        self.assertFalse(cand_bad.feasible)
        self.assertIn("几何干涉", cand_bad.status)

    def test_audit_batch3_physics_and_hardening(self) -> None:
        """Regression checks for audit findings #01, #12, #13, #14, #18, #19, #20, #21, #23, #24, #25, #26."""
        import threading
        from openphe.correlations.single_phase import _eval_sp_single_angle, eval_single_phase
        from openphe.models.assembly import PassConfig
        from openphe.solver.multipass import (
            _cell_effectiveness,
            build_multipass_topology,
            solve_multipass_network_detailed,
        )
        from openphe.solver.pressure_drop import port_pressure_drop_Pa

        eng = PropertyEngine("coolprop")

        # #01: Multipass F_mp without artificial 0.65 floor & exact arrangement inversion
        topo_21 = build_multipass_topology(20, 20, 2, 1, arrangement="counter")
        mp_21 = solve_multipass_network_detailed(
            topo_21, UA_total=10000.0, C_hot=1000.0, C_cold=1000.0,
        )
        self.assertTrue(mp_21.converged)
        self.assertLess(mp_21.F_mp, 0.30)
        self.assertAlmostEqual(mp_21.F_mp, 0.2074, delta=0.02)
        eps_check = _cell_effectiveness(10.0 * mp_21.F_mp, 1.0, True)
        self.assertAlmostEqual(eps_check, mp_21.eps_net, delta=1e-3)

        mp_pc = solve_multipass_network_detailed(
            topo_21, UA_total=5000.0, C_hot=1000.0, C_cold=1e9,
        )
        self.assertTrue(mp_pc.converged)
        self.assertAlmostEqual(_cell_effectiveness(5.0 * mp_pc.F_mp, 1e-6, True), mp_pc.eps_net, delta=1e-3)

        # #12: H/M/L thermal mixing equal-dP flow split convergence
        p_mix = PlateGeometry(
            L_p=500.0, W_p=200.0, b_press=2.0, pitch=7.0, beta=45.0,
            thermal_mixing=True, beta_H=60.0, beta_L=30.0, frac_H=0.5, frac_M=0.0, frac_L=0.5,
        )
        sv_mix = make_template_project("glycol_chiller").solver
        st_w = eng.state_TP("Water", 25.0, 200.0)
        G_200 = 200.0 * st_w.mu / (p_mix.hot_channel.De_mm * 1e-3)
        ev_mix = eval_single_phase("Martin1996", p_mix, st_w, G_200, sv_mix)
        self.assertGreater(ev_mix.Nu, 0.0)
        self.assertGreater(ev_mix.f_darcy, 0.0)
        # Verify mixed friction lies strictly between pure-L and pure-H at same Re
        _, f_H = _eval_sp_single_angle("Martin1996", ev_mix.Re, st_w.Pr, 60.0, p_mix.Phi, 1.0, sv_mix)
        _, f_L = _eval_sp_single_angle("Martin1996", ev_mix.Re, st_w.Pr, 30.0, p_mix.Phi, 1.0, sv_mix)
        self.assertLess(f_L, ev_mix.f_darcy)
        self.assertLess(ev_mix.f_darcy, f_H)

        # #13: 2/2 vertical multipass gravity cancellation & uneven pass channels [2, 1]
        p_22 = make_template_project("glycol_chiller")
        p_22.assembly.orientation = "vertical"
        p_22.passes = PassConfig(2, 2, "counter")
        r_22 = solve_project(p_22, eng)
        self.assertTrue(r_22.converged)
        self.assertLess(abs(r_22.dp_hot.gravity_kPa), 0.3)
        self.assertLess(abs(r_22.dp_cold.gravity_kPa), 0.3)

        p_uneven = make_template_project("glycol_chiller")
        p_uneven.assembly.n_total = 7  # 3 hot channels -> [2, 1] across 2 passes
        p_uneven.passes = PassConfig(2, 1, "counter")
        # The original 12 m³/h case exceeds the available 300 kPa absolute pressure.
        invalid = solve_project(p_uneven, eng)
        self.assertGreater(invalid.dp_hot.total_kPa, p_uneven.operating.hot.P_in_kPa)
        self.assertFalse(invalid.property_domain_valid)
        self.assertFalse(invalid.converged)
        p_uneven.operating.hot.flow_value = p_uneven.operating.cold.flow_value = 1.5
        r_uneven = solve_project(p_uneven, eng)
        self.assertTrue(r_uneven.converged)
        p_even = copy.deepcopy(p_uneven)
        p_even.assembly.n_total = 9  # 4 hot channels -> [2, 2] across 2 passes
        r_even = solve_project(p_even, eng)
        self.assertTrue(r_even.converged)
        # [2, 1] has 1 narrow channel in pass 2 (~4x local dP vs pass 1), so friction > 1.8x of [2, 2]
        self.assertGreater(r_uneven.dp_hot.friction_kPa, r_even.dp_hot.friction_kPa * 1.8)

        # #14 & #18: Split-density port dP, parallel BVP independent G* residual, reversed streams
        p_port = PlateGeometry(D_port=30.0)
        dp_split, _ = port_pressure_drop_Pa(0.5, 1000.0, 50.0, p_port, n_pass=1, side="hot")
        dp_avg_old = 1.5 * (0.5 / p_port.hot_channel.A_port_m2) ** 2 / (2.0 * 525.0)
        self.assertGreater(dp_split, dp_avg_old * 5.0)

        p_par = make_template_project("glycol_chiller")
        p_par.passes = PassConfig(1, 1, "parallel")
        p_par.solver.solver_method = "bvp"
        p_par.solver.n_segments = 24
        r_par = solve_project(p_par, eng)
        self.assertTrue(r_par.converged)
        self.assertLess(r_par.cell_residual_pct, 2.0)

        p_rev = make_template_project("glycol_chiller")
        p_rev.operating.hot.T_in_C = 5.0
        p_rev.operating.cold.T_in_C = 35.0
        r_rev = solve_project(p_rev, eng)
        self.assertFalse(r_rev.converged)

        # #19 & #20: Part-load <=0% rejection & 100% full-seg fidelity; calibration distinct-flow guard
        base = make_template_project("glycol_chiller")
        with self.assertRaises(ValueError):
            run_part_load_matrix(base, (0.0, 100.0), engine=eng)
        pl_100 = run_part_load_matrix(base, (100.0,), engine=eng)[0]
        r_design = solve_project(base, eng)
        self.assertAlmostEqual(pl_100.Q_kW, r_design.Q_total_kW, delta=0.05)

        dup_pts = [
            CalibrationPoint("D1", 10.0, "m³/h", 10.0, "m³/h", 35.0, 5.0, 150.0, 10.0, 12.0),
            CalibrationPoint("D2", 10.0, "m³/h", 10.0, "m³/h", 35.0, 5.0, 151.0, 10.1, 12.1),
        ]
        cal_dup = run_calibration(base, dup_pts, eng, fit_mode="power_law")
        self.assertFalse(cal_dup.success)

        # #21 & #23: Zeotropic glide basis, incompressible sat rejection, thread-local warnings, LRU bound
        p_bub = eng.saturation_pressure_at_T("R407C", 5.0, basis="bubble")
        p_mid = eng.saturation_pressure_at_T("R407C", 5.0, basis="midpoint")
        p_dew = eng.saturation_pressure_at_T("R407C", 5.0, basis="dew")
        self.assertLess(p_dew, p_mid)
        self.assertLess(p_mid, p_bub)
        with self.assertRaises(ValueError):
            eng.saturation_pressure_at_T("INCOMP::MPG-35%", 5.0)

        # Thread-local fallback warning isolation
        eng_tl = PropertyEngine("coolprop")
        w_t1: list[str] = []
        w_t2: list[str] = []

        def _t1() -> None:
            eng_tl.consume_fallback_warnings()
            eng_tl._record_fallback("T1_FLUID", "TP", RuntimeError("t1_note"))
            w_t1.extend(eng_tl.consume_fallback_warnings())

        def _t2() -> None:
            w_t2.extend(eng_tl.consume_fallback_warnings())

        th1 = threading.Thread(target=_t1)
        th2 = threading.Thread(target=_t2)
        th1.start()
        th2.start()
        th1.join()
        th2.join()
        self.assertEqual(len(w_t1), 1)
        self.assertEqual(len(w_t2), 0)

        # #24: Concurrent cross-instance PlateLibrary writes preserve both entries
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "concurrent_lib.json"
            lib_a = PlateLibrary(lib_path)
            lib_b = PlateLibrary(lib_path)
            lib_a.upsert(PlateLibraryEntry(plate=PlateGeometry(name="Concurrent-A"), exchanger_type="brazed"))
            lib_b.upsert(PlateLibraryEntry(plate=PlateGeometry(name="Concurrent-B"), exchanger_type="brazed"))
            lib_c = PlateLibrary(lib_path)
            names = {e.plate.name for e in lib_c.entries}
            self.assertIn("Concurrent-A", names)
            self.assertIn("Concurrent-B", names)

        # #26: Cooperative cancel_check raises InterruptedError
        with self.assertRaises(InterruptedError):
            solve_project(base, eng, cancel_check=lambda: True)

        # #25/#26: MainWindow failed solve clears stale result snapshot
        from PySide6.QtWidgets import QApplication, QMessageBox
        from openphe.gui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        win = MainWindow()
        try:
            win.run_simulation_sync()
            self.assertIsNotNone(win._last_result)
            self.assertIsNotNone(win._last_snapshot_project)
            # Simulate failed solve via direct handler with monkeypatched QMessageBox
            orig_crit = QMessageBox.critical
            QMessageBox.critical = staticmethod(lambda *args, **kwargs: QMessageBox.StandardButton.Ok)
            try:
                win._on_solve_failed(win._solve_seq, "forced test error")
            finally:
                QMessageBox.critical = orig_crit
            self.assertIsNone(win._last_result)
            self.assertIsNone(win._last_snapshot_project)
        finally:
            win.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)


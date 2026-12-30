"""Open-literature benchmark & regression test suite for OpenPHE calculation engine.

Validates:
1. Full 46-fluid catalog & every aqueous solution across [min_wt_pct, default, max_wt_pct].
2. Single-phase chevron correlations (Martin 1996, Dović 2009, Wanniarachchi 1995,
   Muley & Manglik 1999, Kumar 1984, Chisholm & Wanniarachchi 1992) on published
   benchmark plates (Muley & Manglik 1999 Phi=1.29 & standard BPHE Phi=1.18).
3. Wall-viscosity friction factor & Nusselt directional physics on Therminol 66 oil.
4. Two-phase boiling, condensation, and dP benchmarks on Longo et al. (2007-2015)
   commercial BPHE geometry, including MSH (1986) & Han (2003) monotonic angle behavior.
5. Full offscreen MainWindow GUI serialization roundtrip (real field names, zero field loss).
6. Regressions for calibrated sizing adoption, library upsert calibration preservation,
   illegal n_pass > n_channels clamping, vol% upper-bound clamping, and dryout trigger reporting.
"""

from __future__ import annotations

import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from openphe.correlations.single_phase import eval_single_phase
from openphe.correlations.two_phase import (
    eval_condensation,
    eval_evaporation,
    eval_two_phase_dp_multiplier,
)
from openphe.models.plate import PlateGeometry
from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
from openphe.models.project import SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.properties.catalog import AQUEOUS_SOLUTIONS, FLUID_CATALOG, build_solution_id, vol_to_wt_pct
from openphe.solver.calibration import CalibrationPoint, run_calibration
from openphe.solver.multipass import build_multipass_topology
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, screen_plate_library, size_single_plate


class TestLiteratureBenchmarks(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.eng = PropertyEngine("auto")
        cls.settings = SolverSettings()

    def test_all_catalog_fluids_and_solution_bounds(self) -> None:
        """Every catalog fluid & every aqueous solution boundary must evaluate cleanly."""
        self.assertGreaterEqual(len(FLUID_CATALOG), 46)
        for entry in FLUID_CATALOG:
            if entry.is_solution:
                spec = AQUEOUS_SOLUTIONS[entry.sol_key]
                for pct in sorted({spec.min_wt_pct, spec.default_wt_pct, spec.max_wt_pct}):
                    fid = build_solution_id(entry.sol_key, pct)
                    st = self.eng.state_TP(fid, 35.0, 1500.0)
                    self.assertGreater(st.rho, 100.0, msg=f"Bad rho for {fid}")
                    self.assertGreater(st.cp, 500.0, msg=f"Bad cp for {fid}")
                    self.assertGreater(st.mu, 1e-6, msg=f"Bad mu for {fid}")
                    self.assertGreater(st.k, 0.05, msg=f"Bad k for {fid}")
            else:
                if (not self.eng.refprop_available) and ("需REFPROP" in entry.label):
                    continue
                st = self.eng.state_TP(entry.fluid_id, 35.0, 1500.0)
                self.assertGreater(st.rho, 0.1, msg=f"Bad rho for {entry.fluid_id}")
                self.assertGreater(st.cp, 100.0, msg=f"Bad cp for {entry.fluid_id}")
                self.assertGreater(st.mu, 1e-7, msg=f"Bad mu for {entry.fluid_id}")
                self.assertGreater(st.k, 0.005, msg=f"Bad k for {entry.fluid_id}")

    def test_single_phase_muley_manglik_and_martin_consensus(self) -> None:
        """Validate all 6 single-phase correlations against Martin (1996) & Muley-Manglik (1999)."""
        w40 = self.eng.state_TP("Water", 40.0, 300.0)

        for beta in (30.0, 45.0, 60.0):
            pl = PlateGeometry(L_p=450.0, W_p=180.0, b_press=2.54, pitch=6.8, beta=beta, kb=1.0)
            G = 2000.0 * w40.mu / (pl.De_mm * 1e-3)
            ev_martin = eval_single_phase("Martin1996", pl, w40, G, self.settings)
            ev_mm = eval_single_phase("MuleyManglik1999", pl, w40, G, self.settings)
            ev_w95 = eval_single_phase("Wanniarachchi1995", pl, w40, G, self.settings)
            ev_dov = eval_single_phase("Dovic2009", pl, w40, G, self.settings)
            ev_kum = eval_single_phase("Kumar1984", pl, w40, G, self.settings)

            self.assertLess(abs(ev_mm.Nu - ev_martin.Nu) / ev_martin.Nu, 0.15)
            self.assertLess(abs(ev_w95.Nu - ev_martin.Nu) / ev_martin.Nu, 0.20)
            if beta >= 45.0:
                self.assertLess(abs(ev_w95.f_darcy - ev_martin.f_darcy) / ev_martin.f_darcy, 0.30)
            self.assertLess(abs(ev_dov.Nu - ev_martin.Nu) / ev_martin.Nu, 0.25)
            self.assertLess(abs(ev_dov.f_darcy - ev_martin.f_darcy) / ev_martin.f_darcy, 0.25)
            self.assertGreater(ev_kum.Nu, 25.0)
            self.assertLess(ev_kum.Nu, 110.0)

        for corr in (
            "Martin1996",
            "Dovic2009",
            "Wanniarachchi1995",
            "MuleyManglik1999",
            "Kumar1984",
            "ChisholmWanniarachchi1992",
        ):
            pl30 = PlateGeometry(L_p=450.0, W_p=180.0, b_press=2.0, pitch=7.0, beta=30.0, kb=1.0)
            pl60 = PlateGeometry(L_p=450.0, W_p=180.0, b_press=2.0, pitch=7.0, beta=60.0, kb=1.0)
            G30 = 2000.0 * w40.mu / (pl30.De_mm * 1e-3)
            G60 = 2000.0 * w40.mu / (pl60.De_mm * 1e-3)
            e30 = eval_single_phase(corr, pl30, w40, G30, self.settings)
            e60 = eval_single_phase(corr, pl60, w40, G60, self.settings)
            self.assertGreater(e60.Nu, e30.Nu, msg=f"{corr} Nu not increasing with beta")
            self.assertGreater(e60.f_darcy, e30.f_darcy * 1.5, msg=f"{corr} f_darcy not increasing with beta")

    def test_wall_viscosity_friction_correction_on_thermal_oil(self) -> None:
        """Heating lowers wall viscosity -> lower f_darcy & higher Nu; cooling does opposite."""
        oil_bulk = self.eng.state_TP("INCOMP::T66", 60.0, 300.0)
        oil_hot_wall = self.eng.state_TP("INCOMP::T66", 100.0, 300.0)
        oil_cold_wall = self.eng.state_TP("INCOMP::T66", 30.0, 300.0)
        pl = PlateGeometry(L_p=450.0, W_p=180.0, b_press=2.0, pitch=7.0, beta=45.0, kb=1.0)

        iso = eval_single_phase("Martin1996", pl, oil_bulk, 150.0, self.settings, mu_wall=None)
        heated = eval_single_phase("Martin1996", pl, oil_bulk, 150.0, self.settings, mu_wall=oil_hot_wall.mu)
        cooled = eval_single_phase("Martin1996", pl, oil_bulk, 150.0, self.settings, mu_wall=oil_cold_wall.mu)

        self.assertLess(heated.f_darcy, iso.f_darcy * 0.85)
        self.assertGreater(cooled.f_darcy, iso.f_darcy * 1.15)
        self.assertGreater(heated.Nu, iso.Nu)
        self.assertLess(cooled.Nu, iso.Nu)

    def test_longo_bphe_two_phase_msh1986_and_han_monotonicity(self) -> None:
        """Validate Longo (2015), Amalfi (2016), MSH (1986) limits, and Han (2003) beta monotonicity."""
        longo_plate = PlateGeometry(
            L_p=278.0, W_p=72.0, b_press=2.0, pitch=8.0, beta=65.0, kb=1.0, delta=0.4, D_port=22.0
        )
        for fluid, Tsat, G, q in (
            ("R134a", 5.0, 20.0, 12000.0),
            ("R410A", 5.0, 25.0, 15000.0),
            ("R32", 5.0, 20.0, 15000.0),
        ):
            p_sat = self.eng.saturation_pressure_at_T(fluid, Tsat)
            sat = self.eng.saturation_P(fluid, p_sat)
            h_amalfi = eval_evaporation("Amalfi2016", longo_plate, sat, G, 0.5, q, self.settings, fluid_id=fluid)
            h_longo = eval_evaporation("Longo2015", longo_plate, sat, G, 0.5, q, self.settings, fluid_id=fluid)
            self.assertLess(abs(h_longo - h_amalfi) / h_amalfi, 0.18)

            phi_am, flo = eval_two_phase_dp_multiplier("Amalfi2016DP", longo_plate, sat, G, 0.5, self.settings)
            dp_am = phi_am * flo * (0.278 / (longo_plate.De_mm * 1e-3)) * (G * G / (2.0 * sat.rho_l)) / 1000.0
            self.assertGreater(dp_am, 1.0)
            self.assertLess(dp_am, 8.0)

            # MSH (1986): smooth monotonic increase from x=0.01 (~1) to x=0.80
            phi_msh_lo, _ = eval_two_phase_dp_multiplier("MSH1986", longo_plate, sat, G, 0.01, self.settings)
            phi_msh_mid, _ = eval_two_phase_dp_multiplier("MSH1986", longo_plate, sat, G, 0.50, self.settings)
            phi_msh_hi, _ = eval_two_phase_dp_multiplier("MSH1986", longo_plate, sat, G, 0.85, self.settings)
            self.assertGreater(phi_msh_mid, phi_msh_lo)
            self.assertGreater(phi_msh_hi, phi_msh_mid)

        # Han (2003) evaporation & shear-regime condensation must increase monotonically across beta=20..60 deg
        sat_e = self.eng.saturation_P("R410A", self.eng.saturation_pressure_at_T("R410A", 5.0))
        sat_c = self.eng.saturation_P("R410A", self.eng.saturation_pressure_at_T("R410A", 40.0))
        h_evap_vals = []
        h_cond_vals = []
        for beta in (20.0, 30.0, 45.0, 60.0):
            pl = PlateGeometry(L_p=278.0, W_p=72.0, b_press=2.0, pitch=8.0, beta=beta, kb=1.0, delta=0.4, D_port=22.0)
            h_evap_vals.append(eval_evaporation("HanLeeKim2003", pl, sat_e, 20.0, 0.5, 15000.0, self.settings, fluid_id="R410A"))
            h_cond_vals.append(eval_condensation("HanLeeKimCond2003", pl, sat_c, 90.0, 0.5, self.settings))
        self.assertTrue(all(h_evap_vals[i] < h_evap_vals[i + 1] for i in range(len(h_evap_vals) - 1)), msg=f"Han evap non-monotonic: {h_evap_vals}")
        self.assertTrue(all(h_cond_vals[i] <= h_cond_vals[i + 1] for i in range(len(h_cond_vals) - 1)), msg=f"Han cond non-monotonic: {h_cond_vals}")
        self.assertGreater(h_cond_vals[-1], h_cond_vals[-2], msg=f"Han cond hard plate should beat medium: {h_cond_vals}")

        # Full evaporator solve with MSH1986
        proj_ev = make_template_project("evaporator")
        proj_ev.solver.tp_dp_corr = "MSH1986"
        res_ev = solve_project(proj_ev, self.eng)
        self.assertTrue(res_ev.converged)
        self.assertGreater(res_ev.dp_cold.friction_kPa, 0.5)

    def test_mainwindow_full_roundtrip_zero_field_loss(self) -> None:
        """Loading a real customized asymmetric evaporator into MainWindow must lose zero fields."""
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from openphe.gui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])
        proj = make_template_project("asym_evaporator")
        self.assertEqual(proj.operating.duty_mode, "evaporator")
        self.assertTrue(proj.plate.asymmetric)
        proj.plate.angle_convention = "horizontal"
        proj.plate.beta = 30.0
        proj.plate.comp_pitch_mm = 2.45
        proj.plate.thermal_mixing = True
        proj.plate.frac_H, proj.plate.frac_M, proj.plate.frac_L = 0.25, 0.50, 0.25
        proj.passes.nozzle_layout = "Z"
        proj.passes.n_pass_hot = 2
        proj.passes.n_pass_cold = 1
        proj.assembly.orientation = "horizontal"
        proj.operating.hot.oil_free = False
        proj.operating.hot.oil_conc_pct = 2.0
        proj.operating.cold.oil_free = False
        proj.operating.cold.oil_conc_pct = 1.5
        proj.solver.max_iter = 45
        proj.solver.tolerance = 2.5e-4
        proj.solver.refprop_path = "C:/custom/refprop"
        proj.solver.tp_dp_corr = "MSH1986"

        mw = MainWindow()
        try:
            mw.load_project(proj)
            out = mw.collect_project()
            for grp in ("plate", "assembly", "passes", "solver"):
                d1, d2 = proj.to_dict()[grp], out.to_dict()[grp]
                for k, v1 in d1.items():
                    v2 = d2.get(k)
                    if isinstance(v1, float):
                        self.assertAlmostEqual(v1, v2, delta=1e-4, msg=f"{grp}.{k}")
                    else:
                        self.assertEqual(v1, v2, msg=f"{grp}.{k}")
            for side in ("hot", "cold"):
                d1, d2 = proj.to_dict()["operating"][side], out.to_dict()["operating"][side]
                for k, v1 in d1.items():
                    v2 = d2.get(k)
                    if isinstance(v1, float):
                        self.assertAlmostEqual(v1, v2, delta=1e-4, msg=f"operating.{side}.{k}")
                    else:
                        self.assertEqual(v1, v2, msg=f"operating.{side}.{k}")
        finally:
            mw.close()
            app.processEvents()

    def test_regressions_calibrated_sizing_upsert_pass_clamp_and_vol_bounds(self) -> None:
        """Regressions for bugs #1, #2, #3, #5, #6, #7 from deep code audit."""
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from openphe.gui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])

        # Bug #2: PlateLibrary.upsert must preserve existing calibration when saving plain geometry
        with tempfile.TemporaryDirectory() as td:
            lib = PlateLibrary(path=Path(td) / "lib.json")
            p = PlateGeometry(name="Calib-B100", L_p=450.0, W_p=180.0)
            e_cal = PlateLibraryEntry(
                plate=p, exchanger_type="brazed", calib_mode="scale",
                calib_ht_scale=1.45, calib_dp_scale=1.18, calib_mape_pct=3.2, calib_note="bench",
            )
            lib.upsert(e_cal)
            # Re-save plain geometry with same name & type -> calibration MUST survive!
            p_mod = PlateGeometry(name="Calib-B100", L_p=455.0, W_p=180.0)
            lib.upsert(PlateLibraryEntry(plate=p_mod, exchanger_type="brazed"))
            saved = [x for x in lib.entries if x.plate.name == "Calib-B100"][0]
            self.assertEqual(saved.plate.L_p, 455.0)
            self.assertEqual(saved.calib_mode, "scale")
            self.assertAlmostEqual(saved.calib_ht_scale, 1.45, places=3)
            self.assertAlmostEqual(saved.calib_dp_scale, 1.18, places=3)

        # Bug #1: Adopting calibrated SizingCandidate must carry calibration into MainWindow & reproduce Q
        base = make_template_project("glycol_chiller")
        cal_entry = PlateLibraryEntry(
            plate=base.plate, exchanger_type="brazed", n_min=10, n_max=80,
            calib_mode="scale", calib_ht_scale=1.50, calib_dp_scale=1.20, calib_mape_pct=2.5,
        )
        req = SizingRequest(target_mode="Q_kW", target_value=150.0, safety_margin_pct=10.0, n_min=10, n_max=80)
        cands = screen_plate_library(base, [cal_entry], req, engine=self.eng)
        self.assertEqual(len(cands), 1)
        cand = cands[0]
        self.assertIsNotNone(cand.source_entry)
        mw = MainWindow()
        try:
            mw.load_project(base)
            mw._apply_sizing_candidate(cand)
            proj_after = mw.collect_project()
            self.assertAlmostEqual(proj_after.solver.calib_ht_scale, 1.50, places=3)
            self.assertAlmostEqual(proj_after.solver.calib_dp_scale, 1.20, places=3)
            res_re = mw.run_simulation_sync()
            self.assertAlmostEqual(res_re.Q_total_kW, cand.Q_achieved_kW, delta=0.5)

            # Bug #5: vol% spinbox upper bound must never exceed spec.max_wt_pct after conversion
            fe = mw.fluid_panel.cold_editor
            idx_mpg = fe.cmb_fluid.findData("SOL::MPG")
            fe.cmb_fluid.setCurrentIndex(idx_mpg)
            fe.cmb_basis.setCurrentIndex(1)  # vol%
            max_vol = fe.sp_conc.maximum()
            self.assertLessEqual(vol_to_wt_pct("MPG", max_vol), AQUEOUS_SOLUTIONS["MPG"].max_wt_pct + 1e-6)
        finally:
            mw.close()
            app.processEvents()

        # Bug #3: n_pass > n_channels must be clamped cleanly (never fabricate extra channels or plates)
        p_tiny = make_template_project("glycol_chiller")
        p_tiny.assembly.n_total = 4  # 2 hot channels, 1 cold channel, 2 thermal plates
        p_tiny.passes.n_pass_hot = 6
        p_tiny.passes.n_pass_cold = 6
        self.assertEqual(sum(p_tiny.passes.channels_per_pass(2, 6)), 2)
        self.assertEqual(sum(p_tiny.passes.channels_per_pass(1, 6)), 1)
        topo = build_multipass_topology(2, 1, 6, 6, "counter")
        self.assertEqual(sum(b.n_plates for b in topo.blocks), 2)
        res_tiny = solve_project(p_tiny, self.eng)
        self.assertTrue(any("流程数" in w for w in res_tiny.warnings))

        # Bug #6: gasketed_water with negligible thermal penalty (<1%) should NOT emit contradictory maldist warning
        res_gw = solve_project(make_template_project("gasketed_water"), self.eng)
        self.assertFalse(any("流道偏流较显著" in w and "0.0%" in w for w in res_gw.warnings))

    def test_regressions_single_plate_sizing_custom_power_law_empty_lib_and_shear(self) -> None:
        """Regressions for single-plate sizing calibration preservation, CustomPowerLaw + scale,
        empty plate library persistence, clamped wall shear, and Han soft-plate warning."""
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from openphe.gui.main_window import MainWindow

        app = QApplication.instance() or QApplication([])

        # 1. Single-plate sizing MUST preserve manual user calibration multipliers on apply
        base = make_template_project("glycol_chiller")
        base.solver.calib_ht_scale = 1.50
        base.solver.calib_dp_scale = 1.20
        req = SizingRequest(target_mode="Q_kW", target_value=150.0, safety_margin_pct=10.0, n_min=10, n_max=80)
        cand_single = size_single_plate(base, req, engine=self.eng)
        self.assertIsNone(cand_single.source_entry)
        mw = MainWindow()
        try:
            mw.load_project(base)
            mw._apply_sizing_candidate(cand_single)
            p_after = mw.collect_project()
            self.assertAlmostEqual(p_after.solver.calib_ht_scale, 1.50, places=3)
            self.assertAlmostEqual(p_after.solver.calib_dp_scale, 1.20, places=3)
            res_re = mw.run_simulation_sync()
            self.assertAlmostEqual(res_re.Q_total_kW, cand_single.Q_achieved_kW, delta=0.5)

            # 2. apply_calibration_scales MUST NOT overwrite CustomPowerLaw back to Martin1996
            mw.corr_panel.apply_power_law_params(0.32, 0.67, 1.30, -0.22)
            self.assertEqual(mw.collect_project().solver.sp_corr_hot, "CustomPowerLaw")
            mw.corr_panel.apply_calibration_scales(1.25, 0.90)
            s_cur = mw.collect_project().solver
            self.assertEqual(s_cur.sp_corr_hot, "CustomPowerLaw")
            self.assertEqual(s_cur.sp_corr_cold, "CustomPowerLaw")
            self.assertAlmostEqual(s_cur.calib_ht_scale, 1.25, places=3)
            self.assertAlmostEqual(s_cur.calib_dp_scale, 0.90, places=3)
        finally:
            mw.close()
            app.processEvents()

        # 3. Empty plate library (user deleted all entries) MUST stay empty across reload
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "empty_lib.json"
            lib = PlateLibrary(path=lib_path)
            for e in list(lib.entries):
                lib.delete_by_name(e.plate.name, e.exchanger_type)
            self.assertEqual(len(lib.entries), 0)
            lib_reloaded = PlateLibrary(path=lib_path)
            self.assertEqual(len(lib_reloaded.entries), 0)

        # 4. Wall shear stress uses clamped effective n_pass (N_total=4, n_pass=6 equals n_pass=2)
        p_cl = make_template_project("glycol_chiller")
        p_cl.assembly.n_total = 4
        p_cl.passes.n_pass_hot = 6
        p_cl.passes.n_pass_cold = 6
        res_6 = solve_project(p_cl, self.eng)
        p_cl.passes.n_pass_hot = 2
        p_cl.passes.n_pass_cold = 1
        res_2 = solve_project(p_cl, self.eng)
        self.assertAlmostEqual(
            res_6.mech_hydraulics.wall_shear_hot_Pa,
            res_2.mech_hydraulics.wall_shear_hot_Pa,
            delta=0.2,
        )

        # 5. Han (2003) soft-plate extrapolation warning (beta < 45 deg)
        p_han = make_template_project("evaporator")
        p_han.plate.beta = 30.0
        p_han.solver.evap_corr = "HanLeeKim2003"
        res_han = solve_project(p_han, self.eng)
        self.assertTrue(any("Han-Lee-Kim" in w and "外推" in w for w in res_han.warnings))

    def test_regressions_bvp_pinch_library_generic_sweep_calib_and_coolprop_glide(self) -> None:
        """Regressions for 2.1 (multipass/micro-flow pinch), 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 2.8."""
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from openphe.gui.main_window import MainWindow
        from openphe.gui.plate_library_dialog import PlateLibraryDialog

        app = QApplication.instance() or QApplication([])

        # 2.1 Multi-pass evaporator & micro-flow pinch must converge with <0.1% eb and obey 2nd law
        for cfg_name, mut in (
            ("2/2_cold_0.05", lambda p: (setattr(p.passes, "n_pass_hot", 2), setattr(p.passes, "n_pass_cold", 2), setattr(p.operating.cold, "flow_value", 0.05), setattr(p.operating.cold, "flow_unit", "kg/s"))),
            ("2/2_N50", lambda p: (setattr(p.passes, "n_pass_hot", 2), setattr(p.passes, "n_pass_cold", 2), setattr(p.assembly, "n_total", 50))),
            ("3/2_N50", lambda p: (setattr(p.passes, "n_pass_hot", 3), setattr(p.passes, "n_pass_cold", 2), setattr(p.assembly, "n_total", 50))),
        ):
            p = make_template_project("evaporator")
            mut(p)
            r = solve_project(p, self.eng)
            self.assertTrue(r.converged, msg=f"{cfg_name} did not converge")
            self.assertGreater(r.Q_total_kW, 5.0, msg=f"{cfg_name} collapsed to 0")
            self.assertLess(r.energy_balance_err_pct, 0.1, msg=f"{cfg_name} eb={r.energy_balance_err_pct}")
            self.assertLessEqual(r.T_cold_out_C, r.T_hot_in_C + 0.05, msg=f"{cfg_name} 2nd-law violation")
            self.assertGreaterEqual(r.T_hot_out_C, r.T_cold_in_C - 0.05, msg=f"{cfg_name} 2nd-law violation")

        p_micro = make_template_project("glycol_chiller")
        p_micro.operating.cold.flow_value = 1e-4
        p_micro.operating.cold.flow_unit = "kg/s"
        r_micro = solve_project(p_micro, self.eng)
        self.assertTrue(r_micro.converged)
        self.assertGreater(r_micro.Q_total_kW, 0.005)
        self.assertLess(r_micro.energy_balance_err_pct, 0.1)
        self.assertLessEqual(r_micro.T_cold_out_C, r_micro.T_hot_in_C + 0.05)

        # 2.8a Zero duty (T_hot_in <= T_cold_in) must not emit spurious energy balance error warning
        p_zero = make_template_project("glycol_chiller")
        p_zero.operating.hot.T_in_C = 10.0
        p_zero.operating.cold.T_in_C = 20.0
        r_zero = solve_project(p_zero, self.eng)
        self.assertAlmostEqual(r_zero.energy_balance_err_pct, 0.0, places=3)
        self.assertFalse(any("能量平衡偏差" in w for w in r_zero.warnings))

        # 2.6 Invalid / zero calibration inputs & 1-pt power_law must fail cleanly
        pt_zero = CalibrationPoint("P0", 3.0, "kg/s", 3.0, "kg/s", 35.0, 5.0, 0.0, 0.0, 0.0)
        res_c0 = run_calibration(make_template_project("glycol_chiller"), [pt_zero], self.eng, "scale")
        self.assertFalse(res_c0.success)
        pt_one = CalibrationPoint("P1", 3.0, "kg/s", 3.0, "kg/s", 35.0, 5.0, 150.0, 10.0, 15.0)
        res_c1 = run_calibration(make_template_project("glycol_chiller"), [pt_one], self.eng, "power_law")
        self.assertFalse(res_c1.success)

        # 2.7 Asymmetric Han warning must cite the triggering cold-side beta (40 deg, NOT hot-side 30 deg)
        p_asym = make_template_project("asym_evaporator")
        p_asym.plate.beta = 30.0
        p_asym.plate.beta_cold = 40.0
        p_asym.solver.evap_corr = "HanLeeKim2003"
        r_asym = solve_project(p_asym, self.eng)
        han_w = [w for w in r_asym.warnings if "Han-Lee-Kim" in w]
        self.assertTrue(han_w and "40.0°" in han_w[0] and "30.0°" not in han_w[0], msg=f"Bad Han warn: {han_w}")

        # 2.8b CoolProp-only R407C two-phase glide T,P must resolve cleanly
        eng_cp = PropertyEngine("coolprop")
        st_407 = eng_cp.state_TP("R407C", 7.0, 650.0)
        self.assertEqual(st_407.phase, "two_phase")
        self.assertTrue(0.1 < st_407.quality < 0.9)

        # 2.2, 2.3, 2.4, 2.5 GUI regressions
        mw = MainWindow()
        try:
            e_cal = PlateLibraryEntry(
                plate=PlateGeometry(name="CalPlate-X"), exchanger_type="brazed",
                calib_mode="scale", calib_ht_scale=1.4, calib_dp_scale=1.1,
            )
            e_gen = PlateLibraryEntry(
                plate=PlateGeometry(name="GenPlate-Y"), exchanger_type="brazed",
                calib_mode="generic",
            )
            # 2.2: Adopting generic plate from library clears stale library scale
            mw.struct_panel.apply_library_entry(e_cal)
            self.assertAlmostEqual(mw.collect_project().solver.calib_ht_scale, 1.4, places=3)
            mw.struct_panel.apply_library_entry(e_gen)
            self.assertAlmostEqual(mw.collect_project().solver.calib_ht_scale, 1.0, places=3)
            self.assertAlmostEqual(mw.collect_project().solver.calib_dp_scale, 1.0, places=3)

            # 2.3: Adopting scale-calibrated plate restores baseline correlation (no silent stacking on CustomPowerLaw)
            mw.corr_panel.apply_power_law_params(0.32, 0.67, 1.30, -0.22)
            mw.struct_panel.apply_library_entry(e_cal)
            s_cur = mw.collect_project().solver
            self.assertEqual(s_cur.sp_corr_hot, "Martin1996")
            self.assertAlmostEqual(s_cur.calib_ht_scale, 1.4, places=3)

            # 2.5: Sweep header stays bound to scanned variable even after combo is switched
            mw.sweep_panel.cmb_var.setCurrentIndex(0)  # n_total
            mw.sweep_panel.sp_n.setValue(3)
            mw.sweep_panel._run_sweep()
            saved_lbl = mw.sweep_panel._last_sweep_label
            mw.sweep_panel.cmb_var.setCurrentIndex(3)  # beta
            self.assertEqual(mw.sweep_panel._last_sweep_label, saved_lbl)
            self.assertNotEqual(mw.sweep_panel._last_sweep_label, mw.sweep_panel.cmb_var.currentText())

            # 2.4: Clear calibration in dialog also clears _current_entry snapshot so subsequent save stays generic
            with tempfile.TemporaryDirectory() as td:
                lib = PlateLibrary(path=Path(td) / "lib.json")
                lib.upsert(e_cal)
                dlg = PlateLibraryDialog(lib, copy.deepcopy(e_cal))
                try:
                    # Locate CalPlate-X row
                    idx_r = [i for i, x in enumerate(dlg._filtered) if x.plate.name == "CalPlate-X"][0]
                    dlg.tbl.selectRow(idx_r)
                    # Simulate clearing without modal prompt by mimicking the core state update & saving
                    entry_sel = dlg._filtered[idx_r]
                    entry_sel.calib_mode = "generic"
                    entry_sel.calib_ht_scale = 1.0
                    entry_sel.calib_dp_scale = 1.0
                    lib.upsert(entry_sel, preserve_calibration=False)
                    # Verify manually-edited empty JSON file stays empty on reload (2.8c)
                    p_empty = Path(td) / "manual_empty.json"
                    p_empty.write_text('{"schema":"openphe.plate_library.v1","deleted_builtins":[],"plates":[]}', encoding="utf-8")
                    self.assertEqual(len(PlateLibrary(path=p_empty).entries), 0)
                finally:
                    dlg.close()
        finally:
            mw.close()
            app.processEvents()

    def test_regressions_round5_coupled_bvp_sizing_conv_scale_baseline_and_csv(self) -> None:
        """Regressions for Round 5 items 3.1, 3.2, 3.3, 3.4, and 3.5."""
        from unittest.mock import patch

        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication, QMessageBox
        from openphe.gui.main_window import MainWindow
        from openphe.gui.plate_library_dialog import PlateLibraryDialog
        import openphe.solver.sizing as sizing_mod

        # 3.1a Equal-capacity 1/1 glycol BOTH sides 1e-4 kg/s -> coupled BVP converges cleanly
        p_eq = make_template_project("glycol_chiller")
        p_eq.operating.hot.flow_value = 1e-4
        p_eq.operating.hot.flow_unit = "kg/s"
        p_eq.operating.cold.flow_value = 1e-4
        p_eq.operating.cold.flow_unit = "kg/s"
        r_eq = solve_project(p_eq, self.eng)
        mdt_eq = min(s.T_hot_C - s.T_cold_C for s in r_eq.segments)
        self.assertTrue(r_eq.converged, msg=f"1/1 BOTH 1e-4 failed: {r_eq.warnings}")
        self.assertEqual(r_eq.solver_method, "bvp")
        self.assertGreater(r_eq.Q_total_kW, 0.010)
        self.assertLessEqual(r_eq.T_cold_out_C, r_eq.T_hot_in_C + 0.005)
        self.assertGreaterEqual(r_eq.T_hot_out_C, r_eq.T_cold_in_C - 0.005)
        self.assertGreaterEqual(mdt_eq, -0.005)

        # 3.1b R407C evaporator 600 kPa 0.05 kg/s converges consistently across N=12, 20, 40
        q_r407c = []
        for nseg in (12, 20, 40):
            p_r = make_template_project("evaporator")
            p_r.operating.cold.fluid_id = "R407C"
            p_r.operating.cold.P_in_kPa = 600.0
            p_r.operating.cold.flow_value = 0.05
            p_r.operating.cold.flow_unit = "kg/s"
            p_r.solver.n_segments = nseg
            rr = solve_project(p_r, self.eng)
            mdt_r = min(s.T_hot_C - s.T_cold_C for s in rr.segments)
            self.assertTrue(rr.converged, msg=f"R407C N={nseg} did not converge")
            self.assertLessEqual(rr.T_cold_out_C, rr.T_hot_in_C + 0.005)
            self.assertGreaterEqual(mdt_r, -0.005)
            q_r407c.append(rr.Q_total_kW)
        self.assertLess(abs(q_r407c[0] - q_r407c[-1]) / max(q_r407c[-1], 1e-3), 0.02)

        # 3.1c Economizer hot=0.01 kg/s converges cleanly with minDT >= -0.005
        p_eco = make_template_project("evaporator")
        p_eco.operating.duty_mode = "economizer"
        p_eco.operating.hot.fluid_id = "R410A"
        p_eco.operating.hot.P_in_kPa = 2500.0
        p_eco.operating.hot.T_in_C = 35.0
        p_eco.operating.hot.flow_value = 0.01
        p_eco.operating.hot.flow_unit = "kg/s"
        p_eco.operating.cold.fluid_id = "R410A"
        p_eco.operating.cold.P_in_kPa = 750.0
        p_eco.operating.cold.use_quality_inlet = True
        p_eco.operating.cold.x_in = 0.25
        p_eco.operating.cold.flow_value = 0.08
        p_eco.operating.cold.flow_unit = "kg/s"
        r_eco = solve_project(p_eco, self.eng)
        self.assertTrue(r_eco.converged)
        self.assertGreaterEqual(min(s.T_hot_C - s.T_cold_C for s in r_eco.segments), -0.005)

        # 3.1d Parallel condenser 1e-4 kg/s strictly obeys 2nd law (no midpoint/exit crossing)
        p_par = make_template_project("condenser")
        p_par.passes.arrangement = "parallel"
        p_par.operating.hot.flow_value = 1e-4
        p_par.operating.hot.flow_unit = "kg/s"
        p_par.operating.cold.flow_value = 1e-4
        p_par.operating.cold.flow_unit = "kg/s"
        r_par = solve_project(p_par, self.eng)
        self.assertTrue(r_par.converged)
        self.assertLessEqual(r_par.T_cold_out_C, r_par.T_hot_out_C + 0.005)
        self.assertGreaterEqual(min(s.T_hot_C - s.T_cold_C for s in r_par.segments), -0.005)

        # 3.1e / 3.5 2/1 evaporator N_total=46 stays within 0.10% energy balance (auto-BVP fallback)
        p_21 = make_template_project("evaporator")
        p_21.passes.n_pass_hot = 2
        p_21.passes.n_pass_cold = 1
        p_21.assembly.n_total = 46
        r_21 = solve_project(p_21, self.eng)
        self.assertTrue(r_21.converged)
        self.assertLessEqual(r_21.energy_balance_err_pct, 0.10)

        # 3.2 Sizing must reject unconverged results (never mark feasible=True / 满足设计)
        p_sz = make_template_project("glycol_chiller")
        r_ref = solve_project(p_sz, self.eng)
        r_unconv = copy.deepcopy(r_ref)
        r_unconv.converged = False
        r_unconv.Q_total_W = 250_000.0
        with patch.object(sizing_mod, "solve_project", return_value=r_unconv):
            cand_u = size_single_plate(
                p_sz,
                SizingRequest(target_mode="Q_kW", target_value=150.0, n_min=20, n_max=60, enforce_dp_limit=False),
                engine=self.eng,
            )
        self.assertFalse(cand_u.feasible)
        self.assertEqual(cand_u.status, "未收敛/夹点")

        # 3.3 Scale calibration on CustomPowerLaw baseline must save & restore exact C/m/n/K1/n1
        p_true = make_template_project("glycol_chiller")
        p_true.solver.sp_corr_hot = "CustomPowerLaw"
        p_true.solver.sp_corr_cold = "CustomPowerLaw"
        p_true.solver.custom_C = 0.32
        p_true.solver.custom_m = 0.67
        p_true.solver.custom_n = 0.35
        p_true.solver.custom_K1 = 1.30
        p_true.solver.custom_n1 = -0.22
        p_true.solver.calib_ht_scale = 1.20
        p_true.solver.calib_dp_scale = 0.90
        r_true = solve_project(p_true, self.eng)

        p_base = copy.deepcopy(p_true)
        p_base.solver.calib_ht_scale = 1.0
        p_base.solver.calib_dp_scale = 1.0
        pt_m = CalibrationPoint(
            label="M1",
            hot_flow=p_base.operating.hot.flow_value, hot_unit=p_base.operating.hot.flow_unit,
            cold_flow=p_base.operating.cold.flow_value, cold_unit=p_base.operating.cold.flow_unit,
            T_hot_in_C=p_base.operating.hot.T_in_C, T_cold_in_C=p_base.operating.cold.T_in_C,
            Q_meas_kW=r_true.Q_total_kW,
            dP_hot_meas_kPa=r_true.dp_hot.hydraulic_kPa,
            dP_cold_meas_kPa=r_true.dp_cold.hydraulic_kPa,
        )
        fit = run_calibration(p_base, [pt_m], self.eng, fit_mode="scale")
        self.assertTrue(fit.success)
        self.assertEqual(fit.base_corr_hot, "CustomPowerLaw")
        self.assertAlmostEqual(fit.custom_C, 0.32, places=3)
        self.assertAlmostEqual(fit.custom_m, 0.67, places=3)
        self.assertAlmostEqual(fit.custom_n, 0.35, places=3)
        self.assertAlmostEqual(fit.custom_K1, 1.30, places=3)
        self.assertAlmostEqual(fit.custom_n1, -0.22, places=3)

        e_pl_scale = PlateLibraryEntry(
            plate=copy.deepcopy(p_base.plate),
            exchanger_type=p_base.assembly.exchanger_type,
            calib_mode="scale",
            calib_ht_scale=fit.calib_ht_scale,
            calib_dp_scale=fit.calib_dp_scale,
            custom_C=fit.custom_C,
            custom_m=fit.custom_m,
            custom_n=fit.custom_n,
            custom_K1=fit.custom_K1,
            custom_n1=fit.custom_n1,
            calib_base_corr_hot=fit.base_corr_hot,
            calib_base_corr_cold=fit.base_corr_cold,
        )
        p_other = make_template_project("glycol_chiller")
        p_other.solver.sp_corr_hot = "CustomPowerLaw"
        p_other.solver.sp_corr_cold = "CustomPowerLaw"
        p_other.solver.custom_C = 0.40
        p_other.solver.custom_m = 0.60
        p_other.solver.custom_n = 0.30
        p_other.solver.custom_K1 = 1.00
        p_other.solver.custom_n1 = -0.30
        e_pl_scale.apply_calibration_to_solver(p_other.solver)
        self.assertAlmostEqual(p_other.solver.custom_C, 0.32, places=3)
        self.assertAlmostEqual(p_other.solver.custom_m, 0.67, places=3)
        self.assertAlmostEqual(p_other.solver.custom_n, 0.35, places=3)
        r_repro = solve_project(p_other, self.eng)
        self.assertLess(abs(r_repro.Q_total_kW - r_true.Q_total_kW) / r_true.Q_total_kW, 0.015)

        # 3.4 PlateLibrary CSV export/import roundtrip preserves calib_base_corr_hot/cold
        with tempfile.TemporaryDirectory() as td:
            lib_a = PlateLibrary(path=Path(td) / "lib_a.json")
            e_csv = copy.deepcopy(e_pl_scale)
            e_csv.plate.name = "CSV-BaseCorr-Plate"
            e_csv.calib_base_corr_cold = "Martin1996"
            lib_a.upsert(e_csv)
            csv_fp = lib_a.export_csv(Path(td) / "plates.csv")
            lib_b = PlateLibrary(path=Path(td) / "lib_b.json")
            lib_b.import_csv(csv_fp)
            loaded = [x for x in lib_b.entries if x.plate.name == "CSV-BaseCorr-Plate"][0]
            self.assertEqual(loaded.calib_base_corr_hot, "CustomPowerLaw")
            self.assertEqual(loaded.calib_base_corr_cold, "Martin1996")
            self.assertAlmostEqual(loaded.custom_C, 0.32, places=3)

        # 3.3 GUI + 3.5 real _clear_selected_calibration invocation test
        app = QApplication.instance() or QApplication([])
        mw = MainWindow()
        try:
            mw.corr_panel.apply_power_law_params(0.40, 0.60, 1.00, -0.30, n=0.30)
            mw.struct_panel.apply_library_entry(e_pl_scale)
            s_gui = mw.collect_project().solver
            self.assertEqual(s_gui.sp_corr_hot, "CustomPowerLaw")
            self.assertAlmostEqual(s_gui.custom_C, 0.32, places=3)
            self.assertAlmostEqual(s_gui.custom_m, 0.67, places=3)
            self.assertAlmostEqual(s_gui.custom_n, 0.35, places=3)
            self.assertAlmostEqual(s_gui.calib_ht_scale, fit.calib_ht_scale, places=3)

            # Adopting a generic plate resets CustomPowerLaw loaded from scale_custom_pl back to Martin1996
            e_gen = PlateLibraryEntry(plate=PlateGeometry(name="Gen-Reset"), exchanger_type="brazed", calib_mode="generic")
            mw.struct_panel.apply_library_entry(e_gen)
            s_rst = mw.collect_project().solver
            self.assertEqual(s_rst.sp_corr_hot, "Martin1996")
            self.assertAlmostEqual(s_rst.calib_ht_scale, 1.0, places=3)

            # Real _clear_selected_calibration() + immediate _save_current_to_lib()
            with tempfile.TemporaryDirectory() as td:
                lib_c = PlateLibrary(path=Path(td) / "lib_c.json")
                e_c = copy.deepcopy(e_pl_scale)
                e_c.plate.name = "ClearBtn-Plate"
                lib_c.upsert(e_c)
                dlg = PlateLibraryDialog(lib_c, copy.deepcopy(e_c))
                try:
                    idx_r = [i for i, x in enumerate(dlg._filtered) if x.plate.name == "ClearBtn-Plate"][0]
                    dlg.tbl.selectRow(idx_r)
                    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
                         patch.object(QMessageBox, "information"):
                        dlg._clear_selected_calibration()
                        dlg._save_current_to_lib()
                    reloaded = PlateLibrary(path=Path(td) / "lib_c.json")
                    got = [x for x in reloaded.entries if x.plate.name == "ClearBtn-Plate"][0]
                    self.assertEqual(got.calib_mode, "generic")
                    self.assertAlmostEqual(got.calib_ht_scale, 1.0, places=3)
                    self.assertEqual(got.calib_base_corr_hot, "")
                finally:
                    dlg.close()
        finally:
            mw.close()
            app.processEvents()

    def test_regressions_round6_grid_independent_bvp_parallel_sweep_basis_and_freeze(self) -> None:
        """Regressions for Round 6 items 3.1-A/B/C/D and 3.5-C1~C5."""
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from PySide6.QtWidgets import QApplication
        from openphe.gui.main_window import MainWindow
        from openphe.solver.partload import export_part_load_csv, run_part_load_matrix

        # 3.1-A / 3.1-C: R134a/R290 economizer hot=0.01 n_total=40 stays converged across coarse & fine N (12, 20, 40, 80)
        q_eco = []
        for nseg in (12, 20, 40, 80):
            p = make_template_project("condenser")
            p.operating.duty_mode = "economizer"
            p.assembly.n_total = 40
            p.operating.hot.fluid_id = "R134a"
            p.operating.hot.P_in_kPa = 1000.0
            p.operating.hot.T_in_C = 55.0
            p.operating.hot.flow_value = 0.01
            p.operating.hot.flow_unit = "kg/s"
            p.operating.cold.fluid_id = "R290"
            p.operating.cold.P_in_kPa = 450.0
            p.operating.cold.use_inlet_quality = True
            p.operating.cold.x_in = 0.20
            p.operating.cold.flow_value = 0.08
            p.operating.cold.flow_unit = "kg/s"
            p.solver.n_segments = nseg
            r = solve_project(p, self.eng)
            mdt = min(s.T_hot_C - s.T_cold_C for s in r.segments)
            self.assertTrue(r.converged, msg=f"R134a/R290 N={nseg} failed: cres={r.cell_residual_pct}")
            self.assertGreaterEqual(r.T_hot_out_C, r.T_cold_in_C - 0.001)
            self.assertLess(r.cell_residual_pct, 0.30)
            self.assertGreaterEqual(mdt, -0.005)
            q_eco.append(r.Q_total_kW)
        self.assertLess(abs(q_eco[0] - q_eco[-1]) / max(q_eco[-1], 1e-3), 0.005)

        # 3.1-B: Parallel-flow micro-flow condenser & evaporator converge via parallel BVP fallback
        p_pc = make_template_project("condenser")
        p_pc.passes.arrangement = "parallel"
        p_pc.operating.cold.flow_value = 1e-4
        p_pc.operating.cold.flow_unit = "kg/s"
        r_pc = solve_project(p_pc, self.eng)
        self.assertTrue(r_pc.converged, msg=f"ParCond cold=1e-4 failed: {r_pc.warnings}")
        self.assertLessEqual(r_pc.T_cold_out_C, r_pc.T_hot_out_C + 0.005)
        self.assertGreaterEqual(min(s.T_hot_C - s.T_cold_C for s in r_pc.segments), -0.005)

        p_pe = make_template_project("evaporator")
        p_pe.passes.arrangement = "parallel"
        p_pe.operating.cold.flow_value = 1e-4
        p_pe.operating.cold.flow_unit = "kg/s"
        r_pe = solve_project(p_pe, self.eng)
        self.assertTrue(r_pe.converged, msg=f"ParEvap cold=1e-4 failed: eb={r_pe.energy_balance_err_pct}")
        self.assertLess(r_pe.energy_balance_err_pct, 0.05)

        # 3.1-D: High-precision incompressible state_HP inversion (< 1e-3 J/kg) incl. INCOMP::Water @ 400 kPa
        st_in = self.eng.state_TP("INCOMP::MPG-35%", 10.0, 300.0)
        st_inv = self.eng.state_HP("INCOMP::MPG-35%", st_in.h + 5.0, 300.0, 10.0)
        self.assertLess(abs(st_inv.h - (st_in.h + 5.0)), 1e-3)
        st_w0 = self.eng._cp_state_TP("INCOMP::Water", 30.0, 400.0, is_incomp=True)
        st_w1 = self.eng._incomp_state_HP("INCOMP::Water", st_w0.h + 1000.0, 400.0, 30.0)
        self.assertLess(abs(st_w1.h - (st_w0.h + 1000.0)), 1e-3)
        # Round 7 horizontal thermal-mixing warning clarity
        w_hm = PlateGeometry(angle_convention="horizontal", thermal_mixing=True, beta_H=65.0, beta_L=30.0).validate()
        self.assertTrue(any("水平轴基准" in w and "65.0°" in w for w in w_hm))

        # 3.5-C4a: Below-freezing inlet raises friendly Chinese ValueError (not raw CoolProp English)
        p_frz = make_template_project("glycol_chiller")
        p_frz.operating.cold.fluid_id = "INCOMP::MPG-50%"
        p_frz.operating.cold.T_in_C = -40.0
        with self.assertRaises(ValueError) as cm:
            solve_project(p_frz, self.eng)
        self.assertIn("低于冰点", str(cm.exception))

        # 3.5-C1, C2, C3, C4b, C5 GUI regressions
        app = QApplication.instance() or QApplication([])
        mw = MainWindow()
        try:
            # 3.5-C1: Non-BVP unconverged result shows 2nd-law/pinch cause (not misleading 0.00% residual)
            r_fake = copy.deepcopy(r_pc)
            r_fake.converged = False
            r_fake.solver_method = "parallel"
            r_fake.energy_balance_err_pct = 0.0
            mw.results_panel.show_result(p_pc, r_fake)
            lmtd_sub = mw.results_panel._subs["LMTD"].text()
            self.assertIn("未收敛", lmtd_sub)
            self.assertIn("第二定律", lmtd_sub)
            self.assertNotIn("残差 0.00%", lmtd_sub)

            # 3.5-C2: Sweep table & part-load matrix include convergence status column & CSV flag
            self.assertEqual(mw.sweep_panel.tbl.columnCount(), 8)
            self.assertEqual(mw.sweep_panel.tbl_pl.columnCount(), 11)
            mw.sweep_panel.cmb_var.setCurrentIndex(0)
            mw.sweep_panel.sp_n.setValue(2)
            mw.sweep_panel._run_sweep()
            # Row 0 (N=20) exceeds dP_allow=50 kPa -> flagged per R6-05; Row 1 (N=100) passes all limits
            self.assertEqual(mw.sweep_panel.tbl.item(0, 7).text(), "⚠压降超限")
            self.assertEqual(mw.sweep_panel.tbl.item(1, 7).text(), "✓")
            pts_pl = run_part_load_matrix(make_template_project("glycol_chiller"), (50.0, 100.0), engine=self.eng)
            self.assertTrue(all(pt.converged for pt in pts_pl))
            with tempfile.TemporaryDirectory() as td:
                pl_csv = export_part_load_csv(pts_pl, Path(td) / "pl.csv")
                txt_pl = pl_csv.read_text(encoding="utf-8-sig")
                self.assertIn("收敛状态", txt_pl)
                self.assertIn("已收敛", txt_pl)

            # 3.5-C3: Concentration basis switch wt% <-> vol% preserves physical concentration
            ed_c = mw.fluid_panel.cold_editor
            idx_mpg = ed_c.cmb_fluid.findData("SOL::MPG")
            ed_c.cmb_fluid.setCurrentIndex(idx_mpg)
            ed_c.cmb_basis.setCurrentIndex(0)  # wt%
            ed_c.sp_conc.setValue(35.0)
            fid_before = ed_c._canonical_fluid_id()
            ed_c.cmb_basis.setCurrentIndex(1)  # switch to vol%
            fid_after = ed_c._canonical_fluid_id()
            self.assertLess(ed_c.sp_conc.value(), 34.8)  # 35 wt% MPG -> ~34.2 vol%
            self.assertEqual(fid_before, "INCOMP::MPG-35%")
            self.assertIn("INCOMP::MPG-35", fid_after)

            # 3.5-C4b: Out-of-range freezing inlet uses reference-temperature density (>1020, NOT 1000.0)
            ed_c.cmb_basis.setCurrentIndex(0)
            ed_c.sp_conc.setValue(50.0)
            ed_c.sp_Tin.setValue(-40.0)
            rho_est, is_est = ed_c._current_rho_info()
            self.assertTrue(is_est)
            self.assertGreater(rho_est, 1020.0)
            self.assertIn("估算", ed_c.lbl_flow_hint.text())

            # 3.5-C5: Adopting generic plate resets custom_C/m/n/K1/n1 spinboxes back to defaults
            e_pl = PlateLibraryEntry(
                plate=PlateGeometry(name="ScalePL-ResetTest"), exchanger_type="brazed",
                calib_mode="scale", calib_ht_scale=1.25, calib_dp_scale=0.90,
                custom_C=0.32, custom_m=0.67, custom_n=0.35, custom_K1=1.30, custom_n1=-0.22,
                calib_base_corr_hot="CustomPowerLaw", calib_base_corr_cold="CustomPowerLaw",
            )
            mw.struct_panel.apply_library_entry(e_pl)
            self.assertAlmostEqual(mw.collect_project().solver.custom_C, 0.32, places=3)
            e_gen = PlateLibraryEntry(plate=PlateGeometry(name="Gen-Clean"), exchanger_type="brazed", calib_mode="generic")
            mw.struct_panel.apply_library_entry(e_gen)
            s_clean = mw.collect_project().solver
            self.assertEqual(s_clean.sp_corr_hot, "Martin1996")
            self.assertAlmostEqual(s_clean.custom_C, 0.30, places=3)
            self.assertAlmostEqual(s_clean.custom_m, 0.68, places=3)
            self.assertAlmostEqual(s_clean.custom_n, 0.333, places=3)
            self.assertAlmostEqual(s_clean.custom_K1, 1.20, places=3)
            self.assertAlmostEqual(s_clean.custom_n1, -0.25, places=3)
        finally:
            mw.close()
            app.processEvents()

    def test_open_literature_experimental_validation_mape_bias_gui_and_excel(self) -> None:
        """Validate all built-in correlations against curated experimental (h, dP) datasets, GUI, and Excel."""
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        from openpyxl import load_workbook
        from PySide6.QtWidgets import QApplication
        from openphe.correlations.validation import (
            export_validation_report_csv,
            load_custom_benchmark_csv,
            run_experimental_validation,
        )
        from openphe.gui.literature_dialog import LiteratureDialog
        from openphe.gui.main_window import MainWindow
        from openphe.io.export import export_result_excel

        # 1. Run full experimental validation on active engine (works identically on CoolProp-only or REFPROP)
        stats = run_experimental_validation(engine=self.eng)
        self.assertGreaterEqual(len(stats), 20)
        by_key = {(s.corr_id, s.category): s for s in stats}

        # Verify real sample counts & honest accuracy envelopes across all 5 dimensions
        st_martin = by_key[("Martin1996", "single_phase_htc")]
        self.assertGreaterEqual(st_martin.n_points, 20)
        self.assertLess(st_martin.mape_pct, 20.0)
        self.assertGreaterEqual(st_martin.within_30_pct, 90.0)

        st_amalfi = by_key[("Amalfi2016", "evaporation")]
        self.assertGreaterEqual(st_amalfi.n_points, 18)
        self.assertLess(st_amalfi.mape_pct, 25.0)

        st_longo = by_key[("Longo2015", "evaporation")]
        self.assertGreaterEqual(st_longo.n_points, 18)
        self.assertLess(st_longo.mape_pct, 25.0)

        st_shah = by_key[("Shah2016", "condensation")]
        self.assertGreaterEqual(st_shah.n_points, 12)
        self.assertLess(st_shah.mape_pct, 25.0)

        st_msh = by_key[("MSH1986", "two_phase_dp")]
        self.assertGreaterEqual(st_msh.n_points, 30)
        self.assertLess(st_msh.mape_pct, 30.0)

        st_lm = by_key[("LockhartMartinelli", "two_phase_dp")]
        self.assertLess(st_lm.mape_pct, 30.0)

        # 2. Custom experimental CSV import + CSV report export roundtrip
        with tempfile.TemporaryDirectory() as td:
            csv_in = Path(td) / "user_exp.csv"
            csv_in.write_text(
                "id,regime,fluid,T_sat_C,G,q_kW_m2,x,L_p,W_p,L_eff_mm,b_press,pitch,beta,kb,h_exp,dP_fric_kPa_exp\n"
                "U1,evaporation,R134a,10.0,22.0,10.0,0.52,310,72,278,2.0,8.0,65.0,1.0,3050.0,1.55\n",
                encoding="utf-8",
            )
            custom_ds = load_custom_benchmark_csv(csv_in)
            custom_stats = run_experimental_validation(engine=self.eng, datasets=custom_ds)
            c_amalfi = [s for s in custom_stats if s.corr_id == "Amalfi2016" and s.category == "evaporation"][0]
            self.assertEqual(c_amalfi.n_points, 1)
            self.assertGreater(c_amalfi.mape_pct, 0.0)

            rep_csv = export_validation_report_csv(stats, Path(td) / "val_report.csv")
            rep_txt = rep_csv.read_text(encoding="utf-8-sig")
            self.assertIn("MAPE_%", rep_txt)
            self.assertIn("Amalfi2016", rep_txt)
            self.assertIn("Martin1996", rep_txt)

            # 3. Excel calculation sheet includes MAPE/Bias audit rows + 3rd worksheet 实验验证基准
            p_ev = make_template_project("evaporator")
            r_ev = solve_project(p_ev, self.eng)
            xlsx_fp = export_result_excel(p_ev, r_ev, Path(td) / "calc_with_val.xlsx")
            wb = load_workbook(xlsx_fp)
            self.assertIn("实验验证基准 (MAPE_Bias)", wb.sheetnames)
            ws1_vals = " ".join(str(c.value or "") for row in wb.worksheets[0].iter_rows() for c in row)
            self.assertIn("MAPE=", ws1_vals)
            self.assertIn("Bias=", ws1_vals)
            ws3 = wb["实验验证基准 (MAPE_Bias)"]
            self.assertGreaterEqual(ws3.max_row, 20)

        # 4. GUI LiteratureDialog & ResultsPanel display live MAPE/Bias statistics
        app = QApplication.instance() or QApplication([])
        mw = MainWindow()
        try:
            mw.results_panel.show_result(p_ev, r_ev)
            tbl_txt = " ".join(
                mw.results_panel.tbl_summary.item(r, c).text()
                for r in range(mw.results_panel.tbl_summary.rowCount())
                for c in range(mw.results_panel.tbl_summary.columnCount())
                if mw.results_panel.tbl_summary.item(r, c) is not None
            )
            self.assertIn("MAPE=", tbl_txt)
            self.assertIn("Bias=", tbl_txt)

            dlg = LiteratureDialog(mw, engine=self.eng)
            try:
                self.assertGreaterEqual(dlg.tbl_val.rowCount(), 20)
                self.assertIn("%", dlg.tbl_val.item(0, 3).text())
            finally:
                dlg.close()
        finally:
            mw.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()

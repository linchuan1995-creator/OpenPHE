"""Regression test suite for Round 3 (v0.1.4 -> v0.1.5) audit findings #01-#13."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import threading
import unittest
from collections import OrderedDict
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import CoolProp.CoolProp as CP
from fastapi.testclient import TestClient

from openphe.models.assembly import resolve_flow_directions
from openphe.models.plate_library import PlateLibraryEntry
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine, _RefpropDriver
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, screen_plate_library, size_single_plate
from openphe.web import server


def _make_fake_rp_driver(eng: PropertyEngine) -> _RefpropDriver:
    """Create a headless _RefpropDriver backed by CoolProp for PCHIP / state-machine tests."""
    drv = object.__new__(_RefpropDriver)
    drv.rp_dir = ""
    drv.version = "10.0-stub"
    drv.units = 21
    drv._lock = threading.RLock()
    drv._active_fluid = ""
    drv._z_cache = {}
    drv._pcrit_cache = {}
    drv._molar_cache = {}
    drv._mix_2p_tables = OrderedDict()
    drv._liq_hp_tables = OrderedDict()

    def _cp_name(rp_name: str) -> str:
        up = rp_name.upper()
        if up.startswith("R407C"):
            return "R407C"
        if up == "WATER":
            return "Water"
        return rp_name.replace(".MIX", "")

    def _resolve(rp_name: str):
        z = [0.23, 0.25, 0.52] if rp_name.upper().endswith(".MIX") else [1.0]
        return rp_name, z

    def _sat_p(rp_name: str, P_kPa: float):
        return eng.saturation_P(_cp_name(rp_name), P_kPa)

    def _pcrit(rp_name: str) -> float:
        return CP.PropsSI("Pcrit", _cp_name(rp_name)) / 1000.0

    def _call_rp(fld: str, ab: str, out: str, a: float, b: float, z: list[float]):
        cp_f = _cp_name(fld)
        if ab == "PQ":
            p_pa, q = float(a), float(b)
            t_k = CP.PropsSI("T", "P", p_pa, "Q", q, cp_f)
            h_v = CP.PropsSI("H", "P", p_pa, "Q", q, cp_f)
            d_v = CP.PropsSI("D", "P", p_pa, "Q", q, cp_f)
            return SimpleNamespace(ierr=0, herr="", Output=[t_k, h_v, d_v, q], q=q)
        if ab == "TP":
            t_k, p_pa = float(a), float(b)
            d_v = CP.PropsSI("D", "T", t_k, "P", p_pa, cp_f)
            h_v = CP.PropsSI("H", "T", t_k, "P", p_pa, cp_f)
            cp_v = CP.PropsSI("C", "T", t_k, "P", p_pa, cp_f)
            k_v = CP.PropsSI("L", "T", t_k, "P", p_pa, cp_f)
            mu_v = CP.PropsSI("V", "T", t_k, "P", p_pa, cp_f)
            return SimpleNamespace(ierr=0, herr="", Output=[d_v, h_v, cp_v, k_v, mu_v], q=-998.0)
        raise NotImplementedError(ab)

    drv._resolve_fluid_and_z = _resolve  # type: ignore[method-assign]
    drv.saturation_P = _sat_p  # type: ignore[method-assign]
    drv.p_crit_kPa = _pcrit  # type: ignore[method-assign]
    drv._call_rp = _call_rp  # type: ignore[method-assign]
    return drv


class _StubLibrary:
    def __init__(self, entries: list[PlateLibraryEntry]) -> None:
        self.entries = list(entries)

    def load(self) -> None:
        pass


class TestRoundThree(unittest.TestCase):
    def setUp(self) -> None:
        self.eng = PropertyEngine("coolprop")
        self.base_proj = make_template_project("glycol_chiller")
        self.base_proj.solver.property_backend = "coolprop"
        self.base_proj.solver.n_segments = 12

    # --- #01: Small positive dT energy balance & small negative dT rejection ---
    def test_01_small_delta_t_energy_balance_and_reversed_stream(self) -> None:
        p = copy.deepcopy(self.base_proj)
        p.operating.hot.fluid_id = "Water"
        p.operating.cold.fluid_id = "Water"
        p.operating.hot.T_in_C = 15.04
        p.operating.cold.T_in_C = 15.00
        p.operating.hot.P_in_kPa = 300.0
        p.operating.cold.P_in_kPa = 300.0
        p.operating.hot.flow_value = 2.0
        p.operating.cold.flow_value = 2.0

        res = solve_project(p, self.eng)
        self.assertTrue(res.converged, res.warnings)
        self.assertGreater(res.Q_total_kW, 0.05)
        self.assertLess(res.energy_balance_err_pct, 0.5)
        q_seg_sum = sum(s.Q_seg_W for s in res.segments)
        self.assertAlmostEqual(q_seg_sum, res.Q_total_W, delta=max(1.0, 0.005 * res.Q_total_W))

        # Sizing cannot falsely pass with unattainable duty on tiny dT
        req = SizingRequest(
            target_mode="Q_kW",
            target_value=res.Q_total_kW * 5.0,
            safety_margin_pct=0.0,
            n_min=40,
            n_max=50,
            n_step=10,
            enforce_dp_limit=False,
        )
        cand = size_single_plate(p, req, self.eng)
        self.assertFalse(cand.feasible)

        # Slightly reversed inlet temperatures (-0.04 K) must be rejected cleanly
        p_rev = copy.deepcopy(p)
        p_rev.operating.hot.T_in_C = 14.96
        p_rev.operating.cold.T_in_C = 15.00
        res_rev = solve_project(p_rev, self.eng)
        self.assertFalse(res_rev.converged)
        self.assertEqual(res_rev.Q_total_kW, 0.0)

    # --- #02: Isothermal pressure loop convergence ---
    def test_02_isothermal_pressure_loop_converges(self) -> None:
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
        p.operating.cold.local_loss_k = [5.0, 5.0, 1.0, 1.0, 1.0]
        p.solver.n_segments = 12

        res = solve_project(p, self.eng)
        self.assertTrue(res.pressure_converged, res.warnings)
        self.assertEqual(res.Q_total_kW, 0.0)
        self.assertGreater(res.dp_hot.hydraulic_kPa, 5.0)
        # Segment pressures must reflect inlet port/distribution + channel losses rather than staying stuck at 300 kPa
        self.assertLess(res.segments[0].P_hot_kPa, 299.5)
        self.assertLess(res.segments[-1].P_hot_kPa, res.segments[0].P_hot_kPa - 2.0)

    # --- #03: Sizing input validation (solver & Web API) ---
    def test_03_sizing_validation_rejects_invalid_inputs(self) -> None:
        bad_requests = [
            SizingRequest(target_mode="Q_kW", target_value=float("nan")),
            SizingRequest(target_mode="Q_kW", target_value=float("inf")),
            SizingRequest(target_mode="Q_kW", target_value=-10.0),
            SizingRequest(target_mode="unknown_mode", target_value=10.0),
            SizingRequest(target_mode="Q_kW", target_value=10.0, safety_margin_pct=float("nan")),
            SizingRequest(target_mode="Q_kW", target_value=10.0, dp_hot_max_kPa=-1.0),
            SizingRequest(target_mode="Q_kW", target_value=10.0, dp_cold_max_kPa=float("inf")),
        ]
        for req in bad_requests:
            with self.assertRaises(ValueError):
                size_single_plate(self.base_proj, req, self.eng)

        client = TestClient(server.create_app())
        proj_dict = self.base_proj.to_dict()
        # Non-finite target_value (raw JSON NaN) -> 422
        resp_nan = client.post(
            "/api/sizing",
            content='{"project": ' + json.dumps(proj_dict) + ', "mode": "single", "target_mode": "Q_kW", "target_value": NaN}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(resp_nan.status_code, 422)

        # Unknown target_mode -> 422
        resp_mode = client.post(
            "/api/sizing",
            json={"project": proj_dict, "mode": "single", "target_mode": "bogus", "target_value": 10.0},
        )
        self.assertEqual(resp_mode.status_code, 422)

        # Negative Q_kW -> 400 or 422
        resp_neg = client.post(
            "/api/sizing",
            json={"project": proj_dict, "mode": "single", "target_mode": "Q_kW", "target_value": -5.0},
        )
        self.assertIn(resp_neg.status_code, (400, 422))

    # --- #04: Library plate calibration isolation ---
    def test_04_library_calibration_isolation(self) -> None:
        plate_a = copy.deepcopy(self.base_proj.plate)
        plate_a.name = "CalibPlate-A"
        entry_a = PlateLibraryEntry(
            plate=plate_a,
            exchanger_type="brazed",
            calib_mode="scale",
            calib_ht_scale=2.0,
            calib_dp_scale=2.0,
            n_min=30,
            n_max=30,
        )
        plate_b = copy.deepcopy(self.base_proj.plate)
        plate_b.name = "UncalibPlate-B"
        entry_b = PlateLibraryEntry(
            plate=plate_b,
            exchanger_type="brazed",
            calib_mode="generic",
            n_min=30,
            n_max=30,
        )

        req = SizingRequest(
            target_mode="Q_kW",
            target_value=1.0,
            safety_margin_pct=0.0,
            n_min=30,
            n_max=30,
            n_step=1,
            enforce_dp_limit=False,
        )
        # Baseline uncalibrated sizing of plate B
        p_ref = copy.deepcopy(self.base_proj)
        p_ref.plate = copy.deepcopy(plate_b)
        cand_ref = size_single_plate(p_ref, req, self.eng)

        # Start from project where calibrated plate A was applied
        p_from_a = copy.deepcopy(self.base_proj)
        entry_a.apply_calibration_to_solver(p_from_a.solver)
        self.assertEqual(p_from_a.solver.calib_ht_scale, 2.0)
        self.assertTrue(p_from_a.solver.calib_source_plate.endswith("CalibPlate-A"))

        cands = screen_plate_library(p_from_a, [entry_a, entry_b], req, self.eng)
        by_name = {c.plate.name: c for c in cands}
        self.assertAlmostEqual(by_name["UncalibPlate-B"].Q_achieved_kW, cand_ref.Q_achieved_kW, places=6)
        self.assertGreater(by_name["CalibPlate-A"].Q_achieved_kW, by_name["UncalibPlate-B"].Q_achieved_kW * 1.1)

        # Verify Web API adopted_project also restores baseline calibration for uncalibrated plate B
        with patch.object(server, "PlateLibrary", return_value=_StubLibrary([entry_a, entry_b])):
            client = TestClient(server.create_app())
            resp = client.post(
                "/api/sizing",
                json={
                    "project": p_from_a.to_dict(),
                    "mode": "library",
                    "type_filter": "brazed",
                    "target_mode": "Q_kW",
                    "target_value": 1.0,
                    "safety_margin_pct": 0.0,
                    "n_min": 30,
                    "n_max": 30,
                    "n_step": 1,
                    "enforce_dp_limit": False,
                },
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        web_by_name = {c["plate_name"]: c for c in resp.json()["candidates"]}
        self.assertEqual(web_by_name["UncalibPlate-B"]["adopted_project"]["solver"]["calib_ht_scale"], 1.0)
        self.assertEqual(web_by_name["CalibPlate-A"]["adopted_project"]["solver"]["calib_ht_scale"], 2.0)

        # User's manual global calibration (calib_source_plate == "") must still apply to uncalibrated plate B
        p_manual = copy.deepcopy(self.base_proj)
        p_manual.solver.calib_ht_scale = 1.5
        p_manual.solver.calib_source_plate = ""
        cands_manual = screen_plate_library(p_manual, [entry_b], req, self.eng)
        self.assertGreater(cands_manual[0].Q_achieved_kW, cand_ref.Q_achieved_kW * 1.05)

    # --- #05: Outlet temperature target exact closure ---
    def test_05_outlet_temp_target_exact_closure(self) -> None:
        for tpl in ("glycol_chiller", "condenser"):
            p = make_template_project(tpl)
            p.solver.property_backend = "coolprop"
            p.solver.n_segments = 16
            p.assembly.n_total = 50
            fwd = solve_project(p, self.eng)
            self.assertTrue(fwd.converged, f"{tpl} forward solve failed: {fwd.warnings}")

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
                self.assertTrue(
                    cand.feasible,
                    f"{tpl} {mode}={t_val:.4f} failed 0%-margin closure: {cand.status}",
                )

        # Positive safety margin on T_cold_out must demand strictly more than exact N=50 duty
        p_gc = make_template_project("glycol_chiller")
        p_gc.solver.property_backend = "coolprop"
        p_gc.solver.n_segments = 16
        p_gc.assembly.n_total = 50
        fwd_gc = solve_project(p_gc, self.eng)
        req_margin = SizingRequest(
            target_mode="T_cold_out",
            target_value=fwd_gc.T_cold_out_C,
            safety_margin_pct=10.0,
            n_min=50,
            n_max=50,
            n_step=2,
            enforce_dp_limit=False,
        )
        cand_margin = size_single_plate(p_gc, req_margin, self.eng)
        self.assertFalse(cand_margin.feasible)

    # --- #06: Web library type_filter applied before 60-item cap + incomplete metadata ---
    def test_06_web_library_filter_before_cap_and_incomplete_flag(self) -> None:
        bphe_entries = []
        for idx in range(60):
            pl = copy.deepcopy(self.base_proj.plate)
            pl.name = f"MockBPHE-{idx:02d}"
            bphe_entries.append(PlateLibraryEntry(plate=pl, exchanger_type="brazed", n_min=30, n_max=30))
        gphe_plate = copy.deepcopy(self.base_proj.plate)
        gphe_plate.name = "MockGPHE-61"
        gphe_entry = PlateLibraryEntry(plate=gphe_plate, exchanger_type="gasketed", n_min=30, n_max=30)

        with patch.object(server, "PlateLibrary", return_value=_StubLibrary([*bphe_entries, gphe_entry])):
            client = TestClient(server.create_app())
            resp = client.post(
                "/api/sizing",
                json={
                    "project": self.base_proj.to_dict(),
                    "mode": "library",
                    "type_filter": "gasketed",
                    "target_mode": "Q_kW",
                    "target_value": 10.0,
                    "n_min": 30,
                    "n_max": 30,
                    "n_step": 2,
                    "enforce_dp_limit": False,
                },
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        data = resp.json()
        self.assertEqual(data["total_matching"], 1)
        self.assertEqual(data["evaluated_count"], 1)
        self.assertFalse(data["incomplete"])
        self.assertEqual(len(data["candidates"]), 1)
        self.assertEqual(data["candidates"][0]["plate_name"], "MockGPHE-61")

        # 65 matching BPHE entries -> capped at 60 with incomplete=True
        extra_bphe = [
            PlateLibraryEntry(
                plate=replace(copy.deepcopy(self.base_proj.plate), name=f"MockBPHE-Extra-{i}"),
                exchanger_type="brazed",
                n_min=30,
                n_max=30,
            )
            for i in range(5)
        ]
        base_res = solve_project(self.base_proj, self.eng)
        with (
            patch.object(server, "PlateLibrary", return_value=_StubLibrary([*bphe_entries, *extra_bphe])),
            patch("openphe.solver.sizing.solve_project", return_value=base_res),
        ):
            client_over = TestClient(server.create_app())
            resp_over = client_over.post(
                "/api/sizing",
                json={
                    "project": self.base_proj.to_dict(),
                    "mode": "library",
                    "type_filter": "brazed",
                    "target_mode": "Q_kW",
                    "target_value": 10.0,
                    "n_min": 30,
                    "n_max": 30,
                    "n_step": 2,
                    "enforce_dp_limit": False,
                },
            )
        self.assertEqual(resp_over.status_code, 200, resp_over.text)
        over_data = resp_over.json()
        self.assertEqual(over_data["total_matching"], 65)
        self.assertEqual(over_data["evaluated_count"], 60)
        self.assertTrue(over_data["incomplete"])

    # --- #07: PCHIP bucket-safe phase bounds prevent cross-phase misclassification ---
    def test_07_pchip_bucket_phase_bounds_no_cross_phase(self) -> None:
        drv = _make_fake_rp_driver(self.eng)

        # Case A: R407C at 500.099 kPa, h = h_l(500.0) + 6 J/kg (actually subcooled liquid at 500.099 kPa)
        sat_500 = self.eng.saturation_P("R407C", 500.0)
        h_cross = sat_500.h_l + 6.0
        st_a = drv.fast_state_HP("R407C.MIX", h_cross, 500.099)
        self.assertIsNone(st_a, "fast_state_HP must not intercept near-bubble cross-phase query")

        # Case B: Water at 15.51 kPa, T = T_bub(16.0) - 2.51 K (actual subcooling at 15.51 kPa is < 2.5 K)
        sat_w16 = self.eng.saturation_P("Water", 16.0)
        t_near = sat_w16.T_bub_C - 2.51
        h_near = CP.PropsSI("H", "T", t_near + 273.15, "P", 15510.0, "Water")
        st_b = drv.fast_state_HP("WATER", h_near, 15.51)
        self.assertIsNone(st_b, "fast_state_HP must not intercept water within 2.5 K of true bucket T_bub")

        # Case C: Deep interior points still use fast PCHIP accurately
        h_mid = 0.5 * (sat_500.h_l + sat_500.h_g)
        st_mid = drv.fast_state_HP("R407C.MIX", h_mid, 500.05)
        self.assertIsNotNone(st_mid)
        assert st_mid is not None
        self.assertEqual(st_mid.phase, "two_phase")
        self.assertGreater(st_mid.quality, 0.3)
        self.assertLess(st_mid.quality, 0.7)

        h_liq = CP.PropsSI("H", "T", 25.0 + 273.15, "P", 200000.0, "Water")
        st_liq = drv.fast_state_HP("WATER", h_liq, 200.0)
        self.assertIsNotNone(st_liq)
        assert st_liq is not None
        self.assertEqual(st_liq.phase, "liquid")
        self.assertAlmostEqual(st_liq.T_C, 25.0, delta=0.1)

    # --- #08: Cell-center pressure discretization & high dP/P mesh verification ---
    def test_08_cell_center_pressure_and_high_dp_mesh_check(self) -> None:
        # High dP/P (35%) R410A evaporator: n=48 agrees within ~1% of n=120,
        # and coarse sizing (n_segments=12) automatically upgrades verification mesh to >= 48 segments.
        p = make_template_project("evaporator")
        p.plate.area_model = "core_rect"
        p.solver.property_backend = "coolprop"
        p.assembly.n_total = 12
        p.operating.hot.flow_value = 2.0
        p.operating.cold.flow_value = 0.92

        p12 = copy.deepcopy(p)
        p12.solver.n_segments = 12
        p48 = copy.deepcopy(p)
        p48.solver.n_segments = 48
        p120 = copy.deepcopy(p)
        p120.solver.n_segments = 120

        r48 = solve_project(p48, self.eng)
        r120 = solve_project(p120, self.eng)
        self.assertTrue(r48.converged and r120.converged)
        self.assertLess(abs(r48.Q_total_kW - r120.Q_total_kW) / r120.Q_total_kW, 0.02)

        # Verify cell-center pressure placement (first segment pressure < inlet P minus half-cell friction)
        self.assertLess(r48.segments[-1].P_cold_kPa, p.operating.cold.P_in_kPa)

        req = SizingRequest(
            target_mode="Q_kW",
            target_value=r120.Q_total_kW * 0.85,
            safety_margin_pct=0.0,
            n_min=12,
            n_max=12,
            n_step=2,
            enforce_dp_limit=False,
        )
        cand = size_single_plate(p12, req, self.eng)
        self.assertTrue(cand.feasible, cand.status)
        self.assertIsNotNone(cand.result)
        assert cand.result is not None
        self.assertGreaterEqual(len(cand.result.segments), 48)

    # --- #09: Flow direction unification & parallel gravity sign ---
    def test_09_flow_direction_unification_and_parallel_gravity(self) -> None:
        p = copy.deepcopy(self.base_proj)
        p.passes.arrangement = "parallel"
        p.assembly.hot_flow_dir = "down"
        p.assembly.cold_flow_dir = "up"  # stale opposite value

        fd = resolve_flow_directions(p.assembly, p.passes)
        self.assertTrue(fd["conflict"])
        self.assertEqual(fd["hot_flow_dir"], "down")
        self.assertEqual(fd["cold_flow_dir"], "down")
        self.assertEqual(fd["hot_in_port"], "top")
        self.assertEqual(fd["hot_out_port"], "bottom")
        self.assertEqual(fd["cold_in_port"], "top")
        self.assertEqual(fd["cold_out_port"], "bottom")

        res = solve_project(p, self.eng)
        self.assertTrue(res.converged, res.warnings)
        # Cold stream flowing downward must gain hydrostatic head (negative gravity dP)
        self.assertLess(res.dp_cold.gravity_kPa, -2.0)
        self.assertTrue(any("流向" in w or "并流" in w for w in res.warnings), res.warnings)

        # Even passes (2/2) return on the same elevation side
        p_even = copy.deepcopy(p)
        p_even.passes.arrangement = "counter"
        p_even.passes.n_pass_hot = 2
        p_even.passes.n_pass_cold = 2
        p_even.assembly.hot_flow_dir = "down"
        p_even.assembly.cold_flow_dir = "up"
        fd_even = resolve_flow_directions(p_even.assembly, p_even.passes)
        self.assertEqual(fd_even["hot_in_port"], fd_even["hot_out_port"])
        self.assertEqual(fd_even["cold_in_port"], fd_even["cold_out_port"])

    # --- #10: Web library sizing cancel / timeout returns HTTP 504 ---
    def test_10_web_library_sizing_timeout_returns_504(self) -> None:
        entry = PlateLibraryEntry(plate=copy.deepcopy(self.base_proj.plate), exchanger_type="brazed", n_min=30, n_max=30)
        with (
            patch.object(server, "PlateLibrary", return_value=_StubLibrary([entry])),
            patch.object(server, "_cancelled", return_value=True),
        ):
            client = TestClient(server.create_app())
            resp = client.post(
                "/api/sizing",
                json={
                    "project": self.base_proj.to_dict(),
                    "mode": "library",
                    "type_filter": "all",
                    "target_mode": "Q_kW",
                    "target_value": 50.0,
                    "n_min": 30,
                    "n_max": 30,
                    "n_step": 2,
                    "enforce_dp_limit": False,
                },
            )
        self.assertEqual(resp.status_code, 504, resp.text)

    # --- #11: Fast-mode non-monotonic interior probe fallback ---
    def test_11_fast_mode_non_monotonic_interior_probe(self) -> None:
        base = solve_project(self.base_proj, self.eng)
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
            q_w = 101000.0 if proj.assembly.n_total == 34 else 99000.0
            return replace(base, Q_total_W=q_w)

        with patch("openphe.solver.sizing.solve_project", side_effect=fake_solve):
            cand = size_single_plate(self.base_proj, req, self.eng)

        self.assertTrue(cand.feasible, cand.status)
        self.assertEqual(cand.n_total_opt, 34)

    # --- #12: REFPROP _active_fluid cleared on error / exception ---
    def test_12_refprop_active_fluid_cleared_on_error(self) -> None:
        drv = object.__new__(_RefpropDriver)
        drv.units = 21
        drv._active_fluid = ""
        seen_hflds: list[str] = []
        responses: list[object] = [
            SimpleNamespace(ierr=0, herr="", Output=[1.0]),
            SimpleNamespace(ierr=101, herr="bad state", Output=[0.0]),
            SimpleNamespace(ierr=0, herr="", Output=[2.0]),
            RuntimeError("dll fault"),
            SimpleNamespace(ierr=0, herr="", Output=[3.0]),
        ]

        def fake_refpropdll(h_fld, ab, out, units, i_mass, i_flag, a, b, z):
            seen_hflds.append(h_fld)
            item = responses.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        drv.rp = SimpleNamespace(REFPROPdll=fake_refpropdll)

        # 1. Success loads "A"
        drv._call_rp("A", "TP", "D", 300.0, 1e5, [1.0])
        self.assertEqual(drv._active_fluid, "A")
        self.assertEqual(seen_hflds[-1], "A")

        # 2. Failure on "B" must clear _active_fluid
        drv._call_rp("B", "TP", "D", 300.0, 1e5, [1.0])
        self.assertEqual(drv._active_fluid, "")
        self.assertEqual(seen_hflds[-1], "B")

        # 3. Retry "B" must resend full "B", not ""
        drv._call_rp("B", "TP", "D", 300.0, 1e5, [1.0])
        self.assertEqual(seen_hflds[-1], "B")
        self.assertEqual(drv._active_fluid, "B")

        # 4. Exception on "C" must clear _active_fluid
        with self.assertRaises(RuntimeError):
            drv._call_rp("C", "TP", "D", 300.0, 1e5, [1.0])
        self.assertEqual(drv._active_fluid, "")

        # 5. Next call on "C" resends full "C"
        drv._call_rp("C", "TP", "D", 300.0, 1e5, [1.0])
        self.assertEqual(seen_hflds[-1], "C")

    # --- #13: CoolProp-only offscreen GUI smoke test ---
    def test_13_gui_smoke_coolprop_subprocess(self) -> None:
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["OPENPHE_DISABLE_REFPROP"] = "1"
        src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
        env["PYTHONPATH"] = src_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        proc = subprocess.run(
            [sys.executable, "-m", "openphe.main", "--gui-smoke-coolprop"],
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"--gui-smoke-coolprop failed (rc={proc.returncode})\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        self.assertIn("GUI_SMOKE_COOLPROP_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()

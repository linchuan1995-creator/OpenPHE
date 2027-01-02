"""Regression cases from the independent v0.1.3 audit."""
import math
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import CoolProp.CoolProp as CP
from fastapi.testclient import TestClient

from openphe.models.project import make_template_project, PHEProject
from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, screen_plate_library, size_single_plate
from openphe.correlations.single_phase import _chisholm_wanniarachchi_1992
from openphe.correlations.two_phase import eval_two_phase_dp_multiplier
from openphe.web import server


class TestRoundTwo(unittest.TestCase):
    def setUp(self):
        self.eng = PropertyEngine("coolprop")
        self.p = make_template_project("glycol_chiller")
        self.p.solver.n_segments = 12
        self.p.solver.property_backend = "coolprop"

    def test_hp_sides_and_order(self):
        for fluid, tc in (("R134a", 0), ("Water", 100), ("CO2", 30)):
            p = CP.PropsSI("P", "T", tc + 273.15, "Q", 0, fluid)
            for delta in (-.002, .002, -.002):
                temp = tc + 273.15 + delta
                h = CP.PropsSI("H", "P", p, "T", temp, fluid)
                state = self.eng.state_HP(fluid, h, p / 1000)
                self.assertEqual(state.phase, "liquid" if delta < 0 else "vapor")
                rho = CP.PropsSI("D", "P", p, "T", temp, fluid)
                self.assertAlmostEqual(state.rho / rho, 1, places=6)

    def test_pseudocritical_cp(self):
        for t in (30.976, 30.984):
            h = CP.PropsSI("H", "P", 7378000, "T", t+273.15, "CO2")
            expected = CP.PropsSI("C", "P", 7378000, "H", h, "CO2")
            self.assertAlmostEqual(self.eng.state_HP("CO2", h, 7378).cp / expected, 1, places=6)

    def test_pressure_iteration(self):
        p = make_template_project("evaporator")
        p.assembly.n_total = p.solver.n_segments = 12
        p.operating.hot.flow_value = 2
        p.operating.cold.flow_value = .92
        r = solve_project(p, self.eng)
        self.assertTrue(r.converged, r.warnings)
        self.assertTrue(r.pressure_converged)
        self.assertLess(r.pressure_residual_kPa, .25)

    def test_network_failure_blocks(self):
        p = self.p
        p.passes.arrangement = "parallel"
        p.passes.n_pass_hot = 2
        p.operating.hot.flow_value = p.operating.cold.flow_value = 2
        r = solve_project(p, self.eng)
        self.assertFalse(r.multipass_converged)
        self.assertFalse(r.converged)

    def test_domain_propagation(self):
        original = self.eng.state_HP

        def state(fluid, *args, **kwargs):
            st = original(fluid, *args, **kwargs)
            if fluid == "Water" and 27 < st.T_C < 32:
                return replace(st, valid_domain=False)
            return st

        self.p.assembly.n_total = 6
        self.p.operating.hot.flow_value = self.p.operating.cold.flow_value = .4
        with patch.object(self.eng, "state_HP", state):
            r = solve_project(self.p, self.eng)
        self.assertTrue(any(not s.valid_domain for s in r.segments))
        self.assertFalse(r.property_domain_valid)
        self.assertFalse(r.converged)

    def test_rating_and_pass_limits(self):
        p = self.p
        p.operating.hot.P_in_kPa = 900
        entry = PlateLibraryEntry(plate=p.plate, exchanger_type="brazed",
                                  P_design_MPa=.6, n_min=50, n_max=50)
        req = SizingRequest(n_min=50, n_max=50, target_value=100, enforce_dp_limit=False)
        self.assertFalse(screen_plate_library(p, [entry], req, self.eng)[0].feasible)
        p.passes.n_pass_hot = 4
        p.operating.hot.flow_value = p.operating.cold.flow_value = .4
        req = replace(req, n_min=6, n_max=6, target_value=.1)
        self.assertFalse(size_single_plate(p, req, self.eng).feasible)

    def test_nonmonotone_strict(self):
        base = solve_project(self.p, self.eng)
        req = SizingRequest(n_min=6, n_max=20, n_step=1, strict_minimum=True,
                            target_value=100, safety_margin_pct=0, enforce_dp_limit=False)
        def response(p, *args, **kwargs):
            return replace(base, Q_total_W=110000 if p.assembly.n_total == 7 else 90000)
        with patch("openphe.solver.sizing.solve_project", response):
            c = size_single_plate(self.p, req, self.eng)
        self.assertTrue(c.feasible)
        self.assertEqual(c.n_total_opt, 7)

    def test_friction_limits(self):
        a, b = [_chisholm_wanniarachchi_1992(r, 12, 30, 1.2, 1)[1]
                for r in (199.99999, 200.00001)]
        self.assertAlmostEqual(a, b, places=5)
        for fluid, pressure in (("R134a", 400), ("Water", 100)):
            sat = self.eng.saturation_P(fluid, pressure)
            for name in ("LockhartMartinelli", "MSH1986", "Homogeneous", "Friedel1979", "Amalfi2016DP"):
                # MSH and Friedel approach the limit with fractional powers.
                # At 0.999998 the physical formula still differs by several percent.
                probe = math.nextafter(1., 0.) if name in ("MSH1986", "Friedel1979") else .999998
                near, end = [eval_two_phase_dp_multiplier(name, self.p.plate, sat, 50, x, self.p.solver)[0]
                             for x in (probe, 1)]
                self.assertAlmostEqual(near/end, 1, places=3)
                if fluid == "Water":
                    self.assertGreater(end, 500)

    def test_library_transaction(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/"library.json"
            a, b = PlateLibrary(path), PlateLibrary(path)
            entry = PlateLibraryEntry(plate=replace(self.p.plate, name="item"), exchanger_type="brazed")
            a.upsert(entry)
            b.save()
            self.assertIn("item", [e.plate.name for e in PlateLibrary(path).entries])
            a.upsert(replace(entry, calib_mode="scale", calib_ht_scale=1.7))
            a.upsert(replace(entry, plate=replace(entry.plate, L_p=660)))
            self.assertFalse(next(e for e in a.entries if e.plate.name == "item").is_calibrated)
            csv = Path(td)/"data.csv"
            a.export_csv(csv)
            before = path.read_bytes()
            with patch.object(a, "_merge_entry", side_effect=[None, OSError("interrupted")]):
                with self.assertRaises(OSError):
                    a.import_csv(csv)
            self.assertEqual(path.read_bytes(), before)

    def test_web_snapshot_and_basis(self):
        with tempfile.TemporaryDirectory() as td:
            with patch.object(server, "PlateLibrary", return_value=PlateLibrary(Path(td)/"lib.json")):
                app = server.create_app()
            with TestClient(app) as client:
                for basis, pressure in (("bubble", 567.89), ("dew", 460.72), ("midpoint", 512.79)):
                    data = {"fluid_id": "R407C", "T_C": 0, "basis": basis, "backend": "coolprop"}
                    value = client.post("/api/fluid/psat", json=data).json()["P_sat_kPa"]
                    self.assertAlmostEqual(value, pressure, delta=.2)
                data = self.p.to_dict()
                data["passes"]["flow_arrangement"] = "parallel"
                data["assembly"]["nozzle_layout"] = "Z"
                passes = PHEProject.from_dict(data).passes
                self.assertEqual((passes.arrangement, passes.nozzle_layout), ("parallel", "Z"))
                run = client.post("/api/solve", json=data).json()
                with patch.object(server, "solve_project", side_effect=AssertionError) as solve:
                    for suffix in ("csv", "excel"):
                        resp = client.post("/api/export/"+suffix, json={"run_id":run["run_id"]})
                        self.assertEqual(resp.status_code, 200, resp.text[:100])
                    solve.assert_not_called()
                self.assertEqual(client.post("/api/export/csv", json={"run_id":"expired"}).status_code, 410)

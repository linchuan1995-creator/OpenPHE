"""Automated API tests for OpenPHE Web Studio (FastAPI backend + static frontend).

Runs cleanly under both NIST REFPROP + CoolProp and CoolProp-only CI (OPENPHE_DISABLE_REFPROP=1).
"""

from __future__ import annotations

import io
import unittest

import openpyxl
from fastapi.testclient import TestClient

from openphe.web.server import create_app


class TestOpenPHEWebAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(create_app())

    def test_frontend_and_static_assets(self) -> None:
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("OpenPHE Web Studio", r.text)
        for asset in ("styles.css", "viewer3d.js", "charts.js", "app.js"):
            ra = self.client.get(f"/static/{asset}")
            self.assertEqual(ra.status_code, 200, msg=f"Missing static asset {asset}")
            self.assertGreater(len(ra.text), 200)

    def test_meta_templates_and_plates(self) -> None:
        r = self.client.get("/api/meta")
        self.assertEqual(r.status_code, 200)
        meta = r.json()
        self.assertIn("fluids", meta)
        self.assertIn("correlations", meta)
        self.assertGreaterEqual(len(meta["fluids"]), 15)

        for key in ("glycol_chiller", "gasketed_water", "evaporator", "condenser", "economizer"):
            rt = self.client.get(f"/api/template/{key}")
            self.assertEqual(rt.status_code, 200)
            body = rt.json()
            self.assertIn("project", body)
            self.assertIn("derived_geometry", body)

        rp = self.client.get("/api/plates")
        self.assertEqual(rp.status_code, 200)
        self.assertGreaterEqual(len(rp.json()["plates"]), 10)

    def test_fluid_conc_conversion_and_psat(self) -> None:
        r = self.client.post(
            "/api/fluid/convert_conc",
            json={
                "fluid_id": "INCOMP::MPG-35%",
                "sol_key": "MPG",
                "conc_val": 35.0,
                "basis": "wt%",
                "target_basis": "vol%",
                "T_in_C": 5.0,
                "P_in_kPa": 300.0,
                "flow_value": 12.0,
                "flow_unit": "m³/h",
            },
        )
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["basis"], "vol%")
        self.assertGreater(d["conc_val"], 33.0)
        self.assertLess(d["conc_val"], 35.0)
        self.assertIsNotNone(d["T_freeze_C"])
        self.assertLess(d["T_freeze_C"], -10.0)

        rp = self.client.post("/api/fluid/psat", json={"fluid_id": "R410A", "T_C": 5.0})
        self.assertEqual(rp.status_code, 200)
        self.assertGreater(rp.json()["P_sat_kPa"], 800.0)

    def test_solve_glycol_and_evaporator(self) -> None:
        for key in ("glycol_chiller", "evaporator"):
            proj = self.client.get(f"/api/template/{key}").json()["project"]
            r = self.client.post("/api/solve", json=proj)
            self.assertEqual(r.status_code, 200, msg=r.text)
            res = r.json()
            self.assertTrue(res["converged"], msg=f"{key} did not converge")
            self.assertGreater(res["Q_total_kW"], 10.0)
            self.assertIn("validation_audit", res)
            self.assertGreater(len(res["segments"]), 10)
            # Contract check: every field consumed by browser app.js / charts.js / viewer3d.js
            for fld in (
                "heat_flux_avg_kW_m2", "U_clean", "overdesign_clean_pct",
                "energy_balance_err_pct", "cell_residual_pct", "m_dot_hot_kgs",
                "m_dot_cold_kgs", "vol_hot_m3h", "vol_cold_m3h", "v_ch_hot",
                "v_ch_cold", "vol_internal_hot_L", "weight_dry_kg", "resistance",
                "mech_hydraulics", "zones_hot", "zones_cold",
            ):
                self.assertIn(fld, res, msg=f"Missing frontend-required field {fld}")
            seg0 = res["segments"][0]
            for sfld in ("z_frac", "T_hot_C", "T_cold_C", "T_wall_C", "x_hot", "x_cold", "U", "q_flux_kW_m2", "dP_hot_cum_kPa", "dP_cold_cum_kPa"):
                self.assertIn(sfld, seg0, msg=f"Missing segment field {sfld}")
            for rfld in ("R_hot_pct", "R_cold_pct", "R_wall_pct", "R_foul_hot_pct", "R_foul_cold_pct", "controlling_mechanism"):
                self.assertIn(rfld, res["resistance"], msg=f"Missing resistance field {rfld}")

    def test_sizing_sweep_partload_validation_and_exports(self) -> None:
        proj = self.client.get("/api/template/glycol_chiller").json()["project"]

        # Sizing (single plate)
        rsz = self.client.post(
            "/api/sizing",
            json={
                "project": proj,
                "mode": "single",
                "target_mode": "Q_kW",
                "target_value": 180.0,
                "safety_margin_pct": 10.0,
                "n_min": 10,
                "n_max": 120,
            },
        )
        self.assertEqual(rsz.status_code, 200, msg=rsz.text)
        cands = rsz.json()["candidates"]
        self.assertEqual(len(cands), 1)
        self.assertTrue(cands[0]["feasible"])

        # Sweep
        rsw = self.client.post(
            "/api/sweep",
            json={"project": proj, "var_code": "n_total", "start": 20, "end": 60, "n_points": 3},
        )
        self.assertEqual(rsw.status_code, 200)
        rows = rsw.json()["rows"]
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row["converged"] for row in rows))

        # Part-load matrix
        rpl = self.client.post("/api/partload", json={"project": proj, "control_mode": "both_variable"})
        self.assertEqual(rpl.status_code, 200)
        pts = rpl.json()["points"]
        self.assertEqual(len(pts), 4)
        self.assertTrue(all(pt["converged"] for pt in pts))

        # Experimental validation
        rval = self.client.get("/api/validation")
        self.assertEqual(rval.status_code, 200)
        stats = rval.json()["stats"]
        self.assertGreaterEqual(len(stats), 20)

        # Exports (Excel 3-sheet + Segment CSV + Validation CSV)
        rx = self.client.post("/api/export/excel", json=proj)
        self.assertEqual(rx.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(rx.content))
        self.assertEqual(len(wb.sheetnames), 3)

        rcsv = self.client.post("/api/export/csv", json=proj)
        self.assertEqual(rcsv.status_code, 200)
        self.assertIn("T_hot_C", rcsv.text)

        rvcsv = self.client.get("/api/export/validation_csv")
        self.assertEqual(rvcsv.status_code, 200)
        self.assertIn("MAPE_%", rvcsv.text)

    def test_security_budget_and_sizing_snapshot(self) -> None:
        import os
        from unittest.mock import patch

        proj = self.client.get("/api/template/glycol_chiller").json()["project"]

        # Reject excessive plate count budget (#08)
        bad_proj = dict(proj)
        bad_proj["assembly"] = dict(proj["assembly"], n_total=5000)
        r_huge = self.client.post("/api/solve", json=bad_proj)
        self.assertEqual(r_huge.status_code, 400)

        # Reject zero flow instead of silently clamping (#05)
        zero_proj = dict(proj)
        zero_proj["operating"] = dict(proj["operating"], hot=dict(proj["operating"]["hot"], flow_value=0.0))
        r_zero = self.client.post("/api/solve", json=zero_proj)
        self.assertEqual(r_zero.status_code, 400)

        # Sizing candidate returns adopted_project snapshot (#06, R7-10: isolated small library)
        import tempfile
        from pathlib import Path
        from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
        from openphe.models.project import make_template_project

        with tempfile.TemporaryDirectory() as td:
            lib_fp = Path(td) / "snap_plates.json"
            snap_lib = PlateLibrary(lib_fp)
            tpl_p = make_template_project("glycol_chiller")
            cal_p = make_template_project("glycol_chiller").plate
            cal_p.name = "SnapCalibPlate"
            snap_lib.entries = [
                PlateLibraryEntry(plate=tpl_p.plate, exchanger_type="brazed", n_min=10, n_max=120, P_design_MPa=3.0),
                PlateLibraryEntry(
                    plate=cal_p, exchanger_type="brazed", n_min=10, n_max=120, P_design_MPa=3.0,
                    calib_mode="scale", calib_ht_scale=1.15, calib_dp_scale=1.0,
                ),
            ]
            snap_lib.save()
            with patch("openphe.web.server.PlateLibrary", side_effect=lambda: PlateLibrary(lib_fp)):
                snap_client = TestClient(create_app())
                rsz = snap_client.post(
                    "/api/sizing",
                    json={
                        "project": proj,
                        "mode": "library",
                        "target_mode": "Q_kW",
                        "target_value": 120.0,
                        "safety_margin_pct": 0.0,
                        "n_min": 10,
                        "n_max": 120,
                    },
                )
        self.assertEqual(rsz.status_code, 200)
        c0 = rsz.json()["candidates"][0]
        self.assertIn("adopted_project", c0)
        if c0["source_entry"] is not None:
            self.assertIn("is_calibrated", c0["source_entry"])

        # Read-only library mode blocks POST /api/plates/upsert with 403 (#07)
        with patch.dict(os.environ, {"OPENPHE_READONLY_LIBRARY": "1"}):
            ro_client = TestClient(create_app())
            self.assertTrue(ro_client.get("/api/meta").json()["readonly_library"])
            r_ro = ro_client.post("/api/plates/upsert", json={"plate": proj["plate"], "exchanger_type": "brazed"})
            self.assertEqual(r_ro.status_code, 403)


if __name__ == "__main__":
    unittest.main()

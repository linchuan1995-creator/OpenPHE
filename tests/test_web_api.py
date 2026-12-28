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


if __name__ == "__main__":
    unittest.main()

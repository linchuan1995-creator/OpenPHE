"""Cross-client tests for scoped reference statistics, independent of vendor data."""
import csv
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from openphe.correlations import validation as v
from openphe.gui.results_panel import ResultsPanel
from openphe.io.export import export_result_excel, export_result_summary_csv
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project
from openphe.web.server import create_app


class ProjectReferences(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = PropertyEngine("coolprop")
        cls.project = make_template_project("evaporator")
        cls.project.solver.property_backend = "coolprop"
        cls.project.solver.evap_corr = "Longo2015"
        cold = cls.project.operating.cold
        cold.fluid_id = "R1234zeE"
        cold.P_in_kPa = cls.engine.saturation_pressure_at_T(cold.fluid_id, 2.0)
        cls.result = solve_project(cls.project, cls.engine)

    def test_longo_nucleate_term(self):
        # JSRAE Final_Report-j, printed p.115. Checks implementation, not h0 accuracy.
        from openphe.correlations.two_phase import eval_evaporation
        p = self.project
        sat = self.engine.saturation_P("R1234zeE", 233.0)
        pr = sat.P_kPa / sat.P_crit_kPa
        fp = 1.2 * pr**0.27 + (2.5 + 1 / (1 - pr)) * pr
        for flux in (5000, 20000):
            h = eval_evaporation("Longo2015", p.plate, sat, 10, 0.2, flux, p.solver,
                                 fluid_id="R1234ze(E)")
            expected = 0.58 * p.plate.cold_channel.Phi * 4200 * fp * (flux / 20000)**0.467
            self.assertAlmostEqual(h, expected, places=6)

    def test_zero_coverage_http(self):
        self.assertTrue(self.result.converged)
        with TestClient(create_app()) as client:
            response = client.post("/api/solve", json=self.project.to_dict())
            self.assertEqual(response.status_code, 200, response.text[:250])
            data = response.json()
            self.assertEqual(data["validation_audit"]["evap"]["n"], 0)
            self.assertIsNone(data["validation_audit"]["evap"]["mape"])
            self.assertIsNone(data["validation_audit"]["tp_dp"]["bias"])
            self.assertTrue(any(r["category"] == "evaporation" for r in data["reference_rows"]))
            self.assertAlmostEqual(data["Q_total_kW"], self.result.Q_total_kW, places=5)

    def test_export_scope(self):
        with TemporaryDirectory() as d:
            path = Path(d)
            fp = export_result_summary_csv(self.project, self.result, path / "summary.csv")
            with fp.open(encoding="utf-8-sig") as f:
                rows = {r["key"]: r["value"] for r in csv.DictReader(f)
                        if r["section"] == "reference_cold_evaporation"}
            self.assertEqual((rows["n"], rows["mape"], rows["bias"]), ("0", "", ""))
            wb = load_workbook(export_result_excel(self.project, self.result, path / "calc.xlsx"))
            try:
                summary = [r[4] for r in wb.worksheets[0].values if r[3] == "Longo2015"]
                self.assertEqual(summary, ["N=0，无同工质同相态样本"])
                self.assertIn(22, [r[4] for r in wb.worksheets[2].values if r[1] == "Longo2015"])
            finally:
                wb.close()

    def test_qt_scope(self):
        app = QApplication.instance() or QApplication([])
        panel = ResultsPanel()
        self.addCleanup(panel.close)
        panel.show_result(self.project, self.result)
        table = panel.tbl_summary
        values = [table.item(i, 2).text() for i in range(table.rowCount()) if table.item(i, 2)]
        self.assertTrue(any("Longo2015 N=0" in value for value in values))
        app.processEvents()

    def test_two_sides_and_regimes(self):
        p = make_template_project("evaporator")
        p.operating.hot.fluid_id = "R410A"
        p.operating.hot.phase_mode = "cond"
        p.operating.cold.fluid_id = "R410A"
        p.solver.evap_corr = "Longo2015"
        z = SimpleNamespace(two_phase_area_pct=100.0)
        result = SimpleNamespace(zones_hot=z, zones_cold=z)
        rows = v.project_reference_rows(p, result, lookup=v.get_correlation_stats, engine=self.engine)
        self.assertEqual(len(rows), 4)
        for row in rows:
            pool = v.get_correlation_stats(row["corr"], row["category"], self.engine)
            regime = "condensation" if row["side"] == "hot" else "evaporation"
            group = [r for r in pool.point_results if r.fluid == "R410A" and r.regime == regime]
            self.assertEqual(row["n"], len(group))
            self.assertEqual(row["mape"], round(sum(abs(x.err_pct) for x in group) / len(group), 2))
            self.assertFalse(row["eligible_for_accuracy_claim"])
            if row["side"] == "cold":
                self.assertEqual(row["n"], 9)
                self.assertTrue(row["geometry_notes"])
                self.assertLess(row["quality_range"][1], 0.88)
        p.operating.hot.phase_mode = "evap"
        again = v.project_reference_rows(p, result, lookup=v.get_correlation_stats, engine=self.engine)
        self.assertTrue(all(r["regime"] == "evaporation" for r in again))

    def test_identity_and_domain(self):
        self.assertEqual(v._fluid_key("R1234ze(E)"), v._fluid_key("R1234zeE"))
        self.assertNotEqual(v._fluid_key("R1234ze(E)"), v._fluid_key("R1234yf"))
        self.assertNotEqual(v._fluid_key("INCOMP::MPG-35%"), v._fluid_key("INCOMP::MPG-30%"))
        ds = v.load_benchmark_datasets()[1]
        ds["points"] = [dict(ds["points"][0], T_C=-60, csv_line=2)]
        with self.assertRaisesRegex(ValueError, "第 2 行"):
            v.run_experimental_validation(self.engine, [ds])

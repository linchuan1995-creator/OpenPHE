import csv
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openphe.correlations import validation as v
from openphe.properties.backend import PropertyEngine

HEADER = "id,regime,fluid,beta,b_press,pitch,L_eff_mm,T_C,P_kPa,Re,Nu_exp,f_darcy_exp"
ROW = "A,single_phase,Water,45,2,8,278,40,300,2000,50,"
TP = "regime,fluid,beta,b_press,pitch,L_eff_mm,T_sat_C,G,q_kW_m2,x,h_exp,dP_fric_kPa_exp"


class Integrity(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.file = Path(td.name) / "trial.1.csv"
        self.engine = PropertyEngine("coolprop")

    def read(self, row=ROW, header=HEADER, encoding="utf-8"):
        self.file.write_text(header + "\n" + row + "\n", encoding=encoding)
        return v.load_custom_benchmark_csv(self.file)

    def test_duplicate_and_ragged(self):
        for name in ("Nu_exp", " NU_EXP "):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "重复"):
                self.read(ROW + ",25", HEADER + "," + name)
        for row in (ROW + ",1", ROW[:-1], ROW + "\n" + ROW):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.read(row)

    def test_invalid_tail(self):
        for bad in ("NaN", "Inf", "-Inf", "bad", "0", "-1", ""):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "3.*Re"):
                self.read(ROW + "\n" + ROW.replace("A,", "B,").replace("2000", bad))
        for row in (ROW.replace("Water", ""), ROW.replace("single_phase", "wrong"),
                    ROW.replace(",2,", ",0,"), ROW.replace("50,", ",")):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.read(row)

    def test_input_encoding_and_single_metrics(self):
        for enc in ("utf-8-sig", "gbk"):
            for observation in ("50,", ",0.5", "50,0.5"):
                ds = self.read("\n" + ROW.replace("A,", "样本,").replace("50,", observation),
                               HEADER.upper(), enc)
                self.assertEqual(ds[0]["points"][0]["id"], "样本")
                out = v.run_experimental_validation(self.engine, ds)
                self.assertEqual(sum(s.n_points for s in out), 14 if observation=="50,0.5" else 7)

    def test_unit_and_metric_mismatch(self):
        row = "evaporation,R134a,65,2,8,278,10,22,10,0.4,3000,1.55"
        with self.assertRaisesRegex(ValueError, "单位"):
            self.read(row, TP.replace("kPa", "MPa"))
        with self.assertRaisesRegex(ValueError, "不匹配"):
            self.read(ROW + ",3000", HEADER + ",h_exp")

    def test_two_phase(self):
        for x in ("0", "1"):
            for obs in ("3000,", ",1.55"):
                row = f"evaporation,R134a,65,2,8,278,10,22,10,{x},{obs}"
                out = v.run_experimental_validation(self.engine, self.read(row, TP))
                self.assertEqual(sum(s.n_points for s in out), 4 if obs.startswith("3") else 5)
        for x in ("-0.01","1.01","NaN"):
            with self.assertRaises(ValueError):
                self.read(f"evaporation,R134a,65,2,8,278,10,22,10,{x},3000,", TP)

    def test_origin_and_csv(self):
        ds = self.read(ROW + ",verified", HEADER + ",status")
        out = v.run_experimental_validation(self.engine, ds)
        self.assertIn("用户", out[0].status_badge)
        self.assertIn("trial.1.csv", out[0].dataset_sources)
        path = v.export_validation_report_csv(out, self.file.with_suffix(".out"))
        with path.open(encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))[1:]
        self.assertEqual(len(rows), 29)  # Includes the optional Martin HTC and friction rows
        self.assertEqual(sum(row[1] == "Martin1996Smooth" for row in rows), 2)
        self.assertCountEqual([row[1] for row in rows], [s.corr_id for s in out])
        for core in ("HanLeeKimCond2003Core", "YanLioLin1999Core"):
            matches = [row for row in rows if row[1] == core]
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0][15], "False")
        for row in rows:
            if row[4] == '0':
                self.assertEqual(row[5:9], [""]*4)
        mixed = v.run_experimental_validation(self.engine, [v.load_benchmark_datasets()[0], *ds])
        self.assertEqual(sorted(s.n_points for s in mixed if s.category=="single_phase_htc"
                                and s.corr_id=="Martin1996"), [1,15])

    def test_no_sample_vs_exact(self):
        def stats(errors):
            pts = [v.BenchmarkPointResult("p","d","single_phase","Water","Martin1996",
                                         "Nu",100,100+x,x) for x in errors]
            return v._aggregate("Martin1996","single_phase_htc","Nu",pts,set(),set())
        self.assertIsNone(stats([]).mape_pct)
        self.assertEqual(stats([0]).mape_pct,0)
        a = stats([-10,20])
        self.assertEqual((a.mape_pct,a.bias_pct,a.within_20_pct),(15,5,100))

    def test_qt_preserves_previous_import(self):
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
        from openphe.gui.literature_dialog import LiteratureDialog
        app = QApplication.instance() or QApplication([])
        dialog = LiteratureDialog(engine=self.engine)
        self.addCleanup(dialog.close)
        self.read()
        with patch.object(QFileDialog,"getOpenFileName",return_value=(str(self.file),"")), \
             patch.object(QMessageBox,"warning") as warning:
            dialog._import_custom_csv()
            before = dialog._all_stats
            self.assertIn("trial.1.csv",dialog.lbl_val_source.text())
            self.file.write_text(HEADER+"\n"+ROW.replace("Water","unlisted-test-fluid"))
            with patch.object(self.engine,"state_TP",side_effect=ValueError("bad fluid")):
                dialog._import_custom_csv()
            warning.assert_called_once()
            self.assertIs(before,dialog._all_stats)
            dialog._reset_and_run_builtin()
            self.assertIsNone(dialog._custom_datasets)

    def test_http_and_excel_empty(self):
        from fastapi.testclient import TestClient
        from openpyxl import load_workbook
        from openphe.web import server
        from openphe.io import export
        from openphe.models.project import make_template_project
        from openphe.solver.segmented import solve_project

        stats = v.run_experimental_validation(self.engine, [])
        with patch.object(server, "run_experimental_validation", return_value=stats):
            with TestClient(server.create_app()) as client:
                r = client.get("/api/validation?backend=coolprop")
                self.assertEqual(r.status_code, 200)
                for item in r.json()["stats"]:
                    for key in ("mape_pct", "bias_pct", "within_20_pct", "within_30_pct"):
                        self.assertIsNone(item[key])
                    self.assertFalse(item["eligible_for_accuracy_claim"])
        project = make_template_project("glycol_chiller")
        project.solver.property_backend = "coolprop"
        project.solver.n_segments = 12
        result = solve_project(project, self.engine)
        with patch.object(server, "get_correlation_stats", return_value=stats[0]):
            audit = server._serialize_result(project, result, self.engine)["validation_audit"]
            self.assertTrue(all(item["mape"] is None for item in audit.values()))
        with patch.object(export, "get_cached_validation_map", return_value={"empty":stats[0]}), \
             patch.object(export, "get_correlation_stats", return_value=stats[0]):
            path = export.export_result_excel(project, result, self.file.with_suffix(".xlsx"))
            book = load_workbook(path)
            self.assertEqual([book.worksheets[2].cell(2,k).value for k in range(5,10)],
                             [0,None,None,None,None])
            book.close()

    def test_partial_tp_and_synthetic(self):
        for row in ("evaporation,R134a,65,2,8,278,10,22,,0.4,,1.55",
                    "condensation,R134a,65,2,8,,30,22,10,0.4,3000,"):
            ds = self.read(row, TP)
            ds[0]["source_kind"] = "synthetic"
            out = v.run_experimental_validation(self.engine, ds)
            nonempty = [s for s in out if s.n_points]
            self.assertTrue(nonempty)
            self.assertTrue(all("合成" in s.status_badge for s in nonempty))
            self.assertFalse(any(s.eligible_for_accuracy_claim for s in out))

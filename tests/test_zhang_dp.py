import csv
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools import check_zhang_dp as dp


class CondensationGradient(unittest.TestCase):
    def test_midpoint(self):
        self.assertAlmostEqual(dp.integrate(lambda x: 1+4*x, 13), 3)
        self.assertAlmostEqual(dp.integrate(lambda x: x*x, 128), 1/3 - 1/(12*128**2), places=14)
        with self.assertRaises(ValueError):
            dp.integrate(lambda x: x, 0)

    def test_cli_units_and_quality_sweep(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "dp.csv"
            with patch("sys.argv", ["check_zhang_dp", str(dst)]), redirect_stdout(io.StringIO()):
                dp.main()
            with dst.open(encoding="utf8") as fp:
                rows = list(csv.DictReader(fp))
        self.assertEqual(len({r["cells"] for r in rows}), 109)
        self.assertEqual(len(rows), 109)
        first = rows[0]
        self.assertEqual(first["cells"], "Sheet1!A24:B24")
        for name, expected in (("Re_eq", 3192.84), ("We", 17.1169), ("f40", 2.30162),
                               ("Zhang_Fanning", 50.63376), ("Friedel1979_mid", 22.48278)):
            self.assertAlmostEqual(float(first[name]), expected, delta=.01*expected)
        for row in rows:
            self.assertEqual(row["eligible_for_accuracy_claim"], "False")
            self.assertEqual(row["metric"], "friction_kPa_m")
            self.assertAlmostEqual(float(row["Zhang_Fanning"]), 4*float(row["Zhang_Darcy"]))
            for model in ("Friedel1979", "MSH1986"):
                fine = float(row[model+"_fine"])
                self.assertGreater(fine, 0)
                self.assertLess(fine, float(row[model+"_peak"]))
                self.assertLess(abs(float(row[model+"_avg"])/fine-1), .001)

import csv
import hashlib
import math
import unittest
from collections import Counter

from tools.check_zhang2018 import DATA, SOURCE, evaluate, geometry


class ZhangSource(unittest.TestCase):
    def test_archive(self):
        self.assertEqual(hashlib.sha256(DATA.read_text(encoding="utf8").encode()).hexdigest(),
                         "2659e292322655fbc0f98cc95610c281196779d444b378e81346566735f45c55")
        with DATA.open(encoding="utf8") as src:
            rows = list(csv.DictReader(src))
        self.assertEqual({r["doi"] for r in rows}, {SOURCE})
        self.assertEqual(Counter(r["figure"] for r in rows),
                         {"6a": 56, "7a": 56, "6b": 53, "7b": 53})
        self.assertEqual(len({r["cells"] for r in rows}), 218)
        by_cell = {r["cells"]: r for r in rows}
        self.assertEqual(by_cell["Sheet1!J4:K4"]["Re_l"], "528.86588")
        self.assertEqual(by_cell["Sheet1!J24:K24"]["Re_l"], "528.88206")

    def test_offline_only(self):
        self.assertAlmostEqual(geometry().De_mm, 3.389151, places=5)
        rows = list(evaluate())
        self.assertEqual(len(rows), 109*7)
        self.assertTrue(all(not r["eligible_for_accuracy_claim"] for r in rows))
        self.assertTrue(all(math.isfinite(r["err_pct"]) for r in rows))
        dp = [r for r in rows if r["model"] == "Friedel1979"]
        self.assertEqual(sum(not r["in_abstract_G_range"] for r in dp), 15)
        self.assertAlmostEqual(dp[0]["G_inferred_kg_m2s"], 52.08, delta=.3)
        self.assertTrue(1 < dp[0]["pred_x05"] < 40)

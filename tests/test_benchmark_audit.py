import json
import unittest

from openphe.correlations import validation as v
from openphe.properties.backend import PropertyEngine
from tools.audit_benchmarks import audit, describe


class BenchmarkAudit(unittest.TestCase):
    def test_archive_separate_from_project_defaults(self):
        data = audit()
        json.dumps(data, allow_nan=False)
        self.assertEqual((data["archive"], data["reference"], data["verified"]), (62, 59, 0))
        excluded = {r["point"]["id"] for r in data["inventory"] if r["status"] == "quarantined"}
        self.assertEqual(excluded, {"HLKC-45-1", "HLKC-55-1", "HLKC-70-1"})
        active = v.run_experimental_validation(PropertyEngine("coolprop"))
        points = [p for s in active for p in s.point_results]
        self.assertEqual({p.point_id for p in points},
                         {r["point"]["id"] for r in data["inventory"]} - excluded)
        for row in data["comparisons"]:
            self.assertEqual(row["verified"], describe([]))
            if row["fluid"] == "r1234zee":
                self.assertEqual(row["reference"], describe([]))
            if row["fluid"] == "r410a" and row["regime"] == "condensation":
                self.assertEqual((row["archive"]["n"], row["reference"]["n"]), (5, 2))
                errors = [p.err_pct for p in points if p.fluid == "R410A"
                          and p.regime == "condensation" and p.metric == row["metric"]
                          and p.corr_id == row["corr"]]
                self.assertEqual(row["reference"], describe(errors))
        self.assertEqual([r["reference"] for r in data["focus"]], [0, 0, 7, 6, 9, 2])

    def test_bias_and_nearest_rank(self):
        self.assertEqual(describe([-30, 10]), dict(n=2, mape_pct=20, bias_pct=-10,
                                                  median_abs_pct=20, p90_abs_pct=30))
        self.assertIsNone(describe([])["mape_pct"])

"""Offline audit of the built-in reference archive. No rows certified to date."""
import argparse
import hashlib
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import fmean, median

import CoolProp

from openphe.correlations import validation as v
from openphe.properties.backend import PropertyEngine


def describe(errors):
    absolute = sorted(map(abs, errors))
    n = len(absolute)
    return dict(n=n, mape_pct=fmean(absolute) if n else None,
                bias_pct=fmean(errors) if n else None,
                median_abs_pct=median(absolute) if n else None,
                p90_abs_pct=absolute[math.ceil(.9*n)-1] if n else None)


def audit():
    datasets = v.load_benchmark_datasets()
    inventory = {}
    for ds in datasets:
        for pt in ds["points"]:
            key = ds["id"], pt["id"]
            if key in inventory:
                raise ValueError(f"Duplicate observation: {key}")
            inventory[key] = dict(dataset=key[0], regime=ds["regime"], point=pt,
                                  claimed_origin=ds.get("provenance"), citation=ds["citation"],
                                  status="quarantined" if pt.get("quarantine") else "unverified",
                                  evidence_group=v.normalize_evidence_group(
                                      pt.get("evidence_group", ds.get("evidence_group")), default="D"),
                                  usage_role=v.normalize_usage_role(
                                      pt.get("usage_role", ds.get("usage_role")), default="regression"),
                                  area_basis=pt.get("area_basis", ds.get("area_basis", "unknown")),
                                  eligible_for_accuracy_claim=False)

    groups = defaultdict(list)
    stats = v.run_experimental_validation(PropertyEngine("coolprop"), datasets,
                                          include_quarantined=True)
    for stat in stats:
        for p in stat.point_results:
            row = inventory[p.dataset_id, p.point_id]
            row["geometry_note"] = p.geometry_note
            key = v._fluid_key(p.fluid), p.regime, p.metric, p.corr_id
            groups[key, "archive"].append(p.err_pct)
            if row["status"] != "quarantined":
                groups[key, "reference"].append(p.err_pct)

    def count(rows):
        return dict(archive=len(rows), reference=sum(r["status"] != "quarantined" for r in rows))

    focus = []
    keys = {key for key, _ in groups}
    for name in ("R1234ze(E)", "R134a", "R410A"):
        fluid = v._fluid_key(name)
        for phase in ("evaporation", "condensation"):
            rows = [r for r in inventory.values() if r["regime"] == phase
                    and v._fluid_key(r["point"]["fluid"]) == fluid]
            focus.append(dict(fluid=name, regime=phase, **count(rows),
                              verified=0, ids=[r["point"]["id"] for r in rows]))
            # Empty cells are explicit even for refrigerants absent from the archive.
            keys.update((fluid, phase, metric, corr) for _, reg, metric, corr in list(keys)
                        if reg == phase)

    # No independently reconciled point-level sources yet. Never accept a
    # self-declared flag in an input file as a substitute for an evidence review.
    comparisons = [dict(fluid=f, regime=r, metric=m, corr=c,
                        archive=describe(groups[key, "archive"]),
                        reference=describe(groups[key, "reference"]), verified=describe([]))
                   for key in sorted(keys) for f, r, m, c in [key]]
    by_evidence_group = {
        g: sum(1 for r in inventory.values() if r["evidence_group"] == g)
        for g in ("A", "B", "C", "D")
    }
    return dict(coolprop=CoolProp.__version__,
                sha256=hashlib.sha256(v.default_benchmark_json_path().read_bytes()).hexdigest(),
                **count(inventory.values()), verified=0, by_evidence_group=by_evidence_group,
                focus=focus, inventory=list(inventory.values()), comparisons=comparisons)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = audit()
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False),
                           encoding="utf-8")
    print({k: result[k] for k in ("coolprop", "archive", "reference", "verified")})

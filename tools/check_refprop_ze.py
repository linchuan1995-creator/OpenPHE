"""Strict NIST REFPROP 10 vs CoolProp parity verification for R1234ze(E) BPHE evaporation.

Designed for local Windows verification where NIST REFPROP 10 (REFPRP64.DLL) is installed.
Refuses silent fallback to CoolProp when REFPROP mode is active, and records actual
`backend_cold` / `backend_hot` tags for every case.

Usage (Windows):
    python tools/check_refprop_ze.py
    python tools/check_refprop_ze.py --refprop-path "C:\\Program Files (x86)\\REFPROP" --sizing
    python tools/check_refprop_ze.py --coolprop-only   # dry-run smoke check without REFPROP DLL
"""
from __future__ import annotations

import argparse
import csv
import json
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import CoolProp

from openphe import __version__ as OPENPHE_VERSION
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import solve_project
from openphe.solver.sizing import SizingRequest, size_single_plate

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.study_r1234ze_evaporator import (  # noqa: E402
    make_large_evap_project,
    outlet_superheat_at_actual_p,
)


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
    except Exception:
        return "unknown"


def _rel_pct(a: float, b: float) -> float | None:
    if not b:
        return None
    return 100.0 * (a / b - 1.0)


def compare_saturation(eng_rp: PropertyEngine, eng_cp: PropertyEngine) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for t_c in (-5.0, 2.0, 5.0, 10.0, 20.0):
        p_cp = eng_cp.saturation_pressure_at_T("R1234zeE", t_c)
        sat_cp = eng_cp.saturation_P("R1234zeE", p_cp)
        p_rp = eng_rp.saturation_pressure_at_T("R1234zeE", t_c)
        sat_rp = eng_rp.saturation_P("R1234zeE", p_rp)
        row: dict[str, Any] = {
            "T_sat_C": t_c,
            "backend_rp": sat_rp.backend_used,
            "backend_cp": sat_cp.backend_used,
            "P_sat_rp_kPa": round(p_rp, 4),
            "P_sat_cp_kPa": round(p_cp, 4),
            "dP_sat_pct": round(_rel_pct(p_rp, p_cp) or 0.0, 5),
        }
        for attr in ("rho_l", "rho_g", "h_fg", "mu_l", "mu_g", "k_l", "cp_l", "sigma"):
            vr = float(getattr(sat_rp, attr))
            vc = float(getattr(sat_cp, attr))
            row[f"{attr}_rp"] = round(vr, 6)
            row[f"{attr}_cp"] = round(vc, 6)
            row[f"d_{attr}_pct"] = round(_rel_pct(vr, vc) or 0.0, 4)
        rows.append(row)
    return rows


def build_cases(eng: PropertyEngine, mode: str, refprop_path: str) -> list[tuple[str, Any]]:
    cases: list[tuple[str, Any]] = []
    # 1. Legacy Longo 4 cases (from check_longo_ze.py)
    for cid, n, th, mc in (
        ("legacy_46_12_025", 46, 12.0, 0.25),
        ("legacy_24_8_040", 24, 8.0, 0.40),
        ("legacy_46_12_010", 46, 12.0, 0.10),
        ("legacy_24_18_015", 24, 18.0, 0.15),
    ):
        p = make_template_project("evaporator")
        p.solver.property_backend = mode
        p.solver.refprop_path = refprop_path
        p.solver.evap_corr = "Longo2015"
        p.solver.n_segments = 40
        p.assembly.n_total = n
        p.operating.hot.T_in_C = th
        p.operating.cold.fluid_id = "R1234zeE"
        p.operating.cold.flow_value = mc
        p.operating.cold.P_in_kPa = eng.saturation_pressure_at_T("R1234zeE", 2.0)
        cases.append((cid, p))

    # 2. P0-C large 570x495 mm boundary cases (plate/d88, projected/d88, plate/off)
    large_specs = (
        ("large_wet_plate_d88", dict(n_total=40, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.60)),
        ("large_near_sat_plate_d88", dict(n_total=40, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.36)),
        ("large_sh_plate_d88", dict(n_total=60, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.05)),
        ("large_sh_proj_d88", dict(n_total=60, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.05, longo_evap_area_basis="projected")),
        ("large_sh_plate_off", dict(n_total=60, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.05, evap_dryout_blend=False)),
        ("large_dp_plate_d88", dict(n_total=52, hot_flow_m3h=65.0, T_hot_in_C=10.0, m_cold_kgs=1.60)),
    )
    for cid, kw in large_specs:
        p = make_large_evap_project(cid, eng=eng, **kw)
        p.solver.property_backend = mode
        p.solver.refprop_path = refprop_path
        cases.append((cid, p))
    return cases


def compare_cases(
    eng_rp: PropertyEngine,
    eng_cp: PropertyEngine,
    rp_mode: str,
    refprop_path: str,
    strict_refprop: bool,
) -> list[dict[str, Any]]:
    rp_cases = build_cases(eng_rp, rp_mode, refprop_path)
    cp_cases = build_cases(eng_cp, "coolprop", "")
    rows: list[dict[str, Any]] = []
    for (cid, p_rp), (_, p_cp) in zip(rp_cases, cp_cases):
        t0 = time.perf_counter()
        r_rp = solve_project(p_rp, eng_rp, verify_mesh=False)
        t_rp = time.perf_counter() - t0
        t1 = time.perf_counter()
        r_cp = solve_project(p_cp, eng_cp, verify_mesh=False)
        t_cp = time.perf_counter() - t1

        if strict_refprop and "REFPROP" not in (r_rp.backend_cold or "").upper():
            raise RuntimeError(
                f"Case {cid} did NOT execute cold side on REFPROP "
                f"(backend_cold={r_rp.backend_cold!r}, warnings={r_rp.warnings})"
            )

        _, sh_rp = outlet_superheat_at_actual_p(r_rp, eng_rp, fluid_id=p_rp.operating.cold.fluid_id)
        _, sh_cp = outlet_superheat_at_actual_p(r_cp, eng_cp, fluid_id=p_cp.operating.cold.fluid_id)
        fb_warns = [w for w in r_rp.warnings if "回退" in w or "fallback" in w.lower()]

        rows.append({
            "case_id": cid,
            "backend_cold_rp": r_rp.backend_cold,
            "backend_hot_rp": r_rp.backend_hot,
            "backend_cold_cp": r_cp.backend_cold,
            "Q_rp_kW": round(r_rp.Q_total_kW, 6),
            "Q_cp_kW": round(r_cp.Q_total_kW, 6),
            "dQ_pct": round(_rel_pct(r_rp.Q_total_kW, r_cp.Q_total_kW) or 0.0, 4),
            "dPc_rp_kPa": round(r_rp.dp_cold.hydraulic_kPa, 4),
            "dPc_cp_kPa": round(r_cp.dp_cold.hydraulic_kPa, 4),
            "ddPc_pct": round(_rel_pct(r_rp.dp_cold.hydraulic_kPa, r_cp.dp_cold.hydraulic_kPa) or 0.0, 4),
            "Tout_rp_C": round(r_rp.T_cold_out_C, 4),
            "Tout_cp_C": round(r_cp.T_cold_out_C, 4),
            "SH_rp_K": "" if sh_rp is None else round(sh_rp, 4),
            "SH_cp_K": "" if sh_cp is None else round(sh_cp, 4),
            "phase_rp": r_rp.phase_cold_out,
            "phase_cp": r_cp.phase_cold_out,
            "conv_rp": r_rp.converged,
            "conv_cp": r_cp.converged,
            "fallback_count": len(fb_warns),
            "elapsed_rp_s": round(t_rp, 3),
            "elapsed_cp_s": round(t_cp, 3),
        })
    return rows


def compare_sizing(
    eng_rp: PropertyEngine,
    eng_cp: PropertyEngine,
    rp_mode: str,
    refprop_path: str,
) -> list[dict[str, Any]]:
    specs = (
        ("S1_plate_d88", dict(hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.05),
         SizingRequest(target_mode="Q_kW", target_value=152.5, safety_margin_pct=0.0, dp_hot_max_kPa=120.0, dp_cold_max_kPa=50.0, n_min=44, n_max=96, n_step=2, enforce_dp_limit=True, strict_minimum=False, fixed_mesh=True)),
        ("S1_proj_d88", dict(hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.05, longo_evap_area_basis="projected"),
         SizingRequest(target_mode="Q_kW", target_value=152.5, safety_margin_pct=0.0, dp_hot_max_kPa=120.0, dp_cold_max_kPa=50.0, n_min=44, n_max=110, n_step=2, enforce_dp_limit=True, strict_minimum=False, fixed_mesh=True)),
        ("S3_dp_plate_d88", dict(hot_flow_m3h=55.0, T_hot_in_C=11.0, m_cold_kgs=1.85),
         SizingRequest(target_mode="Q_kW", target_value=265.0, safety_margin_pct=0.0, dp_hot_max_kPa=160.0, dp_cold_max_kPa=45.0, n_min=44, n_max=110, n_step=2, enforce_dp_limit=True, strict_minimum=False, fixed_mesh=True)),
    )
    rows: list[dict[str, Any]] = []
    for sid, kw, req in specs:
        p_rp = make_large_evap_project(sid, eng=eng_rp, n_total=req.n_min, dp_hot_allow_kPa=req.dp_hot_max_kPa, dp_cold_allow_kPa=req.dp_cold_max_kPa, **kw)
        p_rp.solver.property_backend = rp_mode
        p_rp.solver.refprop_path = refprop_path
        p_cp = make_large_evap_project(sid, eng=eng_cp, n_total=req.n_min, dp_hot_allow_kPa=req.dp_hot_max_kPa, dp_cold_allow_kPa=req.dp_cold_max_kPa, **kw)
        p_cp.solver.property_backend = "coolprop"
        c_rp = size_single_plate(p_rp, req, engine=eng_rp)
        c_cp = size_single_plate(p_cp, req, engine=eng_cp)
        rows.append({
            "scenario": sid,
            "feasible_rp": c_rp.feasible,
            "N_min_rp": c_rp.n_total_opt if c_rp.feasible else None,
            "Q_rp_kW": round(c_rp.Q_achieved_kW, 4) if c_rp.feasible else None,
            "dPc_rp_kPa": round(c_rp.dP_cold_kPa, 4) if c_rp.feasible else None,
            "feasible_cp": c_cp.feasible,
            "N_min_cp": c_cp.n_total_opt if c_cp.feasible else None,
            "Q_cp_kW": round(c_cp.Q_achieved_kW, 4) if c_cp.feasible else None,
            "dPc_cp_kPa": round(c_cp.dP_cold_kPa, 4) if c_cp.feasible else None,
            "delta_N": (c_rp.n_total_opt - c_cp.n_total_opt) if (c_rp.feasible and c_cp.feasible) else None,
        })
    return rows


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refprop-path", default="", help="Optional path to NIST REFPROP installation directory")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "docs" / "ze_p0_study" / "refprop10",
                        help="Output directory for REFPROP 10 parity CSV/JSON reports")
    parser.add_argument("--sizing", action="store_true", help="Also compare native minimum feasible plate counts")
    parser.add_argument("--coolprop-only", action="store_true",
                        help="Dry-run smoke test without REFPROP DLL (compares CoolProp against CoolProp; NEVER counts as REFPROP pass)")
    args = parser.parse_args()

    rp_mode = "coolprop" if args.coolprop_only else "refprop"
    eng_rp = PropertyEngine(rp_mode, refprop_path=args.refprop_path)
    eng_cp = PropertyEngine("coolprop")

    if not args.coolprop_only and not eng_rp.refprop_available:
        print(f"ERROR: NIST REFPROP 10 is NOT available: {eng_rp.refprop_error}", file=sys.stderr)
        print("Set RPPREFIX / pass --refprop-path, or unset OPENPHE_DISABLE_REFPROP.", file=sys.stderr)
        raise SystemExit(2)

    rp_ver = eng_rp._rp.version if eng_rp._rp is not None else "NOT_LOADED"
    meta = {
        "git_sha": _git_sha(),
        "os": platform.platform(),
        "python": platform.python_version(),
        "openphe_version": OPENPHE_VERSION,
        "coolprop_version": CoolProp.__version__,
        "refprop_available": bool(eng_rp.refprop_available),
        "refprop_version": rp_ver,
        "refprop_dir": eng_rp.refprop_dir,
        "status_summary": eng_rp.status_summary,
        "dry_run_coolprop_only": bool(args.coolprop_only),
    }

    print("=== Environment ===")
    print(json.dumps(meta, ensure_ascii=False, indent=2))

    sat_rows = compare_saturation(eng_rp, eng_cp)
    case_rows = compare_cases(eng_rp, eng_cp, rp_mode, args.refprop_path, strict_refprop=not args.coolprop_only)
    sizing_rows = compare_sizing(eng_rp, eng_cp, rp_mode, args.refprop_path) if args.sizing else []

    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "refprop10_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_csv(args.out_dir / "refprop10_saturation_parity.csv", sat_rows)
    _write_csv(args.out_dir / "refprop10_cases_parity.csv", case_rows)
    if sizing_rows:
        _write_csv(args.out_dir / "refprop10_sizing_parity.csv", sizing_rows)

    print("\n=== R1234ze(E) Saturation Parity (REFPROP vs CoolProp) ===")
    print(f"{'T_C':>5s} | {'Backend':14s} | {'dPsat%':>8s} | {'d_rhol%':>8s} | {'d_rhog%':>8s} | {'d_hfg%':>8s} | {'d_mul%':>8s} | {'d_kl%':>8s} | {'d_sig%':>8s}")
    for r in sat_rows:
        print(
            f"{r['T_sat_C']:5.1f} | {r['backend_rp']:14s} | {r['dP_sat_pct']:+8.4f} | "
            f"{r['d_rho_l_pct']:+8.4f} | {r['d_rho_g_pct']:+8.4f} | {r['d_h_fg_pct']:+8.4f} | "
            f"{r['d_mu_l_pct']:+8.4f} | {r['d_k_l_pct']:+8.4f} | {r['d_sigma_pct']:+8.4f}"
        )

    print("\n=== Full-Unit Evaporation Cases Parity ===")
    print(f"{'Case':26s} | {'Cold_Backend':14s} | {'Q_rp':>9s} | {'Q_cp':>9s} | {'dQ%':>7s} | {'dPc_rp':>7s} | {'ddPc%':>7s} | {'SH_rp':>6s} | {'SH_cp':>6s} | {'Ph_rp/cp'}")
    for r in case_rows:
        print(
            f"{r['case_id']:26s} | {r['backend_cold_rp']:14s} | {r['Q_rp_kW']:9.4f} | {r['Q_cp_kW']:9.4f} | "
            f"{r['dQ_pct']:+7.3f} | {r['dPc_rp_kPa']:7.3f} | {r['ddPc_pct']:+7.3f} | "
            f"{str(r['SH_rp_K']):>6s} | {str(r['SH_cp_K']):>6s} | {r['phase_rp']}/{r['phase_cp']}"
        )

    if sizing_rows:
        print("\n=== Sizing Minimum N Parity ===")
        for r in sizing_rows:
            print(r)

    print(f"\nReports written to: {args.out_dir}")


if __name__ == "__main__":
    main()

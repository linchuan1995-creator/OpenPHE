"""P0-B & P0-C reproducible study for R1234ze(E) BPHE evaporation & sizing sensitivity.

Generates:
- docs/ze_p0_study/input_snapshot.json
- docs/ze_p0_study/local_scan.csv
- docs/ze_p0_study/full_unit_scan.csv
- docs/ze_p0_study/mesh_check.csv
- docs/ze_p0_study/sizing_sensitivity.csv
- docs/ze-evaporator-local.svg
- docs/ze-evaporator-profiles.svg
- docs/ze-sizing-sensitivity.svg

All synthetic large-evaporator boundaries (plate thickness, port diameter, N range,
allowable dP, target superheat) are explicitly labeled as research assumptions and
must NOT be used to certify commercial equipment selection without confirmed drawings
and experimental validation.
"""
from __future__ import annotations

import argparse
import copy
import csv
import json
import math
import platform
import subprocess
import time
from pathlib import Path
from typing import Any

import CoolProp
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from openphe import __version__ as OPENPHE_VERSION
from openphe.correlations.two_phase import (
    _GORENFLO_H0_W_M2K,
    eval_evaporation,
    eval_two_phase_dp_gradient,
    r1234ze_reference,
)
from openphe.models.assembly import AssemblyConfig, PassConfig
from openphe.models.fluid_case import FluidStreamSpec, OperatingConditions
from openphe.models.plate import PlateGeometry
from openphe.models.project import PHEProject, SolverSettings, make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import SimulationResult, solve_project
from openphe.solver.sizing import SizingRequest, size_single_plate


ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "docs" / "ze_p0_study"
DOCS_DIR = ROOT / "docs"


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
    except Exception:
        return "unknown"


def _pitch_for_phi(b_press_mm: float, target_phi: float) -> float:
    """Solve Martin 3-point Simpson Phi(X) = target_phi for pitch (mm)."""
    lo, hi = 0.05, 5.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        phi = (1.0 + math.sqrt(1.0 + mid * mid) + 4.0 * math.sqrt(1.0 + 0.5 * mid * mid)) / 6.0
        if phi < target_phi:
            lo = mid
        else:
            hi = mid
    x_star = 0.5 * (lo + hi)
    return math.pi * b_press_mm / x_star


PITCH_PHI_124 = round(_pitch_for_phi(2.01, 1.24), 6)


def make_large_plate(variant: str = "net_2.01", beta: float = 60.0) -> PlateGeometry:
    """Construct the 570x495 mm research geometry (net gap 2.01 mm vs b_press=2.01, kb=0.92)."""
    a_proj = 0.570 * 0.495
    a_plate = a_proj * 1.24
    if variant == "net_2.01":
        return PlateGeometry(
            name="ZE-570x495-net2.01",
            L_p=740.0,
            W_p=525.0,
            L_eff_override=570.0,
            W_eff_override=495.0,
            b_press=2.01,
            pitch=PITCH_PHI_124,
            beta=beta,
            delta=0.40,
            D_port=110.0,
            w_edge=5.0,
            kb=1.0,
            material="SUS316L",
            channel_volume_ml=567.1215,
            comp_pitch_mm=0.0,
            A_plate_override=a_plate,
        )
    if variant == "press_2.01_kb0.92":
        # Clear higher-precedence channel_volume_ml and comp_pitch_mm overrides so b = b_press * kb = 1.8492 mm
        return PlateGeometry(
            name="ZE-570x495-bpress2.01-kb0.92",
            L_p=740.0,
            W_p=525.0,
            L_eff_override=570.0,
            W_eff_override=495.0,
            b_press=2.01,
            pitch=PITCH_PHI_124,
            beta=beta,
            delta=0.40,
            D_port=110.0,
            w_edge=5.0,
            kb=0.92,
            material="SUS316L",
            channel_volume_ml=0.0,
            comp_pitch_mm=0.0,
            A_plate_override=a_plate,
        )
    raise ValueError(f"Unknown geometry variant: {variant}")


def make_large_evap_project(
    name: str,
    *,
    geom_variant: str = "net_2.01",
    n_total: int = 60,
    hot_fluid: str = "INCOMP::MPG-30%",
    hot_flow_m3h: float = 45.0,
    T_hot_in_C: float = 8.0,
    m_cold_kgs: float = 1.05,
    T_evap_in_C: float = 2.0,
    x_in: float = 0.22,
    dp_hot_allow_kPa: float = 120.0,
    dp_cold_allow_kPa: float = 50.0,
    evap_corr: str = "Longo2015",
    tp_dp_corr: str = "Friedel1979",
    n_segments: int = 40,
    evap_dryout_blend: bool = True,
    evap_dryout_onset: float = 0.88,
    longo_evap_area_basis: str = "plate",
    longo_h0_mode: str = "legacy",
    beta: float = 60.0,
    eng: PropertyEngine,
) -> PHEProject:
    p_in = eng.saturation_pressure_at_T("R1234ze(E)", T_evap_in_C)
    conc = 30.0 if "30%" in hot_fluid else 0.0
    return PHEProject(
        name=name,
        plate=make_large_plate(geom_variant, beta=beta),
        assembly=AssemblyConfig(
            exchanger_type="brazed",
            n_total=n_total,
            braze_filler="Cu",
            t_cover_mm=6.0,
            P_design_MPa=3.0,
            T_design_C=150.0,
        ),
        passes=PassConfig(n_pass_hot=1, n_pass_cold=1, arrangement="counter", nozzle_layout="U"),
        operating=OperatingConditions(
            duty_mode="evaporator",
            hot=FluidStreamSpec(
                fluid_id=hot_fluid,
                concentration_pct=conc,
                phase_mode="single_phase",
                flow_value=hot_flow_m3h,
                flow_unit="m³/h",
                T_in_C=T_hot_in_C,
                P_in_kPa=350.0,
                dP_allow_kPa=dp_hot_allow_kPa,
            ),
            cold=FluidStreamSpec(
                fluid_id="R1234ze(E)",
                phase_mode="evap",
                flow_value=m_cold_kgs,
                flow_unit="kg/s",
                T_in_C=T_evap_in_C,
                P_in_kPa=p_in,
                use_inlet_quality=True,
                x_in=x_in,
                dP_allow_kPa=dp_cold_allow_kPa,
            ),
        ),
        solver=SolverSettings(
            property_backend="coolprop",
            n_segments=n_segments,
            evap_corr=evap_corr,
            tp_dp_corr=tp_dp_corr,
            evap_dryout_blend=evap_dryout_blend,
            evap_dryout_onset=evap_dryout_onset,
            longo_evap_area_basis=longo_evap_area_basis,
            longo_h0_mode=longo_h0_mode,
        ),
    )


def outlet_superheat_at_actual_p(
    res: SimulationResult, eng: PropertyEngine, fluid_id: str = "R1234ze(E)"
) -> tuple[float, float | None]:
    """Compute outlet dew-point temperature and superheat strictly at actual P_cold_out_kPa.

    Wet two-phase outlets ALWAYS return superheat=None (never reported as positive superheat).
    """
    sat_out = eng.saturation_P(fluid_id, max(10.0, float(res.P_cold_out_kPa)))
    t_dew = float(sat_out.T_dew_C)
    if res.phase_cold_out == "vapor":
        return t_dew, float(res.T_cold_out_C) - t_dew
    return t_dew, None


def extract_full_row(
    group: str,
    case_id: str,
    variant_label: str,
    proj: PHEProject,
    res: SimulationResult,
    elapsed_s: float,
    eng: PropertyEngine,
    *,
    baseline_Q_kW: float | None = None,
) -> dict[str, Any]:
    t_dew, sh_K = outlet_superheat_at_actual_p(res, eng, proj.operating.cold.fluid_id)
    min_dT = min((s.T_hot_C - s.T_cold_C for s in res.segments), default=math.nan)
    ua_kW_K = (res.U_avg * res.A_total_m2) / 1000.0
    dq_pct = (
        100.0 * (res.Q_total_kW / baseline_Q_kW - 1.0)
        if (baseline_Q_kW and baseline_Q_kW > 0 and res.converged and res.property_domain_valid)
        else math.nan
    )
    ch_c = proj.plate.cold_channel
    return {
        "group": group,
        "case_id": case_id,
        "variant": variant_label,
        "plate": proj.plate.name,
        "b_cold_mm": round(ch_c.b_mm, 4),
        "Phi_cold": round(ch_c.Phi, 5),
        "Dh_cold_mm": round(ch_c.De_mm, 5),
        "b_source": ch_c.b_source,
        "n_total": proj.assembly.n_total,
        "n_segments_req": proj.solver.n_segments,
        "n_segments_act": len(res.segments),
        "evap_corr": proj.solver.evap_corr,
        "tp_dp_corr": proj.solver.tp_dp_corr,
        "longo_area_basis": proj.solver.longo_evap_area_basis,
        "longo_h0_mode": proj.solver.longo_h0_mode,
        "dryout_blend": proj.solver.evap_dryout_blend,
        "dryout_onset": proj.solver.evap_dryout_onset,
        "G_cold_kg_m2s": round(res.G_cold, 3),
        "Q_kW": round(res.Q_total_kW, 6),
        "delta_Q_pct": "" if math.isnan(dq_pct) else round(dq_pct, 4),
        "UA_kW_K": round(ua_kW_K, 4),
        "U_avg_W_m2K": round(res.U_avg, 2),
        "q_avg_kW_m2": round(res.heat_flux_avg_kW_m2, 3),
        "cold_sub_pct": round(res.zones_cold.subcooled_area_pct, 2),
        "cold_tp_pct": round(res.zones_cold.two_phase_area_pct, 2),
        "cold_sup_pct": round(res.zones_cold.superheated_area_pct, 2),
        "T_hot_out_C": round(res.T_hot_out_C, 4),
        "P_cold_out_kPa": round(res.P_cold_out_kPa, 3),
        "T_cold_out_C": round(res.T_cold_out_C, 4),
        "h_cold_out_kJ_kg": round(res.h_cold_out_J_kg / 1000.0, 3),
        "x_cold_out": round(res.x_cold_out, 5),
        "phase_cold_out": res.phase_cold_out,
        "T_dew_out_C": round(t_dew, 4),
        "superheat_K": "" if sh_K is None else round(sh_K, 4),
        "dP_hot_hyd_kPa": round(res.dp_hot.hydraulic_kPa, 4),
        "dP_hot_fric_kPa": round(res.dp_hot.friction_kPa, 4),
        "dP_hot_port_kPa": round(res.dp_hot.port_kPa, 4),
        "dP_cold_hyd_kPa": round(res.dp_cold.hydraulic_kPa, 4),
        "dP_cold_fric_kPa": round(res.dp_cold.friction_kPa, 4),
        "dP_cold_port_kPa": round(res.dp_cold.port_kPa, 4),
        "dP_cold_acc_kPa": round(res.dp_cold.accel_kPa, 4),
        "dP_cold_grav_kPa": round(res.dp_cold.gravity_kPa, 4),
        "dP_cold_tot_kPa": round(res.dp_cold.total_kPa, 4),
        "charge_cold_kg": round(res.charge_cold_kg, 4),
        "min_local_dT_K": round(min_dT, 4),
        "eb_err_pct": round(res.energy_balance_err_pct, 5),
        "eb_err_W": round(res.energy_balance_err_W, 3),
        "converged": res.converged,
        "property_domain_valid": res.property_domain_valid,
        "design_limits_ok": res.design_limits_ok,
        "dryout_model_triggered_segs": res.regime_cold.dryout_model_triggered_segs,
        "dryout_risk": res.regime_cold.dryout_risk,
        "dryout_note": res.regime_cold.dryout_note,
        "elapsed_s": round(elapsed_s, 4),
    }


def run_local_scan(eng: PropertyEngine) -> list[dict[str, Any]]:
    """Local evaporation HTC & two-phase friction gradient scan for R1234ze(E)."""
    p_sat = eng.saturation_pressure_at_T("R1234ze(E)", 2.0)
    sat = eng.saturation_P("R1234ze(E)", p_sat)
    q_flux = 10000.0
    betas = (30.0, 45.0, 60.0)
    fluxes = (10.0, 25.0, 50.0, 75.0, 100.0, 150.0)
    qualities = (0.0, 0.005, 0.01, 0.25, 0.50, 0.78, 0.80, 0.85, 0.88, 0.90, 0.95, 0.98, 0.99, 0.995, 1.0)

    rows: list[dict[str, Any]] = []
    for beta in betas:
        plate = make_large_plate("net_2.01", beta=beta)
        for G in fluxes:
            for x in qualities:
                def _ev(corr: str, **kw: Any) -> float:
                    sv = SolverSettings(property_backend="coolprop", evap_corr=corr, **kw)
                    return eval_evaporation(corr, plate, sat, G, x, q_flux, sv, side="cold", fluid_id="R1234ze(E)")

                sv_dp = SolverSettings(property_backend="coolprop")
                dp_amalfi = eval_two_phase_dp_gradient("Amalfi2016DP", plate, sat, G, x, sv_dp, side="cold") / 1000.0
                dp_msh = eval_two_phase_dp_gradient("MSH1986", plate, sat, G, x, sv_dp, side="cold") / 1000.0
                dp_friedel = eval_two_phase_dp_gradient("Friedel1979", plate, sat, G, x, sv_dp, side="cold") / 1000.0

                rows.append({
                    "beta_deg": beta,
                    "G_kg_m2s": G,
                    "x": x,
                    "q_W_m2": q_flux,
                    "h_longo_plate_4200_d88": round(_ev("Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.88), 2),
                    "h_longo_plate_heos_d88": round(_ev("Longo2015", longo_evap_area_basis="plate", longo_h0_mode="heos_pf", evap_dryout_blend=True, evap_dryout_onset=0.88), 2),
                    "h_longo_proj_4200_d88": round(_ev("Longo2015", longo_evap_area_basis="projected", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.88), 2),
                    "h_longo_proj_heos_d88": round(_ev("Longo2015", longo_evap_area_basis="projected", longo_h0_mode="heos_pf", evap_dryout_blend=True, evap_dryout_onset=0.88), 2),
                    "h_longo_plate_4200_off": round(_ev("Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=False), 2),
                    "h_longo_plate_4200_d80": round(_ev("Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.80), 2),
                    "h_longo_plate_4200_d95": round(_ev("Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.95), 2),
                    "h_amalfi_d88": round(_ev("Amalfi2016", evap_dryout_blend=True, evap_dryout_onset=0.88), 2),
                    "h_amalfi_off": round(_ev("Amalfi2016", evap_dryout_blend=False), 2),
                    "h_huang_d88": round(_ev("Huang2012", evap_dryout_blend=True, evap_dryout_onset=0.88), 2),
                    "h_han_d88": round(_ev("HanLeeKim2003", evap_dryout_blend=True, evap_dryout_onset=0.88), 2),
                    "dp_dz_amalfi_kPa_m": round(dp_amalfi, 4),
                    "dp_dz_msh_kPa_m": round(dp_msh, 4),
                    "dp_dz_friedel_kPa_m": round(dp_friedel, 4),
                })
    return rows


def run_full_unit_scan(eng: PropertyEngine) -> tuple[list[dict[str, Any]], dict[str, SimulationResult]]:
    """Run the 4 legacy Longo cases + large 570x495 mm evaporator boundary cases (30% MPG hot side)."""
    rows: list[dict[str, Any]] = []
    saved_profiles: dict[str, SimulationResult] = {}

    variants = [
        ("longo_plate_4200_d88", dict(evap_corr="Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.88)),
        ("longo_plate_heos_d88", dict(evap_corr="Longo2015", longo_evap_area_basis="plate", longo_h0_mode="heos_pf", evap_dryout_blend=True, evap_dryout_onset=0.88)),
        ("longo_proj_4200_d88", dict(evap_corr="Longo2015", longo_evap_area_basis="projected", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.88)),
        ("longo_plate_4200_off", dict(evap_corr="Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=False, evap_dryout_onset=0.88)),
        ("longo_plate_4200_d80", dict(evap_corr="Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.80)),
        ("longo_plate_4200_d95", dict(evap_corr="Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.95)),
        ("amalfi_d88", dict(evap_corr="Amalfi2016", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.88)),
    ]

    # Group 1: Existing 4 Longo cases (526x246 mm template)
    p_sat_2 = eng.saturation_pressure_at_T("R1234zeE", 2.0)
    for n_tot, th_in, mc in ((46, 12.0, 0.25), (24, 8.0, 0.40), (46, 12.0, 0.10), (24, 18.0, 0.15)):
        cid = f"legacy_N{n_tot}_Th{int(th_in)}_mc{mc:.2f}"
        base_Q: float | None = None
        for vlabel, ovr in variants:
            p = make_template_project("evaporator")
            p.assembly.n_total = n_tot
            p.operating.hot.T_in_C = th_in
            p.operating.cold.fluid_id = "R1234zeE"
            p.operating.cold.P_in_kPa = p_sat_2
            p.operating.cold.flow_value = mc
            p.solver.property_backend = "coolprop"
            p.solver.n_segments = 40
            for k, v in ovr.items():
                setattr(p.solver, k, v)
            t0 = time.perf_counter()
            r = solve_project(p, eng, verify_mesh=False)
            dt = time.perf_counter() - t0
            if base_Q is None:
                base_Q = r.Q_total_kW
            rows.append(extract_full_row("legacy_4cases", cid, vlabel, p, r, dt, eng, baseline_Q_kW=base_Q))

    # Group 2: Large 570x495 mm R1234ze(E) evaporator cases (30% MPG hot side)
    large_specs = [
        # Wet two-phase outlet (x_out ~ 0.85-0.90)
        ("large_wet", "net_2.01", 40, "INCOMP::MPG-30%", 45.0, 8.0, 1.60, "Friedel1979"),
        # Near-saturated boundary (right on wet/vapor edge, x_out ~ 0.97-1.00)
        ("large_near_sat", "net_2.01", 40, "INCOMP::MPG-30%", 45.0, 8.0, 1.36, "Friedel1979"),
        # Just reaching ~5 K superheat at actual outlet dew point
        ("large_sh_boundary", "net_2.01", 60, "INCOMP::MPG-30%", 45.0, 8.0, 1.05, "Friedel1979"),
        # Near cold-side dP limit (~45-50 kPa)
        ("large_dp_boundary", "net_2.01", 60, "INCOMP::MPG-30%", 55.0, 11.0, 1.85, "Friedel1979"),
        # Geometry-ambiguity twin (b_press=2.01, kb=0.92 -> b=1.8492 mm) on sh_boundary & dp_boundary
        ("large_sh_boundary_kb092", "press_2.01_kb0.92", 60, "INCOMP::MPG-30%", 45.0, 8.0, 1.05, "Friedel1979"),
        ("large_dp_boundary_kb092", "press_2.01_kb0.92", 60, "INCOMP::MPG-30%", 55.0, 11.0, 1.85, "Friedel1979"),
        # Two-phase dP model sensitivity on dp_boundary
        ("large_dp_msh", "net_2.01", 60, "INCOMP::MPG-30%", 55.0, 11.0, 1.85, "MSH1986"),
        ("large_dp_amalfi", "net_2.01", 60, "INCOMP::MPG-30%", 55.0, 11.0, 1.85, "Amalfi2016DP"),
    ]

    for cid, gvar, n_tot, hfluid, hflow, th_in, mc, dp_corr in large_specs:
        base_Q = None
        var_list = variants if cid in ("large_wet", "large_near_sat", "large_sh_boundary", "large_dp_boundary") else variants[:4]
        for vlabel, ovr in var_list:
            p = make_large_evap_project(
                f"{cid}_{vlabel}",
                geom_variant=gvar,
                n_total=n_tot,
                hot_fluid=hfluid,
                hot_flow_m3h=hflow,
                T_hot_in_C=th_in,
                m_cold_kgs=mc,
                tp_dp_corr=dp_corr,
                n_segments=40,
                eng=eng,
                **ovr,
            )
            t0 = time.perf_counter()
            r = solve_project(p, eng, verify_mesh=False)
            dt = time.perf_counter() - t0
            if base_Q is None:
                base_Q = r.Q_total_kW
            rows.append(extract_full_row("large_570x495", cid, vlabel, p, r, dt, eng, baseline_Q_kW=base_Q))
            if cid == "large_sh_boundary" and vlabel in (
                "longo_plate_4200_d88", "longo_proj_4200_d88", "longo_plate_4200_d80", "longo_plate_4200_off", "amalfi_d88"
            ):
                saved_profiles[vlabel] = r
    return rows, saved_profiles


def _run_one_mesh_case(args: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    cid, kwargs = args
    eng = PropertyEngine("coolprop")
    base_p = make_large_evap_project(f"mesh_{cid}", eng=eng, **kwargs)
    out: list[dict[str, Any]] = []
    q_ref = None
    for mode, nseg, auto_ref in (
        ("fixed_40", 40, False),
        ("fixed_80", 80, False),
        ("fixed_120", 120, False),
        ("auto_from_40", 40, True),
    ):
        p = copy.deepcopy(base_p)
        p.solver.n_segments = nseg
        p.solver.auto_mesh_refine = auto_ref
        t0 = time.perf_counter()
        r = solve_project(p, eng, verify_mesh=auto_ref)
        dt = time.perf_counter() - t0
        t_dew, sh_K = outlet_superheat_at_actual_p(r, eng)
        if mode == "fixed_120":
            q_ref = r.Q_total_kW
        out.append({
            "case_id": cid,
            "mesh_mode": mode,
            "requested_n": r.mesh_verification.requested_n,
            "actual_n": r.mesh_verification.actual_n,
            "grids": "->".join(map(str, r.mesh_verification.grids)),
            "mesh_status": r.mesh_verification.status,
            "Q_kW": round(r.Q_total_kW, 6),
            "dP_cold_hyd_kPa": round(r.dp_cold.hydraulic_kPa, 4),
            "T_cold_out_C": round(r.T_cold_out_C, 4),
            "T_dew_out_C": round(t_dew, 4),
            "superheat_K": "" if sh_K is None else round(sh_K, 4),
            "phase_cold_out": r.phase_cold_out,
            "x_cold_out": round(r.x_cold_out, 5),
            "cold_tp_pct": round(r.zones_cold.two_phase_area_pct, 2),
            "cold_sup_pct": round(r.zones_cold.superheated_area_pct, 2),
            "converged": r.converged,
            "property_domain_valid": r.property_domain_valid,
            "elapsed_s": round(dt, 4),
            "mesh_message": r.mesh_verification.message,
        })
    for row in out:
        row["delta_Q_vs_120_pct"] = round(100.0 * (row["Q_kW"] / q_ref - 1.0), 4) if q_ref else ""
    return out


def run_mesh_checks(eng: PropertyEngine, max_workers: int = 4) -> list[dict[str, Any]]:
    """Independent 40 / 80 / 120 segment runs (verify_mesh=False) + separate auto_mesh_refine run."""
    from concurrent.futures import ProcessPoolExecutor

    jobs = [
        ("large_wet", dict(n_total=40, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.60)),
        ("large_near_sat", dict(n_total=40, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.36)),
        ("large_sh_boundary", dict(n_total=60, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.05)),
        ("large_sh_projected", dict(n_total=60, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.05, longo_evap_area_basis="projected")),
    ]
    rows: list[dict[str, Any]] = []
    if max_workers > 1:
        with ProcessPoolExecutor(max_workers=min(max_workers, len(jobs))) as ex:
            for chunk in ex.map(_run_one_mesh_case, jobs):
                rows.extend(chunk)
    else:
        for job in jobs:
            rows.extend(_run_one_mesh_case(job))
    return rows


def _run_one_sizing_job(job: tuple[dict[str, Any], tuple[Any, ...]]) -> dict[str, Any]:
    sc, variant = job
    vlabel, gvar, ecorr, dpcorr, abasis, h0mode, dblend, donset = variant
    eng = PropertyEngine("coolprop")
    req: SizingRequest = sc["req"]
    min_sh: float = sc["script_min_sh_K"]

    base_proj = make_large_evap_project(
        f"{sc['scenario_id']}_{vlabel}",
        geom_variant=gvar,
        n_total=req.n_min,
        hot_fluid=sc["hot_fluid"],
        hot_flow_m3h=sc["hot_flow_m3h"],
        T_hot_in_C=sc["T_hot_in_C"],
        m_cold_kgs=sc["m_cold_kgs"],
        dp_hot_allow_kPa=req.dp_hot_max_kPa,
        dp_cold_allow_kPa=req.dp_cold_max_kPa,
        evap_corr=ecorr,
        tp_dp_corr=dpcorr,
        n_segments=40,
        evap_dryout_blend=dblend,
        evap_dryout_onset=donset,
        longo_evap_area_basis=abasis,
        longo_h0_mode=h0mode,
        eng=eng,
    )
    t0 = time.perf_counter()
    cand = size_single_plate(base_proj, req, engine=eng)

    single_cache: dict[int, Any] = {}
    if cand.feasible and cand.result is not None:
        single_cache[cand.n_total_opt] = cand

    def _eval_one(n_val: int):
        if n_val not in single_cache:
            sr = copy.deepcopy(req)
            sr.n_min = n_val
            sr.n_max = n_val
            single_cache[n_val] = size_single_plate(base_proj, sr, engine=eng)
        return single_cache[n_val]

    def _passes_combined(c_obj) -> bool:
        if not (c_obj.feasible and c_obj.result is not None):
            return False
        _, sh_v = outlet_superheat_at_actual_p(c_obj.result, eng)
        return (sh_v is not None) and (sh_v >= min_sh)

    n_sh_opt: int | None = None
    res_sh_opt: SimulationResult | None = None
    if cand.feasible and cand.result is not None:
        if _passes_combined(cand):
            n_sh_opt = cand.n_total_opt
            res_sh_opt = cand.result
        else:
            grid_up = list(range(cand.n_total_opt + req.n_step, req.n_max + 1, req.n_step))
            if grid_up and _passes_combined(_eval_one(grid_up[-1])):
                lo_i, hi_i = 0, len(grid_up) - 1
                while lo_i < hi_i:
                    mid = (lo_i + hi_i) // 2
                    if _passes_combined(_eval_one(grid_up[mid])):
                        hi_i = mid
                    else:
                        lo_i = mid + 1
                c_best = _eval_one(grid_up[lo_i])
                n_sh_opt = c_best.n_total_opt
                res_sh_opt = c_best.result

    n_ref = n_sh_opt if n_sh_opt is not None else (cand.n_total_opt if cand.feasible else None)
    adj_n = (n_ref - req.n_step) if (n_ref is not None and n_ref - req.n_step >= req.n_min) else None
    adj_info: dict[str, Any] = {
        "adj_n": adj_n or "",
        "adj_native_feasible": "",
        "adj_native_status": "",
        "adj_native_reject_reason": "",
        "adj_Q_kW": "",
        "adj_dP_cold_hyd_kPa": "",
        "adj_phase_cold_out": "",
        "adj_x_cold_out": "",
        "adj_superheat_K": "",
        "adj_script_sh_ok": "",
        "adj_combined_reject": "",
    }
    if adj_n is not None:
        c_adj = _eval_one(adj_n)
        adj_info["adj_native_feasible"] = c_adj.feasible
        adj_info["adj_native_status"] = c_adj.status
        adj_info["adj_native_reject_reason"] = c_adj.reject_reason
        if c_adj.result is not None:
            _, sh_adj = outlet_superheat_at_actual_p(c_adj.result, eng)
            sh_ok = (sh_adj is not None) and (sh_adj >= min_sh)
            adj_info["adj_Q_kW"] = round(c_adj.result.Q_total_kW, 3)
            adj_info["adj_dP_cold_hyd_kPa"] = round(c_adj.result.dp_cold.hydraulic_kPa, 3)
            adj_info["adj_phase_cold_out"] = c_adj.result.phase_cold_out
            adj_info["adj_x_cold_out"] = round(c_adj.result.x_cold_out, 4)
            adj_info["adj_superheat_K"] = "" if sh_adj is None else round(sh_adj, 3)
            adj_info["adj_script_sh_ok"] = sh_ok
            reasons: list[str] = []
            if not c_adj.feasible:
                reasons.append(f"[原生]{c_adj.status}: {c_adj.reject_reason}")
            if not sh_ok:
                if sh_adj is None:
                    reasons.append(f"[脚本过热度]出口为两相(x={c_adj.result.x_cold_out:.4f})，不得判为正过热度")
                else:
                    reasons.append(f"[脚本过热度]ΔT_sh={sh_adj:.2f} K < {min_sh:.1f} K")
            adj_info["adj_combined_reject"] = " ; ".join(reasons)

    dt = time.perf_counter() - t0
    r_nat = cand.result
    _, sh_nat = outlet_superheat_at_actual_p(r_nat, eng) if r_nat is not None else (math.nan, None)
    _, sh_opt_val = outlet_superheat_at_actual_p(res_sh_opt, eng) if res_sh_opt is not None else (math.nan, None)

    return {
        "scenario_id": sc["scenario_id"],
        "variant": vlabel,
        "geom": gvar,
        "evap_corr": ecorr,
        "tp_dp_corr": dpcorr,
        "longo_area_basis": abasis,
        "longo_h0_mode": h0mode,
        "dryout_blend": dblend,
        "dryout_onset": donset,
        "native_feasible": cand.feasible,
        "native_status": cand.status,
        "native_N_min": cand.n_total_opt if cand.feasible else "",
        "delta_N_native": "",
        "native_Q_kW": round(r_nat.Q_total_kW, 3) if r_nat else "",
        "native_G_cold": round(r_nat.G_cold, 2) if r_nat else "",
        "native_dP_cold_hyd_kPa": round(r_nat.dp_cold.hydraulic_kPa, 3) if r_nat else "",
        "native_phase_out": r_nat.phase_cold_out if r_nat else "",
        "native_x_out": round(r_nat.x_cold_out, 4) if r_nat else "",
        "native_superheat_K": "" if sh_nat is None else round(sh_nat, 3),
        "native_dryout_trig_segs": r_nat.regime_cold.dryout_model_triggered_segs if r_nat else "",
        "native_dryout_risk": cand.dryout_risk,
        "script_min_sh_K": min_sh,
        "combined_feasible": n_sh_opt is not None,
        "combined_N_min": n_sh_opt if n_sh_opt is not None else "",
        "delta_N_combined": "",
        "combined_Q_kW": round(res_sh_opt.Q_total_kW, 3) if res_sh_opt else "",
        "combined_G_cold": round(res_sh_opt.G_cold, 2) if res_sh_opt else "",
        "combined_dP_cold_hyd_kPa": round(res_sh_opt.dp_cold.hydraulic_kPa, 3) if res_sh_opt else "",
        "combined_superheat_K": "" if sh_opt_val is None else round(sh_opt_val, 3),
        "elapsed_s": round(dt, 3),
        **adj_info,
    }


def run_sizing_sensitivity(eng: PropertyEngine, max_workers: int = 4) -> list[dict[str, Any]]:
    """Run P0-B / P0-C coupled sizing scans across Longo area basis, h0, dryout onset, geometry ambiguity & dP models."""
    from concurrent.futures import ProcessPoolExecutor

    scenarios = [
        {
            "scenario_id": "S1_thermal_sh5K",
            "desc": "Synthetic thermal+SH5K boundary: 30% MPG 45 m3/h @ 8C, R1234ze(E) 1.05 kg/s @ 2C(x=0.22), Q_tgt=152.5 kW, 0% margin, dP_cold<=50 kPa, script SH>=5.0 K",
            "hot_fluid": "INCOMP::MPG-30%", "hot_flow_m3h": 45.0, "T_hot_in_C": 8.0, "m_cold_kgs": 1.05,
            "req": SizingRequest(target_mode="Q_kW", target_value=152.5, safety_margin_pct=0.0, n_min=44, n_max=96, n_step=2, enforce_dp_limit=True, dp_hot_max_kPa=120.0, dp_cold_max_kPa=50.0, strict_minimum=False, fixed_mesh=True),
            "script_min_sh_K": 5.0,
        },
        {
            "scenario_id": "S2_native_Tcold_5C",
            "desc": "Native T_cold_out boundary: 30% MPG 45 m3/h @ 8C, R1234ze(E) 1.05 kg/s @ 2C(x=0.22), native T_cold_out>=5.0C, 0% margin, dP_cold<=50 kPa, script SH>=5.0 K",
            "hot_fluid": "INCOMP::MPG-30%", "hot_flow_m3h": 45.0, "T_hot_in_C": 8.0, "m_cold_kgs": 1.05,
            "req": SizingRequest(target_mode="T_cold_out", target_value=5.0, safety_margin_pct=0.0, n_min=44, n_max=96, n_step=2, enforce_dp_limit=True, dp_hot_max_kPa=120.0, dp_cold_max_kPa=50.0, strict_minimum=False, fixed_mesh=True),
            "script_min_sh_K": 5.0,
        },
        {
            "scenario_id": "S3_dp_limit_45kPa",
            "desc": "Synthetic dP-limited boundary: 30% MPG 55 m3/h @ 11C, R1234ze(E) 1.85 kg/s @ 2C(x=0.22), Q_tgt=265 kW, 0% margin, dP_cold<=45 kPa, script SH>=3.0 K",
            "hot_fluid": "INCOMP::MPG-30%", "hot_flow_m3h": 55.0, "T_hot_in_C": 11.0, "m_cold_kgs": 1.85,
            "req": SizingRequest(target_mode="Q_kW", target_value=265.0, safety_margin_pct=0.0, n_min=44, n_max=110, n_step=2, enforce_dp_limit=True, dp_hot_max_kPa=160.0, dp_cold_max_kPa=45.0, strict_minimum=False, fixed_mesh=True),
            "script_min_sh_K": 3.0,
        },
        {
            "scenario_id": "S4_near_sat_dryout",
            "desc": "Synthetic near-sat/dryout boundary: 30% MPG 45 m3/h @ 8C, R1234ze(E) 1.25 kg/s @ 2C(x=0.22), Q_tgt=177 kW, 0% margin, dP_cold<=50 kPa, script SH>=1.5 K",
            "hot_fluid": "INCOMP::MPG-30%", "hot_flow_m3h": 45.0, "T_hot_in_C": 8.0, "m_cold_kgs": 1.25,
            "req": SizingRequest(target_mode="Q_kW", target_value=177.0, safety_margin_pct=0.0, n_min=36, n_max=96, n_step=2, enforce_dp_limit=True, dp_hot_max_kPa=160.0, dp_cold_max_kPa=50.0, strict_minimum=False, fixed_mesh=True),
            "script_min_sh_K": 1.5,
        },
    ]

    model_variants = [
        ("Longo_plate_4200_d88", "net_2.01", "Longo2015", "Friedel1979", "plate", "legacy", True, 0.88),
        ("Longo_plate_HEOS_d88", "net_2.01", "Longo2015", "Friedel1979", "plate", "heos_pf", True, 0.88),
        ("Longo_proj_4200_d88", "net_2.01", "Longo2015", "Friedel1979", "projected", "legacy", True, 0.88),
        ("Longo_proj_HEOS_d88", "net_2.01", "Longo2015", "Friedel1979", "projected", "heos_pf", True, 0.88),
        ("Longo_plate_4200_off", "net_2.01", "Longo2015", "Friedel1979", "plate", "legacy", False, 0.88),
        ("Longo_plate_4200_d80", "net_2.01", "Longo2015", "Friedel1979", "plate", "legacy", True, 0.80),
        ("Longo_plate_4200_d95", "net_2.01", "Longo2015", "Friedel1979", "plate", "legacy", True, 0.95),
        ("Amalfi_d88", "net_2.01", "Amalfi2016", "Friedel1979", "plate", "legacy", True, 0.88),
        ("Amalfi_d80", "net_2.01", "Amalfi2016", "Friedel1979", "plate", "legacy", True, 0.80),
        ("Amalfi_off", "net_2.01", "Amalfi2016", "Friedel1979", "plate", "legacy", False, 0.88),
        ("Longo_plate_kb092", "press_2.01_kb0.92", "Longo2015", "Friedel1979", "plate", "legacy", True, 0.88),
        ("Longo_proj_kb092", "press_2.01_kb0.92", "Longo2015", "Friedel1979", "projected", "legacy", True, 0.88),
        ("Longo_plate_MSH", "net_2.01", "Longo2015", "MSH1986", "plate", "legacy", True, 0.88),
        ("Longo_plate_AmalfiDP", "net_2.01", "Longo2015", "Amalfi2016DP", "plate", "legacy", True, 0.88),
    ]

    jobs = [(sc, var) for sc in scenarios for var in model_variants]
    if max_workers > 1:
        with ProcessPoolExecutor(max_workers=max_workers) as ex:
            rows = list(ex.map(_run_one_sizing_job, jobs))
    else:
        rows = [_run_one_sizing_job(j) for j in jobs]

    # Populate delta_N vs baseline (Longo_plate_4200_d88) per scenario
    base_nat: dict[str, int] = {}
    base_comb: dict[str, int] = {}
    for r in rows:
        if r["variant"] == "Longo_plate_4200_d88":
            if r["native_N_min"] != "":
                base_nat[r["scenario_id"]] = int(r["native_N_min"])
            if r["combined_N_min"] != "":
                base_comb[r["scenario_id"]] = int(r["combined_N_min"])
    for r in rows:
        sid = r["scenario_id"]
        if r["native_N_min"] != "" and sid in base_nat:
            r["delta_N_native"] = int(r["native_N_min"]) - base_nat[sid]
        if r["combined_N_min"] != "" and sid in base_comb:
            r["delta_N_combined"] = int(r["combined_N_min"]) - base_comb[sid]
    return rows


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def _read_csv_typed(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            out: dict[str, Any] = {}
            for k, v in r.items():
                try:
                    out[k] = float(v) if ("." in v or "e" in v.lower()) else int(v)
                except ValueError:
                    out[k] = v
            rows.append(out)
    return rows


def plot_local_svg(local_rows: list[dict[str, Any]], out_path: Path) -> None:
    """Plot local h(x) and dP/dz(x) at beta=60 deg, G=50/100 kg/(m2*s) across x in [0, 1]."""
    sub = [r for r in local_rows if float(r["beta_deg"]) == 60.0 and float(r["G_kg_m2s"]) == 50.0]
    xs = [float(r["x"]) for r in sub]

    fig, axes = plt.subplots(1, 2, figsize=(12.2, 4.6), dpi=120)
    ax1, ax2 = axes
    ax1.plot(xs, [float(r["h_longo_plate_4200_d88"]) for r in sub], "o-", lw=2.0, ms=4, label="Longo plate h0=4200 (d=0.88)")
    ax1.plot(xs, [float(r["h_longo_proj_4200_d88"]) for r in sub], "s-", lw=1.8, ms=4, label="Longo projected h0=4200 (d=0.88)")
    ax1.plot(xs, [float(r["h_longo_plate_4200_off"]) for r in sub], "--", lw=1.7, label="Longo plate (dryout=off)")
    ax1.plot(xs, [float(r["h_longo_plate_4200_d80"]) for r in sub], ":", lw=1.8, label="Longo plate (d=0.80)")
    ax1.plot(xs, [float(r["h_longo_plate_4200_d95"]) for r in sub], "-.", lw=1.5, label="Longo plate (d=0.95)")
    ax1.plot(xs, [float(r["h_amalfi_d88"]) for r in sub], "^-", lw=1.5, ms=3.5, alpha=0.85, label="Amalfi2016 (d=0.88)")
    ax1.plot(xs, [float(r["h_huang_d88"]) for r in sub], "d-", lw=1.2, ms=3.0, alpha=0.75, label="Huang2012 (d=0.88)")
    ax1.axvline(0.88, color="#64748b", lw=0.9, ls="--", alpha=0.7)
    ax1.set_title("R1234ze(E) Local Boiling HTC (Tsat=2 C, beta=60 deg, G=50, q=10 kW/m2)", fontsize=9.5)
    ax1.set_xlabel("Vapor quality x (-)")
    ax1.set_ylabel("Local h [W/(m2*K)]")
    ax1.grid(True, alpha=0.3)
    ax1.legend(fontsize=7.6, loc="lower left")

    sub_g100 = [r for r in local_rows if float(r["beta_deg"]) == 60.0 and float(r["G_kg_m2s"]) == 100.0]
    xs2 = [float(r["x"]) for r in sub_g100]
    ax2.plot(xs2, [float(r["dp_dz_friedel_kPa_m"]) for r in sub_g100], "o-", lw=2.0, ms=4, label="Friedel1979 (G=100)")
    ax2.plot(xs2, [float(r["dp_dz_msh_kPa_m"]) for r in sub_g100], "s-", lw=1.8, ms=4, label="MSH1986 (G=100)")
    ax2.plot(xs2, [float(r["dp_dz_amalfi_kPa_m"]) for r in sub_g100], "^-", lw=1.8, ms=4, label="Amalfi2016DP (G=100)")
    ax2.plot(xs, [float(r["dp_dz_friedel_kPa_m"]) for r in sub], "o--", lw=1.2, ms=3, alpha=0.7, label="Friedel1979 (G=50)")
    ax2.plot(xs, [float(r["dp_dz_amalfi_kPa_m"]) for r in sub], "^--", lw=1.2, ms=3, alpha=0.7, label="Amalfi2016DP (G=50)")
    ax2.set_title("R1234ze(E) Two-Phase Friction Gradient (Tsat=2 C, Dh=3.24 mm)", fontsize=9.5)
    ax2.set_xlabel("Vapor quality x (-)")
    ax2.set_ylabel("dP_fric / dz [kPa/m]")
    ax2.grid(True, alpha=0.3)
    ax2.legend(fontsize=8.0, loc="upper left")

    fig.tight_layout()
    fig.savefig(out_path, format="svg")
    plt.close(fig)


def plot_profiles_svg(saved_profiles: dict[str, SimulationResult], out_path: Path) -> None:
    """Plot coupled axial profiles for large_sh_boundary (N=60, 570x495 mm, 30% MPG)."""
    fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.3), dpi=120)
    styles = {
        "longo_plate_4200_d88": ("Longo plate (d=0.88)", "-", "#0f766e", 2.1),
        "longo_proj_4200_d88": ("Longo projected (d=0.88)", "-", "#dc2626", 2.0),
        "longo_plate_4200_d80": ("Longo plate (d=0.80)", ":", "#d97706", 1.8),
        "longo_plate_4200_off": ("Longo plate (dryout=off)", "--", "#2563eb", 1.6),
        "amalfi_d88": ("Amalfi2016 (d=0.88)", "-.", "#7c3aed", 1.6),
    }
    for key, (label, ls, color, lw) in styles.items():
        r = saved_profiles.get(key)
        if r is None:
            continue
        z = [s.z_mm for s in r.segments]
        axes[0].plot(z, [s.T_cold_C for s in r.segments], ls=ls, color=color, lw=lw, label=label)
        axes[1].plot(z, [s.h_cold for s in r.segments], ls=ls, color=color, lw=lw, label=label)
        axes[2].plot(z, [s.dP_cold_cum_kPa for s in r.segments], ls=ls, color=color, lw=lw, label=label)

    if "longo_plate_4200_d88" in saved_profiles:
        r0 = saved_profiles["longo_plate_4200_d88"]
        axes[0].plot([s.z_mm for s in r0.segments], [s.T_hot_C for s in r0.segments], "-", color="#0f172a", lw=1.4, alpha=0.65, label="Hot 30% MPG (baseline)")

    axes[0].set_title("Axial Temperature (z=0: Hot In / Cold Out)", fontsize=9.2)
    axes[0].set_xlabel("z [mm]")
    axes[0].set_ylabel("Temperature [C]")
    axes[0].grid(True, alpha=0.3)
    axes[0].legend(fontsize=7.3, loc="lower left")

    axes[1].set_title("Cold-Side Local h_cold(z)", fontsize=9.2)
    axes[1].set_xlabel("z [mm]")
    axes[1].set_ylabel("h_cold [W/(m2*K)]")
    axes[1].grid(True, alpha=0.3)

    axes[2].set_title("Cold-Side Cumulative Friction dP(z)", fontsize=9.2)
    axes[2].set_xlabel("z [mm]")
    axes[2].set_ylabel("Cumulative dP_fric [kPa]")
    axes[2].grid(True, alpha=0.3)

    fig.tight_layout()
    fig.savefig(out_path, format="svg")
    plt.close(fig)


def plot_sizing_svg(sizing_rows: list[dict[str, Any]], out_path: Path) -> None:
    """Bar chart comparing combined feasible N_min across assumptions for all 4 scenarios."""
    scenarios = ["S1_thermal_sh5K", "S2_native_Tcold_5C", "S3_dp_limit_45kPa", "S4_near_sat_dryout"]
    titles = [
        "S1: Thermal + SH>=5K (1.05 kg/s)",
        "S2: Native T_cold_out>=5C (1.05 kg/s)",
        "S3: dP_cold<=45 kPa (1.85 kg/s)",
        "S4: Near-Sat Dryout Edge (1.25 kg/s)",
    ]
    focus_variants = [
        "Longo_plate_4200_d88",
        "Longo_plate_HEOS_d88",
        "Longo_proj_4200_d88",
        "Longo_plate_4200_off",
        "Longo_plate_4200_d80",
        "Longo_plate_4200_d95",
        "Amalfi_d88",
        "Longo_plate_kb092",
        "Longo_plate_MSH",
        "Longo_plate_AmalfiDP",
    ]
    short_labels = [
        "Longo plate (0.88)",
        "Longo HEOS h0",
        "Longo proj (hA)",
        "Dryout OFF",
        "Dryout x=0.80",
        "Dryout x=0.95",
        "Amalfi2016",
        "Geom kb=0.92",
        "dP: MSH1986",
        "dP: AmalfiDP",
    ]
    colors = [
        "#0f766e", "#0d9488", "#dc2626", "#2563eb", "#d97706",
        "#0284c7", "#7c3aed", "#b91c1c", "#475569", "#64748b",
    ]

    fig, axes = plt.subplots(2, 2, figsize=(12.6, 7.6), dpi=120)
    for ax, sc_id, title in zip(axes.flat, scenarios, titles):
        by_var = {r["variant"]: r for r in sizing_rows if r["scenario_id"] == sc_id}
        vals = []
        for v in focus_variants:
            n_val = by_var.get(v, {}).get("combined_N_min", "")
            vals.append(int(n_val) if n_val != "" else 0)
        y = np.arange(len(short_labels))
        bars = ax.barh(y, vals, color=colors, alpha=0.88)
        base_v = vals[0]
        for bar, val in zip(bars, vals):
            if val > 0:
                diff = val - base_v
                tag = f"N={val} ({diff:+d})" if diff != 0 else f"N={val}"
                ax.text(val + 0.8, bar.get_y() + bar.get_height() / 2.0, tag, va="center", fontsize=8.0)
            else:
                ax.text(1.0, bar.get_y() + bar.get_height() / 2.0, "INFEASIBLE", va="center", fontsize=8.0, color="#dc2626")
        ax.set_yticks(y)
        ax.set_yticklabels(short_labels, fontsize=8.3)
        ax.invert_yaxis()
        ax.set_title(title, fontsize=9.8, fontweight="bold")
        ax.set_xlabel("Minimum Feasible Plates N_total (Combined Native + SH)")
        ax.set_xlim(0, max(vals + [60]) * 1.24)
        ax.grid(True, axis="x", alpha=0.3)

    fig.suptitle("R1234ze(E) 570x495 mm Evaporator Sizing Sensitivity (CoolProp 8.1.0, 30% MPG Hot Side, Synthetic Boundaries)", fontsize=10.6, fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(out_path, format="svg")
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=OUT_DIR)
    parser.add_argument("--stages", default="all", help="Comma-separated subset of local,full,mesh,sizing,plots or 'all'")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    stages = {"local", "full", "mesh", "sizing", "plots"} if args.stages == "all" else {s.strip().lower() for s in args.stages.split(",")}
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    eng = PropertyEngine("coolprop")
    t_start = time.perf_counter()

    geom_a = make_large_plate("net_2.01")
    geom_b = make_large_plate("press_2.01_kb0.92")
    snapshot = {
        "study": "OpenPHE P0-B & P0-C R1234ze(E) Large Evaporator Sensitivity Study",
        "git_sha": _git_sha(),
        "python": platform.python_version(),
        "openphe_version": OPENPHE_VERSION,
        "coolprop_version": CoolProp.__version__,
        "refprop_available": bool(eng.refprop_available),
        "property_backend_used": "CoolProp (HEOS) - NIST REFPROP 10 DLL NOT installed in this Linux environment",
        "longo_h0_legacy_W_m2K": _GORENFLO_H0_W_M2K["r1234zee"],
        "longo_h0_heos_estimate_W_m2K": round(r1234ze_reference(), 4),
        "pitch_for_phi_1.24_mm": PITCH_PHI_124,
        "hot_fluid_large_study": "INCOMP::MPG-30% (avoids sub-zero water freezing at 2 C evaporation with pressure drop; consistent with docs/longo-ze-zh.md)",
        "geometries_research_assumptions": {
            "net_2.01": {
                "L_eff_mm": geom_a.L_eff_mm,
                "W_eff_mm": geom_a.W_eff_mm,
                "b_mm": round(geom_a.cold_channel.b_mm, 6),
                "Phi": round(geom_a.cold_channel.Phi, 6),
                "Dh_mm": round(geom_a.cold_channel.De_mm, 6),
                "active_volume_ml": round(geom_a.cold_channel.active_volume_ml, 4),
                "A_plate_m2": round(geom_a.A_plate_m2, 6),
                "b_source": geom_a.cold_channel.b_source,
                "phi_source": geom_a.cold_channel.phi_source,
                "note": "Research assumption; real drawing thickness, port diameter, and N range unconfirmed.",
            },
            "press_2.01_kb0.92": {
                "L_eff_mm": geom_b.L_eff_mm,
                "W_eff_mm": geom_b.W_eff_mm,
                "b_mm": round(geom_b.cold_channel.b_mm, 6),
                "Phi": round(geom_b.cold_channel.Phi, 6),
                "Dh_mm": round(geom_b.cold_channel.De_mm, 6),
                "active_volume_ml": round(geom_b.cold_channel.active_volume_ml, 4),
                "A_plate_m2": round(geom_b.A_plate_m2, 6),
                "b_source": geom_b.cold_channel.b_source,
                "phi_source": geom_b.cold_channel.phi_source,
                "note": "Geometry-ambiguity variant: b_press=2.01 mm, kb=0.92, volume & comp_pitch overrides cleared.",
            },
        },
    }
    (out_dir / "input_snapshot.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")

    local_rows: list[dict[str, Any]] = []
    saved_profiles: dict[str, SimulationResult] = {}
    sizing_rows: list[dict[str, Any]] = []

    if "local" in stages:
        print("[1/4] Running local scan...", flush=True)
        local_rows = run_local_scan(eng)
        write_csv(out_dir / "local_scan.csv", local_rows)
        print(f"      -> {len(local_rows)} local rows written ({time.perf_counter()-t_start:.1f}s).", flush=True)
    elif (out_dir / "local_scan.csv").is_file():
        local_rows = _read_csv_typed(out_dir / "local_scan.csv")

    if "full" in stages:
        print("[2/4] Running coupled full-unit scan...", flush=True)
        full_rows, saved_profiles = run_full_unit_scan(eng)
        write_csv(out_dir / "full_unit_scan.csv", full_rows)
        print(f"      -> {len(full_rows)} full-unit rows written ({time.perf_counter()-t_start:.1f}s).", flush=True)

    if "mesh" in stages:
        print(f"[3/4] Running independent mesh check (40 / 80 / 120 + auto, workers={args.workers})...", flush=True)
        mesh_rows = run_mesh_checks(eng, max_workers=args.workers)
        write_csv(out_dir / "mesh_check.csv", mesh_rows)
        print(f"      -> {len(mesh_rows)} mesh rows written ({time.perf_counter()-t_start:.1f}s).", flush=True)

    if "sizing" in stages:
        print(f"[4/4] Running sizing sensitivity study (workers={args.workers})...", flush=True)
        sizing_rows = run_sizing_sensitivity(eng, max_workers=args.workers)
        write_csv(out_dir / "sizing_sensitivity.csv", sizing_rows)
        print(f"      -> {len(sizing_rows)} sizing rows written ({time.perf_counter()-t_start:.1f}s).", flush=True)
    elif (out_dir / "sizing_sensitivity.csv").is_file():
        sizing_rows = _read_csv_typed(out_dir / "sizing_sensitivity.csv")

    if "plots" in stages:
        print("[Plots] Generating SVG charts...", flush=True)
        if local_rows:
            plot_local_svg(local_rows, DOCS_DIR / "ze-evaporator-local.svg")
        if not saved_profiles:
            for vlabel, ovr in (
                ("longo_plate_4200_d88", dict(evap_corr="Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.88)),
                ("longo_proj_4200_d88", dict(evap_corr="Longo2015", longo_evap_area_basis="projected", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.88)),
                ("longo_plate_4200_d80", dict(evap_corr="Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.80)),
                ("longo_plate_4200_off", dict(evap_corr="Longo2015", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=False, evap_dryout_onset=0.88)),
                ("amalfi_d88", dict(evap_corr="Amalfi2016", longo_evap_area_basis="plate", longo_h0_mode="legacy", evap_dryout_blend=True, evap_dryout_onset=0.88)),
            ):
                p = make_large_evap_project(f"prof_{vlabel}", n_total=60, hot_flow_m3h=45.0, T_hot_in_C=8.0, m_cold_kgs=1.05, eng=eng, **ovr)
                saved_profiles[vlabel] = solve_project(p, eng, verify_mesh=False)
        plot_profiles_svg(saved_profiles, DOCS_DIR / "ze-evaporator-profiles.svg")
        if sizing_rows:
            plot_sizing_svg(sizing_rows, DOCS_DIR / "ze-sizing-sensitivity.svg")

    elapsed = time.perf_counter() - t_start
    if sizing_rows:
        print(f"\nDone in {elapsed:.1f}s. Headline Sizing Summary:", flush=True)
        print(f"{'Scenario':22s} | {'Variant':22s} | {'Nat_N':>5s} | {'dN_n':>4s} | {'Comb_N':>6s} | {'dN_c':>4s} | {'SH_K':>6s} | {'dPc_kPa':>7s} | Adj_Reject", flush=True)
        print("-" * 128, flush=True)
        for r in sizing_rows:
            print(
                f"{r['scenario_id']:22s} | {r['variant']:22s} | {str(r['native_N_min']):>5s} | {str(r['delta_N_native']):>4s} | "
                f"{str(r['combined_N_min']):>6s} | {str(r['delta_N_combined']):>4s} | {str(r['combined_superheat_K']):>6s} | "
                f"{str(r['combined_dP_cold_hyd_kPa']):>7s} | {str(r['adj_combined_reject'])[:56]}",
                flush=True,
            )


if __name__ == "__main__":
    main()

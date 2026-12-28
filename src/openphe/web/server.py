"""FastAPI backend exposing OpenPHE's core thermal-hydraulic calculation engine to the browser UI."""

from __future__ import annotations

import copy
import io
import math
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import __version__
from ..correlations.references import LITERATURE_CATALOG
from ..correlations.validation import (
    export_validation_report_csv,
    get_correlation_stats,
    run_experimental_validation,
)
from ..io.export import export_result_csv, export_result_excel
from ..models.assembly import BRAZE_FILLERS, GASKET_MATERIALS
from ..models.fluid_case import FLOW_UNITS, kgs_to_unit, unit_to_kgs
from ..models.plate import PLATE_MATERIALS
from ..models.plate_library import PlateLibrary, PlateLibraryEntry
from ..models.project import PHEProject, make_template_project
from ..properties.backend import PropertyEngine
from ..properties.catalog import (
    AQUEOUS_SOLUTIONS,
    FLUID_CATALOG,
    build_solution_id,
    friendly_fluid_label,
    parse_solution_id,
    vol_to_wt_pct,
    wt_to_vol_pct,
)
from ..solver.partload import run_part_load_matrix
from ..solver.segmented import SimulationResult, solve_project
from ..solver.sizing import SizingRequest, screen_plate_library, size_single_plate


STATIC_DIR = Path(__file__).resolve().parent / "static"


def _sanitize_json(obj: Any) -> Any:
    """Recursively replace NaN/Inf floats with safe JSON numbers."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else 0.0
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_json(v) for v in obj]
    return obj


def _derived_geometry(proj: PHEProject) -> dict[str, Any]:
    p = proj.plate
    a = proj.assembly
    ps = proj.passes
    ch_h = p.hot_channel
    ch_c = p.cold_channel
    return {
        "b_hot_mm": round(ch_h.b_mm, 3),
        "b_cold_mm": round(ch_c.b_mm, 3),
        "De_hot_mm": round(ch_h.De_mm, 3),
        "De_cold_mm": round(ch_c.De_mm, 3),
        "Phi_hot": round(ch_h.Phi, 4),
        "Phi_cold": round(ch_c.Phi, 4),
        "A_plate_m2": round(p.A_plate_m2, 4),
        "A_total_m2": round(a.n_thermal_plates * p.A_plate_m2, 4),
        "L_eff_mm": round(p.L_eff_mm, 1),
        "W_eff_mm": round(p.W_eff_mm, 1),
        "n_thermal_plates": a.n_thermal_plates,
        "n_channels_total": a.n_channels_total,
        "n_channels_hot": a.n_channels_hot,
        "n_channels_cold": a.n_channels_cold,
        "bundle_length_mm": round(
            a.bundle_length_mm(ch_h.b_mm, p.delta, ch_c.b_mm if p.asymmetric else None), 1
        ),
        "channel_area_ratio": round(p.channel_area_ratio, 3),
        "pass_label": ps.label,
        "plate_warnings": p.validate(),
    }


def _serialize_result(proj: PHEProject, res: SimulationResult, engine: PropertyEngine) -> dict[str, Any]:
    d = asdict(res)
    d["Q_total_kW"] = res.Q_total_kW
    d["dp_hot"]["hydraulic_kPa"] = res.dp_hot.hydraulic_kPa
    d["dp_hot"]["with_distributor_kPa"] = res.dp_hot.with_distributor_kPa
    d["dp_hot"]["total_kPa"] = res.dp_hot.total_kPa
    d["dp_cold"]["hydraulic_kPa"] = res.dp_cold.hydraulic_kPa
    d["dp_cold"]["with_distributor_kPa"] = res.dp_cold.with_distributor_kPa
    d["dp_cold"]["total_kPa"] = res.dp_cold.total_kPa
    d["hot_fluid_label"] = friendly_fluid_label(proj.operating.hot.fluid_id)
    d["cold_fluid_label"] = friendly_fluid_label(proj.operating.cold.fluid_id)
    d["derived_geometry"] = _derived_geometry(proj)

    sv = proj.solver
    st_sp_h = get_correlation_stats(sv.sp_corr_hot, "single_phase_htc", engine=engine)
    st_sp_c = get_correlation_stats(sv.sp_corr_cold, "single_phase_htc", engine=engine)
    st_ev = get_correlation_stats(sv.evap_corr, "evaporation", engine=engine)
    st_cd = get_correlation_stats(sv.cond_corr, "condensation", engine=engine)
    st_dp = get_correlation_stats(sv.tp_dp_corr, "two_phase_dp", engine=engine)
    d["validation_audit"] = {
        "sp_hot": {"corr": sv.sp_corr_hot, "n": st_sp_h.n_points, "mape": round(st_sp_h.mape_pct, 2), "bias": round(st_sp_h.bias_pct, 2), "range": st_sp_h.applicability_range},
        "sp_cold": {"corr": sv.sp_corr_cold, "n": st_sp_c.n_points, "mape": round(st_sp_c.mape_pct, 2), "bias": round(st_sp_c.bias_pct, 2), "range": st_sp_c.applicability_range},
        "evap": {"corr": sv.evap_corr, "n": st_ev.n_points, "mape": round(st_ev.mape_pct, 2), "bias": round(st_ev.bias_pct, 2), "range": st_ev.applicability_range},
        "cond": {"corr": sv.cond_corr, "n": st_cd.n_points, "mape": round(st_cd.mape_pct, 2), "bias": round(st_cd.bias_pct, 2), "range": st_cd.applicability_range},
        "tp_dp": {"corr": sv.tp_dp_corr, "n": st_dp.n_points, "mape": round(st_dp.mape_pct, 2), "bias": round(st_dp.bias_pct, 2), "range": st_dp.applicability_range},
    }
    return _sanitize_json(d)


class SizingPayload(BaseModel):
    project: dict[str, Any]
    mode: str = "single"            # "single" | "library"
    type_filter: str = "all"        # "all" | "brazed" | "gasketed"
    target_mode: str = "Q_kW"       # "Q_kW" | "T_hot_out" | "T_cold_out"
    target_value: float = 180.0
    safety_margin_pct: float = 10.0
    n_min: int = 10
    n_max: int = 160
    dp_hot_max_kPa: float = 50.0
    dp_cold_max_kPa: float = 50.0
    enforce_dp_limit: bool = True


class SweepPayload(BaseModel):
    project: dict[str, Any]
    var_code: str = "n_total"       # "n_total" | "hot_flow" | "cold_flow" | "beta" | "T_hot_in" | "cold_conc"
    start: float = 20.0
    end: float = 80.0
    n_points: int = 7


class PartLoadPayload(BaseModel):
    project: dict[str, Any]
    control_mode: str = "both_variable"


class ConcPreviewPayload(BaseModel):
    fluid_id: str
    sol_key: str = ""
    conc_val: float = 35.0
    basis: str = "wt%"              # "wt%" | "vol%"
    target_basis: Optional[str] = None
    T_in_C: float = 10.0
    P_in_kPa: float = 300.0
    flow_value: float = 10.0
    flow_unit: str = "m³/h"
    backend: str = "auto"


class PsatPayload(BaseModel):
    fluid_id: str
    T_C: float = 5.0
    backend: str = "auto"


def create_app() -> FastAPI:
    app = FastAPI(
        title="OpenPHE Web Studio API",
        version=__version__,
        description="Open-source Plate Heat Exchanger (BPHE/GPHE) Thermal-Hydraulic Calculation Engine & Browser Visualization",
    )

    engine_lock = threading.Lock()
    engines: dict[tuple[str, str], PropertyEngine] = {}
    library = PlateLibrary()

    def _get_engine(mode: str = "auto", refprop_path: str = "") -> PropertyEngine:
        key = ((mode or "auto").lower(), (refprop_path or "").strip())
        with engine_lock:
            eng = engines.get(key)
            if eng is None:
                eng = PropertyEngine(mode=key[0], refprop_path=key[1])
                engines[key] = eng
            return eng

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> Response:
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="7" fill="#0f766e"/><text x="16" y="21" text-anchor="middle" font-size="13" font-weight="800" fill="#fff" font-family="sans-serif">PHE</text></svg>'
        return Response(content=svg, media_type="image/svg+xml")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        idx_file = STATIC_DIR / "index.html"
        if not idx_file.is_file():
            raise HTTPException(status_code=404, detail="Frontend index.html not found")
        return FileResponse(str(idx_file))

    @app.get("/api/meta")
    def get_meta() -> dict[str, Any]:
        eng = _get_engine("auto")
        return {
            "version": __version__,
            "backend_status": eng.status_summary,
            "refprop_available": eng.refprop_available,
            "fluids": [
                {
                    "label": f.label,
                    "fluid_id": f.fluid_id,
                    "category": f.category,
                    "is_solution": f.is_solution,
                    "sol_key": f.sol_key,
                }
                for f in FLUID_CATALOG
            ],
            "solutions": {
                k: {
                    "key": v.key,
                    "label_cn": v.label_cn,
                    "min_wt_pct": v.min_wt_pct,
                    "max_wt_pct": v.max_wt_pct,
                    "default_wt_pct": v.default_wt_pct,
                    "supports_vol_pct": v.supports_vol_pct,
                }
                for k, v in AQUEOUS_SOLUTIONS.items()
            },
            "flow_units": list(FLOW_UNITS),
            "plate_materials": {k: {"k": v[0], "rho": v[1], "t_max": v[2]} for k, v in PLATE_MATERIALS.items()},
            "braze_fillers": list(BRAZE_FILLERS),
            "gasket_materials": list(GASKET_MATERIALS),
            "correlations": {
                "single_phase": [
                    ("Martin1996", "Martin (1996) / VDI Heat Atlas N6（推荐通用）"),
                    ("Dovic2009", "Dović, Palm & Švaić (2009) 广义单元流道"),
                    ("Wanniarachchi1995", "Wanniarachchi et al. (1995) 高黏/过渡区平滑"),
                    ("MuleyManglik1999", "Muley & Manglik (1999) 显式 Φ 多项式"),
                    ("Kumar1984", "Kumar (1984) Kakaç 分段幂律"),
                    ("ChisholmWanniarachchi1992", "Chisholm & Wanniarachchi (1992)"),
                    ("CustomPowerLaw", "自定义幂律 (CustomPowerLaw)"),
                ],
                "evaporation": [
                    ("Amalfi2016", "Amalfi, Vakili-Farahani & Thome (2016)（1903点推荐）"),
                    ("Longo2015", "Longo, Mancin, Righetti & Zilio (2015) BPHE 沸腾"),
                    ("HanLeeKim2003", "Han, Lee & Kim (2003) 蒸发"),
                    ("Huang2012", "Huang, Sheen & Wang (2012) 核态主导"),
                ],
                "condensation": [
                    ("LongoCond2015", "Longo, Righetti & Zilio (2015) 重力/剪切分区（推荐）"),
                    ("Shah2016", "Shah (1979/2016 修正) 液膜倍增"),
                    ("YanLioLin1999", "Yan, Lio & Lin (1999) 高流速剪切冷凝"),
                    ("HanLeeKimCond2003", "Han, Lee & Kim (2003) 冷凝"),
                ],
                "two_phase_dp": [
                    ("Friedel1979", "Friedel (1979) 两相摩擦倍增"),
                    ("MSH1986", "Müller-Steinhagen & Heck (1986) 全干度平滑（推荐）"),
                    ("LockhartMartinelli", "Lockhart-Martinelli (Chisholm C=8)"),
                    ("Amalfi2016DP", "Amalfi et al. (2016) 板换沸腾压降（仅推荐沸腾）"),
                    ("Homogeneous", "均相流模型 (Homogeneous)"),
                ],
            },
            "literature": list(LITERATURE_CATALOG),
        }

    @app.get("/api/template/{key}")
    def get_template(key: str) -> dict[str, Any]:
        proj = make_template_project(key)
        return {
            "project": proj.to_dict(),
            "derived_geometry": _derived_geometry(proj),
        }

    @app.get("/api/plates")
    def list_plates() -> dict[str, Any]:
        library.load()
        out = []
        for e in library.entries:
            d = e.to_dict()
            d["calibration_badge"] = e.calibration_badge
            d["is_calibrated"] = e.is_calibrated
            d["A_plate_m2"] = round(e.plate.A_plate_m2, 4)
            d["De_mm"] = round(e.plate.De_mm, 2)
            out.append(d)
        return {"plates": out, "path": str(library.path)}

    @app.post("/api/plates/upsert")
    def upsert_plate(body: dict[str, Any]) -> dict[str, Any]:
        try:
            entry = PlateLibraryEntry.from_dict(body)
            library.upsert(entry)
            return {"ok": True, "name": entry.plate.name}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/fluid/convert_conc")
    def convert_conc(req: ConcPreviewPayload) -> dict[str, Any]:
        eng = _get_engine(req.backend)
        fid = req.fluid_id
        new_conc = req.conc_val
        basis_out = req.target_basis or req.basis
        if req.sol_key and req.sol_key.upper() in AQUEOUS_SOLUTIONS:
            sk = req.sol_key.upper()
            if req.target_basis and req.target_basis != req.basis:
                new_conc = round(
                    wt_to_vol_pct(sk, req.conc_val) if req.target_basis == "vol%" else vol_to_wt_pct(sk, req.conc_val),
                    2,
                )
            wt = vol_to_wt_pct(sk, new_conc) if basis_out == "vol%" else new_conc
            fid = build_solution_id(sk, wt)
        rho = 1000.0
        rho_estimated = False
        t_frz = eng.freezing_point_C(fid)
        try:
            rho = eng.state_TP(fid, req.T_in_C, max(20.0, req.P_in_kPa)).rho
        except Exception:
            rho_estimated = True
            try:
                t_ref = max(20.0, (t_frz + 5.0) if t_frz is not None else 20.0)
                rho = eng.state_TP(fid, t_ref, max(101.325, req.P_in_kPa)).rho
            except Exception:
                rho = 1000.0
        m_kgs = unit_to_kgs(req.flow_value, req.flow_unit, rho)
        v_m3h = kgs_to_unit(m_kgs, "m³/h", rho)
        return _sanitize_json({
            "fluid_id": fid,
            "label": friendly_fluid_label(fid),
            "conc_val": new_conc,
            "basis": basis_out,
            "rho": round(rho, 2),
            "rho_estimated": rho_estimated,
            "T_freeze_C": round(t_frz, 2) if t_frz is not None else None,
            "m_dot_kgs": round(m_kgs, 5),
            "vol_m3h": round(v_m3h, 3),
        })

    @app.post("/api/fluid/psat")
    def get_psat(req: PsatPayload) -> dict[str, Any]:
        eng = _get_engine(req.backend)
        if eng.is_incompressible(req.fluid_id):
            raise HTTPException(status_code=400, detail="不可压缩水溶液无饱和蒸汽压曲线")
        try:
            p_sat = eng.saturation_pressure_at_T(req.fluid_id, req.T_C)
            return {"P_sat_kPa": round(p_sat, 2)}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/solve")
    def solve_endpoint(body: dict[str, Any]) -> dict[str, Any]:
        try:
            proj = PHEProject.from_dict(body)
            eng = _get_engine(proj.solver.property_backend, proj.solver.refprop_path)
            res = solve_project(proj, eng)
            return _serialize_result(proj, res, eng)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/sizing")
    def sizing_endpoint(payload: SizingPayload) -> dict[str, Any]:
        try:
            proj = PHEProject.from_dict(payload.project)
            eng = _get_engine(proj.solver.property_backend, proj.solver.refprop_path)
            req = SizingRequest(
                target_mode=payload.target_mode,
                target_value=payload.target_value,
                safety_margin_pct=payload.safety_margin_pct,
                n_min=payload.n_min,
                n_max=payload.n_max,
                dp_hot_max_kPa=payload.dp_hot_max_kPa,
                dp_cold_max_kPa=payload.dp_cold_max_kPa,
                enforce_dp_limit=payload.enforce_dp_limit,
            )
            if payload.mode == "library":
                library.load()
                cands = screen_plate_library(proj, library.entries, req, engine=eng, type_filter=payload.type_filter)
            else:
                cands = [size_single_plate(proj, req, engine=eng)]
            out = []
            for c in cands:
                out.append({
                    "plate_name": c.plate.name,
                    "exchanger_type": c.exchanger_type,
                    "feasible": c.feasible,
                    "status": c.status,
                    "n_total_opt": c.n_total_opt,
                    "Q_target_kW": round(c.Q_target_kW, 2),
                    "Q_achieved_kW": round(c.Q_achieved_kW, 2),
                    "margin_pct": round(c.margin_pct, 2),
                    "A_total_m2": round(c.A_total_m2, 3),
                    "U_avg": round(c.U_avg, 1),
                    "T_hot_out_C": round(c.T_hot_out_C, 2),
                    "T_cold_out_C": round(c.T_cold_out_C, 2),
                    "dP_hot_kPa": round(c.dP_hot_kPa, 2),
                    "dP_cold_kPa": round(c.dP_cold_kPa, 2),
                    "v_port_hot": round(c.v_port_hot, 2),
                    "v_port_cold": round(c.v_port_cold, 2),
                    "plate": c.plate.to_dict(),
                    "source_entry": c.source_entry.to_dict() if c.source_entry is not None else None,
                })
            return _sanitize_json({"candidates": out})
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/sweep")
    def sweep_endpoint(payload: SweepPayload) -> dict[str, Any]:
        try:
            base = PHEProject.from_dict(payload.project)
            eng = _get_engine(base.solver.property_backend, base.solver.refprop_path)
            n_pts = max(2, min(25, int(payload.n_points)))
            lo, hi = min(payload.start, payload.end), max(payload.start, payload.end)
            xs = np.linspace(lo, hi, n_pts)
            if payload.var_code == "n_total":
                xs = np.unique(np.maximum(6, np.round(xs)).astype(int)).astype(float)
            rows = []
            for v_raw in xs:
                v = float(v_raw)
                p = copy.deepcopy(base)
                p.solver.n_segments = min(24, max(16, p.solver.n_segments))
                if payload.var_code == "n_total":
                    v = float(max(6, int(round(v))))
                    p.assembly.n_total = int(v)
                elif payload.var_code == "hot_flow":
                    p.operating.hot.flow_value = max(1e-4, v)
                elif payload.var_code == "cold_flow":
                    p.operating.cold.flow_value = max(1e-4, v)
                elif payload.var_code == "beta":
                    p.plate.beta = max(20.0, min(72.0, v))
                elif payload.var_code == "T_hot_in":
                    p.operating.hot.T_in_C = v
                elif payload.var_code == "cold_conc":
                    parsed = parse_solution_id(p.operating.cold.fluid_id)
                    sk = parsed[0] if parsed else "MPG"
                    p.operating.cold.fluid_id = build_solution_id(sk, v)
                    p.operating.cold.concentration_pct = v
                r = solve_project(p, eng)
                rows.append({
                    "x": round(v, 4),
                    "Q_kW": round(r.Q_total_kW, 3),
                    "U_avg": round(r.U_avg, 1),
                    "T_hot_out_C": round(r.T_hot_out_C, 2),
                    "T_cold_out_C": round(r.T_cold_out_C, 2),
                    "dP_hot_kPa": round(r.dp_hot.hydraulic_kPa, 2),
                    "dP_cold_kPa": round(r.dp_cold.hydraulic_kPa, 2),
                    "converged": r.converged,
                })
            return _sanitize_json({"var_code": payload.var_code, "rows": rows})
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/partload")
    def partload_endpoint(payload: PartLoadPayload) -> dict[str, Any]:
        try:
            base = PHEProject.from_dict(payload.project)
            eng = _get_engine(base.solver.property_backend, base.solver.refprop_path)
            pts = run_part_load_matrix(base, (25.0, 50.0, 75.0, 100.0), control_mode=payload.control_mode, engine=eng)
            return _sanitize_json({
                "points": [
                    {
                        "load_pct": pt.load_pct,
                        "Q_kW": round(pt.Q_kW, 2),
                        "U_avg": round(pt.U_avg, 1),
                        "T_hot_out_C": round(pt.T_hot_out_C, 2),
                        "T_cold_out_C": round(pt.T_cold_out_C, 2),
                        "dP_hot_kPa": round(pt.dP_hot_kPa, 2),
                        "dP_cold_kPa": round(pt.dP_cold_kPa, 2),
                        "T_wall_min_C": round(pt.T_wall_min_C, 2),
                        "min_freeze_margin_K": round(pt.min_freeze_margin_K, 2) if pt.min_freeze_margin_K is not None else None,
                        "charge_cold_kg": round(pt.charge_cold_kg, 3),
                        "converged": pt.converged,
                    }
                    for pt in pts
                ]
            })
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/validation")
    def get_validation(backend: str = "auto") -> dict[str, Any]:
        eng = _get_engine(backend)
        stats = run_experimental_validation(engine=eng)
        return _sanitize_json({
            "backend": eng.status_summary,
            "stats": [
                {
                    "corr_id": s.corr_id,
                    "category": s.category,
                    "category_cn": s.category_cn,
                    "display_name": s.display_name,
                    "n_points": s.n_points,
                    "mape_pct": round(s.mape_pct, 2),
                    "bias_pct": round(s.bias_pct, 2),
                    "within_20_pct": round(s.within_20_pct, 1),
                    "within_30_pct": round(s.within_30_pct, 1),
                    "applicability_range": s.applicability_range,
                    "validated_fluids": s.validated_fluids,
                    "dataset_sources": s.dataset_sources,
                    "published_benchmark_note": s.published_benchmark_note,
                    "status_badge": s.status_badge,
                    "points": [
                        {
                            "id": p.point_id,
                            "fluid": p.fluid.replace("INCOMP::", ""),
                            "metric": p.metric,
                            "exp": round(p.exp_val, 4),
                            "pred": round(p.pred_val, 4),
                            "err_pct": round(p.err_pct, 2),
                        }
                        for p in s.point_results
                    ],
                }
                for s in stats
            ],
        })

    @app.post("/api/export/excel")
    def export_excel_endpoint(body: dict[str, Any]) -> Response:
        try:
            proj = PHEProject.from_dict(body)
            eng = _get_engine(proj.solver.property_backend, proj.solver.refprop_path)
            res = solve_project(proj, eng)
            with tempfile.TemporaryDirectory() as td:
                out_fp = export_result_excel(proj, res, Path(td) / "openphe_report.xlsx")
                data = out_fp.read_bytes()
            return Response(
                content=data,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": 'attachment; filename="OpenPHE_Report.xlsx"'},
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/export/csv")
    def export_csv_endpoint(body: dict[str, Any]) -> Response:
        try:
            proj = PHEProject.from_dict(body)
            eng = _get_engine(proj.solver.property_backend, proj.solver.refprop_path)
            res = solve_project(proj, eng)
            with tempfile.TemporaryDirectory() as td:
                out_fp = export_result_csv(res, Path(td) / "openphe_segments.csv")
                data = out_fp.read_bytes()
            return Response(
                content=data,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="OpenPHE_Segments.csv"'},
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/export/validation_csv")
    def export_validation_csv_endpoint(backend: str = "auto") -> Response:
        eng = _get_engine(backend)
        stats = run_experimental_validation(engine=eng)
        with tempfile.TemporaryDirectory() as td:
            out_fp = export_validation_report_csv(stats, Path(td) / "openphe_validation.csv")
            data = out_fp.read_bytes()
        return Response(
            content=data,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="OpenPHE_Validation_MAPE_Bias.csv"'},
        )

    return app

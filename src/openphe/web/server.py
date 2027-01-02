"""FastAPI backend exposing OpenPHE's core thermal-hydraulic calculation engine to the browser UI."""

from __future__ import annotations

import copy
import logging
import secrets
import time
from collections import OrderedDict
from contextvars import ContextVar

from starlette.requests import Request
import io
import math
import os
import tempfile
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional, Literal
from ..properties.catalog import checked_solution_id

import numpy as np
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, FiniteFloat

from .. import __version__
from ..correlations.single_phase import SINGLE_PHASE_CORRELATIONS
from ..correlations.two_phase import (EVAPORATION_CORRELATIONS, CONDENSATION_CORRELATIONS, TWO_PHASE_DP_CORRELATIONS)
from ..correlations.references import LITERATURE_CATALOG
from ..correlations.validation import (
    export_validation_report_csv,
    get_correlation_stats,
    project_reference_rows,
    run_experimental_validation,
)
from ..io.export import export_result_csv, export_result_excel, export_result_summary_csv
from ..models.assembly import BRAZE_FILLERS, GASKET_MATERIALS, resolve_flow_directions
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
from ..solver.partload import prepare_sweep_point, run_part_load_matrix
from ..solver.segmented import SimulationResult, solve_project
from ..solver.sizing import (
    SizingRequest,
    prepare_library_screening_solver,
    screen_plate_library,
    size_single_plate,
)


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
        "active_volume_hot_ml": round(ch_h.active_volume_ml, 6),
        "active_volume_cold_ml": round(ch_c.active_volume_ml, 6),
        "phi_hot_source": ch_h.phi_source,
        "phi_cold_source": ch_c.phi_source,
        "b_hot_source": ch_h.b_source,
        "b_cold_source": ch_c.b_source,
        "b_hot_mm": round(ch_h.b_mm, 3),
        "b_cold_mm": round(ch_c.b_mm, 3),
        "De_hot_mm": round(ch_h.De_mm, 3),
        "De_cold_mm": round(ch_c.De_mm, 3),
        "Phi_hot": round(ch_h.Phi, 4),
        "Phi_cold": round(ch_c.Phi, 4),
        "A_plate_m2": round(p.A_plate_m2, 4),
        "A_total_m2": round(a.n_thermal_plates * p.A_plate_m2, 4),
        "A_core_proj_m2": round(p.A_core_proj_m2, 4),
        "A_port_band_net_m2": round(p.A_port_band_net_m2, 4),
        "A_port_band_eff_m2": round(p.A_port_band_eff_m2, 4),
        "A_proj_m2": round(p.A_proj_m2, 4),
        "area_model": p.normalized_area_model,
        "area_source": p.area_source,
        "port_zone_eta": round(float(p.port_zone_eta), 3),
        "port_collar_mm": round(float(p.port_collar_mm), 2),
        "L_eff_mm": round(p.L_eff_mm, 1),
        "L_flow_mm": round(p.L_flow_mm, 1),
        "L_th_equiv_mm": round(p.L_th_equiv_mm, 1),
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
        "flow_directions": resolve_flow_directions(a, ps),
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

    rows = project_reference_rows(proj, res, lookup=get_correlation_stats, engine=engine)
    d["reference_rows"] = rows
    # Keep legacy fields, but never pool different sides into a single statistic.
    def single(category, corr, side=None):
        matches = [r for r in rows if r["category"] == category and (not side or r["side"] == side)]
        if len(matches) == 1:
            return matches[0]
        return dict(corr=corr, n=0, mape=None, bias=None, status_badge="按侧查看或未使用", range="")

    sv = proj.solver
    d["validation_audit"] = {
        "sp_hot": single("single_phase_htc", sv.sp_corr_hot, "hot"),
        "sp_cold": single("single_phase_htc", sv.sp_corr_cold, "cold"),
        "evap": single("evaporation", sv.evap_corr),
        "cond": single("condensation", sv.cond_corr),
        "tp_dp": single("two_phase_dp", sv.tp_dp_corr),
    }
    return _sanitize_json(d)


class SizingPayload(BaseModel):
    strict_minimum: bool = False
    project: dict[str, Any]
    mode: Literal["single", "library"] = "single"
    type_filter: Literal["all", "brazed", "gasketed"] = "all"
    target_mode: Literal["Q_kW", "T_hot_out", "T_cold_out"] = "Q_kW"
    target_value: FiniteFloat = 180.0
    safety_margin_pct: FiniteFloat = 10.0
    n_step: int = 2
    n_min: int = 10
    n_max: int = 160
    dp_hot_max_kPa: FiniteFloat = 50.0
    dp_cold_max_kPa: FiniteFloat = 50.0
    enforce_dp_limit: bool = True


class SweepPayload(BaseModel):
    project: dict[str, Any]
    var_code: Literal["n_total", "hot_flow", "cold_flow", "beta", "T_hot_in", "cold_conc"] = "n_total"
    start: FiniteFloat = 20.0
    end: FiniteFloat = 80.0
    n_points: int = 7
    mesh_mode: Literal["design", "fast"] = "design"


class PartLoadPayload(BaseModel):
    project: dict[str, Any]
    control_mode: Literal["both_variable", "cold_variable", "hot_variable"] = "both_variable"
    mesh_mode: Literal["design", "fast"] = "design"


class ConcPreviewPayload(BaseModel):
    fluid_id: str
    sol_key: str = ""
    conc_val: FiniteFloat = 35.0
    basis: Literal["wt%", "vol%"] = "wt%"
    target_basis: Optional[Literal["wt%", "vol%"]] = None
    T_in_C: FiniteFloat = 10.0
    P_in_kPa: FiniteFloat = 300.0
    flow_value: FiniteFloat = 10.0
    flow_unit: str = "m³/h"
    backend: str = "auto"


class PsatPayload(BaseModel):
    basis: Literal["bubble", "dew", "midpoint"] = "bubble"
    fluid_id: str
    T_C: FiniteFloat = 5.0
    backend: str = "auto"


_deadline: ContextVar[float] = ContextVar("openphe_deadline", default=math.inf)


def _cancelled() -> bool:
    return time.monotonic() >= _deadline.get()


class _ApiBudget:
    """Bound the raw request before JSON decoding, including chunked uploads."""

    def __init__(self, app):
        self.app = app
        self.slots = threading.BoundedSemaphore(4)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        if not self.slots.acquire(blocking=False):
            return await JSONResponse({"detail": "计算队列已满"}, 503)(scope, receive, send)
        token = _deadline.set(time.monotonic() + 300)
        try:
            if request.method == "POST":
                origin = request.headers.get("origin")
                if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
                    return await JSONResponse({"detail": "请使用同源请求"}, 403)(scope, receive, send)
                data = bytearray()
                async for chunk in request.stream():
                    if len(data) + len(chunk) > 1024 * 1024:
                        return await JSONResponse({"detail": "请求内容过大"}, 413)(scope, receive, send)
                    data.extend(chunk)
                consumed = False

                async def replay():
                    nonlocal consumed
                    if consumed:
                        return await receive()
                    consumed = True
                    return {"type": "http.request", "body": bytes(data), "more_body": False}

                return await self.app(scope, replay, send)
            return await self.app(scope, receive, send)
        finally:
            _deadline.reset(token)
            self.slots.release()


def _api_error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, InterruptedError):
        return HTTPException(504, "计算超时，请缩小计算范围")
    if isinstance(exc, ValueError):
        msg = str(exc).strip().splitlines()[0][:240] if str(exc).strip() else ""
        if msg and "\\" not in msg and "Traceback" not in msg:
            return HTTPException(400, msg)
    logging.getLogger(__name__).info("OpenPHE request rejected", exc_info=True)
    return HTTPException(400, "计算未完成，请检查工质、流量、几何及计算范围")


def create_app() -> FastAPI:
    app = FastAPI(
        title="OpenPHE Web Studio API",
        version=__version__,
        description="Open-source Plate Heat Exchanger (BPHE/GPHE) Thermal-Hydraulic Calculation Engine & Browser Visualization",
    )

    app.add_middleware(_ApiBudget)

    def _safe_validation_obj(obj: Any) -> Any:
        if isinstance(obj, float):
            return obj if math.isfinite(obj) else str(obj)
        if isinstance(obj, dict):
            return {k: _safe_validation_obj(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [_safe_validation_obj(v) for v in obj]
        return obj

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": _safe_validation_obj(exc.errors())})

    snapshot_lock = threading.Lock()
    snapshots = OrderedDict()

    def _export_input(body):
        if "run_id" in body:
            with snapshot_lock:
                item = snapshots.get(body["run_id"])
                if item is None or time.monotonic() - item[0] > 1800:
                    raise HTTPException(410, "结果快照已过期，请重新计算")
                return copy.deepcopy(item[1:])
        # Legacy clients explicitly request a fresh calculation.
        proj = PHEProject.from_dict(body)
        _validate_project_budget(proj)
        eng = _get_engine(proj.solver.property_backend)
        return proj, solve_project(proj, eng, cancel_check=_cancelled)

    engine_lock = threading.Lock()
    library_lock = threading.Lock()
    engines: dict[tuple[str, str], PropertyEngine] = {}
    library = PlateLibrary()
    readonly_library = os.environ.get("OPENPHE_READONLY_LIBRARY", "").strip().lower() in ("1", "true", "yes")
    disable_refprop = os.environ.get("OPENPHE_DISABLE_REFPROP", "").strip().lower() in ("1", "true", "yes")

    def _validate_project_budget(proj: PHEProject) -> None:
        """Enforce safe server-side bounds on plate count, passes, segments, and refprop_path."""
        proj.solver.refprop_path = ""
        if errors := proj.plate.volume_errors():
            raise ValueError(errors[0])
        if not 1 <= proj.solver.max_iter <= 2000:
            raise ValueError("迭代上限超出范围")
        n_tot = int(proj.assembly.n_total)
        if n_tot < 4 or n_tot > 1000:
            raise ValueError(f"总板片数 N_total={n_tot} 超出允许计算范围 [4, 1000]")
        if int(proj.passes.n_pass_hot) < 1 or int(proj.passes.n_pass_hot) > 20:
            raise ValueError(f"热侧流程数 {proj.passes.n_pass_hot} 超出允许范围 [1, 20]")
        if int(proj.passes.n_pass_cold) < 1 or int(proj.passes.n_pass_cold) > 20:
            raise ValueError(f"冷侧流程数 {proj.passes.n_pass_cold} 超出允许范围 [1, 20]")
        n_seg = int(proj.solver.n_segments)
        if n_seg < 10 or n_seg > 120:
            raise ValueError(f"轴向分段数 n_segments={n_seg} 超出允许范围 [10, 120]")
        if not math.isfinite(float(proj.plate.L_p)) or proj.plate.L_p <= 0 or proj.plate.L_p > 5000:
            raise ValueError(f"板长 L_p={proj.plate.L_p} 超出合理范围 (0, 5000] mm")
        if not math.isfinite(float(proj.plate.W_p)) or proj.plate.W_p <= 0 or proj.plate.W_p > 3000:
            raise ValueError(f"板宽 W_p={proj.plate.W_p} 超出合理范围 (0, 3000] mm")

    def _get_engine(mode: str = "auto", refprop_path: str = "") -> PropertyEngine:
        if mode not in ("auto", "coolprop", "refprop"):
            raise HTTPException(400, "未知物性后端")
        safe_path = ""
        key = ((mode or "auto").lower(), safe_path)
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
            "readonly_library": readonly_library,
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
                "single_phase": list(SINGLE_PHASE_CORRELATIONS),
                "evaporation": list(EVAPORATION_CORRELATIONS),
                "condensation": list(CONDENSATION_CORRELATIONS),
                "two_phase_dp": list(TWO_PHASE_DP_CORRELATIONS),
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
        with library_lock:
            library.load()
            entries = list(library.entries)
        out = []
        for e in entries:
            d = e.to_dict()
            d["calibration_badge"] = e.calibration_badge
            d["is_calibrated"] = e.is_calibrated
            d["A_plate_m2"] = round(e.plate.A_plate_m2, 4)
            d["De_mm"] = round(e.plate.De_mm, 2)
            d["geometry_digest"] = e.geometry_digest()
            out.append(d)
        return {"plates": out, "path": "", "readonly": readonly_library}

    @app.post("/api/plates/upsert")
    def upsert_plate(body: dict[str, Any]) -> dict[str, Any]:
        if readonly_library:
            raise HTTPException(
                status_code=403,
                detail="当前公开部署为只读板片库模式，禁止修改服务端共享板片库（请使用「保存工程 (.ophe)」在本地保存自定义板型）",
            )
        try:
            raw_update = body.get("update_ratings", False)
            if not isinstance(raw_update, bool):
                raise HTTPException(
                    status_code=422,
                    detail="字段 update_ratings 必须为严格的 JSON 布尔值 (true / false)，禁止传入字符串或其他类型",
                )
            allow_rating = raw_update
            with library_lock:
                saved, preserved = library.upsert_from_payload(body, allow_rating_overwrite=allow_rating)
            return {
                "ok": True,
                "name": saved.plate.name,
                "preserved_ratings": preserved,
                "P_design_MPa": saved.P_design_MPa,
                "n_min": saved.n_min,
                "n_max": saved.n_max,
            }
        except HTTPException:
            raise
        except Exception as exc:
            raise _api_error(exc)

    @app.post("/api/fluid/convert_conc")
    def convert_conc(req: ConcPreviewPayload) -> dict[str, Any]:
        eng = _get_engine(req.backend)
        fid = req.fluid_id
        new_conc = req.conc_val
        basis_out = req.target_basis or req.basis
        if req.sol_key and req.sol_key.upper() in AQUEOUS_SOLUTIONS:
            sk = req.sol_key.upper()
            sdef = AQUEOUS_SOLUTIONS[sk]
            if (req.basis == "vol%" or req.target_basis == "vol%") and not sdef.supports_vol_pct:
                raise _api_error(ValueError(f"{sdef.label_cn} 仅支持质量分数 wt%，不支持体积分数 vol%"))
            try:
                fid = checked_solution_id(sk, req.conc_val, req.basis)
            except ValueError as exc:
                raise _api_error(exc) from exc
            if req.target_basis and req.target_basis != req.basis:
                new_conc = round(
                    wt_to_vol_pct(sk, req.conc_val) if req.target_basis == "vol%" else vol_to_wt_pct(sk, req.conc_val),
                    2,
                )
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
            p_sat = eng.saturation_pressure_at_T(req.fluid_id, req.T_C, basis=req.basis)
            return {"P_sat_kPa": round(p_sat, 2)}
        except Exception as exc:
            raise _api_error(exc)

    @app.post("/api/solve")
    def solve_endpoint(body: dict[str, Any]) -> dict[str, Any]:
        try:
            proj = PHEProject.from_dict(body)
            _validate_project_budget(proj)
            eng = _get_engine(proj.solver.property_backend, proj.solver.refprop_path)
            res = solve_project(proj, eng, cancel_check=_cancelled)
            result = _serialize_result(proj, res, eng)
            run_id = secrets.token_urlsafe(32)
            with snapshot_lock:
                snapshots[run_id] = (time.monotonic(), copy.deepcopy(proj), copy.deepcopy(res))
                while len(snapshots) > 64:
                    snapshots.popitem(last=False)
            result["run_id"] = run_id
            return result
        except Exception as exc:
            raise _api_error(exc)

    @app.post("/api/sizing")
    def sizing_endpoint(payload: SizingPayload) -> dict[str, Any]:
        try:
            proj = PHEProject.from_dict(payload.project)
            _validate_project_budget(proj)
            n_min = int(payload.n_min)
            n_max = int(payload.n_max)
            if not 1 <= payload.n_step <= 10:
                raise ValueError("片数步长应为 1–10")
            if n_min < 6 or n_max > 1000 or n_max < n_min:
                raise ValueError(f"选型片数区间 [{n_min}, {n_max}] 非法（需满足 6 ≤ n_min ≤ n_max ≤ 1000）")
            if not math.isfinite(payload.safety_margin_pct) or payload.safety_margin_pct < 0.0 or payload.safety_margin_pct > 200.0:
                raise ValueError(f"安全余量 {payload.safety_margin_pct}% 超出合理范围 [0, 200]%")
            eng = _get_engine(proj.solver.property_backend, proj.solver.refprop_path)
            req = SizingRequest(
                target_mode=payload.target_mode,
                target_value=payload.target_value,
                safety_margin_pct=payload.safety_margin_pct,
                n_min=n_min,
                n_step=payload.n_step,
                n_max=n_max,
                dp_hot_max_kPa=payload.dp_hot_max_kPa,
                dp_cold_max_kPa=payload.dp_cold_max_kPa,
                enforce_dp_limit=payload.enforce_dp_limit,
                strict_minimum=payload.strict_minimum,
            )
            incomplete = False
            evaluated_count = 1
            total_matching = 1
            if payload.mode == "library":
                with library_lock:
                    library.load()
                    all_entries = list(library.entries)
                matching = [
                    e for e in all_entries
                    if (payload.type_filter == "all" or e.exchanger_type == payload.type_filter)
                ]
                total_matching = len(matching)
                incomplete = total_matching > 60
                entries = matching[:60]
                evaluated_count = len(entries)
                cands = screen_plate_library(
                    proj,
                    entries,
                    req,
                    engine=eng,
                    type_filter=payload.type_filter,
                    cancel_check=_cancelled,
                    raise_on_cancel=True,
                )
            else:
                cands = [size_single_plate(proj, req, engine=eng, cancel_check=_cancelled)]
            out = []
            for c in cands:
                src_dict = None
                if c.adopted_project is not None:
                    adopted_proj = copy.deepcopy(c.adopted_project)
                else:
                    adopted_proj = copy.deepcopy(proj)
                    adopted_proj.plate = copy.deepcopy(c.plate)
                    adopted_proj.assembly.exchanger_type = c.exchanger_type
                    if c.n_total_opt >= 4:
                        adopted_proj.assembly.n_total = c.n_total_opt
                    if c.actual_n_segments > 0:
                        adopted_proj.solver.n_segments = c.actual_n_segments
                if c.source_entry is not None:
                    src_dict = c.source_entry.to_dict()
                    src_dict["is_calibrated"] = c.source_entry.is_calibrated
                    src_dict["calibration_badge"] = c.source_entry.calibration_badge
                    src_dict["geometry_digest"] = c.source_entry.geometry_digest()
                    if c.source_entry.exchanger_type == proj.assembly.exchanger_type:
                        adopted_proj.assembly.P_design_MPa = min(proj.assembly.P_design_MPa, c.source_entry.P_design_MPa)
                    else:
                        adopted_proj.assembly.P_design_MPa = c.source_entry.P_design_MPa
                    adopted_proj.assembly.library_source_plate = f"{c.source_entry.exchanger_type}:{c.source_entry.plate.name}"
                    adopted_proj.assembly.library_n_min = int(c.source_entry.n_min)
                    adopted_proj.assembly.library_n_max = int(c.source_entry.n_max)
                    adopted_proj.assembly.library_P_design_MPa = float(c.source_entry.P_design_MPa)
                    adopted_proj.assembly.library_geom_digest = c.source_entry.geometry_digest()
                    adopted_proj.solver = prepare_library_screening_solver(proj.solver, c.source_entry)
                    if c.actual_n_segments > 0:
                        adopted_proj.solver.n_segments = c.actual_n_segments
                if c.actual_n_segments > 0:
                    adopted_proj.solver.auto_mesh_refine = False
                q_tgt_val = round(c.Q_target_kW, 2) if (c.target_valid and math.isfinite(c.Q_target_kW)) else None
                margin_val = round(c.margin_pct, 2) if (c.target_valid and math.isfinite(c.margin_pct)) else None
                out.append({
                    "plate_name": c.plate.name,
                    "exchanger_type": c.exchanger_type,
                    "feasible": c.feasible,
                    "status": c.status,
                    "reject_reason": c.reject_reason,
                    "target_valid": c.target_valid,
                    "multipass_network_converged": c.multipass_network_converged,
                    "multipass_inversion_ok": c.multipass_inversion_ok,
                    "dryout_risk": c.dryout_risk,
                    "dryout_note": c.dryout_note,
                    "warnings": list(c.warnings),
                    "n_total_opt": c.n_total_opt,
                    "Q_target_kW": q_tgt_val,
                    "Q_achieved_kW": round(c.Q_achieved_kW, 2),
                    "margin_pct": margin_val,
                    "A_total_m2": round(c.A_total_m2, 3),
                    "U_avg": round(c.U_avg, 1),
                    "T_hot_out_C": round(c.T_hot_out_C, 2),
                    "T_cold_out_C": round(c.T_cold_out_C, 2),
                    "dP_hot_kPa": round(c.dP_hot_kPa, 2),
                    "dP_cold_kPa": round(c.dP_cold_kPa, 2),
                    "v_port_hot": round(c.v_port_hot, 2),
                    "v_port_cold": round(c.v_port_cold, 2),
                    "requested_n_segments": int(c.requested_n_segments or proj.solver.n_segments),
                    "actual_n_segments": int(c.actual_n_segments or adopted_proj.solver.n_segments),
                    "mesh_warning": c.mesh_warning,
                    "plate": c.plate.to_dict(),
                    "source_entry": src_dict,
                    "adopted_project": adopted_proj.to_dict(),
                })
            return _sanitize_json({
                "candidates": out,
                "incomplete": incomplete,
                "evaluated_count": evaluated_count,
                "total_matching": total_matching,
            })
        except Exception as exc:
            raise _api_error(exc)

    @app.post("/api/sweep")
    def sweep_endpoint(payload: SweepPayload) -> dict[str, Any]:
        try:
            base = PHEProject.from_dict(payload.project)
            _validate_project_budget(base)
            eng = _get_engine(base.solver.property_backend, base.solver.refprop_path)
            n_pts = max(2, min(25, int(payload.n_points)))
            lo, hi = min(payload.start, payload.end), max(payload.start, payload.end)
            xs = np.linspace(lo, hi, n_pts)
            if payload.var_code == "n_total":
                xs = np.unique(np.round(xs).astype(int)).astype(float)
            # Validate all points up front before running solves so out-of-range inputs fail fast (F06)
            prepared = [
                (float(v_raw), *prepare_sweep_point(base, payload.var_code, float(v_raw), mesh_mode=payload.mesh_mode))
                for v_raw in xs
            ]
            rows = []
            for v_req, p, v_actual in prepared:
                r = solve_project(p, eng, cancel_check=_cancelled, verify_mesh=False)
                dp_ok = bool(r.dp_limits_ok)
                usable = bool(r.converged and r.design_limits_ok and r.property_domain_valid and dp_ok)
                rows.append({
                    "x": round(v_actual, 4),
                    "x_requested": round(v_req, 4),
                    "x_actual": round(v_actual, 4),
                    "Q_kW": round(r.Q_total_kW, 3),
                    "U_avg": round(r.U_avg, 1),
                    "T_hot_out_C": round(r.T_hot_out_C, 2),
                    "T_cold_out_C": round(r.T_cold_out_C, 2),
                    "dP_hot_kPa": round(r.dp_hot.hydraulic_kPa, 2),
                    "dP_cold_kPa": round(r.dp_cold.hydraulic_kPa, 2),
                    "n_segments": len(r.segments),
                    "converged": r.converged,
                    "design_limits_ok": r.design_limits_ok,
                    "dp_limits_ok": dp_ok,
                    "property_domain_valid": r.property_domain_valid,
                    "usable": usable,
                    "warnings": list(r.warnings),
                })
            return _sanitize_json({"var_code": payload.var_code, "mesh_mode": payload.mesh_mode, "rows": rows})
        except Exception as exc:
            raise _api_error(exc)

    @app.post("/api/partload")
    def partload_endpoint(payload: PartLoadPayload) -> dict[str, Any]:
        try:
            base = PHEProject.from_dict(payload.project)
            _validate_project_budget(base)
            eng = _get_engine(base.solver.property_backend, base.solver.refprop_path)
            pts = run_part_load_matrix(
                base, (25.0, 50.0, 75.0, 100.0),
                control_mode=payload.control_mode,
                engine=eng,
                cancel_check=_cancelled,
                mesh_mode=payload.mesh_mode,
            )
            return _sanitize_json({
                "mesh_mode": payload.mesh_mode,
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
                        "n_segments": pt.n_segments,
                        "converged": pt.converged,
                        "design_limits_ok": pt.design_limits_ok,
                        "dp_limits_ok": pt.dp_limits_ok,
                        "property_domain_valid": pt.property_domain_valid,
                        "usable": pt.usable,
                        "warnings": list(pt.warnings),
                    }
                    for pt in pts
                ]
            })
        except Exception as exc:
            raise _api_error(exc)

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
                    **dict(zip(("mape_pct", "bias_pct", "within_20_pct", "within_30_pct"),
                               s.rounded_metrics())),
                    "applicability_range": s.applicability_range,
                    "validated_fluids": s.validated_fluids,
                    "dataset_sources": s.dataset_sources,
                    "published_benchmark_note": s.published_benchmark_note,
                    "status_badge": s.status_badge,
                    "source_kind": s.source_kind,
                    "verification_status": s.verification_status,
                    "eligible_for_accuracy_claim": s.eligible_for_accuracy_claim,
                    "max_abs_err_pct": None if s.max_abs_err_pct is None else round(s.max_abs_err_pct, 2),
                    "evidence_group": s.evidence_group,
                    "usage_role": s.usage_role,
                    "points": [
                        {
                            "id": p.point_id,
                            "dataset_id": p.dataset_id, "regime": p.regime, "geometry_note": p.geometry_note,
                            "fluid": p.fluid.replace("INCOMP::", ""),
                            "metric": p.metric,
                            "exp": round(p.exp_val, 4),
                            "pred": round(p.pred_val, 4),
                            "err_pct": round(p.err_pct, 2),
                            "evidence_group": p.evidence_group,
                            "usage_role": p.usage_role,
                            "figure_or_table": p.figure_or_table,
                            "area_basis": p.area_basis,
                            "dp_tap_location": p.dp_tap_location,
                            "exp_uncertainty_pct": p.exp_uncertainty_pct,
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
            proj, res = _export_input(body)
            with tempfile.TemporaryDirectory() as td:
                out_fp = export_result_excel(proj, res, Path(td) / "openphe_report.xlsx")
                data = out_fp.read_bytes()
            return Response(
                content=data,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": 'attachment; filename="OpenPHE_Report.xlsx"'},
            )
        except Exception as exc:
            raise _api_error(exc)

    @app.post("/api/export/csv")
    def export_csv_endpoint(body: dict[str, Any]) -> Response:
        try:
            proj, res = _export_input(body)
            with tempfile.TemporaryDirectory() as td:
                out_fp = export_result_csv(res, Path(td) / "openphe_segments.csv")
                data = out_fp.read_bytes()
            return Response(
                content=data,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="OpenPHE_Segments.csv"'},
            )
        except Exception as exc:
            raise _api_error(exc)

    @app.post("/api/export/summary_csv")
    def export_summary_csv_endpoint(body: dict[str, Any]) -> Response:
        try:
            proj, res = _export_input(body)
            with tempfile.TemporaryDirectory() as td:
                out_fp = export_result_summary_csv(proj, res, Path(td) / "openphe_summary.csv")
                data = out_fp.read_bytes()
            return Response(
                content=data,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="OpenPHE_Summary.csv"'},
            )
        except Exception as exc:
            raise _api_error(exc)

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

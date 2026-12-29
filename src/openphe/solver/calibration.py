"""Experimental test-bench calibration for PHE / BPHE correlations.

Supports:
- Mode 1 ("scale"): Fit global heat-transfer scaling factor ``calib_ht_scale`` and
  friction scaling factor ``calib_dp_scale`` (compatible with all single- & two-phase correlations).
- Mode 2 ("power_law"): Fit custom single-phase power-law ``Nu = C * Re^m * Pr^n``,
  ``f_Darcy = K1 * Re^n1`` directly from test-bench data.
- Batch CSV / Excel (.xlsx) import with flexible Chinese/English column matching
  and multi-unit flow rate support.
"""

from __future__ import annotations

import copy
import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from openpyxl import load_workbook
from scipy.optimize import least_squares

from ..models.fluid_case import FLOW_UNITS, unit_to_kgs
from ..models.project import PHEProject
from ..properties.backend import PropertyEngine
from .segmented import solve_project


@dataclass
class CalibrationPoint:
    """Single experimental measurement point."""

    label: str = "P1"
    hot_flow: float = 3.0
    hot_unit: str = "kg/s"
    cold_flow: float = 3.0
    cold_unit: str = "kg/s"
    T_hot_in_C: float = 60.0
    T_cold_in_C: float = 15.0
    Q_meas_kW: float = 100.0
    dP_hot_meas_kPa: float = 0.0     # <= 0 means not measured / ignore
    dP_cold_meas_kPa: float = 0.0    # <= 0 means not measured / ignore
    notes: str = ""


@dataclass
class CalibrationPointComparison:
    label: str
    Q_meas_kW: float
    Q_pred_kW: float
    Q_err_pct: float
    dP_hot_meas_kPa: float
    dP_hot_pred_kPa: float
    dP_hot_err_pct: float
    dP_cold_meas_kPa: float
    dP_cold_pred_kPa: float
    dP_cold_err_pct: float


@dataclass
class CalibrationResult:
    success: bool
    message: str
    fit_mode: str = "scale"          # "scale" | "power_law"
    calib_ht_scale: float = 1.0
    calib_dp_scale: float = 1.0
    custom_C: float = 0.30
    custom_m: float = 0.68
    custom_n: float = 0.333
    custom_K1: float = 1.20
    custom_n1: float = -0.25
    base_corr_hot: str = ""
    base_corr_cold: str = ""
    Q_mape_pct: float = 0.0
    dP_mape_pct: float = 0.0
    comparisons: list[CalibrationPointComparison] = field(default_factory=list)


def export_calibration_template_csv(filepath: str | Path, hot_unit: str = "m³/h", cold_unit: str = "m³/h") -> Path:
    """Write a ready-to-fill standard CSV template for batch bench-test import."""
    out = Path(filepath)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([
            "测点", "热侧流量", "热侧单位", "冷侧流量", "冷侧单位",
            "热侧进口温度_C", "冷侧进口温度_C", "实测换热量_kW",
            "实测热侧压降_kPa", "实测冷侧压降_kPa", "备注",
        ])
        w.writerow(["P1", 10.0, hot_unit, 10.0, cold_unit, 35.0, 5.0, 175.0, 6.2, 10.8, "示例点1"])
        w.writerow(["P2", 14.0, hot_unit, 14.0, cold_unit, 35.0, 5.0, 225.0, 10.5, 18.2, "示例点2"])
    return out


def _match_col(row: dict[str, str], aliases: tuple[str, ...]) -> str:
    norm_map = {str(k).strip().lower().replace(" ", "").replace("（", "(").replace("）", ")"): v for k, v in row.items() if k is not None}
    for alias in aliases:
        a = alias.lower()
        for nk, val in norm_map.items():
            if a == nk or a in nk:
                if val is not None and str(val).strip() != "":
                    return str(val).strip()
    return ""


def _parse_float(val: str, default: float = 0.0) -> float:
    try:
        return float(str(val).strip())
    except (ValueError, TypeError):
        return default


def _normalize_unit(raw: str, fallback: str) -> str:
    s = raw.strip().replace("m3/h", "m³/h").replace("M3/H", "m³/h").replace("l/min", "L/min")
    return s if s in FLOW_UNITS else fallback


def load_calibration_points_from_file(
    filepath: str | Path,
    default_hot_unit: str = "kg/s",
    default_cold_unit: str = "kg/s",
) -> list[CalibrationPoint]:
    """Load batch experimental test points from CSV (UTF-8/GBK) or Excel (.xlsx)."""
    fp = Path(filepath)
    rows: list[dict[str, str]] = []

    if fp.suffix.lower() in (".xlsx", ".xlsm"):
        wb = load_workbook(fp, data_only=True)
        ws = wb.active
        raw_rows = list(ws.iter_rows(values_only=True))
        if len(raw_rows) < 2:
            return []
        headers = [str(h).strip() if h is not None else "" for h in raw_rows[0]]
        for r in raw_rows[1:]:
            if not any(v is not None and str(v).strip() != "" for v in r):
                continue
            rows.append({headers[i]: ("" if r[i] is None else str(r[i])) for i in range(min(len(headers), len(r)))})
    else:
        raw_bytes = fp.read_bytes()
        text = None
        for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("无法识别 CSV 文件编码，请使用 UTF-8 或 GBK 保存")
        reader = csv.DictReader(text.splitlines())
        for r in reader:
            if any(v is not None and str(v).strip() != "" for v in r.values()):
                rows.append({str(k): ("" if v is None else str(v)) for k, v in r.items() if k is not None})

    pts: list[CalibrationPoint] = []
    for idx, row in enumerate(rows, start=1):
        lbl = _match_col(row, ("测点", "label", "point", "id", "序号", "编号")) or f"P{idx}"
        hf = _parse_float(_match_col(row, ("热侧流量", "hot_flow", "m_hot", "热流量")), 0.0)
        cf = _parse_float(_match_col(row, ("冷侧流量", "cold_flow", "m_cold", "冷流量")), 0.0)
        hu = _normalize_unit(_match_col(row, ("热侧单位", "hot_unit")), default_hot_unit)
        cu = _normalize_unit(_match_col(row, ("冷侧单位", "cold_unit")), default_cold_unit)
        th = _parse_float(_match_col(row, ("热侧进口温度", "热侧tin", "t_hot_in", "th_in", "热进温度")), 50.0)
        tc = _parse_float(_match_col(row, ("冷侧进口温度", "冷侧tin", "t_cold_in", "tc_in", "冷进温度")), 15.0)
        qm = _parse_float(_match_col(row, ("实测换热量", "实测q", "q_meas", "q_kw", "换热量")), 0.0)
        dph = _parse_float(_match_col(row, ("实测热侧压降", "实测Δp热", "dp_hot", "热压降")), 0.0)
        dpc = _parse_float(_match_col(row, ("实测冷侧压降", "实测Δp冷", "dp_cold", "冷压降")), 0.0)
        notes = _match_col(row, ("备注", "notes", "remark"))

        if hf <= 0 or cf <= 0:
            continue
        pts.append(CalibrationPoint(
            label=lbl, hot_flow=hf, hot_unit=hu, cold_flow=cf, cold_unit=cu,
            T_hot_in_C=th, T_cold_in_C=tc, Q_meas_kW=qm,
            dP_hot_meas_kPa=dph, dP_cold_meas_kPa=dpc, notes=notes,
        ))
    return pts


def export_calibration_report_csv(cal: CalibrationResult, filepath: str | Path) -> Path:
    """Export calibration parity comparison table to UTF-8 BOM CSV."""
    out = Path(filepath)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["标定模式", cal.fit_mode, "摘要", cal.message])
        w.writerow([
            "测点", "实测Q_kW", "预测Q_kW", "Q偏差_%",
            "实测热压降_kPa", "预测热压降_kPa", "热压降偏差_%",
            "实测冷压降_kPa", "预测冷压降_kPa", "冷压降偏差_%",
        ])
        for c in cal.comparisons:
            w.writerow([
                c.label, f"{c.Q_meas_kW:.3f}", f"{c.Q_pred_kW:.3f}", f"{c.Q_err_pct:+.2f}",
                f"{c.dP_hot_meas_kPa:.3f}", f"{c.dP_hot_pred_kPa:.3f}", f"{c.dP_hot_err_pct:+.2f}",
                f"{c.dP_cold_meas_kPa:.3f}", f"{c.dP_cold_pred_kPa:.3f}", f"{c.dP_cold_err_pct:+.2f}",
            ])
    return out


def run_calibration(
    base_project: PHEProject,
    points: list[CalibrationPoint],
    engine: Optional[PropertyEngine] = None,
    fit_mode: str = "scale",
    cancel_check: Optional[Callable[[], bool]] = None,
) -> CalibrationResult:
    """Fit correlation parameters against experimental bench test points."""
    if not points:
        return CalibrationResult(False, "请至少添加或导入 1 个实测标定点")

    has_q = any(p.Q_meas_kW > 0 for p in points)
    has_dp = any((p.dP_hot_meas_kPa > 0 or p.dP_cold_meas_kPa > 0) for p in points)
    if not (has_q or has_dp):
        return CalibrationResult(False, "实测点中缺少有效的换热量 Q 或压降 ΔP（均 ≤ 0），无法执行标定拟合")

    eng = engine or PropertyEngine(
        mode=base_project.solver.property_backend,
        refprop_path=base_project.solver.refprop_path,
    )

    if fit_mode == "power_law":
        if len(points) < 2:
            return CalibrationResult(
                False,
                "自定义幂律拟合 (C, m, K1, n1) 至少需要 2 组不同工况的实测点；单点数据请改用双倍率 (scale) 标定",
                fit_mode="power_law",
            )
        def normalized_flow(point, side):
            spec = getattr(base_project.operating, side)
            temperature = getattr(point, f"T_{side}_in_C")
            rho = eng.state_TP(spec.fluid_id, temperature, spec.P_in_kPa).rho
            return round(unit_to_kgs(getattr(point, side + "_flow"), getattr(point, side + "_unit"), rho), 8)

        distinct_flows = {
            (normalized_flow(p, "hot"), normalized_flow(p, "cold"))
            for p in points
        }
        if len(distinct_flows) < 2:
            return CalibrationResult(
                False,
                "幂律拟合要求至少 2 组不同流量的实测点才能独立辨识系数 C 与雷诺数指数 m（重复同一流量请改用双倍率 scale 标定）",
                fit_mode="power_law",
            )

    def _jac_ill_conditioned(jac) -> bool:
        try:
            import numpy as np
            sv = np.linalg.svd(jac, compute_uv=False)
            return len(sv) >= 2 and (sv[0] <= 1e-12 or (sv[-1] / sv[0]) < 1e-4)
        except Exception:
            return False

    if fit_mode == "power_law" and len(points) >= 2:
        def _eval_pl(pt: CalibrationPoint, C: float, m: float, K1: float, n1: float):
            if cancel_check is not None and cancel_check():
                raise InterruptedError("标定计算已取消")
            proj = copy.deepcopy(base_project)
            proj.operating.hot.flow_value = pt.hot_flow
            proj.operating.hot.flow_unit = pt.hot_unit
            proj.operating.hot.T_in_C = pt.T_hot_in_C
            proj.operating.cold.flow_value = pt.cold_flow
            proj.operating.cold.flow_unit = pt.cold_unit
            proj.operating.cold.T_in_C = pt.T_cold_in_C
            proj.solver.sp_corr_hot = "CustomPowerLaw"
            proj.solver.sp_corr_cold = "CustomPowerLaw"
            proj.solver.calib_ht_scale = 1.0
            proj.solver.calib_dp_scale = 1.0
            proj.solver.custom_C = C
            proj.solver.custom_m = m
            proj.solver.custom_K1 = K1
            proj.solver.custom_n1 = n1
            proj.solver.n_segments = min(20, max(14, proj.solver.n_segments))
            return solve_project(proj, eng, cancel_check=cancel_check)

        def res_pl(params):
            C, m = float(params[0]), float(params[1])
            K1 = float(params[2]) if has_dp else base_project.solver.custom_K1
            n1 = float(params[3]) if has_dp else base_project.solver.custom_n1
            out: list[float] = []
            for pt in points:
                sim = _eval_pl(pt, C, m, K1, n1)
                pen = 0.0 if (sim.converged and getattr(sim, "property_domain_valid", True)) else 2.0
                if pt.Q_meas_kW > 0:
                    out.append((sim.Q_total_kW - pt.Q_meas_kW) / max(pt.Q_meas_kW, 0.1) + pen)
                if pt.dP_hot_meas_kPa > 0:
                    out.append((sim.dp_hot.hydraulic_kPa - pt.dP_hot_meas_kPa) / max(pt.dP_hot_meas_kPa, 0.5) + pen)
                if pt.dP_cold_meas_kPa > 0:
                    out.append((sim.dp_cold.hydraulic_kPa - pt.dP_cold_meas_kPa) / max(pt.dP_cold_meas_kPa, 0.5) + pen)
            return out or [0.0]

        if has_dp:
            x0 = [base_project.solver.custom_C, base_project.solver.custom_m, base_project.solver.custom_K1, base_project.solver.custom_n1]
            bounds = ([0.05, 0.35, 0.15, -0.85], [2.50, 0.95, 25.0, -0.02])
        else:
            x0 = [base_project.solver.custom_C, base_project.solver.custom_m]
            bounds = ([0.05, 0.35], [2.50, 0.95])

        opt = least_squares(res_pl, x0=x0, bounds=bounds, xtol=1e-3, ftol=1e-3, max_nfev=45)
        C_fit, m_fit = float(opt.x[0]), float(opt.x[1])
        K1_fit = float(opt.x[2]) if has_dp else base_project.solver.custom_K1
        n1_fit = float(opt.x[3]) if has_dp else base_project.solver.custom_n1

        sims = [_eval_pl(pt, C_fit, m_fit, K1_fit, n1_fit) for pt in points]
        comps, q_mape, dp_mape = _build_comparisons(points, sims)
        all_valid = all(s.converged and getattr(s, "property_domain_valid", True) for s in sims)
        notes: list[str] = []
        if C_fit <= 0.055 or C_fit >= 2.45 or m_fit <= 0.36 or m_fit >= 0.94:
            notes.append("拟合参数触及搜索边界，建议补充宽流速范围测点")
        if _jac_ill_conditioned(opt.jac):
            notes.append("雅可比矩阵条件数较差，参数辨识度偏低")
        if not opt.success:
            notes.append(f"优化器未完全收敛: {opt.message}")
        if not all_valid:
            notes.append("部分终解工况未收敛或物性域越界，禁止发布标定")
        ok = bool(opt.success) and all_valid
        note_str = f"（{'；'.join(notes)}）" if notes else ""
        msg = (
            f"幂律标定{'完成' if ok else '未通过检验'}：C={C_fit:.4f}, m={m_fit:.3f}, K1={K1_fit:.3f}, n1={n1_fit:.3f} "
            f"（Q 平均绝对误差 {q_mape:.2f}%，ΔP 平均误差 {dp_mape:.2f}%）{note_str}"
        )
        return CalibrationResult(
            success=ok, message=msg, fit_mode="power_law",
            calib_ht_scale=1.0, calib_dp_scale=1.0,
            custom_C=C_fit, custom_m=m_fit, custom_n=base_project.solver.custom_n,
            custom_K1=K1_fit, custom_n1=n1_fit,
            Q_mape_pct=q_mape, dP_mape_pct=dp_mape, comparisons=comps,
        )

    # Default "scale" mode: fit global ht and dp multipliers
    def _eval_scale(pt: CalibrationPoint, ht_s: float, dp_s: float):
        if cancel_check is not None and cancel_check():
            raise InterruptedError("标定计算已取消")
        proj = copy.deepcopy(base_project)
        proj.operating.hot.flow_value = pt.hot_flow
        proj.operating.hot.flow_unit = pt.hot_unit
        proj.operating.hot.T_in_C = pt.T_hot_in_C
        proj.operating.cold.flow_value = pt.cold_flow
        proj.operating.cold.flow_unit = pt.cold_unit
        proj.operating.cold.T_in_C = pt.T_cold_in_C
        proj.solver.calib_ht_scale = ht_s
        proj.solver.calib_dp_scale = dp_s
        proj.solver.n_segments = min(22, max(16, proj.solver.n_segments))
        return solve_project(proj, eng, cancel_check=cancel_check)

    def res_scale(params):
        ht_s = float(params[0])
        dp_s = float(params[1]) if has_dp else 1.0
        out: list[float] = []
        for pt in points:
            sim = _eval_scale(pt, ht_s, dp_s)
            pen = 0.0 if (sim.converged and getattr(sim, "property_domain_valid", True)) else 2.0
            if pt.Q_meas_kW > 0:
                out.append((sim.Q_total_kW - pt.Q_meas_kW) / max(pt.Q_meas_kW, 0.1) + pen)
            if pt.dP_hot_meas_kPa > 0:
                out.append((sim.dp_hot.hydraulic_kPa - pt.dP_hot_meas_kPa) / max(pt.dP_hot_meas_kPa, 0.5) + pen)
            if pt.dP_cold_meas_kPa > 0:
                out.append((sim.dp_cold.hydraulic_kPa - pt.dP_cold_meas_kPa) / max(pt.dP_cold_meas_kPa, 0.5) + pen)
        return out or [0.0]

    x0 = [base_project.solver.calib_ht_scale, base_project.solver.calib_dp_scale] if has_dp else [base_project.solver.calib_ht_scale]
    bounds = ([0.35, 0.30], [2.80, 3.00]) if has_dp else ([0.35], [2.80])

    opt = least_squares(res_scale, x0=x0, bounds=bounds, xtol=1e-3, ftol=1e-3, max_nfev=35)
    ht_fit = float(opt.x[0])
    dp_fit = float(opt.x[1]) if has_dp else float(base_project.solver.calib_dp_scale)

    sims = [_eval_scale(pt, ht_fit, dp_fit) for pt in points]
    comps, q_mape, dp_mape = _build_comparisons(points, sims)
    all_valid = all(s.converged and getattr(s, "property_domain_valid", True) for s in sims)
    ok = bool(opt.success) and all_valid
    fail_notes: list[str] = []
    if not opt.success:
        fail_notes.append(f"优化器未收敛: {opt.message}")
    if not all_valid:
        fail_notes.append("部分终解未收敛或物性域越界")
    note_str = f"（{'；'.join(fail_notes)}）" if fail_notes else ""
    msg = (
        f"双倍率标定{'完成' if ok else '未通过检验'}：传热修正 = {ht_fit:.4f}，压降修正 = {dp_fit:.4f} "
        f"（Q 平均绝对误差 {q_mape:.2f}%，ΔP 平均误差 {dp_mape:.2f}%）{note_str}"
    )
    return CalibrationResult(
        success=ok, message=msg, fit_mode="scale",
        calib_ht_scale=ht_fit, calib_dp_scale=dp_fit,
        custom_C=base_project.solver.custom_C,
        custom_m=base_project.solver.custom_m,
        custom_n=base_project.solver.custom_n,
        custom_K1=base_project.solver.custom_K1,
        custom_n1=base_project.solver.custom_n1,
        base_corr_hot=base_project.solver.sp_corr_hot,
        base_corr_cold=base_project.solver.sp_corr_cold,
        Q_mape_pct=q_mape, dP_mape_pct=dp_mape, comparisons=comps,
    )


def _build_comparisons(points: list[CalibrationPoint], sims: list) -> tuple[list[CalibrationPointComparison], float, float]:
    comps: list[CalibrationPointComparison] = []
    q_errs: list[float] = []
    dp_errs: list[float] = []
    for pt, sim in zip(points, sims):
        q_err = 100.0 * (sim.Q_total_kW - pt.Q_meas_kW) / max(pt.Q_meas_kW, 0.1) if pt.Q_meas_kW > 0 else 0.0
        dph_err = 100.0 * (sim.dp_hot.hydraulic_kPa - pt.dP_hot_meas_kPa) / max(pt.dP_hot_meas_kPa, 0.1) if pt.dP_hot_meas_kPa > 0 else 0.0
        dpc_err = 100.0 * (sim.dp_cold.hydraulic_kPa - pt.dP_cold_meas_kPa) / max(pt.dP_cold_meas_kPa, 0.1) if pt.dP_cold_meas_kPa > 0 else 0.0
        if pt.Q_meas_kW > 0:
            q_errs.append(abs(q_err))
        if pt.dP_hot_meas_kPa > 0:
            dp_errs.append(abs(dph_err))
        if pt.dP_cold_meas_kPa > 0:
            dp_errs.append(abs(dpc_err))
        comps.append(CalibrationPointComparison(
            label=pt.label,
            Q_meas_kW=pt.Q_meas_kW, Q_pred_kW=sim.Q_total_kW, Q_err_pct=q_err,
            dP_hot_meas_kPa=pt.dP_hot_meas_kPa, dP_hot_pred_kPa=sim.dp_hot.hydraulic_kPa, dP_hot_err_pct=dph_err,
            dP_cold_meas_kPa=pt.dP_cold_meas_kPa, dP_cold_pred_kPa=sim.dp_cold.hydraulic_kPa, dP_cold_err_pct=dpc_err,
        ))
    q_mape = sum(q_errs) / max(len(q_errs), 1) if q_errs else 0.0
    dp_mape = sum(dp_errs) / max(len(dp_errs), 1) if dp_errs else 0.0
    return comps, q_mape, dp_mape

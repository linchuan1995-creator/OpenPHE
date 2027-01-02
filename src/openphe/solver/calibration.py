"""Experimental test-bench calibration for PHE / BPHE correlations.

Supports:
- Mode 1 ("scale"): Fit global heat-transfer scaling factor ``calib_ht_scale`` and
  friction scaling factor ``calib_dp_scale`` (compatible with all single- & two-phase correlations).
- Mode 2 ("power_law"): Fit custom single-phase power-law ``Nu = C * Re^m * Pr^n``,
  ``f_Darcy = K1 * Re^n1`` directly from test-bench data.
- Batch CSV / Excel (.xlsx) import with strict validation (no silent coercion of unknown
  units or malformed numbers) and multi-unit flow rate support.
"""

from __future__ import annotations

import copy
import csv
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import numpy as np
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
class CalibrationImportReport:
    """Structured outcome of batch CSV/Excel calibration import (P1-6)."""

    points: list[CalibrationPoint] = field(default_factory=list)
    skipped_rows: list[str] = field(default_factory=list)
    error_rows: list[str] = field(default_factory=list)
    total_rows: int = 0


@dataclass
class CalibrationPointComparison:
    label: str
    Q_meas_kW: float
    Q_pred_kW: float
    Q_err_pct: float                 # NaN when Q was not measured
    dP_hot_meas_kPa: float
    dP_hot_pred_kPa: float
    dP_hot_err_pct: float            # NaN when hot dP was not measured
    dP_cold_meas_kPa: float
    dP_cold_pred_kPa: float
    dP_cold_err_pct: float           # NaN when cold dP was not measured
    Q_measured: bool = True
    dP_hot_measured: bool = False
    dP_cold_measured: bool = False


@dataclass
class CalibrationResult:
    success: bool
    message: str
    fit_mode: str = "scale"          # "scale" | "scale_dp_split" | "scale_split" | "power_law"
    calib_ht_scale: float = 1.0
    calib_dp_scale: float = 1.0
    calib_ht_scale_hot: float = 1.0
    calib_ht_scale_cold: float = 1.0
    calib_dp_scale_hot: float = 1.0
    calib_dp_scale_cold: float = 1.0
    custom_C: float = 0.30
    custom_m: float = 0.68
    custom_n: float = 0.333
    custom_K1: float = 1.20
    custom_n1: float = -0.25
    base_corr_hot: str = ""
    base_corr_cold: str = ""
    Q_mape_pct: float = float("nan")
    dP_mape_pct: float = float("nan")
    has_Q_obs: bool = False
    has_dP_obs: bool = False
    identifiable: bool = True
    jacobian_cond: float = float("nan")
    identifiability_warnings: list[str] = field(default_factory=list)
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


_EXCLUDED_COL_TOKENS = (
    "uncertainty", "uncert", "unc", "error", "err", "pred", "predicted",
    "calc", "sim", "std", "stdev", "dev", "bias", "residual", "diff",
    "偏差", "误差", "预测", "计算", "不确定", "标准差", "残差",
)

# Case-sensitive SI prefix maps (R6-06): explicitly prevent milliwatt 'mW' -> Megawatt 'MW'
# and millipascal 'mPa' -> Megapascal 'MPa' 10^9x unit confusion.
_Q_UNIT_SCALE = {"": 1.0, "kW": 1.0, "kw": 1.0, "KW": 1.0, "Kw": 1.0, "W": 1e-3, "w": 1e-3, "MW": 1e3}
_DP_UNIT_SCALE = {
    "": 1.0,
    "kPa": 1.0, "kpa": 1.0, "KPA": 1.0, "KPa": 1.0,
    "Pa": 1e-3, "pa": 1e-3, "PA": 1e-3,
    "bar": 100.0, "BAR": 100.0, "Bar": 100.0,
    "MPa": 1000.0,
}
_T_UNIT_OFFSET = {"": 0.0, "C": 0.0, "c": 0.0, "°C": 0.0, "°c": 0.0, "℃": 0.0, "degC": 0.0, "degc": 0.0, "K": -273.15, "k": -273.15}


def _norm_header(key: str) -> str:
    return (
        str(key or "")
        .strip()
        .lower()
        .replace(" ", "")
        .replace("（", "(")
        .replace("）", ")")
        .replace("℃", "c")
        .replace("δ", "d")
        .replace("Δ".lower(), "d")
    )


def _norm_header_preserve_case(key: str) -> str:
    return (
        str(key or "")
        .strip()
        .replace(" ", "")
        .replace("（", "(")
        .replace("）", ")")
        .replace("δ", "d")
        .replace("Δ", "d")
    )


def _split_col_base_and_unit(raw_key: str, base_aliases: tuple[str, ...]) -> tuple[bool, str]:
    """Match a column name strictly against base_aliases while preserving raw unit suffix case (F04, R6-06)."""
    nk = _norm_header(raw_key)
    if any(tok in nk for tok in _EXCLUDED_COL_TOKENS):
        return False, ""

    # 1. Exact match (no suffix)
    if nk in base_aliases:
        return True, ""

    raw_clean = _norm_header_preserve_case(raw_key)
    # 2. Trailing parenthesized unit: base(unit)
    if raw_clean.endswith(")") and "(" in raw_clean:
        idx = raw_clean.rfind("(")
        base_part = _norm_header(raw_clean[:idx].rstrip("_"))
        unit_part = raw_clean[idx + 1 : -1].strip()
        if base_part in base_aliases:
            return True, unit_part

    # 3. Trailing underscore unit: base_unit (longest base alias first)
    for alias in sorted(base_aliases, key=len, reverse=True):
        if nk.startswith(alias + "_"):
            # Extract original-case suffix after the matching underscore position
            parts = raw_clean.split("_")
            for split_i in range(len(parts) - 1, 0, -1):
                if _norm_header("_".join(parts[:split_i])) == alias:
                    suffix = "_".join(parts[split_i:]).strip()
                    if suffix:
                        return True, suffix
    return False, ""


def _extract_field(
    row: dict[str, str],
    base_aliases: tuple[str, ...],
    unit_map: Optional[dict[str, float]] = None,
    *,
    field_label: str = "",
) -> tuple[bool, str, float]:
    """Find a unique non-ambiguous matching column and return (found, raw_val, scale_or_offset) (F04, R6-06)."""
    matches: list[tuple[str, str, str]] = []
    for raw_k, raw_v in row.items():
        if raw_k is None:
            continue
        ok, unit_tok = _split_col_base_and_unit(str(raw_k), base_aliases)
        if ok:
            val_s = "" if raw_v is None else str(raw_v).strip()
            matches.append((str(raw_k), unit_tok, val_s))

    non_empty = [m for m in matches if m[2] != ""]
    if len(non_empty) > 1:
        cols = ", ".join(m[0] for m in non_empty)
        raise ValueError(f"「{field_label}」存在多个冲突列 ({cols})，请移除重复列后重试")
    if not non_empty:
        return False, "", 1.0 if unit_map is not _T_UNIT_OFFSET else 0.0

    col_name, unit_tok, val_s = non_empty[0]
    if unit_map is None:
        if unit_tok:
            raise ValueError(f"列 {col_name!r} 含有无法识别的后缀 {unit_tok!r}")
        return True, val_s, 1.0

    u_raw = unit_tok.strip()
    if u_raw not in unit_map:
        allowed = ", ".join(dict.fromkeys(k for k in unit_map if k))
        raise ValueError(f"列 {col_name!r} 的单位后缀 {unit_tok!r} 不受支持（区分大小写，支持: {allowed}）")
    return True, val_s, unit_map[u_raw]


def _parse_float(val: str, default: float = 0.0) -> float:
    try:
        v = float(str(val).strip())
        return v if math.isfinite(v) else default
    except (ValueError, TypeError):
        return default


def _parse_strict_float(raw: str, field_name: str, *, required: bool, default: float = 0.0) -> float:
    """Strictly parse a finite float; reject explicit malformed/non-finite strings instead of coercing (P1-6)."""
    s = str(raw or "").strip()
    if s == "":
        if required:
            raise ValueError(f"缺少必填项「{field_name}」")
        return default
    try:
        v = float(s)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"「{field_name}」数值非法: {s!r}") from exc
    if not math.isfinite(v):
        raise ValueError(f"「{field_name}」必须为有限实数: {s!r}")
    return v


def _normalize_unit(raw: str, fallback: str, *, strict: bool = False) -> str:
    """Normalize known flow-unit aliases; when strict=True, reject unknown non-blank units (P1-6)."""
    s_raw = str(raw or "").strip()
    if not s_raw:
        return fallback
    s = s_raw.replace("m3/h", "m³/h").replace("M3/H", "m³/h").replace("l/min", "L/min")
    if s in FLOW_UNITS:
        return s
    if strict:
        raise ValueError(f"不支持的流量单位 {s_raw!r}（仅支持: {', '.join(FLOW_UNITS)}）")
    return fallback


def load_calibration_points_with_report(
    filepath: str | Path,
    default_hot_unit: str = "kg/s",
    default_cold_unit: str = "kg/s",
) -> CalibrationImportReport:
    """Load batch experimental test points with strict header matching, unit conversion, and row-level errors (P1-6, F04)."""
    fp = Path(filepath)
    raw_records: list[tuple[int, dict[str, str]]] = []

    def _check_unique_headers(hdrs: list[str]) -> None:
        seen_norm: dict[str, str] = {}
        dups: list[str] = []
        for h in hdrs:
            hs = str(h or "").strip()
            if not hs:
                continue
            hn = _norm_header(hs)
            if hn in seen_norm:
                dups.append(f"{seen_norm[hn]!r}/{hs!r}")
            else:
                seen_norm[hn] = hs
        if dups:
            raise ValueError(f"表头存在重复列 ({', '.join(dups)})，请移除重复列后重试")

    if fp.suffix.lower() in (".xlsx", ".xlsm"):
        wb = load_workbook(fp, data_only=True)
        ws = wb.active
        raw_rows = list(ws.iter_rows(values_only=True))
        if len(raw_rows) < 2:
            return CalibrationImportReport(total_rows=0)
        headers = [str(h).strip() if h is not None else "" for h in raw_rows[0]]
        _check_unique_headers(headers)
        for excel_row_no, r in enumerate(raw_rows[1:], start=2):
            if not any(v is not None and str(v).strip() != "" for v in r):
                continue
            raw_records.append((
                excel_row_no,
                {headers[i]: ("" if r[i] is None else str(r[i])) for i in range(min(len(headers), len(r))) if headers[i]},
            ))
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
        csv_rows = list(csv.reader(text.splitlines()))
        if len(csv_rows) < 2:
            return CalibrationImportReport(total_rows=0)
        headers = [str(h).strip() for h in csv_rows[0]]
        _check_unique_headers(headers)
        for csv_row_no, r in enumerate(csv_rows[1:], start=2):
            if not any(str(v).strip() != "" for v in r):
                continue
            raw_records.append((
                csv_row_no,
                {headers[i]: (str(r[i]) if i < len(r) else "") for i in range(len(headers)) if headers[i]},
            ))

    report = CalibrationImportReport(total_rows=len(raw_records))
    for seq_idx, (line_no, row) in enumerate(raw_records, start=1):
        row_errs: list[str] = []
        try:
            _, lbl_raw, _ = _extract_field(row, ("测点", "label", "point", "id", "序号", "编号"), field_label="测点")
        except ValueError as exc:
            lbl_raw = ""
            row_errs.append(str(exc))
        lbl = lbl_raw or f"P{seq_idx}"

        try:
            _, hf_raw, _ = _extract_field(row, ("热侧流量", "hot_flow", "m_hot", "热流量"), field_label="热侧流量")
            hf = _parse_strict_float(hf_raw, "热侧流量", required=True)
            if hf <= 0.0:
                row_errs.append(f"热侧流量必须 > 0（当前 {hf}）")
        except ValueError as exc:
            hf = 0.0
            row_errs.append(str(exc))

        try:
            _, cf_raw, _ = _extract_field(row, ("冷侧流量", "cold_flow", "m_cold", "冷流量"), field_label="冷侧流量")
            cf = _parse_strict_float(cf_raw, "冷侧流量", required=True)
            if cf <= 0.0:
                row_errs.append(f"冷侧流量必须 > 0（当前 {cf}）")
        except ValueError as exc:
            cf = 0.0
            row_errs.append(str(exc))

        try:
            _, hu_raw, _ = _extract_field(row, ("热侧单位", "hot_unit"), field_label="热侧单位")
            hu = _normalize_unit(hu_raw, default_hot_unit, strict=True)
        except ValueError as exc:
            hu = default_hot_unit
            row_errs.append(f"热侧单位: {exc}")

        try:
            _, cu_raw, _ = _extract_field(row, ("冷侧单位", "cold_unit"), field_label="冷侧单位")
            cu = _normalize_unit(cu_raw, default_cold_unit, strict=True)
        except ValueError as exc:
            cu = default_cold_unit
            row_errs.append(f"冷侧单位: {exc}")

        try:
            _, th_raw, th_off = _extract_field(
                row,
                ("热侧进口温度", "热侧tin", "t_hot_in", "th_in", "热进温度"),
                _T_UNIT_OFFSET,
                field_label="热侧进口温度",
            )
            th = _parse_strict_float(th_raw, "热侧进口温度", required=True) + th_off
        except ValueError as exc:
            th = 0.0
            row_errs.append(str(exc))

        try:
            _, tc_raw, tc_off = _extract_field(
                row,
                ("冷侧进口温度", "冷侧tin", "t_cold_in", "tc_in", "冷进温度"),
                _T_UNIT_OFFSET,
                field_label="冷侧进口温度",
            )
            tc = _parse_strict_float(tc_raw, "冷侧进口温度", required=True) + tc_off
        except ValueError as exc:
            tc = 0.0
            row_errs.append(str(exc))

        try:
            _, qm_raw, q_scale = _extract_field(
                row,
                ("实测换热量", "实测q", "q_meas", "q", "换热量"),
                _Q_UNIT_SCALE,
                field_label="实测换热量",
            )
            qm = _parse_strict_float(qm_raw, "实测换热量", required=False, default=0.0) * q_scale
            if qm < 0.0:
                row_errs.append(f"实测换热量不能为负（当前 {qm}）")
        except ValueError as exc:
            qm = 0.0
            row_errs.append(str(exc))

        try:
            _, dph_raw, dph_scale = _extract_field(
                row,
                ("实测热侧压降", "实测dp热", "实测dp_热", "dp_hot", "dp_hot_meas", "热压降", "热侧压降"),
                _DP_UNIT_SCALE,
                field_label="实测热侧压降",
            )
            dph = _parse_strict_float(dph_raw, "实测热侧压降", required=False, default=0.0) * dph_scale
            if dph < 0.0:
                row_errs.append(f"实测热侧压降不能为负（当前 {dph}）")
        except ValueError as exc:
            dph = 0.0
            row_errs.append(str(exc))

        try:
            _, dpc_raw, dpc_scale = _extract_field(
                row,
                ("实测冷侧压降", "实测dp冷", "实测dp_冷", "dp_cold", "dp_cold_meas", "冷压降", "冷侧压降"),
                _DP_UNIT_SCALE,
                field_label="实测冷侧压降",
            )
            dpc = _parse_strict_float(dpc_raw, "实测冷侧压降", required=False, default=0.0) * dpc_scale
            if dpc < 0.0:
                row_errs.append(f"实测冷侧压降不能为负（当前 {dpc}）")
        except ValueError as exc:
            dpc = 0.0
            row_errs.append(str(exc))

        try:
            _, notes, _ = _extract_field(row, ("备注", "notes", "remark"), field_label="备注")
        except ValueError:
            notes = ""

        if not row_errs and not (qm > 0.0 or dph > 0.0 or dpc > 0.0):
            row_errs.append("缺少有效实测目标（实测 Q、热侧 ΔP、冷侧 ΔP 至少需有一项 > 0）")

        if row_errs:
            report.error_rows.append(f"第 {line_no} 行 ({lbl}): " + "；".join(row_errs))
            continue

        report.points.append(CalibrationPoint(
            label=lbl,
            hot_flow=hf,
            hot_unit=hu,
            cold_flow=cf,
            cold_unit=cu,
            T_hot_in_C=th,
            T_cold_in_C=tc,
            Q_meas_kW=qm,
            dP_hot_meas_kPa=dph,
            dP_cold_meas_kPa=dpc,
            notes=notes,
        ))
    return report


def load_calibration_points_from_file(
    filepath: str | Path,
    default_hot_unit: str = "kg/s",
    default_cold_unit: str = "kg/s",
) -> list[CalibrationPoint]:
    """Load batch experimental test points from CSV/Excel; raises ValueError on any malformed row (P1-6)."""
    report = load_calibration_points_with_report(filepath, default_hot_unit, default_cold_unit)
    if report.error_rows:
        preview = "\n".join(report.error_rows[:8])
        more = f"\n... 另有 {len(report.error_rows) - 8} 行错误" if len(report.error_rows) > 8 else ""
        raise ValueError(f"标定数据文件存在 {len(report.error_rows)} 行格式或单位错误，已拒绝静默导入：\n{preview}{more}")
    return report.points


def _fmt_err_pct(val: float, measured: bool) -> str:
    if not measured or not math.isfinite(val):
        return "N/A"
    return f"{val:+.2f}"


def _fmt_mape_pct(val: float, has_obs: bool) -> str:
    if not has_obs or not math.isfinite(val):
        return "N/A"
    return f"{val:.2f}%"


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
                c.label,
                f"{c.Q_meas_kW:.3f}" if c.Q_measured else "N/A",
                f"{c.Q_pred_kW:.3f}",
                _fmt_err_pct(c.Q_err_pct, c.Q_measured),
                f"{c.dP_hot_meas_kPa:.3f}" if c.dP_hot_measured else "N/A",
                f"{c.dP_hot_pred_kPa:.3f}",
                _fmt_err_pct(c.dP_hot_err_pct, c.dP_hot_measured),
                f"{c.dP_cold_meas_kPa:.3f}" if c.dP_cold_measured else "N/A",
                f"{c.dP_cold_pred_kPa:.3f}",
                _fmt_err_pct(c.dP_cold_err_pct, c.dP_cold_measured),
            ])
    return out


def _validate_calibration_points(points: list[CalibrationPoint]) -> None:
    """Validate finiteness, units, and physical bounds on all CalibrationPoint inputs."""
    for idx, p in enumerate(points, start=1):
        lbl = p.label or f"P{idx}"
        for name, val in (
            ("热侧流量", p.hot_flow),
            ("冷侧流量", p.cold_flow),
            ("热侧进口温度", p.T_hot_in_C),
            ("冷侧进口温度", p.T_cold_in_C),
            ("实测换热量", p.Q_meas_kW),
            ("实测热侧压降", p.dP_hot_meas_kPa),
            ("实测冷侧压降", p.dP_cold_meas_kPa),
        ):
            if not math.isfinite(float(val)):
                raise ValueError(f"测点 {lbl} 的「{name}」不是有限实数: {val!r}")
        if p.hot_flow <= 0.0 or p.cold_flow <= 0.0:
            raise ValueError(f"测点 {lbl} 的冷热侧流量必须均大于 0")
        if p.hot_unit not in FLOW_UNITS:
            raise ValueError(f"测点 {lbl} 热侧单位不受支持: {p.hot_unit!r}")
        if p.cold_unit not in FLOW_UNITS:
            raise ValueError(f"测点 {lbl} 冷侧单位不受支持: {p.cold_unit!r}")
        if p.Q_meas_kW < 0.0 or p.dP_hot_meas_kPa < 0.0 or p.dP_cold_meas_kPa < 0.0:
            raise ValueError(f"测点 {lbl} 的实测 Q / ΔP 不能为负值")


def _jacobian_rank_info(jac: np.ndarray, n_params: int) -> tuple[int, bool, float]:
    """Compute column-normalized Jacobian rank & condition ratio for identifiability checks (P1-7)."""
    arr = np.asarray(jac, dtype=float)
    if arr.ndim != 2 or arr.shape[0] < n_params or arr.shape[1] != n_params:
        return 0, False, float("inf")
    if not np.all(np.isfinite(arr)):
        return 0, False, float("inf")
    col_norms = np.linalg.norm(arr, axis=0)
    if np.any(col_norms <= 1e-12):
        nonzero_cols = int(np.sum(col_norms > 1e-12))
        return nonzero_cols, False, float("inf")
    jac_norm = arr / col_norms
    sv = np.linalg.svd(jac_norm, compute_uv=False)
    if len(sv) < n_params or sv[0] <= 1e-12:
        return len(sv), False, float("inf")
    cond = float(sv[0] / max(sv[-1], 1e-30))
    rank = int(np.sum(sv > max(1e-8, 1e-4 * sv[0])))
    full_rank = (rank == n_params) and (sv[-1] / sv[0] >= 1e-4)
    return rank, full_rank, cond


def run_calibration(
    base_project: PHEProject,
    points: list[CalibrationPoint],
    engine: Optional[PropertyEngine] = None,
    fit_mode: str = "scale",
    cancel_check: Optional[Callable[[], bool]] = None,
) -> CalibrationResult:
    """Fit correlation parameters against experimental bench test points with strict identifiability checks (P1-7)."""
    if not points:
        return CalibrationResult(False, "请至少添加或导入 1 个实测标定点", fit_mode=fit_mode, identifiable=False)

    try:
        _validate_calibration_points(points)
    except ValueError as exc:
        return CalibrationResult(False, str(exc), fit_mode=fit_mode, identifiable=False)

    q_points = [p for p in points if p.Q_meas_kW > 0.0]
    dp_points = [p for p in points if (p.dP_hot_meas_kPa > 0.0 or p.dP_cold_meas_kPa > 0.0)]
    dp_obs_count = sum((1 if p.dP_hot_meas_kPa > 0.0 else 0) + (1 if p.dP_cold_meas_kPa > 0.0 else 0) for p in points)
    has_q = len(q_points) > 0
    has_dp = dp_obs_count > 0
    if not (has_q or has_dp):
        return CalibrationResult(
            False,
            "实测点中缺少有效的换热量 Q 或压降 ΔP（均 ≤ 0），无法执行标定拟合",
            fit_mode=fit_mode,
            identifiable=False,
        )

    eng = engine or PropertyEngine(
        mode=base_project.solver.property_backend,
        refprop_path=base_project.solver.refprop_path,
    )

    if fit_mode == "power_law":
        def _normalized_flow(point: CalibrationPoint, side: str) -> float:
            spec = getattr(base_project.operating, side)
            temperature = getattr(point, f"T_{side}_in_C")
            rho = eng.state_TP(spec.fluid_id, temperature, spec.P_in_kPa).rho
            return round(unit_to_kgs(getattr(point, side + "_flow"), getattr(point, side + "_unit"), rho), 8)

        # Count distinct flow conditions ONLY across points that actually observe the target metric (P1-7)
        if has_q:
            distinct_q_flows = {(_normalized_flow(p, "hot"), _normalized_flow(p, "cold")) for p in q_points}
            if len(q_points) < 2 or len(distinct_q_flows) < 2:
                return CalibrationResult(
                    False,
                    f"幂律传热拟合 (C, m) 欠定：仅检测到 {len(q_points)} 组有效 Q 观测（{len(distinct_q_flows)} 组不同流量），"
                    f"至少需要 2 组不同流量的有效 Q 实测点（否则请改用双倍率 scale 标定）",
                    fit_mode="power_law",
                    has_Q_obs=has_q,
                    has_dP_obs=has_dp,
                    identifiable=False,
                )
        if has_dp:
            distinct_dp_flows = {(_normalized_flow(p, "hot"), _normalized_flow(p, "cold")) for p in dp_points}
            if dp_obs_count < 2 or len(distinct_dp_flows) < 2:
                return CalibrationResult(
                    False,
                    f"幂律压降拟合 (K1, n1) 欠定：仅检测到 {dp_obs_count} 个有效 ΔP 观测（{len(distinct_dp_flows)} 组不同流量），"
                    f"至少需要 2 组不同流量的有效 ΔP 实测点（否则请改用双倍率 scale 标定）",
                    fit_mode="power_law",
                    has_Q_obs=has_q,
                    has_dP_obs=has_dp,
                    identifiable=False,
                )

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
            proj.solver.calib_ht_scale_hot = 1.0
            proj.solver.calib_ht_scale_cold = 1.0
            proj.solver.calib_dp_scale_hot = 1.0
            proj.solver.calib_dp_scale_cold = 1.0
            proj.solver.custom_C = C
            proj.solver.custom_m = m
            proj.solver.custom_K1 = K1
            proj.solver.custom_n1 = n1
            proj.solver.n_segments = min(20, max(14, proj.solver.n_segments))
            return solve_project(proj, eng, cancel_check=cancel_check, verify_mesh=False)

        # Build parameter vector containing ONLY parameters constrained by actual measurements (P1-7)
        x0: list[float] = []
        lb: list[float] = []
        ub: list[float] = []
        if has_q:
            x0.extend([float(base_project.solver.custom_C), float(base_project.solver.custom_m)])
            lb.extend([0.05, 0.35])
            ub.extend([2.50, 0.95])
        if has_dp:
            x0.extend([float(base_project.solver.custom_K1), float(base_project.solver.custom_n1)])
            lb.extend([0.15, -0.85])
            ub.extend([25.0, -0.02])
        x0 = [min(max(v, lo + 1e-6), hi - 1e-6) for v, lo, hi in zip(x0, lb, ub)]

        def _unpack_pl(params) -> tuple[float, float, float, float]:
            idx = 0
            if has_q:
                c_v, m_v = float(params[idx]), float(params[idx + 1])
                idx += 2
            else:
                c_v, m_v = float(base_project.solver.custom_C), float(base_project.solver.custom_m)
            if has_dp:
                k1_v, n1_v = float(params[idx]), float(params[idx + 1])
            else:
                k1_v, n1_v = float(base_project.solver.custom_K1), float(base_project.solver.custom_n1)
            return c_v, m_v, k1_v, n1_v

        def res_pl(params):
            C, m, K1, n1 = _unpack_pl(params)
            out: list[float] = []
            for pt in points:
                if not (pt.Q_meas_kW > 0 or pt.dP_hot_meas_kPa > 0 or pt.dP_cold_meas_kPa > 0):
                    continue
                sim = _eval_pl(pt, C, m, K1, n1)
                pen = 0.0 if (sim.converged and getattr(sim, "property_domain_valid", True)) else 2.0
                if pt.Q_meas_kW > 0:
                    out.append((sim.Q_total_kW - pt.Q_meas_kW) / max(pt.Q_meas_kW, 0.1) + pen)
                if pt.dP_hot_meas_kPa > 0:
                    out.append((sim.dp_hot.hydraulic_kPa - pt.dP_hot_meas_kPa) / max(pt.dP_hot_meas_kPa, 0.5) + pen)
                if pt.dP_cold_meas_kPa > 0:
                    out.append((sim.dp_cold.hydraulic_kPa - pt.dP_cold_meas_kPa) / max(pt.dP_cold_meas_kPa, 0.5) + pen)
            return out

        opt = least_squares(res_pl, x0=x0, bounds=(lb, ub), xtol=1e-3, ftol=1e-3, max_nfev=45)
        C_fit, m_fit, K1_fit, n1_fit = _unpack_pl(opt.x)

        sims = [_eval_pl(pt, C_fit, m_fit, K1_fit, n1_fit) for pt in points]
        comps, q_mape, dp_mape = _build_comparisons(points, sims)
        all_valid = all(s.converged and getattr(s, "property_domain_valid", True) for s in sims)
        rank, full_rank, cond = _jacobian_rank_info(opt.jac, len(x0))

        notes: list[str] = []
        if has_q and (C_fit <= 0.055 or C_fit >= 2.45 or m_fit <= 0.36 or m_fit >= 0.94):
            notes.append("拟合参数触及搜索边界，建议补充宽流速范围测点")
        if not full_rank:
            notes.append(f"雅可比矩阵欠定/秩不足（rank={rank}/{len(x0)}），禁止固化标定")
        if not opt.success:
            notes.append(f"优化器未完全收敛: {opt.message}")
        if not all_valid:
            notes.append("部分终解工况未收敛或物性域越界，禁止发布标定")
        ok = bool(opt.success) and all_valid and full_rank
        note_str = f"（{'；'.join(notes)}）" if notes else ""
        msg = (
            f"幂律标定{'完成' if ok else '未通过检验'}：C={C_fit:.4f}, m={m_fit:.3f}, K1={K1_fit:.3f}, n1={n1_fit:.3f} "
            f"（Q 平均绝对误差 {_fmt_mape_pct(q_mape, has_q)}，ΔP 平均误差 {_fmt_mape_pct(dp_mape, has_dp)}）{note_str}"
        )
        return CalibrationResult(
            success=ok,
            message=msg,
            fit_mode="power_law",
            calib_ht_scale=1.0,
            calib_dp_scale=1.0,
            custom_C=C_fit,
            custom_m=m_fit,
            custom_n=base_project.solver.custom_n,
            custom_K1=K1_fit,
            custom_n1=n1_fit,
            Q_mape_pct=q_mape,
            dP_mape_pct=dp_mape,
            has_Q_obs=has_q,
            has_dP_obs=has_dp,
            identifiable=full_rank,
            jacobian_cond=cond,
            identifiability_warnings=[n for n in notes if "欠定" in n or "辨识" in n],
            comparisons=comps,
        )

    if fit_mode in ("scale_dp_split", "scale_split"):
        has_dp_hot = any(p.dP_hot_meas_kPa > 0.0 for p in points)
        has_dp_cold = any(p.dP_cold_meas_kPa > 0.0 for p in points)
        split_ht = (fit_mode == "scale_split")
        id_warnings: list[str] = []

        if split_ht and has_q:
            # Physical identifiability pre-check: overall Q alone only constrains 1/U = 1/(ah*hh) + Rw + 1/(ac*hc).
            # Without wall-temperature measurements or wide hot/cold flow-ratio variation (Wilson-plot separation),
            # hot-side and cold-side h multipliers are collinear and cannot be uniquely identified.
            def _mass_flow_side(point: CalibrationPoint, side: str) -> float:
                spec = getattr(base_project.operating, side)
                temp = getattr(point, f"T_{side}_in_C")
                try:
                    rho = eng.state_TP(spec.fluid_id, temp, spec.P_in_kPa).rho
                except Exception:
                    rho = 1000.0
                return max(unit_to_kgs(getattr(point, side + "_flow"), getattr(point, side + "_unit"), rho), 1e-9)

            ratios = [_mass_flow_side(p, "hot") / _mass_flow_side(p, "cold") for p in q_points]
            ratio_spread = (max(ratios) / min(ratios)) if ratios else 1.0
            if len(q_points) < 2 or ratio_spread < 1.35:
                warn = (
                    f"仅有整机 Q 观测（有效 Q 测点 {len(q_points)} 组，冷热流比跨度 {ratio_spread:.2f} < 1.35），"
                    "缺少单侧壁温或充分冷热流比变化（Wilson-plot 分离），无法唯一辨识冷热两侧各自换热倍率，禁止固化双侧传热倍率；"
                    "请改用「分侧压降+全局传热 (scale_dp_split)」或补充宽流比实测点"
                )
                return CalibrationResult(
                    False,
                    warn,
                    fit_mode="scale_split",
                    has_Q_obs=has_q,
                    has_dP_obs=has_dp,
                    identifiable=False,
                    jacobian_cond=float("inf"),
                    identifiability_warnings=[warn],
                )

        def _eval_split(pt: CalibrationPoint, ht_g: float, ht_h: float, ht_c: float, dp_h: float, dp_c: float):
            if cancel_check is not None and cancel_check():
                raise InterruptedError("标定计算已取消")
            proj = copy.deepcopy(base_project)
            proj.operating.hot.flow_value = pt.hot_flow
            proj.operating.hot.flow_unit = pt.hot_unit
            proj.operating.hot.T_in_C = pt.T_hot_in_C
            proj.operating.cold.flow_value = pt.cold_flow
            proj.operating.cold.flow_unit = pt.cold_unit
            proj.operating.cold.T_in_C = pt.T_cold_in_C
            proj.solver.calib_ht_scale = ht_g
            proj.solver.calib_dp_scale = 1.0
            proj.solver.calib_ht_scale_hot = ht_h
            proj.solver.calib_ht_scale_cold = ht_c
            proj.solver.calib_dp_scale_hot = dp_h
            proj.solver.calib_dp_scale_cold = dp_c
            proj.solver.n_segments = min(22, max(16, proj.solver.n_segments))
            return solve_project(proj, eng, cancel_check=cancel_check, verify_mesh=False)

        x0_sp: list[float] = []
        lb_sp: list[float] = []
        ub_sp: list[float] = []
        active_names: list[str] = []
        if has_q:
            if split_ht:
                x0_sp.extend([float(base_project.solver.calib_ht_scale_hot), float(base_project.solver.calib_ht_scale_cold)])
                lb_sp.extend([0.35, 0.35])
                ub_sp.extend([2.80, 2.80])
                active_names.extend(["ht_hot", "ht_cold"])
            else:
                x0_sp.append(float(base_project.solver.calib_ht_scale))
                lb_sp.append(0.35)
                ub_sp.append(2.80)
                active_names.append("ht_global")
        if has_dp_hot:
            x0_sp.append(float(base_project.solver.calib_dp_scale_hot))
            lb_sp.append(0.30)
            ub_sp.append(3.00)
            active_names.append("dp_hot")
        if has_dp_cold:
            x0_sp.append(float(base_project.solver.calib_dp_scale_cold))
            lb_sp.append(0.30)
            ub_sp.append(3.00)
            active_names.append("dp_cold")
        x0_sp = [min(max(v, lo + 1e-6), hi - 1e-6) for v, lo, hi in zip(x0_sp, lb_sp, ub_sp)]

        def _unpack_split(params) -> tuple[float, float, float, float, float]:
            vals = dict(zip(active_names, (float(v) for v in params)))
            ht_g = vals.get("ht_global", 1.0 if split_ht else float(base_project.solver.calib_ht_scale))
            ht_h = vals.get("ht_hot", 1.0 if not split_ht else float(base_project.solver.calib_ht_scale_hot))
            ht_c = vals.get("ht_cold", 1.0 if not split_ht else float(base_project.solver.calib_ht_scale_cold))
            dp_h = vals.get("dp_hot", float(base_project.solver.calib_dp_scale_hot))
            dp_c = vals.get("dp_cold", float(base_project.solver.calib_dp_scale_cold))
            return ht_g, ht_h, ht_c, dp_h, dp_c

        def res_split(params):
            ht_g, ht_h, ht_c, dp_h, dp_c = _unpack_split(params)
            out: list[float] = []
            for pt in points:
                if not (pt.Q_meas_kW > 0 or pt.dP_hot_meas_kPa > 0 or pt.dP_cold_meas_kPa > 0):
                    continue
                sim = _eval_split(pt, ht_g, ht_h, ht_c, dp_h, dp_c)
                pen = 0.0 if (sim.converged and getattr(sim, "property_domain_valid", True)) else 2.0
                if pt.Q_meas_kW > 0:
                    out.append((sim.Q_total_kW - pt.Q_meas_kW) / max(pt.Q_meas_kW, 0.1) + pen)
                if pt.dP_hot_meas_kPa > 0:
                    out.append((sim.dp_hot.hydraulic_kPa - pt.dP_hot_meas_kPa) / max(pt.dP_hot_meas_kPa, 0.5) + pen)
                if pt.dP_cold_meas_kPa > 0:
                    out.append((sim.dp_cold.hydraulic_kPa - pt.dP_cold_meas_kPa) / max(pt.dP_cold_meas_kPa, 0.5) + pen)
            return out

        opt = least_squares(res_split, x0=x0_sp, bounds=(lb_sp, ub_sp), xtol=1e-3, ftol=1e-3, max_nfev=45)
        ht_g_fit, ht_h_fit, ht_c_fit, dp_h_fit, dp_c_fit = _unpack_split(opt.x)
        sims = [_eval_split(pt, ht_g_fit, ht_h_fit, ht_c_fit, dp_h_fit, dp_c_fit) for pt in points]
        comps, q_mape, dp_mape = _build_comparisons(points, sims)
        all_valid = all(s.converged and getattr(s, "property_domain_valid", True) for s in sims)
        rank, full_rank, cond = _jacobian_rank_info(opt.jac, len(x0_sp))

        # Tight condition-number check for split heat-transfer identifiability
        ht_cond_ok = True
        if split_ht and has_q and (not math.isfinite(cond) or cond > 40.0):
            ht_cond_ok = False
            id_warnings.append(
                f"冷热双侧传热倍率雅可比条件数过高（cond={cond:.1f} > 40），两侧 h 强共线、无法唯一辨识，禁止固化"
            )
        if not full_rank:
            id_warnings.append(f"雅可比矩阵欠定/秩不足（rank={rank}/{len(x0_sp)}），禁止固化标定")
        identifiable_ok = full_rank and ht_cond_ok

        fail_notes: list[str] = list(id_warnings)
        if not has_q:
            fail_notes.append("无有效 Q 观测，传热倍率保持原值未拟合")
        if not has_dp_hot:
            fail_notes.append("无有效热侧 ΔP 观测，热侧压降倍率保持原值")
        if not has_dp_cold:
            fail_notes.append("无有效冷侧 ΔP 观测，冷侧压降倍率保持原值")
        if not opt.success:
            fail_notes.append(f"优化器未收敛: {opt.message}")
        if not all_valid:
            fail_notes.append("部分终解未收敛或物性域越界")

        ok = bool(opt.success) and all_valid and identifiable_ok
        note_str = f"（{'；'.join(fail_notes)}）" if fail_notes else ""
        mode_cn = "冷热分侧四倍率标定" if split_ht else "分侧压降+全局传热标定"
        ht_desc = (
            f"传热热/冷 = {ht_h_fit:.4f}/{ht_c_fit:.4f}" if split_ht
            else f"全局传热 = {ht_g_fit:.4f}"
        )
        msg = (
            f"{mode_cn}{'完成' if ok else '未通过检验'}：{ht_desc}，"
            f"压降热/冷 = {dp_h_fit:.4f}/{dp_c_fit:.4f} "
            f"（Q 平均绝对误差 {_fmt_mape_pct(q_mape, has_q)}，ΔP 平均误差 {_fmt_mape_pct(dp_mape, has_dp)}，cond={cond:.1f}）{note_str}"
        )
        return CalibrationResult(
            success=ok,
            message=msg,
            fit_mode=fit_mode,
            calib_ht_scale=ht_g_fit,
            calib_dp_scale=1.0,
            calib_ht_scale_hot=ht_h_fit,
            calib_ht_scale_cold=ht_c_fit,
            calib_dp_scale_hot=dp_h_fit,
            calib_dp_scale_cold=dp_c_fit,
            custom_C=base_project.solver.custom_C,
            custom_m=base_project.solver.custom_m,
            custom_n=base_project.solver.custom_n,
            custom_K1=base_project.solver.custom_K1,
            custom_n1=base_project.solver.custom_n1,
            base_corr_hot=base_project.solver.sp_corr_hot,
            base_corr_cold=base_project.solver.sp_corr_cold,
            Q_mape_pct=q_mape,
            dP_mape_pct=dp_mape,
            has_Q_obs=has_q,
            has_dP_obs=has_dp,
            identifiable=identifiable_ok,
            jacobian_cond=cond,
            identifiability_warnings=id_warnings,
            comparisons=comps,
        )

    # Default "scale" mode: optimize ONLY parameters with actual observations (P1-7)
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
        proj.solver.calib_ht_scale_hot = 1.0
        proj.solver.calib_ht_scale_cold = 1.0
        proj.solver.calib_dp_scale_hot = 1.0
        proj.solver.calib_dp_scale_cold = 1.0
        proj.solver.n_segments = min(22, max(16, proj.solver.n_segments))
        return solve_project(proj, eng, cancel_check=cancel_check, verify_mesh=False)

    x0_s: list[float] = []
    lb_s: list[float] = []
    ub_s: list[float] = []
    if has_q:
        x0_s.append(float(base_project.solver.calib_ht_scale))
        lb_s.append(0.35)
        ub_s.append(2.80)
    if has_dp:
        x0_s.append(float(base_project.solver.calib_dp_scale))
        lb_s.append(0.30)
        ub_s.append(3.00)
    x0_s = [min(max(v, lo + 1e-6), hi - 1e-6) for v, lo, hi in zip(x0_s, lb_s, ub_s)]

    def _unpack_scale(params) -> tuple[float, float]:
        idx = 0
        if has_q:
            ht_v = float(params[idx])
            idx += 1
        else:
            ht_v = float(base_project.solver.calib_ht_scale)
        if has_dp:
            dp_v = float(params[idx])
        else:
            dp_v = float(base_project.solver.calib_dp_scale)
        return ht_v, dp_v

    def res_scale(params):
        ht_s, dp_s = _unpack_scale(params)
        out: list[float] = []
        for pt in points:
            if not (pt.Q_meas_kW > 0 or pt.dP_hot_meas_kPa > 0 or pt.dP_cold_meas_kPa > 0):
                continue
            sim = _eval_scale(pt, ht_s, dp_s)
            pen = 0.0 if (sim.converged and getattr(sim, "property_domain_valid", True)) else 2.0
            if pt.Q_meas_kW > 0:
                out.append((sim.Q_total_kW - pt.Q_meas_kW) / max(pt.Q_meas_kW, 0.1) + pen)
            if pt.dP_hot_meas_kPa > 0:
                out.append((sim.dp_hot.hydraulic_kPa - pt.dP_hot_meas_kPa) / max(pt.dP_hot_meas_kPa, 0.5) + pen)
            if pt.dP_cold_meas_kPa > 0:
                out.append((sim.dp_cold.hydraulic_kPa - pt.dP_cold_meas_kPa) / max(pt.dP_cold_meas_kPa, 0.5) + pen)
        return out

    opt = least_squares(res_scale, x0=x0_s, bounds=(lb_s, ub_s), xtol=1e-3, ftol=1e-3, max_nfev=35)
    ht_fit, dp_fit = _unpack_scale(opt.x)

    sims = [_eval_scale(pt, ht_fit, dp_fit) for pt in points]
    comps, q_mape, dp_mape = _build_comparisons(points, sims)
    all_valid = all(s.converged and getattr(s, "property_domain_valid", True) for s in sims)
    rank, full_rank, cond = _jacobian_rank_info(opt.jac, len(x0_s))

    ok = bool(opt.success) and all_valid and full_rank
    fail_notes: list[str] = []
    if not has_q:
        fail_notes.append("无有效 Q 观测，传热倍率保持原值未拟合")
    if not has_dp:
        fail_notes.append("无有效 ΔP 观测，压降倍率保持原值未拟合")
    if not full_rank:
        fail_notes.append(f"雅可比矩阵欠定/秩不足（rank={rank}/{len(x0_s)}），禁止固化标定")
    if not opt.success:
        fail_notes.append(f"优化器未收敛: {opt.message}")
    if not all_valid:
        fail_notes.append("部分终解未收敛或物性域越界")
    note_str = f"（{'；'.join(fail_notes)}）" if fail_notes else ""
    msg = (
        f"双倍率标定{'完成' if ok else '未通过检验'}：传热修正 = {ht_fit:.4f}，压降修正 = {dp_fit:.4f} "
        f"（Q 平均绝对误差 {_fmt_mape_pct(q_mape, has_q)}，ΔP 平均误差 {_fmt_mape_pct(dp_mape, has_dp)}）{note_str}"
    )
    return CalibrationResult(
        success=ok,
        message=msg,
        fit_mode="scale",
        calib_ht_scale=ht_fit,
        calib_dp_scale=dp_fit,
        custom_C=base_project.solver.custom_C,
        custom_m=base_project.solver.custom_m,
        custom_n=base_project.solver.custom_n,
        custom_K1=base_project.solver.custom_K1,
        custom_n1=base_project.solver.custom_n1,
        base_corr_hot=base_project.solver.sp_corr_hot,
        base_corr_cold=base_project.solver.sp_corr_cold,
        Q_mape_pct=q_mape,
        dP_mape_pct=dp_mape,
        has_Q_obs=has_q,
        has_dP_obs=has_dp,
        identifiable=full_rank,
        jacobian_cond=cond,
        identifiability_warnings=[n for n in fail_notes if "欠定" in n],
        comparisons=comps,
    )


def _build_comparisons(points: list[CalibrationPoint], sims: list) -> tuple[list[CalibrationPointComparison], float, float]:
    comps: list[CalibrationPointComparison] = []
    q_errs: list[float] = []
    dp_errs: list[float] = []
    for pt, sim in zip(points, sims):
        q_meas = pt.Q_meas_kW > 0.0
        dph_meas = pt.dP_hot_meas_kPa > 0.0
        dpc_meas = pt.dP_cold_meas_kPa > 0.0
        q_err = 100.0 * (sim.Q_total_kW - pt.Q_meas_kW) / max(pt.Q_meas_kW, 0.1) if q_meas else float("nan")
        dph_err = 100.0 * (sim.dp_hot.hydraulic_kPa - pt.dP_hot_meas_kPa) / max(pt.dP_hot_meas_kPa, 0.1) if dph_meas else float("nan")
        dpc_err = 100.0 * (sim.dp_cold.hydraulic_kPa - pt.dP_cold_meas_kPa) / max(pt.dP_cold_meas_kPa, 0.1) if dpc_meas else float("nan")
        if q_meas:
            q_errs.append(abs(q_err))
        if dph_meas:
            dp_errs.append(abs(dph_err))
        if dpc_meas:
            dp_errs.append(abs(dpc_err))
        comps.append(CalibrationPointComparison(
            label=pt.label,
            Q_meas_kW=pt.Q_meas_kW,
            Q_pred_kW=sim.Q_total_kW,
            Q_err_pct=q_err,
            dP_hot_meas_kPa=pt.dP_hot_meas_kPa,
            dP_hot_pred_kPa=sim.dp_hot.hydraulic_kPa,
            dP_hot_err_pct=dph_err,
            dP_cold_meas_kPa=pt.dP_cold_meas_kPa,
            dP_cold_pred_kPa=sim.dp_cold.hydraulic_kPa,
            dP_cold_err_pct=dpc_err,
            Q_measured=q_meas,
            dP_hot_measured=dph_meas,
            dP_cold_measured=dpc_meas,
        ))
    q_mape = sum(q_errs) / len(q_errs) if q_errs else float("nan")
    dp_mape = sum(dp_errs) / len(dp_errs) if dp_errs else float("nan")
    return comps, q_mape, dp_mape

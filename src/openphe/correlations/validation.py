"""Open-literature experimental (h, dP) benchmark validation engine for OpenPHE.

Evaluates every built-in single-phase, evaporation, condensation, and two-phase
pressure-drop correlation against reference datasets with unverified point-level provenance
(Muley & Manglik 1999, Focke et al. 1985, Dović et al. 2009, Longo et al. 2007-2015,
Han-Lee-Kim 2003, Yan & Lin 1999, Yan-Lio-Lin 1999) and computes auditable:
  - Sample size N
  - MAPE (%) = mean(|pred - exp| / exp) * 100
  - Bias / MPE (%) = mean((pred - exp) / exp) * 100
  - Hit rate within ±20% and ±30%
  - Applicability range & literature provenance

Runs cleanly on CoolProp-only or NIST REFPROP + CoolProp backends, and supports
importing external user CSV experimental datasets for parity verification.
"""

from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
import csv
import io
import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..models.plate import PlateGeometry
from ..models.project import SolverSettings
from ..properties.backend import PropertyEngine
from .geometry import (_ORIGINAL_BASES, basis_label, geometry_basis, diameter_mm,
                       projected_to_plate, resolved_basis)
from .single_phase import eval_single_phase
from .two_phase import (
    surface_tension_issue,
    CONDENSATION_CORRELATIONS,
    eval_condensation,
    eval_evaporation,
    eval_two_phase_dp_gradient,
    two_phase_dp_for_regime,
)


EVIDENCE_GROUPS: dict[str, str] = {
    "A": "A组-原始实验数据",
    "B": "B组-可复核读图数据",
    "C": "C组-商业软件对标",
    "D": "D组-历史回归算例",
}

USAGE_ROLES: dict[str, str] = {
    "validation": "独立验证",
    "calibration": "参数校准",
    "regression": "回归对照",
}


def normalize_evidence_group(raw: Any, default: str = "D") -> str:
    val = str(raw or "").strip().upper()
    if not val:
        return default
    if val not in EVIDENCE_GROUPS:
        raise ValueError(f"无效的证据分组 evidence_group={raw!r}，仅支持 A / B / C / D")
    return val


def normalize_usage_role(raw: Any, default: str = "regression") -> str:
    val = str(raw or "").strip().lower()
    if not val:
        return default
    if val not in USAGE_ROLES:
        raise ValueError(f"无效的样本用途 usage_role={raw!r}，仅支持 validation / calibration / regression")
    return val


def validate_calibration_validation_split(
    calibration_ids: set[str] | list[str] | tuple[str, ...],
    validation_ids: set[str] | list[str] | tuple[str, ...],
) -> None:
    """Enforce strict separation between calibration and independent validation samples."""
    cal = {str(x).strip() for x in calibration_ids if str(x).strip()}
    val = {str(x).strip() for x in validation_ids if str(x).strip()}
    overlap = sorted(cal & val)
    if overlap:
        sample_str = ", ".join(overlap[:8])
        more = f" 等共 {len(overlap)} 项" if len(overlap) > 8 else ""
        raise ValueError(
            f"校准集与独立验证集禁止共用样本（检测到重叠 ID: {sample_str}{more}）"
        )


@dataclass
class BenchmarkPointResult:
    """Single predicted-vs-experimental comparison record."""

    point_id: str
    dataset_id: str
    regime: str
    fluid: str
    corr_id: str
    metric: str                 # "Nu" | "f_darcy" | "h_W_m2K" | "dP_fric_kPa"
    exp_val: float
    pred_val: float
    err_pct: float              # signed: (pred - exp) / exp * 100
    citation: str = ""
    geometry_note: str = ""
    quality: float | None = None
    evidence_group: str = "D"   # "A" | "B" | "C" | "D"
    usage_role: str = "regression"  # "validation" | "calibration" | "regression"
    figure_or_table: str = ""
    raw_x: str = ""
    raw_y: str = ""
    units: str = ""
    area_basis: str = "unknown"
    dp_tap_location: str = ""
    exp_uncertainty_pct: float | None = None


@dataclass
class CorrelationValidationStats:
    """Aggregated experimental verification statistics for one correlation."""

    corr_id: str
    category: str               # "single_phase_htc" | "single_phase_dp" | "evaporation" | "condensation" | "two_phase_dp"
    category_cn: str
    display_name: str
    n_points: int
    mape_pct: float | None
    bias_pct: float | None
    within_20_pct: float | None
    within_30_pct: float | None
    applicability_range: str
    validated_fluids: str
    dataset_sources: str
    published_benchmark_note: str
    status_badge: str = "未验证"
    point_results: list[BenchmarkPointResult] = field(default_factory=list)
    source_kind: str = "unknown"
    verification_status: str = "unverified"
    eligible_for_accuracy_claim: bool = False
    max_abs_err_pct: float | None = None
    evidence_group: str = "D"
    usage_role: str = "regression"

    def rounded_metrics(self) -> tuple[float | None, ...]:
        values = self.mape_pct, self.bias_pct, self.within_20_pct, self.within_30_pct
        return tuple(None if x is None else round(x, n) for x, n in zip(values, (2, 2, 1, 1)))

    @property
    def compact_summary(self) -> str:
        if self.n_points <= 0:
            return f"{self.display_name}: 无样本，未验证"
        max_s = f", Max|e|={self.max_abs_err_pct:.1f}%" if self.max_abs_err_pct is not None else ""
        return (
            f"{self.display_name}（{self.status_badge}）: N={self.n_points}, MAPE={self.mape_pct:.1f}%, "
            f"Bias={self.bias_pct:+.1f}%{max_s}, ±30%命中={self.within_30_pct:.0f}% | 适用: {self.applicability_range}"
        )


CORRELATION_METADATA: dict[str, dict[str, str]] = {
    "Martin1996": {
        "name": "Martin (1996) / VDI N6",
        "range": "β=15°~78°, Re=10~10⁴, Pr=0.7~500",
        "published": "VDI N6 示例已独立复算；非工程精度保证",
    },
    "Martin1996Smooth": {
        "name": "Martin 连续过渡（工程修正）",
        "range": "沿用 Martin 几何，局部 Re 1800–2200 平滑",
        "published": "OpenPHE 数值处理，区间未经实验标定",
    },
    "Dovic2009": {
        "name": "Dović, Palm & Švaić (2009)",
        "range": "原文对照 β=15°~67°, Re=2~10⁴, b/λ=0.26~0.40",
        "published": "原式 (2–30) 核验；数学外推及实际精度仍需独立验证",
    },
    "Wanniarachchi1995": {
        "name": "Wanniarachchi et al. (1995)",
        "range": "β=20°~65°, Re=1~10⁴, 高黏/过渡区平滑",
        "published": "ASHRAE 手册转录式已核对，原会议论文待核验",
    },
    "MuleyManglik1999": {
        "name": "Muley & Manglik (1999)",
        "range": "项目对照范围 β=30°~60°, Φ=1.0~1.5, Re≥1000",
        "published": "Nu Eq.18 对照独立 Eq.16；摩擦指数原图待复核",
    },
    "Kumar1984": {
        "name": "Kumar (1984)",
        "range": "β=30°~65°, Re=10~10⁴ (Kakaç Table 10.6)",
        "published": "分段表、角度定义待原文逐项核验",
    },
    "ChisholmWanniarachchi1992": {
        "name": "Chisholm & Wanniarachchi (1992)",
        "range": "β=30°~65°, Re=10³~10⁴",
        "published": "原式未完全核验，不建议作为唯一选型依据",
    },
    "CustomPowerLaw": {
        "name": "自定义幂律 (CustomPowerLaw)",
        "range": "取决于用户台架实测标定工况范围",
        "published": "用户自定义/需台架标定验证",
    },
    "Amalfi2016": {
        "name": "Amalfi, Vakili-Farahani & Thome (2016)",
        "range": "表 4 宏观 Bd 4.33~78.9，表 5 微观 Bd 1.89~3.76，分式切换 Bd=4。合并数据库 G=5.5~610 kg/(m²·s)，不代表各分支均覆盖",
        "published": "全球 1,903 点实验库原文献 MAE=22.1%",
    },
    "Longo2015": {
        "name": "Longo, Mancin, Righetti & Zilio (2015)",
        "range": "β=45°~70° BPHE, G=10~50, q=4~30 kW/m²",
        "published": "R1234ze(E) 论文偏差 7.2%（2016，DOI 10.1016/j.ijrefrig.2016.04.002），非本程序验证结果",
    },
    "HanLeeKim2003": {
        "name": "Han, Lee & Kim (2003) 蒸发",
        "range": "R410A/R22，G=13~34，x=0.15~0.9，q=2.5~8.5 kW/m²，蒸发温度 5~15°C",
        "published": "原实验角 20°、35°、45°。程序按水平轴解释，二次文献转录待核，软板外推属程序适配",
    },
    "Huang2012": {
        "name": "Huang, Sheer & Bailey-McEwan (2012)",
        "range": "R134a/R507A 工业板换过量供液/池沸腾主导，干式蒸发需复核",
        "published": "作者学位论文 Eq.7.2 及附录 G 单点对照；不是全面精度验证",
    },
    "LongoCond2015": {
        "name": "Longo, Righetti & Zilio (2015) 冷凝",
        "range": "β=45°~70° BPHE, Re_eq=200~8000",
        "published": "原文献 BPHE 冷凝库 MAPE<16%",
    },
    "HanLeeKimCond2003Core": {
        "name": "Han 2003 冷凝式 20–22 对照",
        "range": "主流轴 45°~70°，含范围外对照点，仅诊断",
        "published": "不含工程下限，按主流轴角代入式中余角项",
    },
    "YanLioLin1999Core": {
        "name": "Yan 1999 冷凝固定板型对照",
        "range": "参考 R134a、60°，含范围外对照点，仅诊断",
        "published": "按公开转录，未加入角度因子和工程下限",
    },
    "HanLeeKimCond2003": {
        "name": "Han, Lee & Kim (2003) 冷凝",
        "range": "β=45°~70° (主流轴), G=14~34, x=0.2~0.85",
        "published": "兼容工程版，含旧角度处理与额外下限",
    },
    "Shah2016": {
        "name": "Shah (1979) 圆管模型·板换适配",
        "range": "通用管/板换液膜冷凝倍增, p_r=0.01~0.8",
        "published": "1979 倍增法适配板换，不是2016原式",
    },
    "YanLioLin1999": {
        "name": "Yan, Lio & Lin (1999) 冷凝",
        "range": "β=60° BPHE, G=60~120 kg/(m²s), R134a",
        "published": "特定板型 R134a 实验；角度因子为程序适配",
    },
    "Friedel1979": {
        "name": "Friedel (1979) 两相摩擦倍增",
        "range": "通用两相流 μ_l/μ_g<1000, x=0~1",
        "published": "圆管倍增关联式的板换适配，依赖所选单相摩擦因子",
    },
    "MSH1986": {
        "name": "Müller-Steinhagen & Heck (1986)",
        "range": "全干度 x=0~1 平滑插值, 宽工质范围",
        "published": "圆管模型板换适配，宽干度对照；实际精度待核验",
    },
    "Amalfi2016DP": {
        "name": "Amalfi et al. (2016) 板换两相压降（待验证）",
        "range": "表 3 沸腾摩擦 Bd 2.40~49.1，β*=0.429~0.929（已按原文 Fanning→Darcy f_D=4f_F 换算；在开放基准库存在显著偏差，工程选型请以 Friedel1979/MSH1986 复核）",
        "published": "原文献 MAE=21.5%（当前开放基准库尚待复核，仅作对照参考）",
    },
    "LockhartMartinelli": {
        "name": "Lockhart-Martinelli (Chisholm C=8)",
        "range": "紧凑流道/BPHE 低至中流速两相压降",
        "published": "气液按各自质量流速重算板片摩擦，C=8 为工程假设",
    },
    "Homogeneous": {
        "name": "均相流模型 (Homogeneous)",
        "range": "高压力/低气液密度比快速参考",
        "published": "密度、黏度均取质量分数加权调和平均，按所选板片摩擦式重算",
    },
}


def default_benchmark_json_path() -> Path:
    """Locate bundled ``data/experimental_benchmarks.json`` across dev & PyInstaller builds."""
    candidates: list[Path] = [Path(__file__).resolve().parents[1] / "data" / "experimental_benchmarks.json"]
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(Path(meipass) / "data" / "experimental_benchmarks.json")
        candidates.append(Path(sys.executable).resolve().parent / "data" / "experimental_benchmarks.json")
    candidates.append(Path(__file__).resolve().parents[3] / "data" / "experimental_benchmarks.json")
    candidates.append(Path.cwd() / "data" / "experimental_benchmarks.json")
    for p in candidates:
        if p.is_file():
            return p
    return candidates[0]


def load_benchmark_datasets(filepath: Optional[str | Path] = None) -> list[dict[str, Any]]:
    """Load structured experimental benchmark datasets from JSON."""
    fp = Path(filepath) if filepath is not None else default_benchmark_json_path()
    data = json.loads(fp.read_text(encoding="utf-8"))
    kind = "builtin" if filepath is None else "user"
    return [dict(ds, source_kind=kind) for ds in data.get("datasets", [])]


def load_custom_benchmark_csv(filepath: str | Path) -> list[dict[str, Any]]:
    """Strict, atomic import. Column names follow the legacy case-insensitive schema.

    No conversion of units. Optional missing observations are omitted, never imputed.
    """
    fp = Path(filepath)
    raw = fp.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            stream = io.StringIO(raw.decode(encoding), newline="")
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("无法识别 CSV 编码，请使用 UTF-8 或 GBK")

    reader = csv.reader(stream, strict=True)
    groups: dict[str, list[dict[str, Any]]] = {}
    ids: dict[str, int] = {}
    keys: list[str] = []
    try:
        for cells in reader:
            line = reader.line_num
            if not cells or (len(cells) == 1 and not cells[0].strip()):
                continue
            if not keys:
                for col, name in enumerate(cells, 1):
                    key = name.strip().casefold()
                    if not key or key in keys:
                        raise ValueError(f"第 {line} 行第 {col} 列 {name!r} 为空或重复")
                    if key.startswith(("dp_fric_", "q_", "p_")) and key not in {
                        "dp_fric_kpa_exp", "q_kw_m2", "p_kpa",
                    }:
                        raise ValueError(f"第 {line} 行第 {col} 列 {name!r} 单位或字段不支持，请用 dP_fric_kPa_exp、q_kW_m2、P_kPa")
                    keys.append(key)
                continue
            if len(cells) != len(keys):
                raise ValueError(f"第 {line} 行有 {len(cells)} 列，应为 {len(keys)} 列")
            row = dict(zip(keys, (c.strip() for c in cells)))
            regime = row.get("regime", "").casefold()
            if regime not in ("single_phase", "evaporation", "condensation"):
                raise ValueError(f"第 {line} 行 regime={regime!r}，需指定 single_phase、evaporation 或 condensation")
            if not row.get("fluid"):
                raise ValueError(f"第 {line} 行 fluid 为空，请指定工质")
            pid = row.get("id") or f"USR-{line - 1}"
            if pid in ids:
                raise ValueError(f"第 {line} 行 id={pid!r} 与第 {ids[pid]} 行重复")
            ids[pid] = line
            point = _benchmark_row(row, regime, line)
            point.update(id=pid, fluid=row["fluid"], csv_line=line)
            ev_grp = point.get("evidence_group", "D")
            u_role = point.get("usage_role", "validation")
            groups.setdefault((regime, ev_grp, u_role), []).append(point)
    except csv.Error as exc:
        raise ValueError(f"第 {reader.line_num} 行 CSV 语法错误：{exc}") from exc
    if not groups:
        raise ValueError("CSV 中没有实验数据行")
    return [
        {
            "id": f"custom_{reg}_{ev_grp}_{u_role}",
            "regime": reg,
            "source_kind": "user",
            "evidence_group": ev_grp,
            "usage_role": u_role,
            "citation": f"用户导入数据 ({fp.name})",
            "provenance": f"User CSV ({EVIDENCE_GROUPS[ev_grp]} / {USAGE_ROLES[u_role]})",
            "points": pts,
        }
        for (reg, ev_grp, u_role), pts in groups.items()
    ]


def _benchmark_row(row: dict[str, str], regime: str, line: int) -> dict[str, Any]:
    single = regime == "single_phase"
    ht, dp = ("Nu_exp", "f_darcy_exp") if single else ("h_exp", "dP_fric_kPa_exp")
    other = ("h_exp", "dP_fric_kPa_exp") if single else ("Nu_exp", "f_darcy_exp")
    for name in other:
        if row.get(name.casefold()):
            raise ValueError(f"第 {line} 行 {name} 与 {regime} 不匹配，请检查观测列")
    required = {"b_press", "pitch", "beta"}
    if single:
        required.update(("T_C", "P_kPa", "Re"))
    else:
        required.update(("T_sat_C", "G", "x"))
        if row.get(ht.casefold()):
            required.add("q_kW_m2")
        if row.get(dp.casefold()):
            required.add("L_eff_mm")
    point: dict[str, Any] = {}
    for field_name in ("b_press", "pitch", "beta", "kb", "L_p", "W_p", "L_eff_mm",
                       "T_C", "P_kPa", "Re", "T_sat_C", "G", "q_kW_m2", "x", ht, dp):
        raw = row.get(field_name.casefold(), "")
        if not raw and field_name not in required:
            continue
        prefix = f"第 {line} 行 {field_name}={raw!r}"
        try:
            value = float(raw)
        except ValueError as exc:
            raise ValueError(f"{prefix}，请填写数值") from exc
        if not math.isfinite(value):
            raise ValueError(f"{prefix}，必须为有限数")
        if field_name == "x":
            if not 0 <= value <= 1:
                raise ValueError(f"{prefix}，干度应在 [0,1]")
        elif field_name in ("T_C", "T_sat_C"):
            if value <= -273.15:
                raise ValueError(f"{prefix}，温度须高于绝对零度")
        elif field_name == "beta":
            if not 0 < value < 90:
                raise ValueError(f"{prefix}，角度应在 0° 与 90° 之间")
        elif value <= 0:
            raise ValueError(f"{prefix}，应为正值，缺测请留空")
        point[field_name] = value
    if ht not in point and dp not in point:
        raise ValueError(f"第 {line} 行至少填写一项有效观测 {ht} 或 {dp}")
    # Optional point-level provenance & evidence tier metadata
    if row.get("evidence_group"):
        point["evidence_group"] = normalize_evidence_group(row["evidence_group"], default="D")
    if row.get("usage_role"):
        point["usage_role"] = normalize_usage_role(row["usage_role"], default="validation")
    if row.get("area_basis"):
        ab = row["area_basis"].strip().lower()
        if ab not in ("projected", "developed", "unknown"):
            raise ValueError(f"第 {line} 行 area_basis={row['area_basis']!r} 无效，仅支持 projected / developed / unknown")
        point["area_basis"] = ab
    for meta_key in ("figure_or_table", "raw_x", "raw_y", "units", "dp_tap_location"):
        if row.get(meta_key):
            point[meta_key] = row[meta_key].strip()
    if row.get("exp_uncertainty_pct"):
        try:
            unc = float(row["exp_uncertainty_pct"])
        except ValueError as exc:
            raise ValueError(f"第 {line} 行 exp_uncertainty_pct={row['exp_uncertainty_pct']!r}，请填写数值") from exc
        if not math.isfinite(unc) or unc < 0.0:
            raise ValueError(f"第 {line} 行 exp_uncertainty_pct 必须为非负有限数")
        point["exp_uncertainty_pct"] = unc
    return point


@contextmanager
def _sample_context(point):
    try:
        yield
    except (ValueError, RuntimeError) as exc:
        if "csv_line" not in point:
            raise
        raise ValueError(
            f"第 {point['csv_line']} 行 fluid={point['fluid']!r}，请核对工质与状态点：{exc}"
        ) from exc


def _aggregate(
    corr_id: str,
    category: str,
    category_cn: str,
    pts: list[BenchmarkPointResult],
    fluids: set[str],
    sources: set[str],
    source_kind: str = "unknown",
    evidence_group: str = "D",
    usage_role: str = "regression",
) -> CorrelationValidationStats:
    meta = CORRELATION_METADATA.get(corr_id, {"name": corr_id, "range": "通用", "published": ""})
    n = len(pts)
    if n == 0:
        return CorrelationValidationStats(
            corr_id=corr_id,
            category=category,
            category_cn=category_cn,
            display_name=meta["name"],
            n_points=0,
            mape_pct=None,
            bias_pct=None,
            within_20_pct=None,
            within_30_pct=None,
            applicability_range=meta["range"],
            validated_fluids="-",
            dataset_sources="-",
            published_benchmark_note=meta["published"],
            source_kind=source_kind,
            status_badge="无样本/未验证",
            max_abs_err_pct=None,
            evidence_group=evidence_group,
            usage_role=usage_role,
        )
    notes = sorted({p.geometry_note for p in pts if p.geometry_note})
    if category == "two_phase_dp":
        # Preserve aggregate for legacy consumers, always expose its regime composition.
        for reg, label in (("evaporation", "蒸发"), ("condensation", "冷凝")):
            errs = [p.err_pct for p in pts if p.regime == reg]
            if errs:
                notes.append(f"{label}子集 N={len(errs)}，MAPE={sum(map(abs, errs))/len(errs):.1f}%，"
                             f"Bias={sum(errs)/len(errs):+.1f}%（未核实参考）")
            elif reg == "condensation" and corr_id == "Amalfi2016DP":
                notes.append("冷凝不适用，不计入 Amalfi2016DP 统计")
    abs_errs = [abs(p.err_pct) for p in pts]
    mape = sum(abs_errs) / n
    max_abs = max(abs_errs)
    bias = sum(p.err_pct for p in pts) / n
    w20 = 100.0 * sum(1 for e in abs_errs if e <= 20.0) / n
    w30 = 100.0 * sum(1 for e in abs_errs if e <= 30.0) / n
    if source_kind == "synthetic":
        badge = "合成数据/仅测试"
    elif usage_role == "calibration":
        badge = f"{evidence_group}组校准样本/非独立验证"
    elif evidence_group == "C":
        badge = "C组商业对标/非实验验证"
    elif source_kind == "builtin":
        badge = "内置参考/待核实"
    elif source_kind == "user":
        badge = f"用户数据({evidence_group}组)/未核实" if evidence_group != "D" else "用户数据/未核实"
    else:
        badge = "来源未知/未验证"
    return CorrelationValidationStats(
        corr_id=corr_id,
        category=category,
        category_cn=category_cn,
        display_name=meta["name"],
        n_points=n,
        mape_pct=mape,
        bias_pct=bias,
        within_20_pct=w20,
        within_30_pct=w30,
        applicability_range=meta["range"],
        validated_fluids=", ".join(sorted(fluids)),
        dataset_sources="; ".join(sorted(sources)),
        published_benchmark_note=" | ".join([*notes, meta["published"]]),
        source_kind=source_kind,
        status_badge=badge,
        point_results=pts,
        max_abs_err_pct=max_abs,
        evidence_group=evidence_group,
        usage_role=usage_role,
    )


def run_experimental_validation(
    engine: Optional[PropertyEngine] = None,
    datasets: Optional[list[dict[str, Any]]] = None,
    *,
    include_quarantined: bool = False,
    calibration_point_ids: Optional[set[str] | list[str] | tuple[str, ...]] = None,
) -> list[CorrelationValidationStats]:
    """Run all built-in OpenPHE correlations against experimental datasets and return MAPE/Bias stats.

    Enforces A/B/C/D evidence-group separation and prohibits sharing sample IDs between
    calibration and independent validation roles.
    """
    eng = engine or PropertyEngine("auto")
    ds_list = datasets if datasets is not None else load_benchmark_datasets()

    # Check calibration vs validation sample-ID isolation across all incoming datasets
    cal_ids: set[str] = {str(x).strip() for x in (calibration_point_ids or ()) if str(x).strip()}
    val_ids: set[str] = set()
    for ds in ds_list:
        ds_role = normalize_usage_role(ds.get("usage_role"), default="regression")
        for pt in ds.get("points", []):
            if pt.get("quarantine") and not include_quarantined:
                continue
            p_role = normalize_usage_role(pt.get("usage_role"), default=ds_role)
            pid = str(pt.get("id", "")).strip()
            if pid:
                if p_role == "calibration":
                    cal_ids.add(pid)
                elif p_role == "validation":
                    val_ids.add(pid)
    validate_calibration_validation_split(cal_ids, val_ids)

    # Never pool observations from unlike sources, evidence groups, or usage roles.
    # No imported self-declared flag grants verification.
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for ds in ds_list:
        kind = ds.get("source_kind", "unknown")
        ev_grp = normalize_evidence_group(ds.get("evidence_group"), default="D")
        u_role = normalize_usage_role(ds.get("usage_role"), default="regression")
        groups.setdefault((kind, ev_grp, u_role), []).append(ds)
    if len(groups) > 1:
        return [
            stat
            for subset in groups.values()
            for stat in run_experimental_validation(
                eng,
                subset,
                include_quarantined=include_quarantined,
                calibration_point_ids=cal_ids,
            )
            if stat.n_points
        ]
    source_kind, evidence_group, usage_role = next(iter(groups), ("unknown", "D", "regression"))
    settings = SolverSettings(enable_wall_viscosity=False)

    sp_corrs = (
        "Martin1996",
        "Martin1996Smooth",
        "Dovic2009",
        "Wanniarachchi1995",
        "MuleyManglik1999",
        "Kumar1984",
        "ChisholmWanniarachchi1992",
    )
    evap_corrs = ("Amalfi2016", "Longo2015", "HanLeeKim2003", "Huang2012")
    cond_corrs = tuple(code for code, _ in CONDENSATION_CORRELATIONS)
    tp_dp_corrs = ("Friedel1979", "MSH1986", "Amalfi2016DP", "LockhartMartinelli", "Homogeneous")

    buckets: dict[tuple[str, str], list[BenchmarkPointResult]] = {}
    fluids_map: dict[tuple[str, str], set[str]] = {}
    sources_map: dict[tuple[str, str], set[str]] = {}

    def _add(corr_id: str, cat: str, pr: BenchmarkPointResult, citation: str) -> None:
        if not all(math.isfinite(x) for x in (pr.exp_val, pr.pred_val, pr.err_pct)):
            raise ValueError(f"样本 {pr.point_id} 的 {corr_id} 对照结果非有限，请检查量纲与适用范围")
        key = (corr_id, cat)
        pr.citation = citation
        pr.geometry_note = geometry_note
        pr.quality = None if regime == "single_phase" else float(pt["x"])
        pr.evidence_group = normalize_evidence_group(pt.get("evidence_group"), default=evidence_group)
        pr.usage_role = normalize_usage_role(pt.get("usage_role"), default=usage_role)
        pr.figure_or_table = str(pt.get("figure_or_table", ds.get("figure_or_table", "")) or "")
        pr.raw_x = str(pt.get("raw_x", "") or "")
        pr.raw_y = str(pt.get("raw_y", "") or "")
        pr.units = str(pt.get("units", ds.get("units", "")) or "")
        pr.area_basis = str(pt.get("area_basis", ds.get("area_basis", "unknown")) or "unknown")
        pr.dp_tap_location = str(pt.get("dp_tap_location", ds.get("dp_tap_location", "")) or "")
        raw_unc = pt.get("exp_uncertainty_pct")
        if raw_unc is None:
            raw_unc = ds.get("uncertainty_dp_pct" if pr.metric in ("f_darcy", "dP_fric_kPa") else "uncertainty_htc_pct")
        pr.exp_uncertainty_pct = float(raw_unc) if raw_unc is not None else None
        buckets.setdefault(key, []).append(pr)
        fluids_map.setdefault(key, set()).add(pr.fluid.replace("INCOMP::", ""))
        sources_map.setdefault(key, set()).add(citation)

    for ds in ds_list:
        ds_id = str(ds.get("id", "dataset"))
        regime = str(ds.get("regime", ""))
        citation = str(ds.get("citation", ds_id))
        for pt in ds.get("points", []):
            # Preserve historical rows for explicit offline comparison only.
            if pt.get("quarantine") and not include_quarantined:
                continue
            pl = PlateGeometry(
                name=str(pt.get("id", "bench")),
                L_p=float(pt.get("L_p", 400.0)),
                W_p=float(pt.get("W_p", 120.0)),
                b_press=float(pt.get("b_press", 2.0)),
                pitch=float(pt.get("pitch", 7.0)),
                beta=float(pt.get("beta", 45.0)),
                kb=float(pt.get("kb", 1.0)),
                L_eff_override=float(pt.get("L_eff_mm", 350.0)),
                W_eff_override=float(pt.get("W_eff_mm", 0.0)),
                A_plate_override=float(pt.get("A_plate_m2", 0.0)),
                comp_pitch_mm=float(pt.get("comp_pitch_mm", 0.0)),
                delta=float(pt.get("delta_mm", .45)),
            )
            geometry_note = ""
            reported_phi = ds.get("reported_phi")
            if reported_phi is not None and not math.isclose(pl.Phi, reported_phi, abs_tol=0.005):
                geometry_note = f"{ds_id} 库注 Φ={reported_phi:g}，计算 Φ={pl.Phi:.6f}，几何待核实"
            channel = pl.hot_channel
            L_eff_m = pl.L_eff_mm * 1e-3
            fluid = str(pt["fluid"])

            if regime == "single_phase":
                with _sample_context(pt):
                    st = eng.state_TP(fluid, float(pt["T_C"]), float(pt.get("P_kPa", 300.0)))
                    if not st.valid_domain:
                        raise ValueError(f"物性域外样本不能计入误差统计：{st.domain_note}")
                Re_t = float(pt["Re"])
                nu_exp = float(pt.get("Nu_exp", 0.0))
                f_exp = float(pt.get("f_darcy_exp", 0.0))
                for c in sp_corrs:
                    if c == "Dovic2009":
                        cg = pl.hot_channel
                        gamma = cg.b_mm/cg.pitch
                        if not (0 < gamma < .75 and 0 < cg.beta < 90 and
                                .1429*gamma**3-.6235*gamma**2+1.0871*gamma-.0014 > 0):
                            continue  # outside original polynomial's mathematical domain
                    G = Re_t * st.mu / max(diameter_mm(c, channel) * .001, 1e-6)
                    ev = eval_single_phase(c, pl, st, G, settings)
                    if nu_exp > 0:
                        err = 100.0 * (ev.Nu - nu_exp) / nu_exp
                        _add(c, "single_phase_htc", BenchmarkPointResult(
                            str(pt["id"]), ds_id, regime, fluid, c, "Nu", nu_exp, ev.Nu, err,
                        ), citation)
                    if f_exp > 0:
                        err_f = 100.0 * (ev.f_darcy - f_exp) / f_exp
                        _add(c, "single_phase_dp", BenchmarkPointResult(
                            str(pt["id"]), ds_id, regime, fluid, c, "f_darcy", f_exp, ev.f_darcy, err_f,
                        ), citation)
            elif regime in ("evaporation", "condensation"):
                T_sat = float(pt["T_sat_C"])
                with _sample_context(pt):
                    P_sat = eng.saturation_pressure_at_T(fluid, T_sat)
                    sat = eng.saturation_P(fluid, P_sat)
                G = float(pt["G"])
                q_W = float(pt.get("q_kW_m2", 0.0)) * 1000.0  # Unused for pressure-only rows
                x = float(pt["x"])
                h_exp = float(pt.get("h_exp", 0.0))
                dp_exp = float(pt.get("dP_fric_kPa_exp", 0.0))
                # All correlation outputs use solver developed-area convention.
                # Convert verified projected-area measurements/flux together.
                # Historical unlabeled data remain descriptive, never accuracy eligible.
                basis = pt.get("area_basis", ds.get("area_basis", "unknown"))
                if basis not in ("projected", "developed", "unknown"):
                    raise ValueError(f"样本 {pt['id']} 的换热面积基准无效: {basis}")
                if h_exp > 0:
                    if basis == "projected":
                        conversion = projected_to_plate(pl, 1.)
                        h_exp *= conversion
                        q_W *= conversion
                        geometry_note += "；投影面积 h、q 已转换至求解器面积"
                    elif basis == "unknown":
                        geometry_note += "；实验 h/q 面积基准未核验"

                if regime == "evaporation" and h_exp > 0:
                    for c in evap_corrs:
                        if surface_tension_issue(sat, c, ""):
                            continue
                        h_pred = eval_evaporation(c, pl, sat, G, x, q_W, settings, fluid_id=fluid)
                        err = 100.0 * (h_pred - h_exp) / h_exp
                        _add(c, "evaporation", BenchmarkPointResult(
                            str(pt["id"]), ds_id, regime, fluid, c, "h_W_m2K", h_exp, h_pred, err,
                        ), citation)
                elif regime == "condensation" and h_exp > 0:
                    for c in cond_corrs:
                        # Close the film balance without using the target coefficient.
                        dT_f = 5.0
                        for _ in range(25):
                            h_pred = eval_condensation(c, pl, sat, G, x, settings, dT_film_K=dT_f)
                            updated = q_W / max(h_pred, 1e-9)
                            if abs(updated - dT_f) < 1e-6:
                                break
                            dT_f = updated
                        err = 100.0 * (h_pred - h_exp) / h_exp
                        _add(c, "condensation", BenchmarkPointResult(
                            str(pt["id"]), ds_id, regime, fluid, c, "h_W_m2K", h_exp, h_pred, err,
                        ), citation)

                if dp_exp > 0:
                    for c_dp in tp_dp_corrs:
                        if two_phase_dp_for_regime(c_dp, regime == 'evaporation') != c_dp:
                            continue  # boiling-only model: do not pool condensation into MAPE
                        if surface_tension_issue(sat, "", c_dp):
                            continue
                        gradient = eval_two_phase_dp_gradient(c_dp, pl, sat, G, x, settings)
                        dp_pred_kPa = gradient * L_eff_m / 1000.0
                        err_dp = 100.0 * (dp_pred_kPa - dp_exp) / dp_exp
                        _add(c_dp, "two_phase_dp", BenchmarkPointResult(
                            str(pt["id"]), ds_id, regime, fluid, c_dp, "dP_fric_kPa", dp_exp, dp_pred_kPa, err_dp,
                        ), citation)

    cat_labels = {
        "single_phase_htc": "单相传热 (Nu/h)",
        "single_phase_dp": "单相摩擦 (f/ΔP)",
        "evaporation": "两相蒸发沸腾 (h)",
        "condensation": "两相冷凝 (h)",
        "two_phase_dp": "两相摩擦压降 (ΔP)",
    }
    ordered_specs: list[tuple[str, str]] = (
        [(c, "single_phase_htc") for c in sp_corrs]
        + [(c, "single_phase_dp") for c in sp_corrs]
        + [(c, "evaporation") for c in evap_corrs]
        + [(c, "condensation") for c in cond_corrs]
        + [(c, "two_phase_dp") for c in tp_dp_corrs]
    )
    results: list[CorrelationValidationStats] = []
    for corr_id, cat in ordered_specs:
        key = (corr_id, cat)
        results.append(_aggregate(
            corr_id, cat, cat_labels[cat],
            buckets.get(key, []),
            fluids_map.get(key, set()),
            sources_map.get(key, set()),
            source_kind,
            evidence_group,
            usage_role,
        ))
    return results


_CACHED_VALIDATION_MAP: Optional[dict[tuple[str, str], CorrelationValidationStats]] = None


def get_cached_validation_map(engine: Optional[PropertyEngine] = None) -> dict[tuple[str, str], CorrelationValidationStats]:
    """Return lazily computed & cached ``(corr_id, category) -> CorrelationValidationStats`` map."""
    if engine is not None:
        if not hasattr(engine, "_validation_stats"):
            engine._validation_stats = {(s.corr_id, s.category): s for s in run_experimental_validation(engine=engine)}
        return engine._validation_stats
    global _CACHED_VALIDATION_MAP
    if _CACHED_VALIDATION_MAP is None:
        stats = run_experimental_validation(engine=engine)
        _CACHED_VALIDATION_MAP = {(s.corr_id, s.category): s for s in stats}
    return _CACHED_VALIDATION_MAP


def get_correlation_stats(
    corr_id: str,
    category: str,
    engine: Optional[PropertyEngine] = None,
) -> CorrelationValidationStats:
    """Lookup experimental validation stats for a specific correlation & category."""
    vmap = get_cached_validation_map(engine=engine)
    got = vmap.get((corr_id, category))
    if got is not None:
        return got
    meta = CORRELATION_METADATA.get(corr_id, {"name": corr_id, "range": "用户自定义范围", "published": "未验证"})
    return CorrelationValidationStats(
        corr_id=corr_id,
        category=category,
        category_cn=category,
        display_name=meta["name"],
        n_points=0,
        mape_pct=None,
        bias_pct=None,
        within_20_pct=None,
        within_30_pct=None,
        applicability_range=meta["range"],
        validated_fluids="-",
        dataset_sources="-",
        published_benchmark_note=meta["published"],
        status_badge="无样本/未验证",
    )


def _fluid_key(name: str) -> str:
    # Preserve composition, concentration and stereoisomers. Only fold spelling aliases.
    key = name.strip().casefold().removeprefix("incomp::")
    return {"r1234ze(e)": "r1234zee", "co2": "r744", "ammonia": "r717"}.get(key, key)


@lru_cache(maxsize=3)
def reference_engine(mode: str) -> PropertyEngine:
    """Match the project backend preference without accepting DLL paths from project files."""
    return PropertyEngine(mode if mode in ("coolprop", "refprop") else "auto")


def project_reference_rows(project, result, *, lookup, engine=None):
    """Match only the project fluid and regime. No claim of matching geometry or operating range."""
    sv, op = project.solver, project.operating
    if engine is None:
        engine = reference_engine(sv.property_backend)
    rows = []
    for side, stream, zones, sp in (
        ("hot", op.hot, result.zones_hot, sv.sp_corr_hot),
        ("cold", op.cold, result.zones_cold, sv.sp_corr_cold),
    ):
        tp = zones.two_phase_area_pct
        forced = op.duty_mode == "liquid_liquid" or stream.phase_mode == "single_phase"
        metrics = []
        if forced or tp < 100:
            metrics.extend([(sp, "single_phase_htc", "single_phase", "单相传热"),
                            (sp, "single_phase_dp", "single_phase", "单相摩擦")])
        if not forced and tp > 0:
            evap = stream.phase_mode == "evap" or (stream.phase_mode != "cond" and side == "cold")
            regime = "evaporation" if evap else "condensation"
            label = "蒸发" if evap else "冷凝"
            metrics.extend([(sv.evap_corr if evap else sv.cond_corr, regime, regime, label + "传热"),
                            (two_phase_dp_for_regime(sv.tp_dp_corr, evap), "two_phase_dp", regime, label + "摩擦")])
        for corr, category, regime, label in metrics:
            pool = lookup(corr, category, engine=engine)
            points = [p for p in pool.point_results if p.regime == regime
                      and _fluid_key(p.fluid) == _fluid_key(stream.fluid_id)]
            stat = _aggregate(
                corr, category, label, points, {stream.fluid_id},
                {p.citation for p in points}, pool.source_kind,
                pool.evidence_group, pool.usage_role,
            )
            mape, bias, _, _ = stat.rounded_metrics()
            max_abs = None if stat.max_abs_err_pct is None else round(stat.max_abs_err_pct, 2)
            summary = (f"N={len(points)}, MAPE={mape}%, Bias={bias}%, Max|e|={max_abs}%" if points
                       else "N=0，无同工质同相态样本")
            qualities = [p.quality for p in points if p.quality is not None]
            bounds = [min(qualities), max(qualities)] if qualities else None
            if bounds:
                summary += f"，样本 x={bounds[0]:g}–{bounds[1]:g}"
            basis = resolved_basis(project.plate, side, corr, category)
            rows.append(dict(quality_range=bounds, side=side, fluid=stream.fluid_id, category=category, regime=regime,
                             geometry_basis=basis, basis_label=basis_label(corr, category) + "；" + basis["applied"],
                             label=label, corr=corr, n=len(points), mape=mape, bias=bias, max_abs_err_pct=max_abs,
                             evidence_group=stat.evidence_group, usage_role=stat.usage_role,
                             status_badge=stat.status_badge, summary=summary,
                             geometry_notes=sorted({p.geometry_note for p in points if p.geometry_note}),
                             eligible_for_accuracy_claim=False, range=stat.applicability_range))
    return rows


def export_validation_report_csv(stats: list[CorrelationValidationStats], filepath: str | Path) -> Path:
    """Export correlation experimental validation summary to UTF-8 BOM CSV."""
    out = Path(filepath)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([
            "类别", "关联式ID", "关联式名称", "验证状态", "实测样本数N",
            "MAPE_%", "Bias_%", "±20%命中率_%", "±30%命中率_%",
            "适用范围", "验证工质", "实验数据源", "原文献全库说明", "来源类型", "核实状态", "可用于精度声明",
            "最大绝对偏差_%", "证据分组", "样本用途",
        ])
        for s in stats:
            metrics = (s.mape_pct, s.bias_pct, s.within_20_pct, s.within_30_pct)
            w.writerow([
                s.category_cn, s.corr_id, s.display_name, s.status_badge, s.n_points,
                *("" if x is None else format(x, fmt)
                  for x, fmt in zip(metrics, (".2f", "+.2f", ".1f", ".1f"))),
                s.applicability_range, s.validated_fluids, s.dataset_sources, s.published_benchmark_note,
                s.source_kind, s.verification_status, s.eligible_for_accuracy_claim,
                "" if s.max_abs_err_pct is None else format(s.max_abs_err_pct, ".2f"),
                s.evidence_group, s.usage_role,
            ])
    return out

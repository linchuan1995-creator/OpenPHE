"""Open-literature experimental (h, dP) benchmark validation engine for OpenPHE.

Evaluates every built-in single-phase, evaporation, condensation, and two-phase
pressure-drop correlation against curated published experimental datasets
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

import csv
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..models.plate import PlateGeometry
from ..models.project import SolverSettings
from ..properties.backend import PropertyEngine
from .single_phase import eval_single_phase
from .two_phase import (
    eval_condensation,
    eval_evaporation,
    eval_two_phase_dp_multiplier,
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


@dataclass
class CorrelationValidationStats:
    """Aggregated experimental verification statistics for one correlation."""

    corr_id: str
    category: str               # "single_phase_htc" | "single_phase_dp" | "evaporation" | "condensation" | "two_phase_dp"
    category_cn: str
    display_name: str
    n_points: int
    mape_pct: float
    bias_pct: float
    within_20_pct: float
    within_30_pct: float
    applicability_range: str
    validated_fluids: str
    dataset_sources: str
    published_benchmark_note: str
    status_badge: str = "已对照公开实验验证"
    point_results: list[BenchmarkPointResult] = field(default_factory=list)

    @property
    def compact_summary(self) -> str:
        if self.n_points <= 0:
            return f"{self.display_name}: 未对照实验验证（用户自定义模型）"
        return (
            f"{self.display_name}: N={self.n_points}, MAPE={self.mape_pct:.1f}%, "
            f"Bias={self.bias_pct:+.1f}%, ±30%命中={self.within_30_pct:.0f}% | 适用: {self.applicability_range}"
        )


CORRELATION_METADATA: dict[str, dict[str, str]] = {
    "Martin1996": {
        "name": "Martin (1996) / VDI N6",
        "range": "β=15°~78°, Re=10~10⁴, Pr=0.7~500",
        "published": "VDI Heat Atlas N6 通用基准 (原文献 ±15~20%)",
    },
    "Dovic2009": {
        "name": "Dović, Palm & Švaić (2009)",
        "range": "β=25°~65°, Re=10~10⁴, 任意 b/Λ",
        "published": "原文献宽雷诺数多板型 ±15~20%",
    },
    "Wanniarachchi1995": {
        "name": "Wanniarachchi et al. (1995)",
        "range": "β=20°~65°, Re=1~10⁴, 高黏/过渡区平滑",
        "published": "ASME HTD-314 全区渐近关联式 (±15~25%)",
    },
    "MuleyManglik1999": {
        "name": "Muley & Manglik (1999)",
        "range": "β=30°~60°, Φ=1.1~1.5, Re=600~10⁴",
        "published": "ASME JHT 水湍流实验 ±10~15%",
    },
    "Kumar1984": {
        "name": "Kumar (1984)",
        "range": "β=30°~65°, Re=10~10⁴ (Kakaç Table 10.6)",
        "published": "经典分段幂律基准 (±15~25%)",
    },
    "ChisholmWanniarachchi1992": {
        "name": "Chisholm & Wanniarachchi (1992)",
        "range": "β=30°~65°, Re=10³~10⁴",
        "published": "经典湍流单相关联式 (±15~25%)",
    },
    "CustomPowerLaw": {
        "name": "自定义幂律 (CustomPowerLaw)",
        "range": "取决于用户台架实测标定工况范围",
        "published": "用户自定义/需台架标定验证",
    },
    "Amalfi2016": {
        "name": "Amalfi, Vakili-Farahani & Thome (2016)",
        "range": "β=20°~70°, Bd<4/≥4, G=5~200 kg/(m²s)",
        "published": "全球 1,903 点实验库原文献 MAE=22.1%",
    },
    "Longo2015": {
        "name": "Longo, Mancin, Righetti & Zilio (2015)",
        "range": "β=45°~70° BPHE, G=10~50, q=4~30 kW/m²",
        "published": "Padova BPHE 实验库原文献 MAPE≈10~16%",
    },
    "HanLeeKim2003": {
        "name": "Han, Lee & Kim (2003) 蒸发",
        "range": "β=45°~70° (主流轴), G=13~34, x=0.15~0.9",
        "published": "R410A/R22 原文献 Nu ±25% (β<45° 为外推)",
    },
    "Huang2012": {
        "name": "Huang, Sheen & Wang (2012)",
        "range": "R134a/R507A BPHE 核态主导沸腾, q=2~20 kW/m²",
        "published": "R134a/R507A 核态沸腾实验 ±15~20%",
    },
    "LongoCond2015": {
        "name": "Longo, Righetti & Zilio (2015) 冷凝",
        "range": "β=45°~70° BPHE, Re_eq=200~8000",
        "published": "原文献 BPHE 冷凝库 MAPE<16%",
    },
    "HanLeeKimCond2003": {
        "name": "Han, Lee & Kim (2003) 冷凝",
        "range": "β=45°~70° (主流轴), G=14~34, x=0.2~0.85",
        "published": "R410A/R22 原文献 ±20~25%",
    },
    "Shah2016": {
        "name": "Shah (1979/2016 修正) 冷凝",
        "range": "通用管/板换液膜冷凝倍增, p_r=0.01~0.8",
        "published": "经典广义冷凝模型 (±20~30%)",
    },
    "YanLioLin1999": {
        "name": "Yan, Lio & Lin (1999) 冷凝",
        "range": "β=60° BPHE, G=60~120 kg/(m²s), R134a",
        "published": "高流速剪切冷凝实验 (±15~25%)",
    },
    "Friedel1979": {
        "name": "Friedel (1979) 两相摩擦倍增",
        "range": "通用两相流 μ_l/μ_g<1000, x=0~1",
        "published": "经典通用两相压降基准 (±25~35%)",
    },
    "MSH1986": {
        "name": "Müller-Steinhagen & Heck (1986)",
        "range": "全干度 x=0~1 平滑插值, 宽工质范围",
        "published": "宽工质两相压降基准 (±20~30%)",
    },
    "Amalfi2016DP": {
        "name": "Amalfi et al. (2016) 板换两相压降（待验证）",
        "range": "β=20°~70° PHE 两相沸腾（已按原文 Fanning→Darcy f_D=4f_F 换算；在开放基准库存在显著偏差，工程选型请以 Friedel1979/MSH1986 复核）",
        "published": "原文献 MAE=21.5%（当前开放基准库尚待复核，仅作对照参考）",
    },
    "LockhartMartinelli": {
        "name": "Lockhart-Martinelli (Chisholm C=8)",
        "range": "紧凑流道/BPHE 低至中流速两相压降",
        "published": "经典两相压降倍增模型 (±25~35%)",
    },
    "Homogeneous": {
        "name": "均相流模型 (Homogeneous)",
        "range": "高压力/低气液密度比快速参考",
        "published": "简化参考模型（中低压常偏低）",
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
    return list(data.get("datasets", []))


def load_custom_benchmark_csv(filepath: str | Path) -> list[dict[str, Any]]:
    """Import a user-provided CSV of experimental (h, dP) points into the benchmark schema.

    Expected columns (case-insensitive):
      regime (single_phase|evaporation|condensation), fluid, beta, b_press, pitch, L_eff_mm,
      and either (T_C, P_kPa, Re, Nu_exp, f_darcy_exp) for single_phase
      or (T_sat_C, G, q_kW_m2, x, h_exp, dP_fric_kPa_exp) for two-phase.
    """
    fp = Path(filepath)
    raw = fp.read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("无法识别 CSV 文件编码，请使用 UTF-8 或 GBK")

    by_regime: dict[str, list[dict[str, Any]]] = {}
    reader = csv.DictReader(text.splitlines())
    for idx, row in enumerate(reader, start=1):
        norm = {str(k).strip().lower(): (v.strip() if v is not None else "") for k, v in row.items() if k}
        regime = norm.get("regime", "evaporation").lower()
        if regime not in ("single_phase", "evaporation", "condensation"):
            continue

        def _f(k: str, default: float = 0.0) -> float:
            try:
                return float(norm.get(k, "") or default)
            except ValueError:
                return default

        pt: dict[str, Any] = {
            "id": norm.get("id") or f"USR-{idx}",
            "fluid": norm.get("fluid") or "R134a",
            "L_p": _f("l_p", 400.0),
            "W_p": _f("w_p", 120.0),
            "L_eff_mm": _f("l_eff_mm", 350.0),
            "b_press": _f("b_press", 2.0),
            "pitch": _f("pitch", 7.0),
            "beta": _f("beta", 60.0),
            "kb": _f("kb", 1.0),
        }
        if regime == "single_phase":
            pt.update({
                "T_C": _f("t_c", 40.0),
                "P_kPa": _f("p_kpa", 300.0),
                "Re": _f("re", 2000.0),
                "Nu_exp": _f("nu_exp", 0.0),
                "f_darcy_exp": _f("f_darcy_exp", 0.0),
            })
        else:
            pt.update({
                "T_sat_C": _f("t_sat_c", 10.0),
                "G": _f("g", 25.0),
                "q_kW_m2": _f("q_kw_m2", 10.0),
                "x": _f("x", 0.5),
                "h_exp": _f("h_exp", 0.0),
                "dP_fric_kPa_exp": _f("dp_fric_kpa_exp", 0.0),
            })
        by_regime.setdefault(regime, []).append(pt)

    out: list[dict[str, Any]] = []
    for reg, pts in by_regime.items():
        out.append({
            "id": f"custom_{reg}",
            "regime": reg,
            "citation": f"用户导入实测数据 ({fp.name})",
            "provenance": "User CSV experimental dataset",
            "points": pts,
        })
    return out


def _aggregate(
    corr_id: str,
    category: str,
    category_cn: str,
    pts: list[BenchmarkPointResult],
    fluids: set[str],
    sources: set[str],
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
            mape_pct=0.0,
            bias_pct=0.0,
            within_20_pct=0.0,
            within_30_pct=0.0,
            applicability_range=meta["range"],
            validated_fluids="-",
            dataset_sources="-",
            published_benchmark_note=meta["published"],
            status_badge="自定义/未验证",
        )
    mape = sum(abs(p.err_pct) for p in pts) / n
    bias = sum(p.err_pct for p in pts) / n
    w20 = 100.0 * sum(1 for p in pts if abs(p.err_pct) <= 20.0) / n
    w30 = 100.0 * sum(1 for p in pts if abs(p.err_pct) <= 30.0) / n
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
        published_benchmark_note=meta["published"],
        status_badge="已对照公开实验验证",
        point_results=pts,
    )


def run_experimental_validation(
    engine: Optional[PropertyEngine] = None,
    datasets: Optional[list[dict[str, Any]]] = None,
) -> list[CorrelationValidationStats]:
    """Run all built-in OpenPHE correlations against experimental datasets and return MAPE/Bias stats."""
    eng = engine or PropertyEngine("auto")
    ds_list = datasets if datasets is not None else load_benchmark_datasets()
    settings = SolverSettings(enable_wall_viscosity=False)

    sp_corrs = (
        "Martin1996",
        "Dovic2009",
        "Wanniarachchi1995",
        "MuleyManglik1999",
        "Kumar1984",
        "ChisholmWanniarachchi1992",
    )
    evap_corrs = ("Amalfi2016", "Longo2015", "HanLeeKim2003", "Huang2012")
    cond_corrs = ("LongoCond2015", "HanLeeKimCond2003", "Shah2016", "YanLioLin1999")
    tp_dp_corrs = ("Friedel1979", "MSH1986", "Amalfi2016DP", "LockhartMartinelli", "Homogeneous")

    buckets: dict[tuple[str, str], list[BenchmarkPointResult]] = {}
    fluids_map: dict[tuple[str, str], set[str]] = {}
    sources_map: dict[tuple[str, str], set[str]] = {}

    def _add(corr_id: str, cat: str, pr: BenchmarkPointResult, cite_short: str) -> None:
        key = (corr_id, cat)
        buckets.setdefault(key, []).append(pr)
        fluids_map.setdefault(key, set()).add(pr.fluid.replace("INCOMP::", ""))
        sources_map.setdefault(key, set()).add(cite_short)

    for ds in ds_list:
        ds_id = str(ds.get("id", "dataset"))
        regime = str(ds.get("regime", ""))
        cite_short = str(ds.get("citation", ds_id)).split(".")[0][:42]
        for pt in ds.get("points", []):
            pl = PlateGeometry(
                name=str(pt.get("id", "bench")),
                L_p=float(pt.get("L_p", 400.0)),
                W_p=float(pt.get("W_p", 120.0)),
                b_press=float(pt.get("b_press", 2.0)),
                pitch=float(pt.get("pitch", 7.0)),
                beta=float(pt.get("beta", 45.0)),
                kb=float(pt.get("kb", 1.0)),
                L_eff_override=float(pt.get("L_eff_mm", 350.0)),
            )
            De_m = pl.De_mm * 1e-3
            L_eff_m = pl.L_eff_mm * 1e-3
            fluid = str(pt["fluid"])

            if regime == "single_phase":
                st = eng.state_TP(fluid, float(pt["T_C"]), float(pt.get("P_kPa", 300.0)))
                Re_t = float(pt["Re"])
                G = Re_t * st.mu / max(De_m, 1e-6)
                nu_exp = float(pt.get("Nu_exp", 0.0))
                f_exp = float(pt.get("f_darcy_exp", 0.0))
                for c in sp_corrs:
                    ev = eval_single_phase(c, pl, st, G, settings)
                    if nu_exp > 0:
                        err = 100.0 * (ev.Nu - nu_exp) / nu_exp
                        _add(c, "single_phase_htc", BenchmarkPointResult(
                            str(pt["id"]), ds_id, regime, fluid, c, "Nu", nu_exp, ev.Nu, err,
                        ), cite_short)
                    if f_exp > 0:
                        err_f = 100.0 * (ev.f_darcy - f_exp) / f_exp
                        _add(c, "single_phase_dp", BenchmarkPointResult(
                            str(pt["id"]), ds_id, regime, fluid, c, "f_darcy", f_exp, ev.f_darcy, err_f,
                        ), cite_short)
            elif regime in ("evaporation", "condensation"):
                T_sat = float(pt["T_sat_C"])
                P_sat = eng.saturation_pressure_at_T(fluid, T_sat)
                sat = eng.saturation_P(fluid, P_sat)
                G = float(pt["G"])
                q_W = float(pt["q_kW_m2"]) * 1000.0
                x = float(pt["x"])
                h_exp = float(pt.get("h_exp", 0.0))
                dp_exp = float(pt.get("dP_fric_kPa_exp", 0.0))

                if regime == "evaporation" and h_exp > 0:
                    for c in evap_corrs:
                        h_pred = eval_evaporation(c, pl, sat, G, x, q_W, settings, fluid_id=fluid)
                        err = 100.0 * (h_pred - h_exp) / h_exp
                        _add(c, "evaporation", BenchmarkPointResult(
                            str(pt["id"]), ds_id, regime, fluid, c, "h_W_m2K", h_exp, h_pred, err,
                        ), cite_short)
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
                        ), cite_short)

                if dp_exp > 0:
                    for c_dp in tp_dp_corrs:
                        phi2, f_lo = eval_two_phase_dp_multiplier(c_dp, pl, sat, G, x, settings)
                        dp_lo_Pa = f_lo * (L_eff_m / max(De_m, 1e-6)) * (G * G) / (2.0 * max(sat.rho_l, 1.0))
                        dp_pred_kPa = (phi2 * dp_lo_Pa) / 1000.0
                        err_dp = 100.0 * (dp_pred_kPa - dp_exp) / dp_exp
                        _add(c_dp, "two_phase_dp", BenchmarkPointResult(
                            str(pt["id"]), ds_id, regime, fluid, c_dp, "dP_fric_kPa", dp_exp, dp_pred_kPa, err_dp,
                        ), cite_short)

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
        mape_pct=0.0,
        bias_pct=0.0,
        within_20_pct=0.0,
        within_30_pct=0.0,
        applicability_range=meta["range"],
        validated_fluids="-",
        dataset_sources="-",
        published_benchmark_note=meta["published"],
        status_badge="自定义/未验证",
    )


def export_validation_report_csv(stats: list[CorrelationValidationStats], filepath: str | Path) -> Path:
    """Export correlation experimental validation summary to UTF-8 BOM CSV."""
    out = Path(filepath)
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([
            "类别", "关联式ID", "关联式名称", "验证状态", "实测样本数N",
            "MAPE_%", "Bias_%", "±20%命中率_%", "±30%命中率_%",
            "适用范围", "验证工质", "实验数据源", "原文献全库说明",
        ])
        for s in stats:
            w.writerow([
                s.category_cn, s.corr_id, s.display_name, s.status_badge, s.n_points,
                f"{s.mape_pct:.2f}", f"{s.bias_pct:+.2f}",
                f"{s.within_20_pct:.1f}", f"{s.within_30_pct:.1f}",
                s.applicability_range, s.validated_fluids, s.dataset_sources, s.published_benchmark_note,
            ])
    return out

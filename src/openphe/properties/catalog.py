"""Fluid catalog covering pure fluids, refrigerant blends, and custom-concentration brines."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SolutionSpec:
    """CoolProp Melinder/incompressible aqueous solution specification."""

    key: str                  # CoolProp INCOMP key (e.g. "MPG")
    label_cn: str             # Chinese display name
    min_wt_pct: float         # Valid min mass fraction (%)
    max_wt_pct: float         # Valid max mass fraction (%)
    default_wt_pct: float     # Default mass fraction (%)
    solute_rho_20C: float     # Pure solute density at 20°C (kg/m³) for vol% <-> wt% conversion
    supports_vol_pct: bool = True


# Verified against CoolProp Melinder incompressible solution tables
AQUEOUS_SOLUTIONS: dict[str, SolutionSpec] = {
    "MPG": SolutionSpec("MPG", "丙二醇水溶液", 0.0, 60.0, 30.0, 1036.0, True),
    "MEG": SolutionSpec("MEG", "乙二醇水溶液", 0.0, 60.0, 30.0, 1113.2, True),
    "MNA": SolutionSpec("MNA", "氯化钠盐水", 0.0, 23.0, 20.0, 2160.0, False),
    "MCA": SolutionSpec("MCA", "氯化钙盐水", 0.0, 30.0, 20.0, 2150.0, False),
    "MMA": SolutionSpec("MMA", "甲醇水溶液", 0.0, 60.0, 30.0, 791.8, True),
    "MEA": SolutionSpec("MEA", "乙醇水溶液", 0.0, 60.0, 30.0, 789.3, True),
    "MGL": SolutionSpec("MGL", "甘油水溶液", 0.0, 60.0, 30.0, 1261.0, True),
    "MKF": SolutionSpec("MKF", "甲酸钾水溶液", 0.0, 48.0, 30.0, 1910.0, False),
    "MKC": SolutionSpec("MKC", "碳酸钾盐水", 0.0, 40.0, 20.0, 2428.0, False),
    "PK2": SolutionSpec("PK2", "Pekasol 2000 载冷剂", 30.0, 100.0, 50.0, 1280.0, False),
    "MITSW": SolutionSpec("MITSW", "海水 (自定义盐度)", 0.0, 12.0, 3.5, 2160.0, False),
    "LIBR": SolutionSpec("LiBr", "溴化锂水溶液", 0.0, 75.0, 50.0, 3464.0, False),
}

_WATER_RHO_20C = 998.2


def vol_to_wt_pct(sol_key: str, vol_pct: float) -> float:
    """Convert volume fraction (vol%) to mass fraction (wt%) at 20°C."""
    spec = AQUEOUS_SOLUTIONS.get(sol_key.upper())
    if spec is None or not spec.supports_vol_pct:
        return float(vol_pct)
    v = max(0.0, min(1.0, float(vol_pct) / 100.0))
    m_s = v * spec.solute_rho_20C
    m_w = (1.0 - v) * _WATER_RHO_20C
    return 100.0 * m_s / max(m_s + m_w, 1e-9)


def wt_to_vol_pct(sol_key: str, wt_pct: float) -> float:
    """Convert mass fraction (wt%) to volume fraction (vol%) at 20°C."""
    spec = AQUEOUS_SOLUTIONS.get(sol_key.upper())
    if spec is None or not spec.supports_vol_pct:
        return float(wt_pct)
    w = max(0.0, min(1.0, float(wt_pct) / 100.0))
    v_s = w / spec.solute_rho_20C
    v_w = (1.0 - w) / _WATER_RHO_20C
    return 100.0 * v_s / max(v_s + v_w, 1e-9)


@dataclass(frozen=True)
class FluidEntry:
    label: str
    fluid_id: str             # Canonical ID ("Water", "R410A", "SOL::MPG", "INCOMP::T66")
    refprop_name: str         # REFPROP 10 fluid or .MIX name (empty for INCOMP solutions)
    coolprop_name: str        # CoolProp fluid name
    category: str             # "载冷/载热剂" | "纯制冷剂" | "混合制冷剂" | "工业气体"
    is_solution: bool = False
    sol_key: str = ""


FLUID_CATALOG: tuple[FluidEntry, ...] = (
    # 二次载冷/载热剂
    FluidEntry("水 (Water)", "Water", "WATER", "Water", "载冷/载热剂"),
    FluidEntry("丙二醇水溶液 (自定义浓度)", "SOL::MPG", "", "INCOMP::MPG-30%", "载冷/载热剂", True, "MPG"),
    FluidEntry("乙二醇水溶液 (自定义浓度)", "SOL::MEG", "", "INCOMP::MEG-30%", "载冷/载热剂", True, "MEG"),
    FluidEntry("氯化钠盐水 (自定义浓度)", "SOL::MNA", "", "INCOMP::MNA-20%", "载冷/载热剂", True, "MNA"),
    FluidEntry("氯化钙盐水 (自定义浓度)", "SOL::MCA", "", "INCOMP::MCA-20%", "载冷/载热剂", True, "MCA"),
    FluidEntry("甲醇水溶液 (自定义浓度)", "SOL::MMA", "", "INCOMP::MMA-30%", "载冷/载热剂", True, "MMA"),
    FluidEntry("乙醇水溶液 (自定义浓度)", "SOL::MEA", "", "INCOMP::MEA-30%", "载冷/载热剂", True, "MEA"),
    FluidEntry("甘油水溶液 (自定义浓度)", "SOL::MGL", "", "INCOMP::MGL-30%", "载冷/载热剂", True, "MGL"),
    FluidEntry("甲酸钾水溶液 (自定义浓度)", "SOL::MKF", "", "INCOMP::MKF-30%", "载冷/载热剂", True, "MKF"),
    FluidEntry("碳酸钾盐水 (自定义浓度)", "SOL::MKC", "", "INCOMP::MKC-20%", "载冷/载热剂", True, "MKC"),
    FluidEntry("Pekasol 2000 载冷剂 (30~100%)", "SOL::PK2", "", "INCOMP::PK2-50%", "载冷/载热剂", True, "PK2"),
    FluidEntry("海水 (自定义盐度 wt%)", "SOL::MITSW", "", "INCOMP::MITSW-3.5%", "载冷/载热剂", True, "MITSW"),
    FluidEntry("溴化锂水溶液 (自定义浓度)", "SOL::LIBR", "", "INCOMP::LiBr-50%", "载冷/载热剂", True, "LIBR"),
    FluidEntry("导热油 Therminol 66", "INCOMP::T66", "", "INCOMP::T66", "载冷/载热剂"),
    FluidEntry("高温导热油 Therminol VP-1", "INCOMP::TVP1", "", "INCOMP::TVP1", "载冷/载热剂"),
    FluidEntry("合成油 Syltherm 800", "INCOMP::S800", "", "INCOMP::S800", "载冷/载热剂"),
    # 纯制冷剂
    FluidEntry("R134a", "R134a", "R134A", "R134a", "纯制冷剂"),
    FluidEntry("R32", "R32", "R32", "R32", "纯制冷剂"),
    FluidEntry("R290 (丙烷)", "R290", "PROPANE", "R290", "纯制冷剂"),
    FluidEntry("R600 (正丁烷)", "R600", "BUTANE", "n-Butane", "纯制冷剂"),
    FluidEntry("R600a (异丁烷)", "R600a", "ISOBUTAN", "R600a", "纯制冷剂"),
    FluidEntry("R717 (氨)", "Ammonia", "AMMONIA", "Ammonia", "纯制冷剂"),
    FluidEntry("R744 (CO₂)", "CO2", "CO2", "CO2", "纯制冷剂"),
    FluidEntry("R1234yf", "R1234yf", "R1234YF", "R1234yf", "纯制冷剂"),
    FluidEntry("R1234ze(E)", "R1234zeE", "R1234ZEE", "R1234ze(E)", "纯制冷剂"),
    FluidEntry("R1233zd(E) (低GWP离心/热泵)", "R1233zdE", "R1233ZDE", "R1233zd(E)", "纯制冷剂"),
    FluidEntry("R1336mzz(Z) (高温热泵 HFO)", "R1336mzzZ", "R1336MZZZ", "R1336mzz(Z)", "纯制冷剂"),
    FluidEntry("R152a", "R152a", "R152A", "R152a", "纯制冷剂"),
    FluidEntry("R125", "R125", "R125", "R125", "纯制冷剂"),
    FluidEntry("R22", "R22", "R22", "R22", "纯制冷剂"),
    FluidEntry("R245fa", "R245fa", "R245FA", "R245fa", "纯制冷剂"),
    FluidEntry("R1270 (丙烯)", "R1270", "PROPYLEN", "R1270", "纯制冷剂"),
    # 混合制冷剂 (REFPROP .MIX)
    FluidEntry("R410A", "R410A", "R410A.MIX", "R410A", "混合制冷剂"),
    FluidEntry("R407C", "R407C", "R407C.MIX", "R407C", "混合制冷剂"),
    FluidEntry("R404A", "R404A", "R404A.MIX", "R404A", "混合制冷剂"),
    FluidEntry("R507A", "R507A", "R507A.MIX", "R507A", "混合制冷剂"),
    FluidEntry("R448A (需REFPROP)", "R448A", "R448A.MIX", "R448A", "混合制冷剂"),
    FluidEntry("R449A (需REFPROP)", "R449A", "R449A.MIX", "R449A", "混合制冷剂"),
    FluidEntry("R452A (需REFPROP)", "R452A", "R452A.MIX", "R452A", "混合制冷剂"),
    FluidEntry("R452B (需REFPROP)", "R452B", "R452B.MIX", "R452B", "混合制冷剂"),
    FluidEntry("R454A (需REFPROP)", "R454A", "R454A.MIX", "R454A", "混合制冷剂"),
    FluidEntry("R515B (需REFPROP，缺MIX时为估算)", "R515B", "R515B.MIX", "R515B", "混合制冷剂"),
    FluidEntry("R454B (需REFPROP)", "R454B", "R454B.MIX", "R454B", "混合制冷剂"),
    FluidEntry("R454C (需REFPROP)", "R454C", "R454C.MIX", "R454C", "混合制冷剂"),
    FluidEntry("R513A (需REFPROP)", "R513A", "R513A.MIX", "R513A", "混合制冷剂"),
    # 工业气体
    FluidEntry("空气 (Air)", "Air", "AIR.MIX", "Air", "工业气体"),
    FluidEntry("氮气 (N₂)", "Nitrogen", "NITROGEN", "Nitrogen", "工业气体"),
)

FLUID_CATEGORIES: tuple[str, ...] = ("载冷/载热剂", "纯制冷剂", "混合制冷剂", "工业气体")
FLUID_BY_ID: dict[str, FluidEntry] = {f.fluid_id: f for f in FLUID_CATALOG}

_RE_INCOMP = re.compile(r"^INCOMP::([A-Za-z0-9]+)-([0-9]+(?:\.[0-9]+)?)%$", re.IGNORECASE)
_RE_SOL = re.compile(r"^SOL::([A-Za-z0-9]+)$", re.IGNORECASE)


def checked_solution_id(key: str, value: float, basis: str) -> str:
    spec = AQUEOUS_SOLUTIONS.get(key.upper())
    if spec is None or basis not in ("wt%", "vol%") or not 0 <= value <= 100:
        raise ValueError("无效的溶液、浓度或浓度基准")
    if basis == "vol%" and not spec.supports_vol_pct:
        raise ValueError(f"{spec.label_cn} 仅支持质量分数 wt%，不支持体积分数 vol%")
    wt = vol_to_wt_pct(key.upper(), value) if basis == "vol%" else value
    if not spec.min_wt_pct <= round(wt, 2) <= spec.max_wt_pct:
        raise ValueError(f"{key} 浓度须在 {spec.min_wt_pct}–{spec.max_wt_pct} wt% 内")
    return build_solution_id(key.upper(), wt)


def build_solution_id(sol_key: str, wt_pct: float) -> str:
    """Build canonical CoolProp INCOMP solution identifier (preserving CoolProp key casing e.g. LiBr)."""
    sk = sol_key.upper()
    spec = AQUEOUS_SOLUTIONS[sk]
    p = max(spec.min_wt_pct, min(spec.max_wt_pct, round(float(wt_pct), 2)))
    if p <= 0.05:
        return "Water"
    p_str = f"{p:.2f}".rstrip("0").rstrip(".")
    return f"INCOMP::{spec.key}-{p_str}%"


def parse_solution_id(fluid_id: str) -> Optional[tuple[str, float]]:
    """Parse 'INCOMP::MPG-35%' or 'SOL::MPG' -> (sol_key, wt_pct) or None."""
    s = str(fluid_id or "").strip()
    m = _RE_INCOMP.match(s)
    if m and m.group(1).upper() in AQUEOUS_SOLUTIONS:
        return (m.group(1).upper(), float(m.group(2)))
    m2 = _RE_SOL.match(s)
    if m2 and m2.group(1).upper() in AQUEOUS_SOLUTIONS:
        sk = m2.group(1).upper()
        return (sk, AQUEOUS_SOLUTIONS[sk].default_wt_pct)
    return None


def friendly_fluid_label(fluid_id: str) -> str:
    """Human-readable Chinese fluid name for UI tables and exported sheets."""
    parsed = parse_solution_id(fluid_id)
    if parsed is not None:
        sk, pct = parsed
        p_str = f"{pct:.2f}".rstrip("0").rstrip(".")
        return f"{AQUEOUS_SOLUTIONS[sk].label_cn} {p_str}% (wt)"
    entry = FLUID_BY_ID.get(fluid_id)
    if entry is not None:
        return entry.label
    return str(fluid_id)

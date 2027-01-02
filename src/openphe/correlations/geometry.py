"""Correlation conventions. Keep source evidence separate from solver choices."""
from __future__ import annotations

from ..models.plate import ChannelGeometry, PlateGeometry

# Original-source conventions are independent of OpenPHE's computational basis.
# Never infer an original diameter from an implementation or a different paper.
_PENDING = "待核"
_NA = "不适用"
_HAN = ("2b/Φ", _PENDING, "Han 冷凝式 1–3，b=p−δ")
_ORIGINAL_BASES = {
    "Martin1996": ("2b/Φ", _PENDING, "VDI N6 式 4–6，理想 b=2â"),
    "Martin1996Smooth": ("2b/Φ", _PENDING, "Martin 基式，Re 1800–2200 为 OpenPHE 工程过渡"),
    "Dovic2009": (_PENDING, _PENDING, "另有单元流道尺度换算"),
    "Wanniarachchi1995": (_PENDING, _PENDING, ""),
    "MuleyManglik1999": (_PENDING, _PENDING, ""),
    "Kumar1984": (_PENDING, _PENDING, ""),
    "ChisholmWanniarachchi1992": (_PENDING, _PENDING, ""),
    "CustomPowerLaw": (_NA, _NA, "用户标定依赖当前几何"),
    "Amalfi2016": ("2b/Φ", _PENDING, "Part 2 式 15 后，流动截面 bW"),
    "Longo2015": ("2b (2016 IRACC)", "投影面积 (2016 IRACC)", "2016 Purdue IRACC 实验还原用 S=N·L·W 与 d_h=2b；2015 IJHMT 原文 PDF 待逐式核对，软件默认 A_plate 可选投影换算"),
    "HanLeeKim2003": (_PENDING, _PENDING, "蒸发"),
    "Huang2012": ("气泡脱离直径 d_b", _PENDING, "仅核沸腾项采用 d_b，流道压降仍用 Dh"),
    "LongoCond2015": (_PENDING, "投影面积", "冷凝式 5–9，按 hA 守恒转换"),
    "HanLeeKimCond2003": _HAN,
    "HanLeeKimCond2003Core": _HAN,
    "YanLioLin1999": (_PENDING, _PENDING, ""),
    "YanLioLin1999Core": (_PENDING, _PENDING, ""),
    "Shah2016": ("圆管内径", _NA, "使用 1979 圆管式的板换适配"),
    "Amalfi2016DP": ("2b/Φ", _NA, "Part 1 式 18，Part 2 式 7–8，Fanning ×4"),
    "Friedel1979": ("圆管内径", _NA, "板换适配"),
    "MSH1986": ("圆管内径", _NA, "板换适配"),
    "LockhartMartinelli": (_PENDING, _NA, "板换适配"),
    "Homogeneous": (_NA, _NA, "均相混合物"),
}


def geometry_basis(corr: str, category: str) -> dict[str, str]:
    diameter, area, note = _ORIGINAL_BASES.get(corr, (_PENDING, _PENDING, ""))
    friction = category in ("single_phase_dp", "two_phase_dp")
    if friction:
        area = _NA
    length = "2b" if corr in _GAP_MODELS else "2b/Φ"
    if corr == "Huang2012" and not friction:
        length = "气泡脱离直径 d_b"
    return dict(solver_diameter=length, solver_area=_NA if friction else "A_plate",
                original_diameter=diameter, original_area=area, note=note)


def basis_label(corr: str, category: str) -> str:
    basis = geometry_basis(corr, category)
    text = f"{corr} 原文特征长度={basis['original_diameter']}"
    if basis["solver_area"] != _NA:
        text += f"，面积={basis['original_area']}"
    return text


# Offline only. No user-entered name can switch a production pressure model.
_GAP_MODELS = frozenset({"HL03_gapDh"})
_TRANSVERSE = frozenset({"Kumar1984", "Wanniarachchi1995", "HanLeeKim2003", "HanLeeKimCond2003"})


def gap_diameter(gap: float) -> float:
    """Full clear gap, in the input length unit. No plate thickness or Phi."""
    return 2 * gap


def diameter_mm(corr: str, channel: ChannelGeometry) -> float:
    """Hydraulic length, independent of bubble departure or plate wall thickness."""
    if corr in _GAP_MODELS:
        return gap_diameter(channel.b_mm)
    return channel.De_mm


def flow_angle(plate: PlateGeometry, channel: ChannelGeometry) -> float:
    """Effective angle for models evaluating a single equivalent channel."""
    return plate.effective_mixed_beta if plate.thermal_mixing else channel.beta


def formula_angle(corr: str, beta_flow: float) -> float:
    """Input already normalized by PlateGeometry. Empirical limits stay in the fit."""
    return 90. - beta_flow if corr in _TRANSVERSE else beta_flow


def area_ratio(plate: PlateGeometry) -> float:
    """Use the shared plate area, including catalog overrides, never a side Phi."""
    return plate.A_plate_m2 / plate.A_proj_m2


def projected_to_plate(plate: PlateGeometry, value: float) -> float:
    """Convert an HTC or heat flux, preserving hA or qA, respectively."""
    return value * plate.A_proj_m2 / plate.A_plate_m2


def resolved_basis(plate: PlateGeometry, side: str, corr: str, category: str) -> dict:
    """Expose actual channel geometry alongside the literature metadata."""
    cg = plate.side_geometry(side)
    basis = geometry_basis(corr, category)
    dh = diameter_mm(corr, cg)
    label = f"流道 Dh={dh:.4f} mm"
    if category.startswith("single_phase") and plate.thermal_mixing:
        label += "，H/M/L 分角计算"
    elif corr in _TRANSVERSE or corr == "HanLeeKimCond2003Core":
        axis = "横向" if corr in _TRANSVERSE else "流向"
        angle = formula_angle(corr, flow_angle(plate, cg))
        label += f"，{axis}角输入 {angle:g}°（限幅前）"
    elif corr == "ChisholmWanniarachchi1992":
        label += "，传热横向角、摩擦流向角"
    if corr == "LongoCond2015" and basis["solver_area"] != _NA:
        label += f"，投影转板面 ×{projected_to_plate(plate, 1.):.6g}"
    return dict(basis, channel_diameter_mm=dh, gap_mm=cg.b_mm, applied=label)

"""Corrugated plate geometry model supporting both symmetric and asymmetric channels.

Conventions (consistent with Holger Martin 1996 / VDI Heat Atlas / Shah & Sekulić):
- ``b_press``: Full mid-surface corrugation height H (peak-to-valley, excluding metal) in mm.
  The sinusoidal half-amplitude is ``a = b_press / 2``.
- ``pitch``: Corrugation wavelength (Lambda) perpendicular to ridges in mm.
- ``beta``: Chevron angle measured from the main flow direction in degrees
  (30 deg = low-theta / soft plate; 60 deg = high-theta / hard plate).
- ``kb``: Channel spacing factor (compression / brazing nesting factor).
  Fallback mean gap ``b = b_press * kb``. Direct alternatives are compressed
  pitch minus metal thickness, or single active channel volume / projected area.
- Dimensionless corrugation parameter: ``X = 2 * pi * a / pitch = pi * b_press / pitch``.
- Surface enlargement factor (Martin 1996 3-point Simpson):
  ``Phi = (1 + sqrt(1 + X^2) + 4 * sqrt(1 + X^2 / 2)) / 6``.
- Hydraulic diameter: ``De = 2 * b / Phi``.

Asymmetric channel support (e.g. wide-water / narrow-refrigerant BPHE or H+L mixed GPHE):
- Set ``asymmetric = True`` and specify independent cold-channel geometry
  (``b_press_cold``, ``pitch_cold``, ``beta_cold``, ``kb_cold``, ``D_port_cold``).
- Hot channel uses ``(b_press, pitch, beta, kb, D_port)``; cold channel uses the
  ``*_cold`` overrides (falling back to the hot value when set to 0).
- ``plate.side_geometry("hot" | "cold")`` returns exact per-side hydraulic parameters.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

# Material name -> (thermal conductivity W/(m·K), density kg/m³, max temp °C)
PLATE_MATERIALS: dict[str, tuple[float, float, float]] = {
    "SUS316L": (16.3, 7980.0, 450.0),
    "SUS304": (16.2, 7930.0, 400.0),
    "TA1 钛": (17.0, 4510.0, 300.0),
    "3003 铝合金": (160.0, 2730.0, 200.0),
    "C276 哈氏合金": (10.2, 8890.0, 400.0),
    "紫铜": (390.0, 8960.0, 250.0),
}


AREA_MODELS: tuple[str, ...] = ("core_rect", "bphe_port_net")


@dataclass(frozen=True)
class ChannelGeometry:
    """Resolved geometric & hydraulic dimensions for one side (hot or cold channel)."""

    side: str
    b_press: float
    pitch: float
    beta: float                 # Always normalized to main vertical flow axis (30=soft, 60=hard)
    kb: float
    D_port: float
    W_eff_mm: float
    L_eff_mm: float
    comp_pitch_mm: float = 0.0  # Optional catalog compressed plate pitch p = b + delta (mm)
    delta_mm: float = 0.45
    phi_override: float = 0.0   # Optional surface enlargement factor inferred from catalog A_plate

    channel_volume_ml: float = 0.0  # active fluid only, excluding ports/headers
    A_proj_m2: float = 0.0          # Optional effective projected area (m²); 0 -> W_eff * L_eff

    @property
    def _proj_mm2(self) -> float:
        if self.A_proj_m2 > 0.0:
            return self.A_proj_m2 * 1e6
        return self.W_eff_mm * self.L_eff_mm

    @property
    def active_volume_ml(self) -> float:
        return self.b_mm * self._proj_mm2 / 1000.0

    @property
    def amplitude_mm(self) -> float:
        return 0.5 * self.b_press

    @property
    def b_mm(self) -> float:
        if self.channel_volume_ml > 0:
            return 1000.0 * self.channel_volume_ml / max(self._proj_mm2, 1e-6)
        if self.comp_pitch_mm > self.delta_mm + 0.1:
            return max(0.2, self.comp_pitch_mm - self.delta_mm)
        return max(0.2, self.b_press * self.kb)

    @property
    def X(self) -> float:
        if self.pitch <= 0:
            return 0.0
        if self.channel_volume_ml > 0 or self.comp_pitch_mm > self.delta_mm + 0.1:
            # Compressed pitch p explicitly fixes net gap b = p - delta; use measured corrugation
            # full height b_press (or b_mm fallback) without dividing by kb so kb cannot distort Phi/De.
            b_eff = self.b_press if self.b_press > 0.0 else self.b_mm
        else:
            b_eff = self.b_press
        return math.pi * b_eff / self.pitch

    @property
    def b_source(self) -> str:
        if self.channel_volume_ml > 0:
            return "channel_volume_ml / A_proj"
        if self.comp_pitch_mm > self.delta_mm + 0.1:
            return "comp_pitch (p - delta)"
        return "b_press * kb"

    @property
    def phi_source(self) -> str:
        if self.phi_override > 1.0:
            return "A_plate_override / A_proj"
        return "Martin_3pt(h, pitch)"

    @property
    def Phi(self) -> float:
        if self.phi_override > 1.0:
            return max(1.02, min(1.55, self.phi_override))
        x = self.X
        return (1.0 + math.sqrt(1.0 + x * x) + 4.0 * math.sqrt(1.0 + 0.5 * x * x)) / 6.0

    @property
    def De_mm(self) -> float:
        return 2.0 * self.b_mm / max(self.Phi, 1e-6)

    @property
    def A_channel_m2(self) -> float:
        return (self.b_mm * self.W_eff_mm) * 1e-6

    @property
    def A_port_m2(self) -> float:
        d_m = self.D_port * 1e-3
        return 0.25 * math.pi * d_m * d_m


@dataclass
class PlateGeometry:
    """Single chevron plate geometric parameters (mm / deg), supporting asymmetric channels."""

    name: str = "BPHE-520x240"
    L_p: float = 526.0          # Total plate length (mm)
    W_p: float = 246.0          # Total plate width (mm)
    b_press: float = 2.20       # Peak-to-valley corrugation depth (hot side if asymmetric) (mm)
    pitch: float = 7.50         # Corrugation wavelength / pitch (hot side if asymmetric) (mm)
    beta: float = 45.0          # Chevron angle from main flow axis (hot side if asymmetric) (deg)
    delta: float = 0.45         # Plate wall thickness (mm)
    D_port: float = 54.0        # Port diameter (hot side if asymmetric) (mm)
    w_edge: float = 3.5         # Perimeter sealing rim / gasket groove width (mm)
    kb: float = 0.92            # Channel gap nesting/compression factor (hot side if asymmetric)
    material: str = "SUS316L"
    # Optional overrides from manufacturer datasheet (0 = auto-compute)
    A_plate_override: float = 0.0
    L_eff_override: float = 0.0
    W_eff_override: float = 0.0
    # Optional Catalog Direct Mode (compressed plate pitch p = b + delta, avoids guessing pitch/kb)
    comp_pitch_mm: float = 0.0
    # Chevron angle reference axis:
    #   "flow_axis"  = relative to vertical main flow axis (VDI/Martin default: 30=soft, 60=hard)
    #   "horizontal" = relative to horizontal axis (UniSim/APV/Alfa Laval style: 30=hard, 60=soft -> auto 90-beta)
    angle_convention: str = "flow_axis"
    # Optional port center-to-center distances from catalog datasheet (0 = auto)
    L_v_port: float = 0.0       # Vertical port center distance (mm)
    L_h_port: float = 0.0       # Horizontal port center distance (mm)
    # Asymmetric channel parameters (active when asymmetric=True; 0 = inherit hot-side value)
    asymmetric: bool = False
    b_press_cold: float = 0.0   # Cold channel pressing depth (mm)
    pitch_cold: float = 0.0     # Cold channel pitch (mm)
    beta_cold: float = 0.0      # Cold channel chevron angle (deg)
    kb_cold: float = 0.0        # Cold channel gap factor
    D_port_cold: float = 0.0    # Cold side port diameter (mm)
    # Thermal Mixing (H / M / L mixed plate channels in one unit)
    thermal_mixing: bool = False
    beta_H: float = 60.0        # High-theta (hard) channel chevron angle (deg)
    beta_L: float = 30.0        # Low-theta (soft) channel chevron angle (deg)
    frac_H: float = 0.50        # Fraction of H-channels (0..1)
    frac_M: float = 0.00        # Fraction of M-channels (0..1)
    frac_L: float = 0.50        # Fraction of L-channels (0..1)

    channel_volume_ml: float = 0.0
    channel_volume_cold_ml: float = 0.0
    # Effective area model:
    #   "core_rect"     = conservative rectangular core strip L_eff * W_eff (legacy default)
    #   "bphe_port_net" = BPHE net corrugated area including port-surround chevrons weighted by port_zone_eta
    area_model: str = "core_rect"
    port_zone_eta: float = 0.80
    port_collar_mm: float = 5.0

    def volume_errors(self) -> list[str]:
        volumes = (self.channel_volume_ml, self.channel_volume_cold_ml)
        if any(type(v) not in (float, int) or not 0 <= v <= 1e6 for v in volumes):
            return ["单流道净容积应为 0 至 1000000 mL，0 表示未指定"]
        if not any(volumes):
            return []
        if self.channel_volume_cold_ml and not self.asymmetric:
            return ["冷侧独立净容积仅适用于非对称板片"]
        if self.channel_volume_ml and self.comp_pitch_mm:
            return ["同侧压紧板节距与单流道净容积不能同时指定"]
        area = self.A_proj_m2 * 1e6
        if not math.isfinite(area) or area <= 0:
            return ["容积反算需要正的有效投影面积"]
        for v in volumes:
            gap = 1000.0 * v / area
            if v and (not math.isfinite(gap) or gap < 0.2 - 1e-9):
                return ["单流道净容积反算间隙应有限且至少为 0.2 mm"]
        return []

    def _normalize_beta_flow(self, raw_beta: float) -> float:
        """Convert stored angle to main-flow-axis convention (30=soft, 60=hard)."""
        if (self.angle_convention or "flow_axis").strip().lower() == "horizontal":
            return 90.0 - float(raw_beta)
        return float(raw_beta)

    def side_geometry(self, side: str = "hot") -> ChannelGeometry:
        """Return resolved ChannelGeometry for 'hot' or 'cold' side."""
        volume = self.channel_volume_ml
        s = (side or "hot").lower()
        if s == "cold" and self.asymmetric:
            bp = float(self.b_press_cold) if self.b_press_cold > 0 else float(self.b_press)
            pt = float(self.pitch_cold) if self.pitch_cold > 0 else float(self.pitch)
            bt = self._normalize_beta_flow(self.beta_cold if self.beta_cold > 0 else self.beta)
            kb = float(self.kb_cold) if self.kb_cold > 0 else float(self.kb)
            dp = float(self.D_port_cold) if self.D_port_cold > 0 else float(self.D_port)
            own_gap = self.b_press_cold > 0 or self.kb_cold > 0 or self.channel_volume_cold_ml > 0
            cp_mm = 0.0 if own_gap else float(self.comp_pitch_mm)
            if own_gap:
                volume = self.channel_volume_cold_ml
        else:
            bp = float(self.b_press)
            pt = float(self.pitch)
            bt = self._normalize_beta_flow(self.beta)
            kb = float(self.kb)
            dp = float(self.D_port)
            cp_mm = float(self.comp_pitch_mm)

        # With a directly specified gap and catalog area, infer exact Phi = A_plate / A_proj
        phi_ovr = 0.0
        a_proj = self.A_proj_m2
        if (volume > 0 or cp_mm > self.delta + 0.1) and self.A_plate_override > 0.0 and a_proj > 1e-6:
            ratio = self.A_plate_override / a_proj
            if 1.02 <= ratio <= 1.55:
                phi_ovr = ratio

        return ChannelGeometry(
            side="cold" if s == "cold" else "hot",
            b_press=bp, pitch=pt, beta=bt, kb=kb, D_port=dp,
            W_eff_mm=self.W_eff_mm, L_eff_mm=self.L_eff_mm,
            channel_volume_ml=volume, comp_pitch_mm=cp_mm, delta_mm=float(self.delta),
            phi_override=phi_ovr, A_proj_m2=a_proj,
        )

    @property
    def hot_channel(self) -> ChannelGeometry:
        return self.side_geometry("hot")

    @property
    def cold_channel(self) -> ChannelGeometry:
        return self.side_geometry("cold")

    @property
    def amplitude_mm(self) -> float:
        return self.hot_channel.amplitude_mm

    @property
    def b_mm(self) -> float:
        """Hot-side (or symmetric) mean channel spacing (mm)."""
        return self.hot_channel.b_mm

    @property
    def b_cold_mm(self) -> float:
        """Cold-side mean channel spacing (mm)."""
        return self.cold_channel.b_mm

    @property
    def b_mean_mm(self) -> float:
        """Average channel spacing across a hot+cold channel pair (mm)."""
        return 0.5 * (self.b_mm + self.b_cold_mm)

    @property
    def X(self) -> float:
        return self.hot_channel.X

    @property
    def Phi(self) -> float:
        """Effective plate surface area enlargement factor (mean of both sides if asymmetric)."""
        if self.asymmetric:
            return 0.5 * (self.hot_channel.Phi + self.cold_channel.Phi)
        return self.hot_channel.Phi

    @property
    def De_mm(self) -> float:
        """Hot-side (or symmetric) hydraulic diameter De = 2*b / Phi (mm)."""
        return self.hot_channel.De_mm

    @property
    def De_cold_mm(self) -> float:
        """Cold-side hydraulic diameter (mm)."""
        return self.cold_channel.De_mm

    @property
    def W_eff_mm(self) -> float:
        if self.W_eff_override > 0:
            return float(self.W_eff_override)
        return max(float(self.W_p) - 2.0 * float(self.w_edge), 0.5 * float(self.W_p))

    @property
    def L_eff_mm(self) -> float:
        if self.L_eff_override > 0:
            return float(self.L_eff_override)
        d_max = max(float(self.D_port), float(self.D_port_cold) if self.asymmetric else 0.0)
        if self.L_v_port > d_max + 20.0:
            return max(float(self.L_v_port) - d_max, 0.50 * float(self.L_p))
        return max(float(self.L_p) - 1.8 * d_max, 0.55 * float(self.L_p))

    def normalized_mixing_fractions(self) -> tuple[float, float, float]:
        """Return normalized (f_H, f_M, f_L) summing to 1.0."""
        fh = max(0.0, float(self.frac_H))
        fm = max(0.0, float(self.frac_M))
        fl = max(0.0, float(self.frac_L))
        tot = fh + fm + fl
        if tot <= 1e-6:
            return (0.5, 0.0, 0.5)
        return (fh / tot, fm / tot, fl / tot)

    @property
    def effective_mixed_beta(self) -> float:
        if not self.thermal_mixing:
            return self.hot_channel.beta
        fh, fm, fl = self.normalized_mixing_fractions()
        bH = self._normalize_beta_flow(self.beta_H)
        bL = self._normalize_beta_flow(self.beta_L)
        if bH < bL:
            bH, bL = bL, bH
        bm = 0.5 * (bH + bL)
        return fh * bH + fm * bm + fl * bL

    @property
    def normalized_area_model(self) -> str:
        raw = (self.area_model or "core_rect").strip().lower()
        return "bphe_port_net" if raw == "bphe_port_net" else "core_rect"

    @property
    def A_core_proj_m2(self) -> float:
        """Projected area of the central rectangular strip L_eff × W_eff (m²)."""
        return (self.L_eff_mm * self.W_eff_mm) * 1e-6

    @property
    def A_port_band_net_m2(self) -> float:
        """Geometric net corrugated projected area around/between the 4 corner ports (m²).

        Computed as inside-rim rounded-rectangle area minus the 4 circular port cutouts
        (including annular brazing collars), minus the central rectangular core strip.
        Supports asymmetric hot/cold port diameters.
        """
        w_in = self.W_eff_mm
        l_in = max(float(self.L_p) - 2.0 * float(self.w_edge), self.L_eff_mm)
        d_hot = max(0.0, float(self.D_port))
        d_cold = (
            max(0.0, float(self.D_port_cold))
            if (self.asymmetric and self.D_port_cold > 0.0)
            else d_hot
        )
        d_max = max(d_hot, d_cold)
        if self.L_h_port > 0.0 and self.L_v_port > 0.0:
            margin = min(
                0.5 * max(0.0, float(self.W_p) - float(self.L_h_port)),
                0.5 * max(0.0, float(self.L_p) - float(self.L_v_port)),
            )
            r_corner = max(
                0.0,
                min(margin, 0.5 * d_max + 6.0, 0.35 * w_in, 0.35 * l_in) - float(self.w_edge),
            )
        else:
            r_corner = max(0.0, min(0.5 * d_max, 0.25 * w_in, 0.25 * l_in))
        collar = max(0.0, min(30.0, float(self.port_collar_mm)))
        a_inside_mm2 = l_in * w_in - (4.0 - math.pi) * (r_corner * r_corner)
        a_ports_mm2 = (
            2.0 * 0.25 * math.pi * ((d_hot + 2.0 * collar) ** 2)
            + 2.0 * 0.25 * math.pi * ((d_cold + 2.0 * collar) ** 2)
        )
        a_net_m2 = max(self.A_core_proj_m2, (a_inside_mm2 - a_ports_mm2) * 1e-6)
        return max(0.0, a_net_m2 - self.A_core_proj_m2)

    @property
    def A_port_band_eff_m2(self) -> float:
        """Effective projected area contributed by port-surround chevron regions (m²)."""
        if self.normalized_area_model != "bphe_port_net":
            return 0.0
        eta = max(0.0, min(1.0, float(self.port_zone_eta)))
        return eta * self.A_port_band_net_m2

    @property
    def A_proj_m2(self) -> float:
        return self.A_core_proj_m2 + self.A_port_band_eff_m2

    @property
    def L_th_equiv_mm(self) -> float:
        """Area-equivalent projected length A_proj / W_eff (mm)."""
        return (self.A_proj_m2 * 1e6) / max(self.W_eff_mm, 1e-6)

    @property
    def L_flow_mm(self) -> float:
        """Hydraulic / gravity flow path length along one pass (mm).

        Decoupled from heat-transfer area when ``area_model == 'bphe_port_net'`` so adding
        port-surround chevron area does not artificially double-count frictional length beyond
        the port-to-port center distance ``L_v_port``.
        """
        if self.L_eff_override > 0:
            return float(self.L_eff_override)
        if self.normalized_area_model == "bphe_port_net":
            d_max = max(float(self.D_port), float(self.D_port_cold) if self.asymmetric else 0.0)
            if self.L_v_port > d_max + 20.0:
                return float(self.L_v_port)
            l_in = max(float(self.L_p) - 2.0 * float(self.w_edge), self.L_eff_mm)
            return max(self.L_eff_mm, min(l_in, float(self.L_p) - 1.15 * d_max))
        return self.L_eff_mm

    @property
    def area_source(self) -> str:
        if self.A_plate_override > 0:
            return "A_plate_override (标称指定)"
        if self.normalized_area_model == "bphe_port_net":
            eta = max(0.0, min(1.0, float(self.port_zone_eta)))
            return f"bphe_port_net (主区 + {eta:.2f}×角孔周边净人字纹)"
        return "core_rect (中心主区 L_eff×W_eff)"

    @property
    def A_plate_m2(self) -> float:
        if self.A_plate_override > 0:
            return float(self.A_plate_override)
        return self.Phi * self.A_proj_m2

    @property
    def A_channel_m2(self) -> float:
        return self.hot_channel.A_channel_m2

    @property
    def A_channel_cold_m2(self) -> float:
        return self.cold_channel.A_channel_m2

    @property
    def A_port_m2(self) -> float:
        return self.hot_channel.A_port_m2

    @property
    def k_wall(self) -> float:
        return PLATE_MATERIALS.get(self.material, (16.3, 7980.0, 450.0))[0]

    @property
    def rho_wall(self) -> float:
        return PLATE_MATERIALS.get(self.material, (16.3, 7980.0, 450.0))[1]

    @property
    def channel_area_ratio(self) -> float:
        """Ratio A_channel_hot / A_channel_cold (>1 means wider hot channel)."""
        return self.A_channel_m2 / max(self.A_channel_cold_m2, 1e-9)

    def _area_model_errors(self) -> list[str]:
        errs: list[str] = []
        raw_m = (self.area_model or "core_rect").strip().lower()
        if raw_m not in AREA_MODELS:
            errs.append(f"严重几何错误：不支持的面积模型 area_model={self.area_model!r}（仅支持 core_rect / bphe_port_net）")
        if not math.isfinite(self.port_zone_eta) or not (0.0 <= float(self.port_zone_eta) <= 1.0):
            errs.append(f"严重几何错误：角孔周边参与系数 port_zone_eta={self.port_zone_eta} 必须在 0~1 之间")
        if not math.isfinite(self.port_collar_mm) or not (0.0 <= float(self.port_collar_mm) <= 30.0):
            errs.append(f"严重几何错误：角孔封边环宽 port_collar_mm={self.port_collar_mm} 必须在 0~30 mm 之间")
        return errs

    def hard_errors(self) -> list[str]:
        """Return blocking geometric/manufacturing interference errors (must fail sizing feasibility)."""
        errs = self.volume_errors()
        errs.extend(self._area_model_errors())
        if errs:
            return errs
        if self.L_p <= 0.0 or self.W_p <= 0.0 or self.delta <= 0.0:
            errs.append(f"严重几何错误：板长/板宽/板厚必须为正 (L_p={self.L_p}, W_p={self.W_p}, δ={self.delta})")
        if self._invalid_compressed_pitch():
            errs.append("严重几何错误：压紧板节距应为 0 或至少比板厚大 0.2 mm，避免净间隙被限幅")
        sides = [("热侧", self.hot_channel), ("冷侧", self.cold_channel)] if self.asymmetric else [("", self.hot_channel)]
        for prefix, cg in sides:
            if cg.D_port <= 0.0:
                errs.append(f"严重几何错误：{prefix}角孔直径必须为正 ({cg.D_port})")
            if self.L_h_port > 0.0 and cg.D_port >= self.L_h_port:
                errs.append(f"严重几何干涉：{prefix}角孔直径 D_port={cg.D_port:.1f} mm ≥ 水平孔距 L_h={self.L_h_port:.1f} mm，左右角孔相撞")
            if self.L_v_port > 0.0 and cg.D_port >= self.L_v_port:
                errs.append(f"严重几何干涉：{prefix}角孔直径 D_port={cg.D_port:.1f} mm ≥ 垂直孔距 L_v={self.L_v_port:.1f} mm，上下角孔相撞")
            if self.L_h_port > 0.0 and (self.L_h_port + cg.D_port) > self.W_p * 1.02:
                errs.append(f"严重几何干涉：{prefix}水平孔距+角孔直径 ({self.L_h_port + cg.D_port:.1f} mm) 超过板宽 W_p ({self.W_p:.1f} mm)")
            if self.L_v_port > 0.0 and (self.L_v_port + cg.D_port) > self.L_p * 1.02:
                errs.append(f"严重几何干涉：{prefix}垂直孔距+角孔直径 ({self.L_v_port + cg.D_port:.1f} mm) 超过板长 L_p ({self.L_p:.1f} mm)")
        return errs

    def _invalid_compressed_pitch(self) -> bool:
        p = self.comp_pitch_mm
        return not math.isfinite(p) or (p != 0 and p < self.delta + 0.2 - 1e-9)

    def validate(self) -> list[str]:
        warns = self.volume_errors()
        warns.extend(self._area_model_errors())
        if warns:
            return warns
        if (self.channel_volume_ml or self.channel_volume_cold_ml) and not (
            self.L_eff_override > 0 and self.W_eff_override > 0
        ):
            warns.append("容积反算使用了估算有效尺寸，请核对净容积与投影面积是否对应同一区域")
        if self._invalid_compressed_pitch():
            warns.append("压紧板节距应为 0 或至少比板厚大 0.2 mm，当前净间隙可能已回退或限幅")
        sides = [("热侧", self.hot_channel), ("冷侧", self.cold_channel)] if self.asymmetric else [("", self.hot_channel)]
        for prefix, cg in sides:
            if cg.beta < 15.0 or cg.beta > 75.0:
                warns.append(f"{prefix}波纹角 β={cg.beta:.1f}°（主流轴基准）超出人字板有效范围 (15°~75°)，请检查是否误输 0° 搓板角或混淆水平/主流基准")
            if not (0.5 <= cg.b_mm <= 12.0):
                warns.append(f"{prefix}平均流道间隙 b={cg.b_mm:.2f} mm 超出常见工程范围 (0.5~12.0 mm)")
            if self.L_h_port > 0 and cg.D_port >= self.L_h_port:
                warns.append(f"严重几何干涉：{prefix}角孔直径 D_port={cg.D_port:.1f} mm ≥ 水平孔距 L_h={self.L_h_port:.1f} mm，左右角孔相撞！")
            elif cg.D_port >= 0.48 * self.W_p:
                warns.append(f"{prefix}角孔直径 {cg.D_port:.1f} mm 相对板宽 {self.W_p:.1f} mm 过大")
            if self.L_h_port > 0 and (self.L_h_port + cg.D_port) > self.W_p * 1.02:
                warns.append(f"{prefix}水平孔距+角孔直径 ({self.L_h_port + cg.D_port:.1f} mm) 超过板宽 W_p ({self.W_p:.1f} mm)")
            if self.L_v_port > 0 and (self.L_v_port + cg.D_port) > self.L_p * 1.02:
                warns.append(f"{prefix}垂直孔距+角孔直径 ({self.L_v_port + cg.D_port:.1f} mm) 超过板长 L_p ({self.L_p:.1f} mm)")
            if cg.Phi > 1.60:
                warns.append(f"{prefix}波纹展开系数 Φ={cg.Phi:.3f} 偏高，请核对波深与波纹节距")
        if self.L_eff_override > self.L_p * 1.02:
            warns.append(f"指定有效长度 L_eff={self.L_eff_override:.1f} mm 超过板片总长 L_p ({self.L_p:.1f} mm)")
        if self.W_eff_override > self.W_p * 1.02:
            warns.append(f"指定有效宽度 W_eff={self.W_eff_override:.1f} mm 超过板片总宽 W_p ({self.W_p:.1f} mm)")
        if self.A_plate_override > 0 and self.A_proj_m2 > 1e-6:
            a_ratio = self.A_plate_override / self.A_proj_m2
            if a_ratio < 0.65 or a_ratio > 1.55:
                warns.append(
                    f"单片面积覆盖值 {self.A_plate_override:.4f} m² 与投影面积 {self.A_proj_m2:.4f} m² 比值异常 ({a_ratio:.2f}x)，"
                    f"请核对是否误输整机总面积或英制单位 (ft²/in)"
                )
        if self.thermal_mixing:
            bH = self._normalize_beta_flow(self.beta_H)
            bL = self._normalize_beta_flow(self.beta_L)
            if bH <= bL:
                if self.angle_convention == "horizontal":
                    warns.append(
                        f"热混合板片在水平轴基准下，硬板输入角 β_H={self.beta_H:.1f}°（折合主流轴 {bH:.1f}°）"
                        f"应小于软板输入角 β_L={self.beta_L:.1f}°（折合主流轴 {bL:.1f}°），系统已按主流轴大角为硬板自动排序"
                    )
                else:
                    warns.append(f"热混合板片高角 β_H ({bH:.1f}°) 应大于低角 β_L ({bL:.1f}°)")
        return warns

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlateGeometry":
        valid = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{k: v for k, v in data.items() if k in valid})

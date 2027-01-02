"""Project container and ready-to-run engineering duty templates."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .assembly import AssemblyConfig, PassConfig
from .fluid_case import FluidStreamSpec, OperatingConditions
from .plate import PlateGeometry


@dataclass
class SolverSettings:
    """Numerical & correlation configuration."""

    property_backend: str = "auto"       # "auto" (REFPROP优先+CoolProp溶液) | "refprop" | "coolprop"
    refprop_path: str = ""               # Auto-detected from RPprefix if empty
    n_segments: int = 40
    max_iter: int = 80
    tolerance: float = 1e-4
    sp_corr_hot: str = "Martin1996"
    sp_corr_cold: str = "Martin1996"
    evap_corr: str = "Amalfi2016"
    cond_corr: str = "LongoCond2015"
    tp_dp_corr: str = "Friedel1979"
    enable_wall_viscosity: bool = True   # True -> real (mu/mu_w) iteration using segment T_wall
    # Optional calibration scaling multipliers (fitted from test bench data)
    # Legacy global multipliers (default 1.0); side-specific multipliers compose multiplicatively (global * side)
    calib_ht_scale: float = 1.0
    calib_dp_scale: float = 1.0
    calib_ht_scale_hot: float = 1.0
    calib_ht_scale_cold: float = 1.0
    calib_dp_scale_hot: float = 1.0
    calib_dp_scale_cold: float = 1.0
    # Optional custom power-law overrides when sp_corr == "CustomPowerLaw"
    custom_C: float = 0.30
    custom_m: float = 0.68
    custom_n: float = 0.333
    custom_K1: float = 1.20
    custom_n1: float = -0.25
    # Provenance tracking for library-plate calibration isolation (#04)
    calib_source_plate: str = ""
    calib_base_snapshot: dict[str, Any] = field(default_factory=dict)
    auto_mesh_refine: bool = False     # Opt-in bounded single-point grid sensitivity check
    # Configurable evaporation numerical assumptions (defaults preserve legacy behavior exactly)
    evap_dryout_blend: bool = True     # True -> legacy linear blend to vapor HTC above evap_dryout_onset
    evap_dryout_onset: float = 0.88    # Numerical transition onset quality in [0.50, 0.98]
    longo_evap_area_basis: str = "plate"   # "plate" (legacy A_plate) | "projected" (hA-conserving A_proj)
    longo_h0_mode: str = "legacy"          # "legacy" (table h0) | "heos_pf" (R1234ze(E) fluid-param estimate)

    def effective_ht_scale(self, side: str = "hot") -> float:
        """Return bounded effective heat-transfer calibration multiplier for ``side`` ('hot' | 'cold')."""
        s = (side or "hot").strip().lower()
        if s not in ("hot", "cold"):
            raise ValueError(f"无效流体侧 side={side!r}（仅支持 'hot' 或 'cold'）")
        side_mult = float(self.calib_ht_scale_hot if s == "hot" else self.calib_ht_scale_cold)
        return max(0.2, min(5.0, float(self.calib_ht_scale) * side_mult))

    def effective_dp_scale(self, side: str = "hot") -> float:
        """Return bounded effective friction/pressure-drop calibration multiplier for ``side`` ('hot' | 'cold')."""
        s = (side or "hot").strip().lower()
        if s not in ("hot", "cold"):
            raise ValueError(f"无效流体侧 side={side!r}（仅支持 'hot' 或 'cold'）")
        side_mult = float(self.calib_dp_scale_hot if s == "hot" else self.calib_dp_scale_cold)
        return max(0.2, min(5.0, float(self.calib_dp_scale) * side_mult))

    def restore_global_calibration(self) -> None:
        """Restore user's pre-library global calibration/correlation settings if current settings came from a library plate."""
        if not self.calib_source_plate:
            return
        snap = self.calib_base_snapshot or {}
        self.sp_corr_hot = str(snap.get("sp_corr_hot", "Martin1996"))
        self.sp_corr_cold = str(snap.get("sp_corr_cold", "Martin1996"))
        self.calib_ht_scale = float(snap.get("calib_ht_scale", 1.0))
        self.calib_dp_scale = float(snap.get("calib_dp_scale", 1.0))
        self.calib_ht_scale_hot = float(snap.get("calib_ht_scale_hot", 1.0))
        self.calib_ht_scale_cold = float(snap.get("calib_ht_scale_cold", 1.0))
        self.calib_dp_scale_hot = float(snap.get("calib_dp_scale_hot", 1.0))
        self.calib_dp_scale_cold = float(snap.get("calib_dp_scale_cold", 1.0))
        self.custom_C = float(snap.get("custom_C", 0.30))
        self.custom_m = float(snap.get("custom_m", 0.68))
        self.custom_n = float(snap.get("custom_n", 0.333))
        self.custom_K1 = float(snap.get("custom_K1", 1.20))
        self.custom_n1 = float(snap.get("custom_n1", -0.25))
        self.calib_source_plate = ""
        self.calib_base_snapshot = {}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SolverSettings":
        import math

        valid = {f.name for f in cls.__dataclass_fields__.values()}
        cleaned = {k: v for k, v in data.items() if k in valid}
        if "auto_mesh_refine" in cleaned and type(cleaned["auto_mesh_refine"]) is not bool:
            raise ValueError("auto_mesh_refine 必须为布尔值")
        if "evap_dryout_blend" in cleaned and type(cleaned["evap_dryout_blend"]) is not bool:
            raise ValueError("evap_dryout_blend 必须为布尔值")
        for scale_key in (
            "calib_ht_scale",
            "calib_dp_scale",
            "calib_ht_scale_hot",
            "calib_ht_scale_cold",
            "calib_dp_scale_hot",
            "calib_dp_scale_cold",
        ):
            if scale_key in cleaned:
                raw_s = cleaned[scale_key]
                if type(raw_s) is bool or not isinstance(raw_s, (int, float)):
                    raise ValueError(f"{scale_key} 必须为正有限实数")
                val_s = float(raw_s)
                if not math.isfinite(val_s) or val_s <= 0.0:
                    raise ValueError(f"{scale_key} 必须为正有限实数")
                cleaned[scale_key] = val_s
        if "evap_dryout_onset" in cleaned:
            raw_onset = cleaned["evap_dryout_onset"]
            if type(raw_onset) is bool or not isinstance(raw_onset, (int, float)):
                raise ValueError("evap_dryout_onset 必须为 [0.50, 0.98] 范围内的有限实数")
            onset = float(raw_onset)
            if not math.isfinite(onset) or not (0.50 <= onset <= 0.98):
                raise ValueError("evap_dryout_onset 必须在 [0.50, 0.98] 范围内")
            cleaned["evap_dryout_onset"] = onset
        if "longo_evap_area_basis" in cleaned:
            basis = str(cleaned["longo_evap_area_basis"]).strip().lower()
            if basis not in ("plate", "projected"):
                raise ValueError("longo_evap_area_basis 必须为 'plate' 或 'projected'")
            cleaned["longo_evap_area_basis"] = basis
        if "longo_h0_mode" in cleaned:
            mode = str(cleaned["longo_h0_mode"]).strip().lower()
            if mode not in ("legacy", "heos_pf"):
                raise ValueError("longo_h0_mode 必须为 'legacy' 或 'heos_pf'")
            cleaned["longo_h0_mode"] = mode
        if "calib_base_snapshot" in cleaned and not isinstance(cleaned["calib_base_snapshot"], dict):
            cleaned["calib_base_snapshot"] = {}
        return cls(**cleaned)


@dataclass
class PHEProject:
    """Complete serializable heat exchanger simulation project."""

    name: str = "未命名板换项目"
    notes: str = ""
    plate: PlateGeometry = field(default_factory=PlateGeometry)
    assembly: AssemblyConfig = field(default_factory=AssemblyConfig)
    passes: PassConfig = field(default_factory=PassConfig)
    operating: OperatingConditions = field(default_factory=OperatingConditions)
    solver: SolverSettings = field(default_factory=SolverSettings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "openphe.v1",
            "name": self.name,
            "notes": self.notes,
            "plate": self.plate.to_dict(),
            "assembly": self.assembly.to_dict(),
            "passes": self.passes.to_dict(),
            "operating": self.operating.to_dict(),
            "solver": self.solver.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PHEProject":
        passes = dict(data.get("passes", {}))
        # Earlier Studio versions persisted these overrides alongside stale defaults.
        if "flow_arrangement" in passes:
            passes["arrangement"] = passes.pop("flow_arrangement")
        if "nozzle_layout" in data.get("assembly", {}):
            passes["nozzle_layout"] = data["assembly"]["nozzle_layout"]
        if passes.get("arrangement", "counter") not in ("counter", "parallel") or passes.get("nozzle_layout", "U") not in ("U", "Z"):
            raise ValueError("无效的流向或接管布置")
        return cls(
            name=data.get("name", "未命名板换项目"),
            notes=data.get("notes", ""),
            plate=PlateGeometry.from_dict(data.get("plate", {})),
            assembly=AssemblyConfig.from_dict(data.get("assembly", {})),
            passes=PassConfig.from_dict(passes),
            operating=OperatingConditions.from_dict(data.get("operating", {})),
            solver=SolverSettings.from_dict(data.get("solver", {})),
        )

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "PHEProject":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(raw)


def make_template_project(template_key: str) -> PHEProject:
    """Create a realistic engineering preset for each supported duty mode."""
    if template_key == "glycol_chiller":
        return PHEProject(
            name="水-丙二醇 35% 钎焊换热器",
            plate=PlateGeometry(
                name="BPHE-526x246",
                L_p=526.0, W_p=246.0, b_press=2.0, pitch=7.0,
                beta=45.0, delta=0.45, D_port=54.0, w_edge=3.5, kb=0.90, material="SUS316L",
                area_model="bphe_port_net",
            ),
            assembly=AssemblyConfig(exchanger_type="brazed", n_total=50, braze_filler="Cu", t_cover_mm=4.0, P_design_MPa=3.0),
            passes=PassConfig(n_pass_hot=1, n_pass_cold=1, arrangement="counter", nozzle_layout="U"),
            operating=OperatingConditions(
                duty_mode="liquid_liquid",
                hot=FluidStreamSpec(fluid_id="Water", flow_value=12.0, flow_unit="m³/h", T_in_C=35.0, P_in_kPa=300.0),
                cold=FluidStreamSpec(fluid_id="INCOMP::MPG-35%", concentration_pct=35.0, flow_value=12.0, flow_unit="m³/h", T_in_C=5.0, P_in_kPa=300.0),
            ),
        )

    if template_key == "evaporator":
        return PHEProject(
            name="R410A-丙二醇 30% 钎焊蒸发器",
            plate=PlateGeometry(
                name="BPHE-Evap-526x246",
                L_p=526.0, W_p=246.0, b_press=2.0, pitch=7.0,
                beta=60.0, delta=0.45, D_port=48.0, w_edge=3.5, kb=0.90, material="SUS316L",
                area_model="bphe_port_net",
            ),
            assembly=AssemblyConfig(exchanger_type="brazed", n_total=46, braze_filler="Cu", t_cover_mm=4.0, P_design_MPa=4.5),
            passes=PassConfig(n_pass_hot=1, n_pass_cold=1, arrangement="counter", nozzle_layout="U"),
            operating=OperatingConditions(
                duty_mode="evaporator",
                hot=FluidStreamSpec(
                    fluid_id="INCOMP::MPG-30%", concentration_pct=30.0, phase_mode="single_phase",
                    flow_value=10.0, flow_unit="m³/h", T_in_C=12.0, P_in_kPa=350.0,
                ),
                cold=FluidStreamSpec(
                    fluid_id="R410A", phase_mode="evap",
                    flow_value=0.25, flow_unit="kg/s", T_in_C=2.0, P_in_kPa=853.0,
                    use_inlet_quality=True, x_in=0.22,
                ),
            ),
        )

    if template_key == "condenser":
        return PHEProject(
            name="R410A-水 钎焊冷凝器",
            plate=PlateGeometry(
                name="BPHE-Cond-526x246",
                L_p=526.0, W_p=246.0, b_press=2.0, pitch=7.0,
                beta=60.0, delta=0.45, D_port=48.0, w_edge=3.5, kb=0.90, material="SUS316L",
                area_model="bphe_port_net",
            ),
            assembly=AssemblyConfig(exchanger_type="brazed", n_total=46, braze_filler="Cu", t_cover_mm=4.0, P_design_MPa=4.5),
            passes=PassConfig(n_pass_hot=1, n_pass_cold=1, arrangement="counter", nozzle_layout="U"),
            operating=OperatingConditions(
                duty_mode="condenser",
                hot=FluidStreamSpec(
                    fluid_id="R410A", phase_mode="cond",
                    flow_value=0.35, flow_unit="kg/s", T_in_C=72.0, P_in_kPa=2730.0,
                    use_inlet_quality=False, x_in=1.0,
                ),
                cold=FluidStreamSpec(
                    fluid_id="Water", phase_mode="single_phase",
                    flow_value=12.0, flow_unit="m³/h", T_in_C=30.0, P_in_kPa=350.0,
                ),
            ),
        )

    if template_key == "asym_evaporator":
        return PHEProject(
            name="R410A-丙二醇 非对称宽窄通道蒸发器",
            plate=PlateGeometry(
                name="Open-BPHE-Asy526",
                L_p=526.0, W_p=246.0, b_press=2.60, pitch=7.50,
                beta=45.0, delta=0.45, D_port=54.0, w_edge=3.5, kb=0.92, material="SUS316L",
                asymmetric=True, b_press_cold=1.45, pitch_cold=6.50, beta_cold=60.0, kb_cold=0.88, D_port_cold=36.0,
                area_model="bphe_port_net",
            ),
            assembly=AssemblyConfig(exchanger_type="brazed", n_total=46, braze_filler="Cu", t_cover_mm=4.0, P_design_MPa=4.5),
            passes=PassConfig(n_pass_hot=1, n_pass_cold=1, arrangement="counter", nozzle_layout="U"),
            operating=OperatingConditions(
                duty_mode="evaporator",
                hot=FluidStreamSpec(
                    fluid_id="INCOMP::MPG-30%", concentration_pct=30.0, phase_mode="single_phase",
                    flow_value=12.0, flow_unit="m³/h", T_in_C=12.0, P_in_kPa=350.0,
                ),
                cold=FluidStreamSpec(
                    fluid_id="R410A", phase_mode="evap",
                    flow_value=0.25, flow_unit="kg/s", T_in_C=2.0, P_in_kPa=853.0,
                    use_inlet_quality=True, x_in=0.22,
                ),
            ),
        )

    if template_key == "gasketed_water":
        return PHEProject(
            name="水-水 可拆卸垫片式板换",
            plate=PlateGeometry(
                name="GPHE-860x300",
                L_p=860.0, W_p=300.0, b_press=3.0, pitch=10.0,
                beta=45.0, delta=0.50, D_port=65.0, w_edge=4.0, kb=0.95, material="SUS304",
                area_model="core_rect",
            ),
            assembly=AssemblyConfig(
                exchanger_type="gasketed", n_total=61,
                gasket_material="EPDM", t_gasket_mm=3.0, t_frame_fixed_mm=30.0, t_frame_movable_mm=25.0,
                P_design_MPa=1.6, T_design_C=130.0,
            ),
            passes=PassConfig(n_pass_hot=1, n_pass_cold=1, arrangement="counter", nozzle_layout="U"),
            operating=OperatingConditions(
                duty_mode="liquid_liquid",
                hot=FluidStreamSpec(fluid_id="Water", flow_value=8.0, flow_unit="kg/s", T_in_C=80.0, P_in_kPa=400.0),
                cold=FluidStreamSpec(fluid_id="Water", flow_value=8.0, flow_unit="kg/s", T_in_C=35.0, P_in_kPa=400.0),
            ),
        )

    # Default: liquid_liquid water-water BPHE
    return make_template_project("glycol_chiller")

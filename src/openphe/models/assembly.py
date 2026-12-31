"""Exchanger assembly & multi-pass flow topology models (BPHE vs GPHE)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

GASKET_MATERIALS: tuple[str, ...] = ("EPDM", "NBR", "FKM (氟橡胶)", "HNBR", "PTFE")
GASKET_MAX_TEMP_C: dict[str, float] = {
    "EPDM": 150.0,
    "NBR": 110.0,
    "FKM (氟橡胶)": 180.0,
    "HNBR": 140.0,
    "PTFE": 200.0,
}
BRAZE_FILLERS: tuple[tuple[str, str], ...] = (
    ("铜钎焊 (Cu)", "Cu"),
    ("镍钎焊 (Ni)", "Ni"),
    ("全不锈钢自钎 (SS)", "SS"),
    ("铝钎焊 (Al-Si)", "Al"),
)
BRAZE_MAX_TEMP_C: dict[str, float] = {
    "Cu": 225.0,
    "Ni": 400.0,
    "SS": 400.0,
    "Al": 150.0,
}


def normalize_braze_filler(value: str) -> str:
    """Normalize legacy display strings (e.g. 'Copper (纯铜钎焊)') to canonical codes ('Cu'/'Ni'/'SS'/'Al')."""
    s = str(value or "Cu").strip()
    if s in BRAZE_MAX_TEMP_C:
        return s
    su = s.upper()
    if "NI" in su or "镍" in s:
        return "Ni"
    if "SS" in su or "STAINLESS" in su or "不锈钢" in s:
        return "SS"
    if "AL" in su or "铝" in s:
        return "Al"
    return "Cu"


@dataclass
class AssemblyConfig:
    """Exchanger structural assembly supporting native BPHE and GPHE modes."""

    exchanger_type: str = "brazed"     # "brazed" (BPHE) | "gasketed" (GPHE)
    n_total: int = 50                  # Total plates including 2 outer/end plates
    # Brazed PHE specific parameters
    braze_filler: str = "Cu"           # Cu / Ni / SS / Al
    t_cover_mm: float = 4.0            # Front/rear stainless/aluminum cover plate thickness
    t_braze_mm: float = 0.05           # Braze foil allowance per plate pitch
    # Gasketed PHE specific parameters
    gasket_material: str = "EPDM"
    t_gasket_mm: float = 3.0           # Compressed gasket thickness
    t_frame_fixed_mm: float = 30.0     # Fixed pressure plate thickness
    t_frame_movable_mm: float = 25.0   # Movable pressure plate thickness
    # Design rating
    P_design_MPa: float = 3.0
    T_design_C: float = 200.0
    # Approved plate-library rating snapshot (persisted when loaded from PlateLibrary; cleared when customized, R7-03)
    library_source_plate: str = ""
    library_n_min: int = 0
    library_n_max: int = 0
    library_P_design_MPa: float = 0.0
    library_geom_digest: str = ""
    # Installation orientation & vertical flow direction
    orientation: str = "vertical"      # "vertical" (立式) | "horizontal" (卧式)
    hot_flow_dir: str = "down"         # "down" (顺重力向下) | "up" (逆重力向上)
    cold_flow_dir: str = "up"          # "up" (逆重力向上) | "down" (顺重力向下)

    def __post_init__(self) -> None:
        self.braze_filler = normalize_braze_filler(self.braze_filler)

    @property
    def is_brazed(self) -> bool:
        return self.exchanger_type.lower() == "brazed"

    @property
    def n_thermal_plates(self) -> int:
        """Number of thermally effective plates N_e = N_total - 2."""
        return max(1, int(self.n_total) - 2)

    @property
    def n_channels_total(self) -> int:
        """Total flow channels N_ch = N_total - 1."""
        return max(2, int(self.n_total) - 1)

    @property
    def n_channels_hot(self) -> int:
        return (self.n_channels_total + 1) // 2

    @property
    def n_channels_cold(self) -> int:
        return self.n_channels_total - self.n_channels_hot

    def plate_pitch_mm(self, b_mm: float, delta_mm: float, b_cold_mm: float | None = None) -> float:
        """Mean physical stacking pitch between adjacent plate mid-planes (mm)."""
        b_avg = float(b_mm) if b_cold_mm is None else 0.5 * (float(b_mm) + float(b_cold_mm))
        if self.is_brazed:
            return b_avg + float(delta_mm) + float(self.t_braze_mm)
        return max(b_avg, float(self.t_gasket_mm)) + float(delta_mm)

    def bundle_length_mm(self, b_mm: float, delta_mm: float, b_cold_mm: float | None = None) -> float:
        """Overall exchanger depth / thickness including end/frame plates (mm)."""
        b_h = float(b_mm)
        b_c = b_h if b_cold_mm is None else float(b_cold_mm)
        if self.is_brazed:
            pack = (
                self.n_channels_hot * b_h
                + self.n_channels_cold * b_c
                + self.n_thermal_plates * (float(delta_mm) + float(self.t_braze_mm))
            )
            return pack + 2.0 * float(self.t_cover_mm)
        pack = (
            self.n_channels_hot * max(b_h, float(self.t_gasket_mm))
            + self.n_channels_cold * max(b_c, float(self.t_gasket_mm))
            + self.n_thermal_plates * float(delta_mm)
        )
        return pack + float(self.t_frame_fixed_mm) + float(self.t_frame_movable_mm)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AssemblyConfig":
        valid = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{k: v for k, v in data.items() if k in valid})


@dataclass
class PassConfig:
    """Multi-pass flow arrangement configuration."""

    n_pass_hot: int = 1
    n_pass_cold: int = 1
    arrangement: str = "counter"       # "counter" (逆流) | "parallel" (并流)
    nozzle_layout: str = "U"           # "U" (同侧接管) | "Z" (异侧接管)

    @property
    def label(self) -> str:
        return f"{self.n_pass_hot}{self.nozzle_layout}/{self.n_pass_cold}{self.nozzle_layout}"

    def channels_per_pass(self, total_side_channels: int, n_pass: int) -> list[int]:
        """Distribute channels evenly across passes (clamping n_pass <= total_side_channels)."""
        tot = max(1, int(total_side_channels))
        np_c = max(1, min(int(n_pass), tot))
        base = tot // np_c
        rem = tot - base * np_c
        return [base + (1 if i < rem else 0) for i in range(np_c)]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PassConfig":
        valid = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{k: v for k, v in data.items() if k in valid})


def resolve_flow_directions(
    asm: AssemblyConfig,
    passes: PassConfig,
    n_pass_hot: int | None = None,
    n_pass_cold: int | None = None,
) -> dict[str, Any]:
    """Single source of truth for per-pass vertical flow directions and physical port topology (P1-2, P2-4).

    Convention (shared identically with ``build_multipass_topology``):
    - Hot pass 0 flows in ``asm.hot_flow_dir`` and alternates direction each turn.
    - For ``parallel`` flow: cold pass 0 enters the same end as hot pass 0 and flows in the same direction.
    - For ``counter`` flow: the cold LAST pass (pass ``nc - 1``, adjacent to hot pass 0) flows OPPOSITE
      to hot pass 0 so the hottest interface is true counterflow; cold pass 0 direction follows by parity
      (opposite to hot pass 0 when ``nc`` is odd, same direction as hot pass 0 when ``nc`` is even).
    - Physical nozzles never overlap: odd-pass outlets exit at the opposite elevation (front for U, rear for Z);
      even-pass outlets return to the inlet elevation on the opposite cover plate (front <-> rear).
    """
    nh = max(1, int(n_pass_hot if n_pass_hot is not None else passes.n_pass_hot))
    nc = max(1, int(n_pass_cold if n_pass_cold is not None else passes.n_pass_cold))
    is_parallel = passes.arrangement == "parallel"
    is_z = (passes.nozzle_layout or "U") == "Z"
    hot_dir = "up" if asm.hot_flow_dir == "up" else "down"
    raw_cold_dir = "up" if asm.cold_flow_dir == "up" else "down"

    s_h0 = 1.0 if hot_dir == "up" else -1.0
    if is_parallel:
        s_c0_expected = s_h0
    else:
        # Cold last pass (nc - 1) faces hot pass 0 and flows opposite (-s_h0)
        s_c_last = -s_h0
        s_c0_expected = s_c_last * (1.0 if ((nc - 1) % 2 == 0) else -1.0)
    expected_cold_dir = "up" if s_c0_expected > 0 else "down"

    conflict = (asm.orientation != "horizontal") and (raw_cold_dir != expected_cold_dir)
    # In vertical installations, enforce physical consistency with pass topology & flow arrangement.
    eff_cold_dir = expected_cold_dir if asm.orientation != "horizontal" else raw_cold_dir

    s_c0 = 1.0 if eff_cold_dir == "up" else -1.0
    hot_pass_signs = [s_h0 * (1.0 if (p % 2 == 0) else -1.0) for p in range(nh)]
    cold_pass_signs = [s_c0 * (1.0 if (p % 2 == 0) else -1.0) for p in range(nc)]

    hot_in_port = "top" if hot_dir == "down" else "bottom"
    hot_out_port = ("bottom" if hot_in_port == "top" else "top") if (nh % 2 == 1) else hot_in_port
    cold_in_port = "top" if eff_cold_dir == "down" else "bottom"
    cold_out_port = ("bottom" if cold_in_port == "top" else "top") if (nc % 2 == 1) else cold_in_port

    # Non-overlapping cover face assignment (front vs rear) for 3D and mechanical port mapping (P2-4)
    hot_in_face = "front"
    hot_out_face = ("rear" if is_z else "front") if (nh % 2 == 1) else "rear"
    if (not is_parallel) and (nc % 2 == 0):
        # Counterflow even cold pass: cold pass 0 enters rear end of pack, last pass exits front facing hot inlet
        cold_in_face = "rear"
        cold_out_face = "front"
    else:
        cold_in_face = "front"
        cold_out_face = ("rear" if is_z else "front") if (nc % 2 == 1) else "rear"

    warning = ""
    if conflict:
        arr_cn = "并流" if is_parallel else "逆流"
        h_cn = "向上" if hot_dir == "up" else "向下"
        c_raw_cn = "向上" if raw_cold_dir == "up" else "向下"
        c_eff_cn = "向上" if eff_cold_dir == "up" else "向下"
        warning = (
            f"立式{arr_cn}（{nh}/{nc}流程）下热侧首程{h_cn}而冷侧首程设为{c_raw_cn}，存在流向与静压方向矛盾，"
            f"已按{arr_cn}流程拓扑自动统一冷侧首程为{c_eff_cn}"
        )

    return {
        "hot_flow_dir": hot_dir,
        "cold_flow_dir": eff_cold_dir,
        "raw_cold_flow_dir": raw_cold_dir,
        "conflict": conflict,
        "warning": warning,
        "hot_pass_signs": hot_pass_signs,
        "cold_pass_signs": cold_pass_signs,
        "hot_in_port": hot_in_port,
        "hot_out_port": hot_out_port,
        "cold_in_port": cold_in_port,
        "cold_out_port": cold_out_port,
        "hot_in_face": hot_in_face,
        "hot_out_face": hot_out_face,
        "cold_in_face": cold_in_face,
        "cold_out_face": cold_out_face,
    }

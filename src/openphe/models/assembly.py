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
    # Installation orientation & vertical flow direction
    orientation: str = "vertical"      # "vertical" (立式) | "horizontal" (卧式)
    hot_flow_dir: str = "down"         # "down" (顺重力向下) | "up" (逆重力向上)
    cold_flow_dir: str = "up"          # "up" (逆重力向上) | "down" (顺重力向下)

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
        if b_cold_mm is None:
            pitch = self.plate_pitch_mm(b_mm, delta_mm)
            pack = self.n_thermal_plates * pitch
        else:
            if self.is_brazed:
                pack = (
                    self.n_channels_hot * float(b_mm)
                    + self.n_channels_cold * float(b_cold_mm)
                    + self.n_thermal_plates * (float(delta_mm) + float(self.t_braze_mm))
                )
            else:
                pack = (
                    self.n_channels_hot * max(float(b_mm), float(self.t_gasket_mm))
                    + self.n_channels_cold * max(float(b_cold_mm), float(self.t_gasket_mm))
                    + self.n_thermal_plates * float(delta_mm)
                )
        if self.is_brazed:
            return pack + 2.0 * float(self.t_cover_mm)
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

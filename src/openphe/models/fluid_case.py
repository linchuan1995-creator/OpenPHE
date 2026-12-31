"""Fluid stream operating conditions and flow unit conversions."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

FLOW_UNITS: tuple[str, ...] = ("kg/s", "kg/h", "t/h", "m³/h", "L/min")
VOLUMETRIC_UNITS: frozenset[str] = frozenset({"m³/h", "L/min"})

UNIT_SPIN_LIMITS: dict[str, tuple[float, float, int, float]] = {
    "kg/s": (0.0001, 2000.0, 4, 0.1),
    "kg/h": (0.1, 7200000.0, 2, 10.0),
    "t/h": (0.0001, 7200.0, 4, 0.5),
    "m³/h": (0.001, 7200.0, 3, 0.5),
    "L/min": (0.01, 120000.0, 2, 5.0),
}


_UNIT_ALIASES: dict[str, str] = {
    "kg/s": "kg/s",
    "kg/h": "kg/h",
    "t/h": "t/h",
    "m³/h": "m³/h",
    "m3/h": "m³/h",
    "l/min": "L/min",
    "L/min": "L/min",
}


def normalize_flow_unit(unit: str) -> str:
    """Normalize common ASCII/Unicode flow unit strings or raise ValueError if unknown."""
    key = (unit or "").strip()
    norm = _UNIT_ALIASES.get(key) or _UNIT_ALIASES.get(key.lower())
    if norm is None:
        raise ValueError(f"不支持的流量单位: {unit!r}（支持: {', '.join(FLOW_UNITS)}）")
    return norm


def kgs_to_unit(m_dot_kgs: float, unit: str, rho: float = 1000.0) -> float:
    m = float(m_dot_kgs)
    r = max(float(rho), 1e-4)
    u = normalize_flow_unit(unit)
    if u == "kg/s":
        return m
    if u == "kg/h":
        return m * 3600.0
    if u == "t/h":
        return m * 3.6
    if u == "m³/h":
        return (m / r) * 3600.0
    if u == "L/min":
        return (m / r) * 60000.0
    raise ValueError(f"不支持的流量单位: {unit!r}")


def unit_to_kgs(value: float, unit: str, rho: float = 1000.0) -> float:
    v = float(value)
    r = max(float(rho), 1e-4)
    u = normalize_flow_unit(unit)
    if u == "kg/s":
        return v
    if u == "kg/h":
        return v / 3600.0
    if u == "t/h":
        return v / 3.6
    if u == "m³/h":
        return (v / 3600.0) * r
    if u == "L/min":
        return (v / 60000.0) * r
    raise ValueError(f"不支持的流量单位: {unit!r}")


@dataclass
class FluidStreamSpec:
    """Single-side (hot or cold) fluid and inlet boundary state."""

    fluid_id: str = "Water"            # Canonical fluid ID (e.g. "Water", "R410A", "INCOMP::MPG-35%")
    concentration_pct: float = 30.0    # For aqueous solutions (0-60%)
    conc_basis: str = "wt%"            # "wt%" (mass fraction) | "vol%" (volume fraction)
    phase_mode: str = "auto"           # "auto" | "single_phase" | "evap" | "cond"
    flow_value: float = 3.0            # Flow rate in user's chosen unit
    flow_unit: str = "kg/s"            # "kg/s" | "kg/h" | "t/h" | "m³/h" | "L/min"
    T_in_C: float = 60.0               # Inlet temperature (°C) (used if single-phase or superheated/subcooled)
    P_in_kPa: float = 400.0            # Inlet absolute pressure (kPa)
    use_inlet_quality: bool = False    # True -> specify inlet vapor quality x_in instead of T_in_C
    x_in: float = 0.20                 # Inlet vapor mass quality (0..1) when use_inlet_quality=True
    use_subcooled_liq_inlet: bool = False  # True -> compute x_in by isenthalpic expansion from T_liq_before_txv_C
    T_liq_before_txv_C: float = 38.0   # Liquid refrigerant temperature before expansion valve (°C)
    dP_distributor_kPa: float = 0.0    # Inlet distributor throttling pressure drop (kPa, e.g. DX evaporator)
    inlet_state_location: str = "nozzle"  # Measurement plane for T_in_C / x_in: "nozzle" | "post_distributor" | "first_cell_face" (R7-06)
    oil_free: bool = True              # True -> oil-free compressor (magnetic/centrifugal/oil-free scroll, 0% oil)
    oil_conc_pct: float = 0.0          # Lubricant mass fraction (%) when oil_free=False (0..5%)
    dP_allow_kPa: float = 50.0         # Allowable pressure drop (kPa)
    R_fouling: float = 0.00002         # Fouling thermal resistance (m²·K/W)

    # Measured K values based on full port mass flux, replacing legacy port K.
    local_loss_k: list[float] | None = None  # inlet port, distribution, turn, collection, outlet port
    inventory_model: str = "homogeneous"  # Channel inventory only: homogeneous or zivi

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FluidStreamSpec":
        valid = {f.name for f in cls.__dataclass_fields__.values()}
        stream = cls(**{k: v for k, v in data.items() if k in valid})
        if stream.fluid_id.startswith("SOL::"):
            from ..properties.catalog import checked_solution_id
            stream.fluid_id = checked_solution_id(stream.fluid_id[5:], stream.concentration_pct, stream.conc_basis)
        return stream


@dataclass
class OperatingConditions:
    """Hot and cold stream boundary conditions."""

    duty_mode: str = "liquid_liquid"   # "liquid_liquid" | "evaporator" | "condenser" | "economizer"
    hot: FluidStreamSpec = field(default_factory=lambda: FluidStreamSpec(
        fluid_id="Water", flow_value=3.0, flow_unit="kg/s", T_in_C=60.0, P_in_kPa=400.0
    ))
    cold: FluidStreamSpec = field(default_factory=lambda: FluidStreamSpec(
        fluid_id="INCOMP::MPG-30%", concentration_pct=30.0, flow_value=3.0, flow_unit="kg/s", T_in_C=15.0, P_in_kPa=400.0
    ))

    def to_dict(self) -> dict[str, Any]:
        return {"duty_mode": self.duty_mode, "hot": self.hot.to_dict(), "cold": self.cold.to_dict()}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OperatingConditions":
        return cls(
            duty_mode=data.get("duty_mode", "liquid_liquid"),
            hot=FluidStreamSpec.from_dict(data.get("hot", {})),
            cold=FluidStreamSpec.from_dict(data.get("cold", {})),
        )

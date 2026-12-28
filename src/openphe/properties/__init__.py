"""Dual thermophysical property engine (NIST REFPROP 10 + CoolProp)."""

from .catalog import (
    AQUEOUS_SOLUTIONS,
    FLUID_CATEGORIES,
    FluidEntry,
    build_solution_id,
    friendly_fluid_label,
    parse_solution_id,
    vol_to_wt_pct,
    wt_to_vol_pct,
)
from .backend import FluidState, PropertyEngine, SaturationState, detect_refprop_path

__all__ = [
    "AQUEOUS_SOLUTIONS",
    "FLUID_CATEGORIES",
    "FluidEntry",
    "build_solution_id",
    "friendly_fluid_label",
    "parse_solution_id",
    "vol_to_wt_pct",
    "wt_to_vol_pct",
    "FluidState",
    "SaturationState",
    "PropertyEngine",
    "detect_refprop_path",
]

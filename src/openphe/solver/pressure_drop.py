"""Pressure drop components for chevron plate heat exchangers.

Includes:
- Single-phase & two-phase frictional channel pressure drop
- Port / manifold pressure drop (Shah & Focke 1988: 1.5 * rho * v_p^2 / 2 per pass)
- Two-phase acceleration (momentum) pressure drop
- Static gravitational head (vertical plate orientation)
"""

from __future__ import annotations

from dataclasses import dataclass

from ..models.assembly import AssemblyConfig
from ..models.plate import PlateGeometry


@dataclass
class PressureDropBreakdown:
    friction_kPa: float = 0.0
    port_kPa: float = 0.0
    distributor_kPa: float = 0.0
    accel_kPa: float = 0.0
    gravity_kPa: float = 0.0
    # Optional breakdown of port_kPa, already included in hydraulic_kPa.
    local_losses_kPa: dict[str, float] | None = None

    @property
    def hydraulic_kPa(self) -> float:
        """Core plate hydraulic pressure drop (friction + port, excluding distributor)."""
        return max(0.0, self.friction_kPa + self.port_kPa)

    @property
    def with_distributor_kPa(self) -> float:
        """Hydraulic pressure drop including inlet distributor (friction + port + distributor)."""
        return max(0.0, self.friction_kPa + self.port_kPa + self.distributor_kPa)

    @property
    def total_kPa(self) -> float:
        """Signed net total pressure drop (friction + port + distributor + accel + gravity).

        May be negative in downward condensing/liquid streams when static head recovery
        exceeds hydraulic losses; P_out = P_in - total_kPa preserves exact hydraulic head.
        """
        return self.friction_kPa + self.port_kPa + self.distributor_kPa + self.accel_kPa + self.gravity_kPa


def estimate_dry_weight_kg(plate: PlateGeometry, asm: AssemblyConfig) -> float:
    """Estimate metal dry mass (kg) of BPHE or GPHE assembly."""
    A_gross = (plate.L_p * plate.W_p) * 1e-6
    A_ports = 2.0 * plate.hot_channel.A_port_m2 + 2.0 * plate.cold_channel.A_port_m2
    A_metal = max(0.3 * A_gross, A_gross - A_ports)
    # Mass is conserved during chevron stamping: flat blank area * pre-stamp thickness * density
    m_plates = asm.n_thermal_plates * A_metal * (plate.delta * 1e-3) * plate.rho_wall
    if asm.is_brazed:
        # Front/rear stainless cover plates + braze filler + 4 stub connections
        m_covers = 2.0 * A_gross * (asm.t_cover_mm * 1e-3) * plate.rho_wall
        m_braze = asm.n_thermal_plates * A_metal * (asm.t_braze_mm * 1e-3) * 8900.0
        m_nozzles = 4.0 * 0.18 * (plate.D_port / 50.0)
        return max(0.5, m_plates + m_covers + m_braze + m_nozzles)
    # GPHE: oversized carbon-steel frame plates (rho ~ 7850) + tie bolts + carrying bars + gaskets
    A_frame = A_gross * 1.38
    m_frames = A_frame * ((asm.t_frame_fixed_mm + asm.t_frame_movable_mm) * 1e-3) * 7850.0
    bundle_m = asm.bundle_length_mm(plate.b_mm, plate.delta, plate.b_cold_mm if plate.asymmetric else None) * 1e-3
    m_bolts = 4.0 * (0.00045 * (bundle_m + 0.15) * 7850.0) + 1.8 * bundle_m * 7.85
    m_gaskets = asm.n_thermal_plates * 0.08
    return max(2.0, m_plates + m_frames + m_bolts + m_gaskets)


def local_losses(k, mass_flux, rho_in, rho_out, turn_densities):
    """Measured K times dynamic pressure. Result in kPa, G in kg/(m² s)."""
    import math
    if not isinstance(k, list) or len(k) != 5 or not all(
        type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in k
    ):
        raise ValueError("须提供五个非负有限的局部阻力系数 K")
    head = mass_flux ** 2 / 2000
    return {
        "inlet_port": k[0] * head / rho_in,
        "distribution": k[1] * head / rho_in,
        **{f"turn_{i}": k[2] * head / rho for i, rho in enumerate(turn_densities, 1)},
        "collection": k[3] * head / rho_out,
        "outlet_port": k[4] * head / rho_out,
    }


def port_pressure_drop_Pa(
    m_dot_kgs: float,
    rho_in: float,
    rho_out: float,
    plate: PlateGeometry,
    n_pass: int,
    side: str = "hot",
    nozzle_layout: str = "U",
) -> tuple[float, float]:
    """Compute manifold/port pressure drop (Pa) and peak/mean port velocity (m/s).

    Standard PHE design rule (Shah & Focke 1988 / VDI Heat Atlas):
    - U-type (same-side headers): K_port = 1.5 velocity heads per pass
    - Z-type (opposite-side headers): K_port = 1.3 velocity heads per pass

    Separates inlet and outlet port losses at their own local densities
    ``0.5 * K * G_p^2 / (2 * rho_in) + 0.5 * K * G_p^2 / (2 * rho_out)`` so two-phase
    liquid-in / vapor-out streams preserve the true high-velocity vapor exit head.
    """
    A_port = max(plate.side_geometry(side).A_port_m2, 1e-6)
    G_port = m_dot_kgs / A_port
    r_in = max(float(rho_in), 0.1)
    r_out = max(float(rho_out), 0.1)
    inv_rho_eff = 0.5 * (1.0 / r_in + 1.0 / r_out)
    v_port = G_port * inv_rho_eff
    k_port = 1.3 if (nozzle_layout or "U").upper() == "Z" else 1.5
    dp_Pa = k_port * max(1, int(n_pass)) * (G_port * G_port) * 0.5 * inv_rho_eff
    return dp_Pa, v_port


def acceleration_pressure_drop_Pa(
    G_kg_m2s: float,
    rho_in: float,
    rho_out: float,
    G_out_kg_m2s: float | None = None,
) -> float:
    """Two-phase / multi-pass momentum pressure drop (Pa): G_out^2/rho_out - G_in^2/rho_in."""
    g_in = float(G_kg_m2s)
    g_out = g_in if G_out_kg_m2s is None else float(G_out_kg_m2s)
    return (g_out * g_out) / max(rho_out, 0.1) - (g_in * g_in) / max(rho_in, 0.1)


def gravity_pressure_drop_Pa(rho_mean: float, L_eff_m: float, flow_upward: bool) -> float:
    """Static elevation pressure change (Pa) for vertical plate flow."""
    sign = 1.0 if flow_upward else -1.0
    return sign * rho_mean * 9.81 * L_eff_m

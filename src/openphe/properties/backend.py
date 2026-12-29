"""Authoritative dual thermophysical property backend: NIST REFPROP 10 + CoolProp.

Design:
- When mode == "auto" (default):
  * Pure fluids, refrigerants, and refrigerant blends (.MIX) are computed via
    local NIST REFPROP 10 (``REFPRP64.DLL`` via ``ctREFPROP``) when installed,
    falling back seamlessly to CoolProp if a fluid is unavailable.
  * Incompressible aqueous antifreeze/brine solutions (``INCOMP::MPG-xx%``, etc.)
    and thermal oils (``INCOMP::T66``, ``INCOMP::S800``) are computed via CoolProp's
    Melinder / ASHRAE incompressible backend.
- Every returned ``FluidState`` records which backend (``REFPROP 10`` or ``CoolProp``)
  actually computed the properties for complete engineering traceability.
"""

from __future__ import annotations

import math
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .catalog import AQUEOUS_SOLUTIONS, FLUID_BY_ID, build_solution_id, parse_solution_id


def detect_refprop_path(custom_path: str = "") -> str:
    """Locate NIST REFPROP 64-bit installation directory containing REFPRP64.DLL."""
    custom = (custom_path or "").strip()
    if custom:
        p = Path(custom)
        if p.is_dir() and ((p / "REFPRP64.DLL").is_file() or (p / "REFPROP.DLL").is_file()):
            return str(p)
        return ""
    if os.environ.get("OPENPHE_DISABLE_REFPROP", "").strip().lower() in ("1", "true", "yes"):
        return ""
    candidates: list[str] = []
    for env_key in ("RPPREFIX", "RPprefix", "REFPROP_PATH"):
        v = os.environ.get(env_key, "").strip()
        if v:
            candidates.append(v)
    candidates.extend([
        r"C:\Program Files (x86)\REFPROP",
        r"C:\Program Files\REFPROP",
        r"C:\REFPROP",
        r"D:\REFPROP",
    ])
    for c in candidates:
        p = Path(c)
        if p.is_dir() and ((p / "REFPRP64.DLL").is_file() or (p / "REFPROP.DLL").is_file()):
            return str(p)
    return ""


@dataclass
class FluidState:
    """Thermodynamic and transport state of a fluid."""

    T_C: float                  # Temperature (°C)
    P_kPa: float                # Absolute pressure (kPa)
    rho: float                  # Density (kg/m³)
    h: float                    # Specific enthalpy (J/kg)
    cp: float                   # Isobaric specific heat (J/(kg·K))
    k: float                    # Thermal conductivity (W/(m·K))
    mu: float                   # Dynamic viscosity (Pa·s)
    Pr: float                   # Prandtl number (-)
    phase: str = "liquid"       # "liquid" | "two_phase" | "vapor"
    quality: float = -1.0       # Vapor mass quality in [0, 1] when two_phase, <0 subcooled, >1 superheated
    backend_used: str = ""      # "REFPROP 10" | "CoolProp" | "Fallback"
    valid_domain: bool = True   # False when extrapolated outside EOS/incompressible valid range (e.g. frozen)
    domain_note: str = ""       # Human-readable reason when valid_domain is False


@dataclass
class SaturationState:
    """Saturation properties at a given pressure (supports zeotropic temperature glide)."""

    P_kPa: float
    T_bub_C: float
    T_dew_C: float
    h_l: float
    h_g: float
    rho_l: float
    rho_g: float
    cp_l: float
    cp_g: float
    k_l: float
    k_g: float
    mu_l: float
    mu_g: float
    Pr_l: float
    Pr_g: float
    sigma: float                # Surface tension (N/m)
    P_crit_kPa: float
    molar_mass_g_mol: float = 72.0
    backend_used: str = ""

    @property
    def h_fg(self) -> float:
        return max(1.0, self.h_g - self.h_l)

    @property
    def T_sat_mid_C(self) -> float:
        return 0.5 * (self.T_bub_C + self.T_dew_C)

    @property
    def glide_K(self) -> float:
        return abs(self.T_dew_C - self.T_bub_C)


_DRIVER_LOCK = threading.Lock()
_REFPROP_SINGLETONS: dict[str, "_RefpropDriver"] = {}


def _get_refprop_driver(rp_dir: str) -> "_RefpropDriver":
    """Return process-wide singleton _RefpropDriver so REFPRP64.DLL is never re-initialized."""
    key = str(Path(rp_dir).resolve()).lower()
    with _DRIVER_LOCK:
        drv = _REFPROP_SINGLETONS.get(key)
        if drv is None:
            drv = _RefpropDriver(rp_dir)
            _REFPROP_SINGLETONS[key] = drv
        return drv


class _RefpropDriver:
    """Thin wrapper around ctREFPROP REFPROP 10 high-level API (MASS BASE SI)."""

    def __init__(self, rp_dir: str) -> None:
        from ctREFPROP.ctREFPROP import REFPROPFunctionLibrary

        self.rp_dir = rp_dir
        self.rp = REFPROPFunctionLibrary(rp_dir)
        self.rp.SETPATHdll(rp_dir)
        self.version = str(self.rp.RPVersion()).strip()
        self.units = self.rp.GETENUMdll(0, "MASS BASE SI").iEnum
        self._lock = threading.RLock()
        self._z_cache: dict[str, list[float]] = {}
        self._pcrit_cache: dict[str, float] = {}
        self._molar_cache: dict[str, float] = {}

    def _resolve_fluid_and_z(self, rp_name: str) -> tuple[str, list[float]]:
        with self._lock:
            if rp_name in self._z_cache:
                return rp_name, self._z_cache[rp_name]
            z = [1.0]
            if rp_name.upper().endswith(".MIX"):
                # Authoritative REFPROP 10 API for predefined .MIX files
                rm = self.rp.SETMIXTUREdll(rp_name)
                if rm.ierr <= 0:
                    zs = [float(v) for v in rm.z if v > 0.0]
                    if len(zs) >= 2 and abs(sum(zs) - 1.0) < 0.02:
                        z = zs
                if len(z) < 2:
                    # Fallback via SETFLUIDS / REFPROPdll empty call
                    r = self.rp.REFPROPdll(rp_name, "", "QMASS", self.units, 0, 0, 0.0, 0.0, [1.0])
                    zs = [float(v) for v in r.z if v > 0.0]
                    if len(zs) >= 2 and abs(sum(zs) - 1.0) < 0.02:
                        z = zs
                if len(z) < 2:
                    raise RuntimeError(f"REFPROP 无法解析混合工质组成: {rp_name}")
            self._z_cache[rp_name] = z
            return rp_name, z

    def molar_mass_g_mol(self, rp_name: str) -> float:
        with self._lock:
            if rp_name in self._molar_cache:
                return self._molar_cache[rp_name]
            fld, z = self._resolve_fluid_and_z(rp_name)
            r = self.rp.REFPROPdll(fld, "", "M", self.units, 0, 0, 0.0, 0.0, z)
            # In MASS BASE SI, molar mass M is in kg/mol -> multiply by 1000 for g/mol (if < 1)
            val = float(r.Output[0]) if (r.ierr <= 0 and r.Output[0] > 0) else 72.0
            if val < 1.0:
                val *= 1000.0
            self._molar_cache[rp_name] = val
            return val

    def p_crit_kPa(self, rp_name: str) -> float:
        with self._lock:
            if rp_name in self._pcrit_cache:
                return self._pcrit_cache[rp_name]
            fld, z = self._resolve_fluid_and_z(rp_name)
            r = self.rp.REFPROPdll(fld, "", "PCRIT", self.units, 0, 0, 0.0, 0.0, z)
            if r.ierr > 0 or r.Output[0] <= 0:
                raise RuntimeError(f"REFPROP PCRIT failed for {rp_name}: {r.herr}")
            val = float(r.Output[0]) / 1000.0
            self._pcrit_cache[rp_name] = val
            return val

    @staticmethod
    def _classify_refprop_phase(r_q: float, q_mass: float = -9999.0) -> tuple[str, float]:
        """Classify REFPROP phase using r.q (-998=liquid, 998=vapor, 999=supercritical, [0,1]=two-phase)."""
        if 0.0 <= r_q <= 1.0:
            q_val = q_mass if (0.0 <= q_mass <= 1.0) else r_q
            return "two_phase", float(q_val)
        if r_q >= 998.5:
            return "supercritical", 2.0
        if r_q > 1.0:
            return "vapor", 1.5
        return "liquid", -0.5

    def state_TP(self, rp_name: str, T_C: float, P_kPa: float) -> FluidState:
        with self._lock:
            fld, z = self._resolve_fluid_and_z(rp_name)
            T_K = float(T_C) + 273.15
            P_Pa = float(P_kPa) * 1000.0
            r = self.rp.REFPROPdll(fld, "TP", "D;H;CP;TCX;VIS;PRANDTL", self.units, 0, 0, T_K, P_Pa, z)
            if r.ierr > 0:
                raise RuntimeError(f"REFPROP TP failed ({rp_name}, T={T_C}, P={P_kPa}): {r.herr}")
            rho, h, cp, k, mu, pr = (float(r.Output[i]) for i in range(6))
            if not (math.isfinite(rho) and rho > 0 and math.isfinite(h)):
                raise RuntimeError(f"REFPROP TP non-finite output for {rp_name}")
            q_mass = -9999.0
            if 0.0 <= r.q <= 1.0:
                rq = self.rp.REFPROPdll(fld, "TP", "QMASS", self.units, 0, 0, T_K, P_Pa, z)
                if rq.ierr <= 0 and 0.0 <= rq.Output[0] <= 1.0:
                    q_mass = float(rq.Output[0])
            phase, q = self._classify_refprop_phase(float(r.q), q_mass)
            if phase == "two_phase":
                sat = self.saturation_P(rp_name, P_kPa)
                cp = (1.0 - q) * sat.cp_l + q * sat.cp_g
                k = (1.0 - q) * sat.k_l + q * sat.k_g
                mu = 1.0 / (q / max(sat.mu_g, 1e-8) + (1.0 - q) / max(sat.mu_l, 1e-8))
                pr = cp * mu / max(k, 1e-6)
            substituted = False
            if not (math.isfinite(cp) and cp > 0):
                cp = 2000.0
                substituted = True
            if not (math.isfinite(k) and k > 0):
                k = 0.1
                substituted = True
            if not (math.isfinite(mu) and mu > 0):
                mu = 1e-4
                substituted = True
            if not (math.isfinite(pr) and pr > 0):
                pr = cp * mu / max(k, 1e-6)
            return FluidState(
                T_C=T_C, P_kPa=P_kPa, rho=rho, h=h, cp=cp, k=k, mu=mu, Pr=pr,
                phase=phase, quality=q, backend_used=f"REFPROP {self.version}",
                valid_domain=not substituted,
                domain_note=("REFPROP TP 传输物性异常，已启用兜底替代值" if substituted else ""),
            )

    def state_HP(self, rp_name: str, h_J_kg: float, P_kPa: float) -> FluidState:
        with self._lock:
            fld, z = self._resolve_fluid_and_z(rp_name)
            P_Pa = float(P_kPa) * 1000.0
            r = self.rp.REFPROPdll(fld, "HP", "T;D;CP;TCX;VIS;PRANDTL", self.units, 0, 0, float(h_J_kg), P_Pa, z)
            if r.ierr > 0:
                raise RuntimeError(f"REFPROP HP failed ({rp_name}, h={h_J_kg}, P={P_kPa}): {r.herr}")
            T_K, rho, cp, k, mu, pr = (float(r.Output[i]) for i in range(6))
            T_C = T_K - 273.15
            q_mass = -9999.0
            if 0.0 <= r.q <= 1.0:
                rq = self.rp.REFPROPdll(fld, "HP", "QMASS", self.units, 0, 0, float(h_J_kg), P_Pa, z)
                if rq.ierr <= 0 and 0.0 <= rq.Output[0] <= 1.0:
                    q_mass = float(rq.Output[0])
            phase, q = self._classify_refprop_phase(float(r.q), q_mass)
            if phase == "two_phase":
                sat = self.saturation_P(rp_name, P_kPa)
                cp = (1.0 - q) * sat.cp_l + q * sat.cp_g
                k = (1.0 - q) * sat.k_l + q * sat.k_g
                mu = 1.0 / (q / max(sat.mu_g, 1e-8) + (1.0 - q) / max(sat.mu_l, 1e-8))
                pr = cp * mu / max(k, 1e-6)
            substituted = False
            if not (math.isfinite(cp) and cp > 0):
                cp = 2000.0
                substituted = True
            if not (math.isfinite(k) and k > 0):
                k = 0.1
                substituted = True
            if not (math.isfinite(mu) and mu > 0):
                mu = 1e-4
                substituted = True
            if not (math.isfinite(pr) and pr > 0):
                pr = cp * mu / max(k, 1e-6)
            return FluidState(
                T_C=T_C, P_kPa=P_kPa, rho=rho, h=float(h_J_kg), cp=cp, k=k, mu=mu, Pr=pr,
                phase=phase, quality=q, backend_used=f"REFPROP {self.version}",
                valid_domain=not substituted,
                domain_note=("REFPROP HP 传输物性异常，已启用兜底替代值" if substituted else ""),
            )

    def saturation_P(self, rp_name: str, P_kPa: float) -> SaturationState:
        with self._lock:
            fld, z = self._resolve_fluid_and_z(rp_name)
            P_Pa = float(P_kPa) * 1000.0
            rl = self.rp.REFPROPdll(fld, "PQ", "T;D;H;CP;TCX;VIS;PRANDTL;STN", self.units, 0, 0, P_Pa, 0.0, z)
            rg = self.rp.REFPROPdll(fld, "PQ", "T;D;H;CP;TCX;VIS;PRANDTL", self.units, 0, 0, P_Pa, 1.0, z)
            if rl.ierr > 0 or rg.ierr > 0:
                raise RuntimeError(f"REFPROP PQ failed ({rp_name}, P={P_kPa}): {rl.herr} | {rg.herr}")
            T_bub = float(rl.Output[0]) - 273.15
            rho_l, h_l, cp_l, k_l, mu_l, pr_l, sigma = (float(rl.Output[i]) for i in range(1, 8))
            T_dew = float(rg.Output[0]) - 273.15
            rho_g, h_g, cp_g, k_g, mu_g, pr_g = (float(rg.Output[i]) for i in range(1, 7))
            if not (math.isfinite(sigma) and sigma > 0):
                sigma = 0.01
            if not (math.isfinite(pr_l) and pr_l > 0):
                pr_l = cp_l * mu_l / max(k_l, 1e-6)
            if not (math.isfinite(pr_g) and pr_g > 0):
                pr_g = cp_g * mu_g / max(k_g, 1e-6)
            return SaturationState(
                P_kPa=P_kPa, T_bub_C=T_bub, T_dew_C=T_dew,
                h_l=h_l, h_g=h_g, rho_l=rho_l, rho_g=rho_g,
                cp_l=cp_l, cp_g=cp_g, k_l=k_l, k_g=k_g,
                mu_l=mu_l, mu_g=mu_g, Pr_l=pr_l, Pr_g=pr_g,
                sigma=sigma, P_crit_kPa=self.p_crit_kPa(rp_name),
                molar_mass_g_mol=self.molar_mass_g_mol(rp_name),
                backend_used=f"REFPROP {self.version}",
            )

    def saturation_T(self, rp_name: str, T_C: float, q: float = 0.0) -> float:
        """Saturation pressure (kPa) at temperature T_C and vapor quality q (0=bubble, 1=dew)."""
        with self._lock:
            fld, z = self._resolve_fluid_and_z(rp_name)
            r = self.rp.REFPROPdll(fld, "TQ", "P", self.units, 0, 0, float(T_C) + 273.15, float(q), z)
            if r.ierr > 0 or r.Output[0] <= 0:
                raise RuntimeError(f"REFPROP TQ failed ({rp_name}, T={T_C}, q={q}): {r.herr}")
            return float(r.Output[0]) / 1000.0


class PropertyEngine:
    """Unified REFPROP 10 + CoolProp thermophysical property engine with bounded thread-safe caches."""

    _MAX_TP_CACHE = 4096
    _MAX_SAT_CACHE = 1024
    _MAX_INCOMP_CACHE = 512

    def __init__(self, mode: str = "auto", refprop_path: str = "") -> None:
        self.mode = mode.lower()        # "auto" | "refprop" | "coolprop"
        self.refprop_path = (refprop_path or "").strip()
        self.refprop_dir = detect_refprop_path(self.refprop_path)
        self._rp: Optional[_RefpropDriver] = None
        self.refprop_error: str = ""
        # Per-thread fallback warning isolation so concurrent solves never cross-contaminate (#23)
        self._tls = threading.local()
        self._cache_lock = threading.RLock()
        self._tp_cache: OrderedDict[tuple, FluidState] = OrderedDict()
        self._sat_cache: OrderedDict[tuple, SaturationState] = OrderedDict()
        self._incomp_bounds_cache: OrderedDict[tuple, tuple[float, float, FluidState, FluidState]] = OrderedDict()

        if self.mode in ("auto", "refprop"):
            if self.refprop_dir:
                try:
                    self._rp = _get_refprop_driver(self.refprop_dir)
                except Exception as exc:
                    self.refprop_error = str(exc)
                    self._rp = None
            elif self.mode == "refprop":
                self.refprop_error = "未在本机检测到 NIST REFPROP（请检查 RPprefix 环境变量或在「关联式与求解」中指定 REFPROP 安装路径）"

    def _tls_state(self) -> tuple[list[str], dict[tuple[str, str], tuple[int, str]]]:
        warns = getattr(self._tls, "fallback_warnings", None)
        fmap = getattr(self._tls, "fallback_map", None)
        if warns is None or fmap is None:
            warns = []
            fmap = {}
            self._tls.fallback_warnings = warns
            self._tls.fallback_map = fmap
        return warns, fmap

    @property
    def fallback_warnings(self) -> list[str]:
        return self._tls_state()[0]

    def _cache_get(self, cache: OrderedDict, key: tuple):
        with self._cache_lock:
            val = cache.get(key)
            if val is not None:
                cache.move_to_end(key)
            return val

    def _cache_put(self, cache: OrderedDict, key: tuple, val, max_size: int) -> None:
        with self._cache_lock:
            cache[key] = val
            cache.move_to_end(key)
            while len(cache) > max_size:
                cache.popitem(last=False)

    def _record_fallback(self, fluid_id: str, stage: str, exc: Exception) -> None:
        _, fmap = self._tls_state()
        key = (fluid_id, stage)
        prev_cnt, prev_msg = fmap.get(key, (0, str(exc).splitlines()[0][:90]))
        fmap[key] = (prev_cnt + 1, prev_msg)

    def consume_fallback_warnings(self) -> list[str]:
        """Return and clear deduplicated REFPROP -> CoolProp fallback warnings for the current thread."""
        warns, fmap = self._tls_state()
        out: list[str] = list(dict.fromkeys(warns))
        warns.clear()
        for (fid, stage), (cnt, msg) in fmap.items():
            cnt_note = f"（共 {cnt} 处）" if cnt > 1 else ""
            out.append(f"REFPROP {stage} {fid} 超限回退 CoolProp{cnt_note}: {msg}")
        fmap.clear()
        return out

    @property
    def refprop_available(self) -> bool:
        return self._rp is not None

    @property
    def status_summary(self) -> str:
        if self._rp is not None:
            if self.mode == "coolprop":
                return f"当前模式: 仅 CoolProp（本机已检出 REFPROP {self._rp.version}）"
            if self.mode == "refprop":
                return f"物性引擎: NIST REFPROP {self._rp.version}（强制优先）"
            return f"物性引擎: NIST REFPROP {self._rp.version} 优先 + CoolProp 水溶液协同"
        return "物性引擎: CoolProp（未检测到 REFPROP）"

    def _normalize_names(self, fluid_id: str) -> tuple[str, str, bool]:
        """Return (refprop_name, coolprop_name, is_incomp)."""
        s = str(fluid_id or "Water").strip()
        parsed = parse_solution_id(s)
        if parsed is not None:
            sk, pct = parsed
            cp_id = build_solution_id(sk, pct)
            if cp_id == "Water":
                return ("WATER", "Water", False)
            return ("", cp_id, True)
        if s.upper().startswith("INCOMP::"):
            return ("", s, True)
        entry = FLUID_BY_ID.get(s)
        if entry is None and s.lower() == "r1234ze(e)":
            entry = FLUID_BY_ID.get("R1234zeE")
        if entry is not None:
            is_inc = entry.coolprop_name.upper().startswith("INCOMP::")
            return (entry.refprop_name, entry.coolprop_name, is_inc)
        return (s.upper(), s, False)

    def is_incompressible(self, fluid_id: str) -> bool:
        _, _, is_inc = self._normalize_names(fluid_id)
        return is_inc

    def freezing_point_C(self, fluid_id: str) -> Optional[float]:
        """Return freezing temperature (°C) for water and aqueous solutions, or None if N/A."""
        rp_name, cp_name, is_incomp = self._normalize_names(fluid_id)
        if rp_name == "WATER" or cp_name.lower() == "water":
            return 0.0
        if is_incomp and parse_solution_id(cp_name) is not None:
            try:
                import CoolProp.CoolProp as CP
                t_frz = float(CP.PropsSI("T_freeze", cp_name)) - 273.15
                if math.isfinite(t_frz):
                    return t_frz
            except Exception:
                return None
        return None

    def _use_refprop(self, rp_name: str, is_incomp: bool) -> bool:
        if self.mode == "refprop" and (not is_incomp) and bool(rp_name) and self._rp is None:
            raise RuntimeError(self.refprop_error or "强制 REFPROP 模式下未检测到本机 REFPROP")
        return (self._rp is not None) and (self.mode != "coolprop") and (not is_incomp) and bool(rp_name)

    def _cp_state_TP(self, cp_name: str, T_C: float, P_kPa: float, is_incomp: bool) -> FluidState:
        import CoolProp.CoolProp as CP

        T_K = float(T_C) + 273.15
        P_Pa = float(P_kPa) * 1000.0
        try:
            rho = float(CP.PropsSI("D", "T", T_K, "P", P_Pa, cp_name))
        except Exception as exc:
            err_l = str(exc).lower()
            # Handle zeotropic blend T-P inside two-phase glide region (e.g. R407C in CoolProp-only mode)
            if (not is_incomp) and ("two-phase" in err_l or "pseudo-pure" in err_l):
                sat = self._cp_saturation_P(cp_name, P_kPa)
                if sat.T_bub_C - 0.05 <= T_C <= sat.T_dew_C + 0.05 and sat.glide_K > 0.05:
                    x_est = max(0.0, min(1.0, (T_C - sat.T_bub_C) / max(sat.glide_K, 1e-4)))
                    st_2p = self.state_PQ(cp_name, P_kPa, x_est)
                    st_2p.T_C = float(T_C)
                    st_2p.backend_used = "CoolProp (滑移两相)"
                    return st_2p
            # Handle pure fluid landing within 1e-4% of saturation boundary
            if (not is_incomp) and ("saturation" in err_l or "within 1e-4" in err_l):
                T_K = T_K + 0.02
                T_C = T_K - 273.15
                rho = float(CP.PropsSI("D", "T", T_K, "P", P_Pa, cp_name))
            else:
                raise
        h = float(CP.PropsSI("H", "T", T_K, "P", P_Pa, cp_name))
        cp = float(CP.PropsSI("C", "T", T_K, "P", P_Pa, cp_name))
        phase = "liquid"
        q = -1.0
        if not is_incomp:
            try:
                q_cp = float(CP.PropsSI("Q", "T", T_K, "P", P_Pa, cp_name))
                if 0.0 <= q_cp <= 1.0:
                    phase, q = "two_phase", q_cp
                else:
                    ph_str = CP.PhaseSI("T", T_K, "P", P_Pa, cp_name).lower()
                    if ph_str == "supercritical":
                        phase, q = "supercritical", 2.0
                    elif "gas" in ph_str:
                        phase, q = "vapor", 1.5
            except Exception:
                pass
        try:
            k = float(CP.PropsSI("L", "T", T_K, "P", P_Pa, cp_name))
        except Exception:
            # Fallback for newer HFOs (e.g. R1336mzz(Z)) lacking CoolProp conductivity correlation
            k = 0.015 if phase in ("vapor", "supercritical") else 0.075
        try:
            mu = float(CP.PropsSI("V", "T", T_K, "P", P_Pa, cp_name))
        except Exception:
            mu = 1.2e-5 if phase in ("vapor", "supercritical") else 2.8e-4
        pr = cp * mu / max(k, 1e-8)
        tag = "CoolProp INCOMP" if is_incomp else "CoolProp"
        return FluidState(
            T_C=T_C, P_kPa=P_kPa, rho=rho, h=h, cp=cp, k=k, mu=mu, Pr=pr,
            phase=phase, quality=q, backend_used=tag,
        )

    def _cp_saturation_P(self, cp_name: str, P_kPa: float) -> SaturationState:
        import CoolProp.CoolProp as CP

        P_Pa = float(P_kPa) * 1000.0
        T_bub = float(CP.PropsSI("T", "P", P_Pa, "Q", 0, cp_name)) - 273.15
        T_dew = float(CP.PropsSI("T", "P", P_Pa, "Q", 1, cp_name)) - 273.15
        rho_l = float(CP.PropsSI("D", "P", P_Pa, "Q", 0, cp_name))
        rho_g = float(CP.PropsSI("D", "P", P_Pa, "Q", 1, cp_name))
        h_l = float(CP.PropsSI("H", "P", P_Pa, "Q", 0, cp_name))
        h_g = float(CP.PropsSI("H", "P", P_Pa, "Q", 1, cp_name))
        cp_l = float(CP.PropsSI("C", "P", P_Pa, "Q", 0, cp_name))
        cp_g = float(CP.PropsSI("C", "P", P_Pa, "Q", 1, cp_name))
        k_l = float(CP.PropsSI("L", "P", P_Pa, "Q", 0, cp_name))
        k_g = float(CP.PropsSI("L", "P", P_Pa, "Q", 1, cp_name))
        mu_l = float(CP.PropsSI("V", "P", P_Pa, "Q", 0, cp_name))
        mu_g = float(CP.PropsSI("V", "P", P_Pa, "Q", 1, cp_name))
        try:
            sigma = float(CP.PropsSI("I", "P", P_Pa, "Q", 0, cp_name))
        except Exception:
            sigma = 0.01
        try:
            pcrit = float(CP.PropsSI("Pcrit", cp_name)) / 1000.0
        except Exception:
            pcrit = 5000.0
        try:
            mm_g = float(CP.PropsSI("molar_mass", cp_name)) * 1000.0
        except Exception:
            mm_g = 72.0
        return SaturationState(
            P_kPa=P_kPa, T_bub_C=T_bub, T_dew_C=T_dew,
            h_l=h_l, h_g=h_g, rho_l=rho_l, rho_g=rho_g,
            cp_l=cp_l, cp_g=cp_g, k_l=k_l, k_g=k_g,
            mu_l=mu_l, mu_g=mu_g,
            Pr_l=cp_l * mu_l / max(k_l, 1e-8),
            Pr_g=cp_g * mu_g / max(k_g, 1e-8),
            sigma=max(sigma, 1e-4), P_crit_kPa=pcrit,
            molar_mass_g_mol=mm_g,
            backend_used="CoolProp",
        )

    def state_TP(self, fluid_id: str, T_C: float, P_kPa: float) -> FluidState:
        """Compute fluid state from temperature (°C) and absolute pressure (kPa)."""
        key = (fluid_id, round(float(T_C), 3), round(float(P_kPa), 2), self.mode)
        cached = self._cache_get(self._tp_cache, key)
        if cached is not None:
            return cached

        rp_name, cp_name, is_incomp = self._normalize_names(fluid_id)
        if self._use_refprop(rp_name, is_incomp):
            try:
                st = self._rp.state_TP(rp_name, T_C, P_kPa)  # type: ignore[union-attr]
                self._cache_put(self._tp_cache, key, st, self._MAX_TP_CACHE)
                return st
            except Exception as exc:
                if self.mode == "refprop":
                    raise
                self._record_fallback(fluid_id, "物性", exc)
        st = self._cp_state_TP(cp_name, T_C, P_kPa, is_incomp)
        self._cache_put(self._tp_cache, key, st, self._MAX_TP_CACHE)
        return st

    def saturation_P(self, fluid_id: str, P_kPa: float) -> SaturationState:
        """Saturation properties at absolute pressure P_kPa (for phase-change fluids)."""
        key = (fluid_id, round(float(P_kPa), 2), self.mode)
        cached = self._cache_get(self._sat_cache, key)
        if cached is not None:
            return cached

        rp_name, cp_name, is_incomp = self._normalize_names(fluid_id)
        if is_incomp:
            raise ValueError(f"{fluid_id} 为不可压缩单相载冷剂，不支持两相饱和计算")

        if self._use_refprop(rp_name, is_incomp):
            try:
                sat = self._rp.saturation_P(rp_name, P_kPa)  # type: ignore[union-attr]
                self._cache_put(self._sat_cache, key, sat, self._MAX_SAT_CACHE)
                return sat
            except Exception as exc:
                if self.mode == "refprop":
                    raise
                self._record_fallback(fluid_id, "饱和态", exc)
        sat = self._cp_saturation_P(cp_name, P_kPa)
        self._cache_put(self._sat_cache, key, sat, self._MAX_SAT_CACHE)
        return sat

    def saturation_pressure_at_T(self, fluid_id: str, T_C: float, basis: str = "bubble") -> float:
        """Saturation pressure (kPa) at temperature T_C on explicit 'bubble', 'dew', or 'midpoint' basis."""
        import CoolProp.CoolProp as CP

        rp_name, cp_name, is_incomp = self._normalize_names(fluid_id)
        if is_incomp:
            raise ValueError(f"不可压缩载冷剂 {fluid_id} 无饱和蒸气压曲线")

        mode_b = (basis or "bubble").strip().lower()
        if mode_b not in ("bubble", "dew", "midpoint"):
            raise ValueError(f"未知饱和温度基准 basis={basis!r}（仅支持 bubble / dew / midpoint）")

        def _p_at_q(q_val: float) -> float:
            if self._use_refprop(rp_name, is_incomp):
                try:
                    return self._rp.saturation_T(rp_name, T_C, q=q_val)  # type: ignore[union-attr]
                except Exception:
                    if self.mode == "refprop":
                        raise
            return float(CP.PropsSI("P", "T", float(T_C) + 273.15, "Q", q_val, cp_name)) / 1000.0

        if mode_b == "bubble":
            return _p_at_q(0.0)
        if mode_b == "dew":
            return _p_at_q(1.0)
        # Midpoint (AHRI/EN 14511 mean glide temperature): solve 0.5 * (T_bub(P) + T_dew(P)) == T_C
        p_bub = _p_at_q(0.0)
        p_dew = _p_at_q(1.0)
        if abs(p_bub - p_dew) < 0.05:
            return 0.5 * (p_bub + p_dew)
        lo_p, hi_p = min(p_bub, p_dew), max(p_bub, p_dew)
        for _ in range(14):
            mid_p = 0.5 * (lo_p + hi_p)
            sat_m = self.saturation_P(fluid_id, mid_p)
            t_mid = 0.5 * (sat_m.T_bub_C + sat_m.T_dew_C)
            if abs(t_mid - float(T_C)) < 1e-3:
                return mid_p
            if t_mid < float(T_C):
                lo_p = mid_p
            else:
                hi_p = mid_p
        return 0.5 * (lo_p + hi_p)

    def state_PQ(self, fluid_id: str, P_kPa: float, quality: float) -> FluidState:
        """Two-phase state at pressure P_kPa and mass vapor quality x in [0, 1]."""
        sat = self.saturation_P(fluid_id, P_kPa)
        x = max(0.0, min(1.0, float(quality)))
        h = sat.h_l + x * sat.h_fg
        T_C = sat.T_bub_C + x * (sat.T_dew_C - sat.T_bub_C)
        rho = 1.0 / (x / max(sat.rho_g, 1e-6) + (1.0 - x) / max(sat.rho_l, 1e-6))
        cp = (1.0 - x) * sat.cp_l + x * sat.cp_g
        k = (1.0 - x) * sat.k_l + x * sat.k_g
        mu = 1.0 / (x / max(sat.mu_g, 1e-8) + (1.0 - x) / max(sat.mu_l, 1e-8))
        return FluidState(
            T_C=T_C, P_kPa=P_kPa, rho=rho, h=h, cp=cp, k=k, mu=mu,
            Pr=cp * mu / max(k, 1e-8), phase="two_phase", quality=x,
            backend_used=sat.backend_used,
        )

    def state_HP(self, fluid_id: str, h_J_kg: float, P_kPa: float, T_guess_C: float = 25.0) -> FluidState:
        """Compute fluid state from specific enthalpy (J/kg) and pressure (kPa).

        Handles pure fluids, zeotropic mixtures (via REFPROP/CoolProp HP flash),
        and incompressible aqueous solutions (via fast Newton-bisection on H(T, P)).
        """
        import CoolProp.CoolProp as CP

        rp_name, cp_name, is_incomp = self._normalize_names(fluid_id)

        if is_incomp:
            return self._incomp_state_HP(cp_name, h_J_kg, P_kPa, T_guess_C)

        if self._use_refprop(rp_name, is_incomp):
            # Fast-path for near-azeotropic / pure two-phase states using cached REFPROP saturation table
            try:
                pcrit = self._rp.p_crit_kPa(rp_name)  # type: ignore[union-attr]
                if P_kPa < 0.96 * pcrit:
                    sat = self.saturation_P(fluid_id, P_kPa)
                    if sat.h_l <= h_J_kg <= sat.h_g and sat.glide_K < 0.35:
                        x = (h_J_kg - sat.h_l) / max(sat.h_fg, 1.0)
                        return self.state_PQ(fluid_id, P_kPa, x)
            except Exception:
                pass
            try:
                return self._rp.state_HP(rp_name, h_J_kg, P_kPa)  # type: ignore[union-attr]
            except Exception:
                if self.mode == "refprop":
                    ref = self._rp.state_TP(rp_name, max(2.0, T_guess_C), P_kPa)  # type: ignore[union-attr]
                    T_ext = ref.T_C + (h_J_kg - ref.h) / max(ref.cp, 500.0)
                    return FluidState(
                        T_C=T_ext, P_kPa=P_kPa, rho=ref.rho, h=h_J_kg, cp=ref.cp,
                        k=ref.k, mu=ref.mu, Pr=ref.Pr, phase=ref.phase,
                        quality=ref.quality, backend_used=ref.backend_used,
                        valid_domain=False,
                        domain_note="REFPROP HP 闪蒸失败，采用定比热线性外推",
                    )

        # CoolProp HP flash
        P_Pa = float(P_kPa) * 1000.0
        sat_cp: Optional[SaturationState] = None
        try:
            sat_cp = self.saturation_P(fluid_id, P_kPa)
            if sat_cp.h_l <= h_J_kg <= sat_cp.h_g:
                x = (h_J_kg - sat_cp.h_l) / max(sat_cp.h_fg, 1.0)
                return self.state_PQ(fluid_id, P_kPa, x)
        except Exception:
            pass
        try:
            T_K = float(CP.PropsSI("T", "H", float(h_J_kg), "P", P_Pa, cp_name))
            T_C = T_K - 273.15
            tp_key = (fluid_id, round(T_C, 2), round(P_kPa, 1))
            cached = self._cache_get(self._tp_cache, tp_key)
            if cached is not None:
                return FluidState(
                    T_C=T_C, P_kPa=P_kPa, rho=cached.rho, h=float(h_J_kg),
                    cp=cached.cp, k=cached.k, mu=cached.mu, Pr=cached.Pr,
                    phase=cached.phase, quality=cached.quality,
                    backend_used=cached.backend_used,
                    valid_domain=cached.valid_domain,
                    domain_note=cached.domain_note,
                )
            st = self._cp_state_TP(cp_name, T_C, P_kPa, is_incomp=False)
            self._cache_put(self._tp_cache, tp_key, st, self._MAX_TP_CACHE)
            return FluidState(
                T_C=T_C, P_kPa=P_kPa, rho=st.rho, h=float(h_J_kg),
                cp=st.cp, k=st.k, mu=st.mu, Pr=st.Pr,
                phase=st.phase, quality=st.quality,
                backend_used=st.backend_used,
                valid_domain=st.valid_domain,
                domain_note=st.domain_note,
            )
        except Exception:
            if sat_cp is not None:
                if h_J_kg < sat_cp.h_l:
                    ref = self.state_PQ(fluid_id, P_kPa, 0.0)
                    T_ext = sat_cp.T_bub_C + (h_J_kg - sat_cp.h_l) / max(sat_cp.cp_l, 500.0)
                    return FluidState(
                        T_C=T_ext, P_kPa=P_kPa, rho=sat_cp.rho_l, h=h_J_kg, cp=sat_cp.cp_l,
                        k=sat_cp.k_l, mu=sat_cp.mu_l, Pr=sat_cp.Pr_l, phase="liquid",
                        quality=-1.0, backend_used=ref.backend_used,
                        valid_domain=False,
                        domain_note="过冷液区 HP 闪蒸失败，采用饱和液定比热外推",
                    )
                ref = self.state_PQ(fluid_id, P_kPa, 1.0)
                T_ext = sat_cp.T_dew_C + (h_J_kg - sat_cp.h_g) / max(sat_cp.cp_g, 500.0)
                return FluidState(
                    T_C=T_ext, P_kPa=P_kPa, rho=sat_cp.rho_g, h=h_J_kg, cp=sat_cp.cp_g,
                    k=sat_cp.k_g, mu=sat_cp.mu_g, Pr=sat_cp.Pr_g, phase="vapor",
                    quality=1.5, backend_used=ref.backend_used,
                    valid_domain=False,
                    domain_note="过热汽区 HP 闪蒸失败，采用饱和汽定比热外推",
                )
            ref = self.state_TP(fluid_id, max(5.0, T_guess_C), P_kPa)
            T_ext = ref.T_C + (h_J_kg - ref.h) / max(ref.cp, 500.0)
            return FluidState(
                T_C=T_ext, P_kPa=P_kPa, rho=ref.rho, h=h_J_kg, cp=ref.cp,
                k=ref.k, mu=ref.mu, Pr=ref.Pr, phase=ref.phase,
                quality=ref.quality, backend_used=ref.backend_used,
                valid_domain=False,
                domain_note="CoolProp HP 闪蒸失败，采用参考点定比热外推",
            )

    def _incomp_state_HP(self, cp_name: str, h_target: float, P_kPa: float, T_guess_C: float) -> FluidState:
        """Invert H(T, P) for CoolProp INCOMP fluids via damped Newton with cached freeze-point guard."""
        import CoolProp.CoolProp as CP

        bkey = (cp_name, round(float(P_kPa), 0))
        cached = self._cache_get(self._incomp_bounds_cache, bkey)
        if cached is None:
            t_min, t_max = -35.0, 120.0
            try:
                t_min = float(CP.PropsSI("Tmin", cp_name)) - 273.15
            except Exception:
                pass
            try:
                t_frz = float(CP.PropsSI("T_freeze", cp_name)) - 273.15
                if math.isfinite(t_frz):
                    t_min = max(t_min, t_frz)
            except Exception:
                pass
            try:
                t_max = float(CP.PropsSI("Tmax", cp_name)) - 273.15
            except Exception:
                pass
            t_min += 0.6
            t_max -= 0.6
            st_lo = self._cp_state_TP(cp_name, t_min, P_kPa, is_incomp=True)
            try:
                st_hi = self._cp_state_TP(cp_name, t_max, P_kPa, is_incomp=True)
            except Exception:
                # Some INCOMP entries (e.g. INCOMP::Water) have Tmax above liquid saturation at low P
                t_hi_safe = min(t_max, 95.0)
                try:
                    t_sat_w = float(CP.PropsSI("T", "P", float(P_kPa) * 1000.0, "Q", 0, "Water")) - 273.15
                    t_hi_safe = min(t_max, max(t_min + 5.0, t_sat_w - 1.0))
                except Exception:
                    pass
                t_max = max(t_min + 5.0, t_hi_safe)
                st_hi = self._cp_state_TP(cp_name, t_max, P_kPa, is_incomp=True)
            cached = (t_min, t_max, st_lo, st_hi)
            self._cache_put(self._incomp_bounds_cache, bkey, cached, self._MAX_INCOMP_CACHE)
        else:
            t_min, t_max, st_lo, st_hi = cached
        if h_target <= st_lo.h:
            T_ext = t_min + (h_target - st_lo.h) / max(st_lo.cp, 500.0)
            return FluidState(
                T_C=T_ext, P_kPa=P_kPa, rho=st_lo.rho, h=h_target, cp=st_lo.cp,
                k=st_lo.k, mu=st_lo.mu, Pr=st_lo.Pr, phase="liquid",
                quality=-1.0, backend_used=st_lo.backend_used,
                valid_domain=False,
                domain_note=f"温度外推至不可压缩流体冰点/下限以下 ({T_ext:.2f}°C < {t_min:.2f}°C)",
            )
        if h_target >= st_hi.h:
            T_ext = t_max + (h_target - st_hi.h) / max(st_hi.cp, 500.0)
            return FluidState(
                T_C=T_ext, P_kPa=P_kPa, rho=st_hi.rho, h=h_target, cp=st_hi.cp,
                k=st_hi.k, mu=st_hi.mu, Pr=st_hi.Pr, phase="liquid",
                quality=-1.0, backend_used=st_hi.backend_used,
                valid_domain=False,
                domain_note=f"温度外推至不可压缩流体物性上限以上 ({T_ext:.2f}°C > {t_max:.2f}°C)",
            )

        T = max(t_min, min(t_max, float(T_guess_C)))
        for _ in range(16):
            st = self._cp_state_TP(cp_name, T, P_kPa, is_incomp=True)
            err = st.h - h_target
            if abs(err) < 1e-4:
                return st
            dT = -err / max(st.cp, 200.0)
            T_next = max(t_min, min(t_max, T + max(-25.0, min(25.0, dT))))
            if abs(T_next - T) < 1e-8:
                return self._cp_state_TP(cp_name, T_next, P_kPa, is_incomp=True)
            T = T_next
        return self._cp_state_TP(cp_name, T, P_kPa, is_incomp=True)

    def compute_vapor_compression_cycle(
        self,
        refrigerant: str,
        T_evap_C: float,
        T_cond_C: float,
        superheat_K: float = 5.0,
        subcool_K: float = 5.0,
        Q_evap_kW: float = 30.0,
        eta_isentropic: float = 0.72,
        evap_temp_basis: str = "bubble",
        cond_temp_basis: str = "bubble",
    ) -> dict[str, float | str]:
        """Compute single-stage vapor-compression refrigeration cycle using REFPROP/CoolProp.

        Supports explicit ``evap_temp_basis`` / ``cond_temp_basis`` ('bubble' | 'dew' | 'midpoint')
        for zeotropic blends (e.g. R407C, R454C) so glide references are unambiguous.
        """
        P_evap = self.saturation_pressure_at_T(refrigerant, T_evap_C, basis=evap_temp_basis)
        P_cond = self.saturation_pressure_at_T(refrigerant, T_cond_C, basis=cond_temp_basis)
        sat_e = self.saturation_P(refrigerant, P_evap)
        sat_c = self.saturation_P(refrigerant, P_cond)

        # State 1: Evaporator outlet (suction) = dew point + superheat
        T1 = sat_e.T_dew_C + max(0.05, float(superheat_K))
        st1 = self.state_TP(refrigerant, T1, P_evap)

        # Entropy s1 -> isentropic state 2s at P_cond
        rp_name, cp_name, is_incomp = self._normalize_names(refrigerant)
        if is_incomp:
            raise ValueError("不可压缩载冷剂不支持制冷循环计算")

        h2s: float
        if self._use_refprop(rp_name, is_incomp):
            with self._rp._lock:  # type: ignore[union-attr]
                fld, z = self._rp._resolve_fluid_and_z(rp_name)  # type: ignore[union-attr]
                r1 = self._rp.rp.REFPROPdll(fld, "TP", "S", self._rp.units, 0, 0, T1 + 273.15, P_evap * 1000.0, z)  # type: ignore[union-attr]
                s1 = float(r1.Output[0])
                r2s = self._rp.rp.REFPROPdll(fld, "PS", "H", self._rp.units, 0, 0, P_cond * 1000.0, s1, z)  # type: ignore[union-attr]
                h2s = float(r2s.Output[0])
        else:
            import CoolProp.CoolProp as CP
            s1 = float(CP.PropsSI("S", "T", T1 + 273.15, "P", P_evap * 1000.0, cp_name))
            h2s = float(CP.PropsSI("H", "P", P_cond * 1000.0, "S", s1, cp_name))

        eta_s = max(0.25, min(1.0, float(eta_isentropic)))
        h2 = st1.h + (h2s - st1.h) / eta_s
        st2 = self.state_HP(refrigerant, h2, P_cond)

        # State 3: Condenser outlet = bubble point - subcooling
        T3 = sat_c.T_bub_C - max(0.05, float(subcool_K))
        st3 = self.state_TP(refrigerant, T3, P_cond)

        # State 4: Isenthalpic throttling to P_evap
        st4 = self.state_HP(refrigerant, st3.h, P_evap)
        x4 = max(0.0, min(0.99, st4.quality if st4.phase == "two_phase" else 0.0))

        dh_evap = max(1000.0, st1.h - st4.h)
        dh_cond = max(1000.0, st2.h - st3.h)
        dh_comp = max(100.0, st2.h - st1.h)
        m_dot = max(1e-5, float(Q_evap_kW) * 1000.0 / dh_evap)
        Q_cond_kW = m_dot * dh_cond / 1000.0
        W_comp_kW = m_dot * dh_comp / 1000.0
        cop_cool = Q_evap_kW / max(W_comp_kW, 1e-6)
        cop_heat = Q_cond_kW / max(W_comp_kW, 1e-6)

        return {
            "refrigerant": refrigerant,
            "backend": st1.backend_used,
            "evap_temp_basis": evap_temp_basis,
            "cond_temp_basis": cond_temp_basis,
            "P_evap_kPa": P_evap,
            "P_cond_kPa": P_cond,
            "T_evap_bub_C": sat_e.T_bub_C,
            "T_evap_dew_C": sat_e.T_dew_C,
            "evap_glide_K": sat_e.glide_K,
            "T_cond_bub_C": sat_c.T_bub_C,
            "T_cond_dew_C": sat_c.T_dew_C,
            "cond_glide_K": sat_c.glide_K,
            "T_evap_out_C": T1,
            "T_cond_in_C": st2.T_C,
            "T_cond_out_C": T3,
            "x_evap_in": x4,
            "m_dot_kgs": m_dot,
            "Q_evap_kW": float(Q_evap_kW),
            "Q_cond_kW": Q_cond_kW,
            "W_comp_kW": W_comp_kW,
            "COP_cool": cop_cool,
            "COP_heat": cop_heat,
        }

"""Open, user-extensible plate template library (JSON + CSV import/export).

All built-in entries are clean-room generic engineering reference templates grouped
by size class and exchanger type (BPHE vs GPHE). Users can add, edit, duplicate,
delete, and share their own measured or catalog plate specifications freely.
"""

from __future__ import annotations

import contextlib
import copy
import csv
import hashlib
import json
import math
import os
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator

from .plate import PlateGeometry


def validate_plate_ratings(n_min: Any, n_max: Any, P_design_MPa: Any) -> tuple[int, int, float]:
    """Validate plate rating limits (n_min, n_max, P_design_MPa) strictly before persistence (R7-04).

    Rejects booleans, non-integer plate counts, inverted intervals (n_min > n_max),
    plate counts below 4, and non-positive or non-finite design pressures.
    """
    if isinstance(n_min, bool) or isinstance(n_max, bool):
        raise ValueError("板片数额定限值 n_min / n_max 必须为整数，不能为布尔值")
    if isinstance(P_design_MPa, bool):
        raise ValueError("设计压力 P_design_MPa 必须为正实数，不能为布尔值")
    try:
        n_min_f = float(n_min)
        n_max_f = float(n_max)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"板片数额定限值无法解析为整数: n_min={n_min!r}, n_max={n_max!r}") from exc
    if not (math.isfinite(n_min_f) and math.isfinite(n_max_f)) or not n_min_f.is_integer() or not n_max_f.is_integer():
        raise ValueError(f"板片数额定限值必须为有限整数: n_min={n_min!r}, n_max={n_max!r}")
    n_min_i = int(n_min_f)
    n_max_i = int(n_max_f)
    if n_min_i < 4 or n_max_i < 4 or n_min_i > n_max_i:
        raise ValueError(f"板片数额定区间非法（要求 4 <= n_min <= n_max），当前为 [{n_min_i}, {n_max_i}]")
    try:
        p_val = float(P_design_MPa)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"设计压力 P_design_MPa 无法解析为数值: {P_design_MPa!r}") from exc
    if not math.isfinite(p_val) or p_val <= 0.0:
        raise ValueError(f"设计压力 P_design_MPa 必须为有限正数，当前为 {P_design_MPa!r}")
    return n_min_i, n_max_i, p_val


def get_default_library_path() -> Path:
    """Resolve always-writable plate_library.json path (works even under Program Files)."""
    if getattr(sys, "frozen", False):
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            return Path(local_app) / "OpenPHE" / "plate_library.json"
        return Path(sys.executable).resolve().parent / "data" / "plate_library.json"
    if (Path(__file__).resolve().parents[1] / "data" / "plate_library.json").is_file():
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "OpenPHE" / "plate_library.json"
    return Path(__file__).resolve().parents[3] / "data" / "plate_library.json"


DEFAULT_LIBRARY_PATH = get_default_library_path()


@dataclass
class PlateLibraryEntry:
    """Single plate specification stored in the open library (with optional per-plate calibration)."""

    plate: PlateGeometry
    exchanger_type: str = "brazed"       # "brazed" | "gasketed"
    duty_tags: str = "通用/液-液/蒸发/冷凝"
    n_min: int = 10
    n_max: int = 160
    P_design_MPa: float = 3.0
    notes: str = ""
    is_builtin: bool = False
    # Optional per-plate experimental calibration coefficients (applied automatically in screening & apply)
    calib_mode: str = "generic"          # "generic" | "scale" | "power_law"
    calib_ht_scale: float = 1.0
    calib_dp_scale: float = 1.0
    custom_C: float = 0.30
    custom_m: float = 0.68
    custom_n: float = 0.333
    custom_K1: float = 1.20
    custom_n1: float = -0.25
    calib_mape_pct: float = 0.0
    calib_note: str = "通用文献(未标定)"
    calib_base_corr_hot: str = ""   # Baseline single-phase correlation recorded when scale-calibrated
    calib_base_corr_cold: str = ""
    calibration_stale: bool = False

    @property
    def is_calibrated(self) -> bool:
        return not self.calibration_stale and self.calib_mode in ("scale", "power_law")

    @property
    def calibration_badge(self) -> str:
        if self.calibration_stale:
            return "几何已变更，原标定待复核"
        if self.calib_mode == "power_law":
            return f"✓ 已标定幂律 (MAPE {self.calib_mape_pct:.1f}%)"
        if self.calib_mode == "scale":
            return f"✓ 已标定倍率 {self.calib_ht_scale:.2f}/{self.calib_dp_scale:.2f} (MAPE {self.calib_mape_pct:.1f}%)"
        return "通用文献(未标定)"

    def apply_calibration_to_solver(self, solver: Any) -> None:
        """Apply this plate's stored bench calibration parameters onto a SolverSettings instance."""
        if self.calibration_stale or not self.is_calibrated:
            return
        if hasattr(solver, "calib_source_plate") and not getattr(solver, "calib_source_plate", ""):
            solver.calib_base_snapshot = {
                "sp_corr_hot": getattr(solver, "sp_corr_hot", "Martin1996"),
                "sp_corr_cold": getattr(solver, "sp_corr_cold", "Martin1996"),
                "calib_ht_scale": float(getattr(solver, "calib_ht_scale", 1.0)),
                "calib_dp_scale": float(getattr(solver, "calib_dp_scale", 1.0)),
                "calib_ht_scale_hot": float(getattr(solver, "calib_ht_scale_hot", 1.0)),
                "calib_ht_scale_cold": float(getattr(solver, "calib_ht_scale_cold", 1.0)),
                "calib_dp_scale_hot": float(getattr(solver, "calib_dp_scale_hot", 1.0)),
                "calib_dp_scale_cold": float(getattr(solver, "calib_dp_scale_cold", 1.0)),
                "custom_C": float(getattr(solver, "custom_C", 0.30)),
                "custom_m": float(getattr(solver, "custom_m", 0.68)),
                "custom_n": float(getattr(solver, "custom_n", 0.333)),
                "custom_K1": float(getattr(solver, "custom_K1", 1.20)),
                "custom_n1": float(getattr(solver, "custom_n1", -0.25)),
            }
        for _sk in ("calib_ht_scale_hot", "calib_ht_scale_cold", "calib_dp_scale_hot", "calib_dp_scale_cold"):
            if hasattr(solver, _sk):
                setattr(solver, _sk, 1.0)
        if self.calib_mode == "power_law":
            solver.sp_corr_hot = "CustomPowerLaw"
            solver.sp_corr_cold = "CustomPowerLaw"
            solver.calib_ht_scale = 1.0
            solver.calib_dp_scale = 1.0
            solver.custom_C = self.custom_C
            solver.custom_m = self.custom_m
            solver.custom_n = self.custom_n
            solver.custom_K1 = self.custom_K1
            solver.custom_n1 = self.custom_n1
        elif self.calib_mode == "scale":
            if self.calib_base_corr_hot:
                solver.sp_corr_hot = self.calib_base_corr_hot
            elif getattr(solver, "sp_corr_hot", "") == "CustomPowerLaw":
                solver.sp_corr_hot = "Martin1996"
            if self.calib_base_corr_cold:
                solver.sp_corr_cold = self.calib_base_corr_cold
            elif getattr(solver, "sp_corr_cold", "") == "CustomPowerLaw":
                solver.sp_corr_cold = "Martin1996"
            if (
                self.calib_base_corr_hot == "CustomPowerLaw"
                or self.calib_base_corr_cold == "CustomPowerLaw"
            ):
                solver.custom_C = self.custom_C
                solver.custom_m = self.custom_m
                solver.custom_n = self.custom_n
                solver.custom_K1 = self.custom_K1
                solver.custom_n1 = self.custom_n1
            solver.calib_ht_scale = self.calib_ht_scale
            solver.calib_dp_scale = self.calib_dp_scale
        if hasattr(solver, "calib_source_plate"):
            solver.calib_source_plate = f"{self.exchanger_type}:{self.plate.name}"

    def geometry_digest(self) -> str:
        """Stable SHA-256 fingerprint of plate geometry + exchanger_type for calibration binding (P0-1)."""
        payload = {
            "exchanger_type": self.exchanger_type,
            "plate": self.plate.to_dict(),
        }
        # Preserve calibration bindings created before optional active volumes / port-area model existed.
        for key in ("channel_volume_ml", "channel_volume_cold_ml"):
            if payload["plate"][key] == 0:
                del payload["plate"][key]
            else:
                payload["plate"][key] = float(payload["plate"][key])
        if (payload["plate"].get("area_model") or "core_rect") == "core_rect":
            for key in ("area_model", "port_zone_eta", "port_collar_mm"):
                payload["plate"].pop(key, None)
        else:
            payload["plate"]["area_model"] = str(payload["plate"]["area_model"])
            payload["plate"]["port_zone_eta"] = float(payload["plate"].get("port_zone_eta", 0.80))
            payload["plate"]["port_collar_mm"] = float(payload["plate"].get("port_collar_mm", 5.0))
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "plate": self.plate.to_dict(),
            "exchanger_type": self.exchanger_type,
            "duty_tags": self.duty_tags,
            "n_min": self.n_min,
            "n_max": self.n_max,
            "P_design_MPa": self.P_design_MPa,
            "notes": self.notes,
            "is_builtin": self.is_builtin,
            "calib_mode": self.calib_mode,
            "calib_ht_scale": self.calib_ht_scale,
            "calib_dp_scale": self.calib_dp_scale,
            "custom_C": self.custom_C,
            "custom_m": self.custom_m,
            "custom_n": self.custom_n,
            "custom_K1": self.custom_K1,
            "custom_n1": self.custom_n1,
            "calib_mape_pct": self.calib_mape_pct,
            "calib_note": self.calib_note,
            "calibration_stale": self.calibration_stale,
            "calib_base_corr_hot": self.calib_base_corr_hot,
            "calib_base_corr_cold": self.calib_base_corr_cold,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlateLibraryEntry":
        return cls(
            plate=PlateGeometry.from_dict(data.get("plate", {})),
            exchanger_type=str(data.get("exchanger_type", "brazed")),
            duty_tags=str(data.get("duty_tags", "通用")),
            n_min=int(data.get("n_min", 10)),
            n_max=int(data.get("n_max", 200)),
            P_design_MPa=float(data.get("P_design_MPa", 3.0)),
            notes=str(data.get("notes", "")),
            is_builtin=bool(data.get("is_builtin", False)),
            calibration_stale=bool(data.get("calibration_stale", False)),
            calib_mode=str(data.get("calib_mode", "generic")),
            calib_ht_scale=float(data.get("calib_ht_scale", 1.0)),
            calib_dp_scale=float(data.get("calib_dp_scale", 1.0)),
            custom_C=float(data.get("custom_C", 0.30)),
            custom_m=float(data.get("custom_m", 0.68)),
            custom_n=float(data.get("custom_n", 0.333)),
            custom_K1=float(data.get("custom_K1", 1.20)),
            custom_n1=float(data.get("custom_n1", -0.25)),
            calib_mape_pct=float(data.get("calib_mape_pct", 0.0)),
            calib_note=str(data.get("calib_note", "通用文献(未标定)")),
            calib_base_corr_hot=str(data.get("calib_base_corr_hot", "")),
            calib_base_corr_cold=str(data.get("calib_base_corr_cold", "")),
        )


def default_open_templates() -> list[PlateLibraryEntry]:
    """Generic open-source engineering reference templates (clean-room, non-proprietary)."""
    return [
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-S200 (紧凑小板)",
                L_p=206.0, W_p=76.0, b_press=1.80, pitch=6.50,
                beta=45.0, delta=0.40, D_port=20.0, w_edge=3.0, kb=0.90, material="SUS316L",
                area_model="bphe_port_net",
            ),
            exchanger_type="brazed", duty_tags="小冷量蒸发/冷凝/生活热水", n_min=10, n_max=80, P_design_MPa=3.0,
            notes="通用紧凑型钎焊参考板型（单片约 0.016 m²，含角孔周边人字纹）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-M310-H (中高角度)",
                L_p=310.0, W_p=112.0, b_press=2.00, pitch=7.00,
                beta=60.0, delta=0.40, D_port=28.0, w_edge=3.2, kb=0.90, material="SUS316L",
                area_model="bphe_port_net",
            ),
            exchanger_type="brazed", duty_tags="热泵蒸发器/冷凝器/高NTU", n_min=12, n_max=120, P_design_MPa=4.5,
            notes="通用中型高θ角钎焊参考板型（高传热系数，适合两相制冷剂）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-M310-L (中低角度)",
                L_p=310.0, W_p=112.0, b_press=2.10, pitch=7.20,
                beta=35.0, delta=0.40, D_port=28.0, w_edge=3.2, kb=0.92, material="SUS316L",
                area_model="bphe_port_net",
            ),
            exchanger_type="brazed", duty_tags="液-液/防冻液/低压降", n_min=12, n_max=120, P_design_MPa=3.0,
            notes="通用中型低θ角钎焊参考板型（适合高黏度乙二醇/丙二醇溶液）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-L526-M (中大型通用)",
                L_p=526.0, W_p=246.0, b_press=2.00, pitch=7.00,
                beta=45.0, delta=0.45, D_port=54.0, w_edge=3.5, kb=0.90, material="SUS316L",
                area_model="bphe_port_net",
            ),
            exchanger_type="brazed", duty_tags="冷水机组/水-丙二醇/蒸发/冷凝", n_min=16, n_max=180, P_design_MPa=3.0,
            notes="通用中大型 45° 钎焊参考板型（单片约 0.13 m²，含角孔周边人字纹）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-L526-H (中大型蒸发冷凝)",
                L_p=526.0, W_p=246.0, b_press=2.00, pitch=7.00,
                beta=60.0, delta=0.45, D_port=48.0, w_edge=3.5, kb=0.90, material="SUS316L",
                area_model="bphe_port_net",
            ),
            exchanger_type="brazed", duty_tags="R410A/R32 蒸发器与冷凝器", n_min=16, n_max=160, P_design_MPa=4.5,
            notes="通用中大型高θ角 4.5 MPa 制冷专用参考板型", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-XL620 (大型大流量)",
                L_p=620.0, W_p=280.0, b_press=2.30, pitch=8.00,
                beta=45.0, delta=0.50, D_port=68.0, w_edge=4.0, kb=0.92, material="SUS316L",
                area_model="bphe_port_net",
            ),
            exchanger_type="brazed", duty_tags="大型冷水机组/大流量载冷剂", n_min=20, n_max=220, P_design_MPa=3.0,
            notes="通用大型大角孔钎焊参考板型（单片约 0.18 m²，含角孔周边人字纹）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-GPHE-M650 (中型可拆垫片)",
                L_p=650.0, W_p=230.0, b_press=2.80, pitch=9.50,
                beta=45.0, delta=0.50, D_port=50.0, w_edge=4.0, kb=0.95, material="SUS304",
            ),
            exchanger_type="gasketed", duty_tags="水-水/暖通空调/化工单相", n_min=11, n_max=201, P_design_MPa=1.6,
            notes="通用中型可拆卸垫片式参考板型（单片约 0.14 m²）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-GPHE-L860 (标准工业垫片)",
                L_p=860.0, W_p=300.0, b_press=3.00, pitch=10.00,
                beta=45.0, delta=0.50, D_port=65.0, w_edge=4.0, kb=0.95, material="SUS304",
            ),
            exchanger_type="gasketed", duty_tags="水-水/集中供暖/冷却塔隔离", n_min=15, n_max=301, P_design_MPa=1.6,
            notes="通用大型暖通工业垫片式参考板型（单片约 0.25 m²）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-Asy526 (非对称宽水/窄冷媒)",
                L_p=526.0, W_p=246.0, b_press=2.60, pitch=7.50,
                beta=45.0, delta=0.45, D_port=54.0, w_edge=3.5, kb=0.92, material="SUS316L",
                asymmetric=True, b_press_cold=1.45, pitch_cold=6.50, beta_cold=60.0, kb_cold=0.88, D_port_cold=36.0,
                area_model="bphe_port_net",
            ),
            exchanger_type="brazed", duty_tags="非对称蒸发器/宽水侧窄冷媒/低充注", n_min=16, n_max=160, P_design_MPa=4.5,
            notes="非对称宽窄通道参考板型（热侧宽流道降压降，冷侧窄流道提质流与传热）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-GPHE-Mix860-HL (高低角H+L混装)",
                L_p=860.0, W_p=300.0, b_press=3.20, pitch=10.00,
                beta=35.0, delta=0.50, D_port=65.0, w_edge=4.0, kb=0.95, material="SUS304",
                asymmetric=True, b_press_cold=2.50, pitch_cold=9.00, beta_cold=60.0, kb_cold=0.94, D_port_cold=65.0,
            ),
            exchanger_type="gasketed", duty_tags="非对称混装/油-水/不等流量", n_min=15, n_max=301, P_design_MPa=1.6,
            notes="非对称高低波纹角混装参考板型（热侧低角宽通道，冷侧高角强化传热）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-GPHE-XL1200 (大型高流量垫片)",
                L_p=1200.0, W_p=420.0, b_press=3.50, pitch=12.00,
                beta=45.0, delta=0.60, D_port=100.0, w_edge=5.0, kb=0.96, material="SUS316L",
            ),
            exchanger_type="gasketed", duty_tags="区域供冷供热/大流量水-水", n_min=21, n_max=401, P_design_MPa=1.6,
            notes="通用特大型 DN100 角孔垫片式参考板型（单片约 0.48 m²）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-GPHE-WideGap-800 (宽流道8mm自由流)",
                L_p=1120.0, W_p=460.0, b_press=8.00, pitch=24.00,
                beta=35.0, delta=0.80, D_port=150.0, w_edge=6.0, kb=1.00, material="SUS316L",
                comp_pitch_mm=8.80,
            ),
            exchanger_type="gasketed", duty_tags="宽流道/高黏度/含纤维/食品浆料", n_min=11, n_max=201, P_design_MPa=1.6,
            notes="通用宽流道 (b=8.0 mm) 可拆卸垫片参考板型，防堵塞低压降", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-CO2-HP310 (CO2超临界12MPa)",
                L_p=320.0, W_p=115.0, b_press=1.60, pitch=6.00,
                beta=60.0, delta=0.60, D_port=24.0, w_edge=4.0, kb=0.88, material="SUS316L",
                area_model="bphe_port_net",
            ),
            exchanger_type="brazed", duty_tags="CO2跨临界气冷器/超临界热泵", n_min=12, n_max=100, P_design_MPa=12.0,
            notes="通用高压 CO2 跨临界厚板钎焊参考板型（δ=0.60 mm，承压 12 MPa）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-GPHE-XL1800-DN200 (超大型区域能源)",
                L_p=1850.0, W_p=680.0, b_press=3.80, pitch=13.00,
                beta=45.0, delta=0.60, D_port=200.0, w_edge=6.0, kb=0.96, material="SUS316L",
            ),
            exchanger_type="gasketed", duty_tags="区域供热/数据中心液冷/海水冷却", n_min=25, n_max=501, P_design_MPa=1.6,
            notes="通用超大型 DN200 角孔垫片参考板型（单片约 1.15 m²）", is_builtin=True,
        ),
    ]


class PlateLibrary:
    """Persistent JSON-backed open plate library with safe backup & atomic writes."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else get_default_library_path()
        self.entries: list[PlateLibraryEntry] = []
        self.deleted_builtins: set[str] = set()
        self.load_warning: str = ""
        self.load()

    def load(self) -> None:
        with self._file_lock(readonly_ok=True):
            self._load_locked()
            self._remember()

    def _remember(self) -> None:
        self._baseline = {(e.plate.name, e.exchanger_type): e.to_dict() for e in self.entries}

    def _load_locked(self) -> None:
        self.load_warning = ""
        # Seed from bundled exe/data/plate_library.json on first run in %LOCALAPPDATA%
        if not self.path.is_file():
            root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
            bundled = root / "data" / "plate_library.json"
            if not bundled.is_file() and hasattr(sys, "_MEIPASS"):
                bundled = Path(sys._MEIPASS) / "data" / "plate_library.json"
            if bundled.is_file():
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(bundled, self.path)
                except Exception:
                    pass

        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    items = raw.get("plates", [])
                    self.deleted_builtins = set(raw.get("deleted_builtins", []))
                else:
                    items = raw
                    self.deleted_builtins = set()
                self.entries = [PlateLibraryEntry.from_dict(x) for x in items]
                # Only append newly added builtin templates when the library is non-empty;
                # an explicit empty plates=[] file stays empty even if edited manually.
                if self.entries:
                    existing_keys = {(e.plate.name, e.exchanger_type) for e in self.entries}
                    added = False
                    for tpl in default_open_templates():
                        if tpl.plate.name in self.deleted_builtins:
                            continue
                        if (tpl.plate.name, tpl.exchanger_type) not in existing_keys:
                            self.entries.append(tpl)
                            added = True
                    if added:
                        try:
                            self._write_locked()
                        except OSError as exc:
                            self.load_warning = f"板片库目录只读，新增出厂模板仅在本次内存生效：{exc}"
                return
            except Exception as exc:
                # NEVER silently overwrite user's corrupted file — back it up and use in-memory defaults
                ts = time.strftime("%Y%m%d_%H%M%S")
                bak = self.path.with_name(f"{self.path.stem}.corrupt.{ts}.json")
                try:
                    shutil.copy2(self.path, bak)
                    self.load_warning = f"板片库文件解析失败（已备份至 {bak.name}，未覆盖原文件）：{exc}"
                except Exception:
                    self.load_warning = f"板片库文件解析失败（未覆盖原文件）：{exc}"
                self.entries = default_open_templates()
                return

        self.entries = default_open_templates()
        try:
            self._write_locked()
        except Exception as exc:
            self.load_warning = f"初始化保存板片库失败: {exc}"

    @contextlib.contextmanager
    def _file_lock(self, readonly_ok: bool = False) -> Iterator[None]:
        """Advisory cross-process / cross-instance lock on a sidecar .lock file."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.path.with_name(f"{self.path.name}.lock")
            fh = lock_path.open("a+b")
        except OSError:
            if readonly_ok:
                yield
                return
            raise
        acquired = False
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            acquired = True
            yield
        finally:
            try:
                if not acquired:
                    pass
                elif os.name == "nt":
                    import msvcrt

                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            fh.close()

    def _read_disk_state(self) -> tuple[list[PlateLibraryEntry], set[str]] | None:
        """Read current on-disk entries & deleted_builtins without modifying self."""
        if not self.path.is_file():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                items = raw.get("plates", [])
                deleted = set(raw.get("deleted_builtins", []))
            else:
                items = raw
                deleted = set()
            return [PlateLibraryEntry.from_dict(x) for x in items], deleted
        except Exception:
            return None

    def _reload_locked(self) -> None:
        current = self._read_disk_state()
        if current is None:
            raise ValueError("板片库不存在或损坏，请先恢复并重新加载")
        self.entries, self.deleted_builtins = current

    def save(self) -> None:
        # Three-way merge: keep independent edits and reject conflicts.
        with self._file_lock():
            requested = {(e.plate.name, e.exchanger_type): e for e in self.entries}
            disk = self._read_disk_state()
            if disk is None:
                raise ValueError("板片库不可读，未覆盖原文件")
            current, deleted = disk
            merged = {(e.plate.name, e.exchanger_type): e for e in current}
            for key in dict.fromkeys([*self._baseline, *requested]):
                old = self._baseline.get(key)
                local = requested[key].to_dict() if key in requested else None
                remote = merged[key].to_dict() if key in merged else None
                if local == old:
                    continue
                if remote != old and remote != local:
                    raise ValueError(f"板片 {key[0]} 已被其他实例修改，请重新加载")
                if local is None:
                    if old and old.get("is_builtin"):
                        deleted.add(key[0])
                    merged.pop(key, None)
                else:
                    merged[key] = requested[key]
                    deleted.discard(key[0])
            self.entries, self.deleted_builtins = list(merged.values()), deleted
            self._write_locked()

    def _write_locked(self) -> None:
        for entry in self.entries:
            if errors := entry.plate.volume_errors():
                raise ValueError(errors[0])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema": "openphe.plate_library.v1",
            "deleted_builtins": sorted(self.deleted_builtins),
            "plates": [e.to_dict() for e in self.entries],
        }
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self.path.parent),
                prefix=f".{self.path.stem}.",
                suffix=".tmp",
                delete=False,
            ) as tf:
                tmp_path = tf.name
                json.dump(payload, tf, ensure_ascii=False, indent=2)
                tf.flush()
                os.fsync(tf.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = None
            self._remember()
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def upsert(self, entry: PlateLibraryEntry, preserve_calibration: bool = True) -> None:
        self._commit_entries([entry], preserve_calibration)

    def _commit_entries(self, entries: list[PlateLibraryEntry], preserve: bool = True) -> None:
        for entry in entries:
            validate_plate_ratings(entry.n_min, entry.n_max, entry.P_design_MPa)
        with self._file_lock():
            self._reload_locked()
            previous = copy.deepcopy((self.entries, self.deleted_builtins))
            try:
                for entry in entries:
                    self._merge_entry(copy.deepcopy(entry), preserve)
                self._write_locked()
            except Exception:
                self.entries, self.deleted_builtins = previous
                raise

    def _merge_entry(self, entry: PlateLibraryEntry, preserve_calibration: bool) -> None:
        self.deleted_builtins.discard(entry.plate.name)
        for i, existing in enumerate(self.entries):
            if existing.plate.name == entry.plate.name and existing.exchanger_type == entry.exchanger_type:
                entry.is_builtin = existing.is_builtin
                # Preserve existing bench calibration when saving plain geometry updates
                if preserve_calibration and existing.calib_mode != "generic" and not entry.is_calibrated:
                    entry.calibration_stale = existing.calibration_stale or entry.plate != existing.plate
                    entry.calib_mode = existing.calib_mode
                    entry.calib_ht_scale = existing.calib_ht_scale
                    entry.calib_dp_scale = existing.calib_dp_scale
                    entry.custom_C = existing.custom_C
                    entry.custom_m = existing.custom_m
                    entry.custom_n = existing.custom_n
                    entry.custom_K1 = existing.custom_K1
                    entry.custom_n1 = existing.custom_n1
                    entry.calib_mape_pct = existing.calib_mape_pct
                    entry.calib_note = existing.calib_note
                    entry.calib_base_corr_hot = existing.calib_base_corr_hot
                    entry.calib_base_corr_cold = existing.calib_base_corr_cold
                self.entries[i] = entry
                return
        self.entries.append(entry)

    def update_calibration_only(
        self,
        plate_name: str,
        exchanger_type: str,
        expected_geometry_digest: str,
        calib_fields: dict[str, Any],
    ) -> PlateLibraryEntry:
        """Atomically update ONLY calibration fields on an existing plate record after verifying geometry identity (P0-1).

        Never modifies plate geometry, P_design_MPa, n_min, n_max, duty_tags, or is_builtin.
        """
        allowed_keys = {
            "calib_mode",
            "calib_ht_scale",
            "calib_dp_scale",
            "custom_C",
            "custom_m",
            "custom_n",
            "custom_K1",
            "custom_n1",
            "calib_mape_pct",
            "calib_note",
            "calib_base_corr_hot",
            "calib_base_corr_cold",
        }
        with self._file_lock():
            self._reload_locked()
            previous = copy.deepcopy((self.entries, self.deleted_builtins))
            try:
                target_idx = -1
                for i, existing in enumerate(self.entries):
                    if existing.plate.name == plate_name and existing.exchanger_type == exchanger_type:
                        target_idx = i
                        break
                if target_idx < 0:
                    raise KeyError(
                        f"板片库中不存在「{plate_name}」({exchanger_type})，请先在「结构与板片库」中新增板型并核定承压与片数限值，再固化标定。"
                    )
                existing = self.entries[target_idx]
                actual_digest = existing.geometry_digest()
                if expected_geometry_digest and actual_digest != expected_geometry_digest:
                    raise ValueError(
                        f"板片库中「{plate_name}」({exchanger_type}) 的几何参数已与标定拟合快照不一致，已拒绝写入以防跨板型/过时标定污染。"
                    )
                for key, val in calib_fields.items():
                    if key in allowed_keys:
                        setattr(existing, key, val)
                existing.calibration_stale = False
                self._write_locked()
                return copy.deepcopy(existing)
            except Exception:
                self.entries, self.deleted_builtins = previous
                raise

    def clear_calibration_only(
        self,
        plate_name: str,
        exchanger_type: str,
        expected_geometry_digest: str = "",
    ) -> PlateLibraryEntry:
        """Atomically reset ONLY calibration fields on the latest disk record (R7-01).

        Reloads under file lock and strictly preserves disk ``P_design_MPa``, ``n_min``, ``n_max``,
        ``duty_tags``, ``notes``, ``is_builtin``, and ``plate`` geometry so a stale dialog snapshot
        can never revert ratings tightened by another process/window.
        """
        reset_fields = {
            "calib_mode": "generic",
            "calib_ht_scale": 1.0,
            "calib_dp_scale": 1.0,
            "custom_C": 0.30,
            "custom_m": 0.68,
            "custom_n": 0.333,
            "custom_K1": 1.20,
            "custom_n1": -0.25,
            "calib_mape_pct": 0.0,
            "calib_note": "",
            "calib_base_corr_hot": "",
            "calib_base_corr_cold": "",
        }
        return self.update_calibration_only(
            plate_name,
            exchanger_type,
            expected_geometry_digest=expected_geometry_digest,
            calib_fields=reset_fields,
        )

    def upsert_from_payload(
        self,
        payload: dict[str, Any],
        *,
        allow_rating_overwrite: bool = False,
    ) -> tuple[PlateLibraryEntry, bool]:
        """Atomically save a plate from Web/API payload without silently widening existing rating limits (F01, R7-04).

        Returns ``(saved_entry, preserved_existing_ratings)``.
        - For an existing ``(plate.name, exchanger_type)`` record: updates geometry (marking calibration stale
          if geometry changed) while strictly preserving approved ``P_design_MPa``, ``n_min``, ``n_max``,
          ``duty_tags``, ``notes``, and ``is_builtin`` unless ``allow_rating_overwrite=True`` AND the field
          was explicitly present in ``payload``.
        - For a brand-new plate: validates and appends a new ``PlateLibraryEntry``.
        """
        incoming = PlateLibraryEntry.from_dict(payload)
        errs = incoming.plate.hard_errors()
        if errs:
            raise ValueError(errs[0])
        with self._file_lock():
            self._reload_locked()
            previous = copy.deepcopy((self.entries, self.deleted_builtins))
            try:
                self.deleted_builtins.discard(incoming.plate.name)
                for i, existing in enumerate(self.entries):
                    if existing.plate.name == incoming.plate.name and existing.exchanger_type == incoming.exchanger_type:
                        updated = copy.deepcopy(existing)
                        geom_changed = updated.plate != incoming.plate
                        updated.plate = copy.deepcopy(incoming.plate)
                        if updated.calib_mode != "generic" and geom_changed:
                            updated.calibration_stale = True
                        preserved = True
                        if allow_rating_overwrite:
                            preserved = False
                            raw_p = payload["P_design_MPa"] if ("P_design_MPa" in payload and payload["P_design_MPa"] is not None) else updated.P_design_MPa
                            raw_nmin = payload["n_min"] if ("n_min" in payload and payload["n_min"] is not None) else updated.n_min
                            raw_nmax = payload["n_max"] if ("n_max" in payload and payload["n_max"] is not None) else updated.n_max
                            nmin_v, nmax_v, pdes_v = validate_plate_ratings(raw_nmin, raw_nmax, raw_p)
                            updated.P_design_MPa = pdes_v
                            updated.n_min = nmin_v
                            updated.n_max = nmax_v
                            if "duty_tags" in payload and payload["duty_tags"] is not None:
                                updated.duty_tags = str(incoming.duty_tags)
                            if "notes" in payload and payload["notes"] is not None:
                                updated.notes = str(incoming.notes)
                        else:
                            validate_plate_ratings(updated.n_min, updated.n_max, updated.P_design_MPa)
                        self.entries[i] = updated
                        self._write_locked()
                        return copy.deepcopy(updated), preserved
                raw_p_new = payload["P_design_MPa"] if ("P_design_MPa" in payload and payload["P_design_MPa"] is not None) else incoming.P_design_MPa
                raw_nmin_new = payload["n_min"] if ("n_min" in payload and payload["n_min"] is not None) else incoming.n_min
                raw_nmax_new = payload["n_max"] if ("n_max" in payload and payload["n_max"] is not None) else incoming.n_max
                nmin_v, nmax_v, pdes_v = validate_plate_ratings(raw_nmin_new, raw_nmax_new, raw_p_new)
                incoming.n_min, incoming.n_max, incoming.P_design_MPa = nmin_v, nmax_v, pdes_v
                self.entries.append(copy.deepcopy(incoming))
                self._write_locked()
                return copy.deepcopy(incoming), False
            except Exception:
                self.entries, self.deleted_builtins = previous
                raise


    def delete_by_name(self, name: str, exchanger_type: str | None = None) -> bool:
        with self._file_lock():
            self._reload_locked()
            before = len(self.entries)
            removed = [
                e for e in self.entries
                if e.plate.name == name and (exchanger_type is None or e.exchanger_type == exchanger_type)
            ]
            self.entries = [e for e in self.entries if e not in removed]
            if len(self.entries) != before:
                for e in removed:
                    if e.is_builtin:
                        self.deleted_builtins.add(e.plate.name)
                self._write_locked()
                return True
            return False

    def export_csv(self, filepath: str | Path) -> Path:
        out = Path(filepath)
        with out.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([
                "name", "exchanger_type", "unit_system", "angle_convention",
                "L_p", "W_p", "b_press", "pitch", "comp_pitch_mm", "beta",
                "delta", "D_port", "w_edge", "kb", "material",
                "L_v_port", "L_h_port",
                "asymmetric", "b_press_cold", "pitch_cold", "beta_cold", "kb_cold", "D_port_cold",
                "thermal_mixing", "beta_H", "beta_L", "frac_H", "frac_M", "frac_L",
                "A_plate_override", "L_eff_override", "W_eff_override", "n_min", "n_max", "P_design_MPa",
                "calibration_stale", "calib_mode", "calib_ht_scale", "calib_dp_scale",
                "calib_base_corr_hot", "calib_base_corr_cold",
                "custom_C", "custom_m", "custom_n", "custom_K1", "custom_n1", "calib_mape_pct", "calib_note",
                "duty_tags", "notes", "channel_volume_ml", "channel_volume_cold_ml",
                "area_model", "port_zone_eta", "port_collar_mm",
            ])
            for e in self.entries:
                p = e.plate
                w.writerow([
                    p.name, e.exchanger_type, "SI", p.angle_convention,
                    p.L_p, p.W_p, p.b_press, p.pitch, p.comp_pitch_mm, p.beta,
                    p.delta, p.D_port, p.w_edge, p.kb, p.material,
                    p.L_v_port, p.L_h_port,
                    int(p.asymmetric), p.b_press_cold, p.pitch_cold, p.beta_cold, p.kb_cold, p.D_port_cold,
                    int(p.thermal_mixing), p.beta_H, p.beta_L, p.frac_H, p.frac_M, p.frac_L,
                    p.A_plate_override, p.L_eff_override, p.W_eff_override, e.n_min, e.n_max, e.P_design_MPa,
                    int(e.calibration_stale), e.calib_mode, e.calib_ht_scale, e.calib_dp_scale,
                    e.calib_base_corr_hot, e.calib_base_corr_cold,
                    e.custom_C, e.custom_m, e.custom_n, e.custom_K1, e.custom_n1, e.calib_mape_pct, e.calib_note,
                    e.duty_tags, e.notes, p.channel_volume_ml, p.channel_volume_cold_ml,
                    p.normalized_area_model, p.port_zone_eta, p.port_collar_mm,
                ])
        return out

    def import_csv(
        self,
        filepath: str | Path,
        *,
        update_ratings: bool = False,
        replace_existing: bool = False,
    ) -> int:
        """Import plate definitions from CSV (UTF-8 or GBK), supporting SI/British unit conversion & angle conventions.

        Strict four-state parsing (R7-02, R7-04, R7-05):
        - Missing / blank columns are distinguished from explicit invalid strings (e.g. ``"1.6MPa"``, ``"bad"``),
          which raise ``ValueError`` BEFORE any file write transaction.
        - Existing ``(name, exchanger_type)`` entries receive incremental updates by default (``replace_existing=False``):
          omitted geometry columns strictly preserve existing disk values instead of resetting to defaults.
        - Existing rating fields (``P_design_MPa``, ``n_min``, ``n_max``, ``duty_tags``, ``notes``) are preserved
          unless ``update_ratings=True`` AND the column was explicitly provided with valid values.
        - Unified rating validation (``4 <= n_min <= n_max``, finite ``P_design_MPa > 0``) runs before commit.
        """
        fp = Path(filepath)
        raw_bytes = fp.read_bytes()
        text = None
        for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("无法识别 CSV 文件编码，请另存为 UTF-8 或 GBK 编码")

        self.last_import_warnings: list[str] = []
        reader = csv.DictReader(text.splitlines())
        pending: list[dict[str, Any]] = []
        for row_num, row in enumerate(reader, start=2):
            name = (row.get("name") or row.get("型号") or "").strip()
            if not name:
                continue

            def _opt_str(keys: tuple[str, ...]) -> tuple[bool, str]:
                for k in keys:
                    if k in row and row[k] is not None and str(row[k]).strip() != "":
                        return True, str(row[k]).strip()
                return False, ""

            def _opt_float(keys: tuple[str, ...], field_label: str) -> tuple[bool, float]:
                present, raw = _opt_str(keys)
                if not present:
                    return False, 0.0
                try:
                    val = float(raw)
                except ValueError as exc:
                    raise ValueError(
                        f"CSV 第 {row_num} 行 [{name}] 字段 {field_label} 无法解析为数值: {raw!r}"
                    ) from exc
                if not math.isfinite(val):
                    raise ValueError(
                        f"CSV 第 {row_num} 行 [{name}] 字段 {field_label} 必须为有限数值: {raw!r}"
                    )
                return True, val

            def _opt_int(keys: tuple[str, ...], field_label: str) -> tuple[bool, int]:
                present, val = _opt_float(keys, field_label)
                if not present:
                    return False, 0
                if not val.is_integer():
                    raise ValueError(
                        f"CSV 第 {row_num} 行 [{name}] 字段 {field_label} 必须为整数: {val!r}"
                    )
                return True, int(val)

            def _opt_bool(keys: tuple[str, ...], field_label: str) -> tuple[bool, bool]:
                present, raw = _opt_str(keys)
                if not present:
                    return False, False
                low = raw.lower()
                if low in ("1", "true", "yes", "是"):
                    return True, True
                if low in ("0", "false", "no", "否"):
                    return True, False
                raise ValueError(
                    f"CSV 第 {row_num} 行 [{name}] 字段 {field_label} 必须为布尔值 (0/1/true/false): {raw!r}"
                )

            us_present, us_raw = _opt_str(("unit_system", "单位制"))
            is_british = us_raw.lower() in ("british", "imperial", "in", "inch", "英制", "2") if us_present else False
            len_k = 25.4 if is_british else 1.0
            area_k = 0.09290304 if is_british else 1.0

            ang_present, ang_raw = _opt_str(("angle_convention", "角度基准"))
            ang_conv = (
                "horizontal"
                if (ang_present and ang_raw.lower() in ("horizontal", "horiz", "水平", "水平轴", "unisim"))
                else "flow_axis"
            )

            geom_updates: dict[str, Any] = {}
            for attr, keys, scale, label in (
                ("L_p", ("L_p", "板长"), len_k, "L_p"),
                ("W_p", ("W_p", "板宽", "FlowWidthBetweengaskets"), len_k, "W_p"),
                ("b_press", ("b_press", "波纹全深", "波高"), len_k, "b_press"),
                ("pitch", ("pitch", "波纹节距", "节距"), len_k, "pitch"),
                ("channel_volume_ml", ("channel_volume_ml",), 1.0, "channel_volume_ml"),
                ("channel_volume_cold_ml", ("channel_volume_cold_ml",), 1.0, "channel_volume_cold_ml"),
                ("comp_pitch_mm", ("comp_pitch_mm", "CompPlatePitch", "压紧板间距"), len_k, "comp_pitch_mm"),
                ("beta", ("beta", "ChevronAngle", "波纹角"), 1.0, "beta"),
                ("delta", ("delta", "PlateThickness", "板厚"), len_k, "delta"),
                ("D_port", ("D_port", "PortDiameter", "角孔直径"), len_k, "D_port"),
                ("w_edge", ("w_edge", "封边宽", "垫片槽宽"), len_k, "w_edge"),
                ("kb", ("kb", "间隙系数"), 1.0, "kb"),
                ("A_plate_override", ("A_plate_override", "Areaofplates", "单片面积"), area_k, "A_plate_override"),
                ("L_eff_override", ("L_eff_override", "有效长度"), len_k, "L_eff_override"),
                ("W_eff_override", ("W_eff_override", "有效宽度"), len_k, "W_eff_override"),
                ("L_v_port", ("L_v_port", "VertPortDistance", "垂直孔距"), len_k, "L_v_port"),
                ("L_h_port", ("L_h_port", "HorPortdistance", "水平孔距"), len_k, "L_h_port"),
                ("b_press_cold", ("b_press_cold", "冷侧波深"), len_k, "b_press_cold"),
                ("pitch_cold", ("pitch_cold", "冷侧节距"), len_k, "pitch_cold"),
                ("beta_cold", ("beta_cold", "冷侧波纹角"), 1.0, "beta_cold"),
                ("kb_cold", ("kb_cold", "冷侧间隙系数"), 1.0, "kb_cold"),
                ("D_port_cold", ("D_port_cold", "冷侧角孔"), len_k, "D_port_cold"),
                ("beta_H", ("beta_H",), 1.0, "beta_H"),
                ("beta_L", ("beta_L",), 1.0, "beta_L"),
                ("frac_H", ("frac_H",), 1.0, "frac_H"),
                ("frac_M", ("frac_M",), 1.0, "frac_M"),
                ("frac_L", ("frac_L",), 1.0, "frac_L"),
                ("port_zone_eta", ("port_zone_eta", "角孔参与系数"), 1.0, "port_zone_eta"),
                ("port_collar_mm", ("port_collar_mm", "角孔封边环宽"), len_k, "port_collar_mm"),
            ):
                pres, val = _opt_float(keys, label)
                if pres:
                    geom_updates[attr] = val * scale

            if ang_present:
                geom_updates["angle_convention"] = ang_conv
            am_pres, am_val = _opt_str(("area_model", "面积口径"))
            if am_pres:
                geom_updates["area_model"] = am_val.strip().lower()
            mat_pres, mat_val = _opt_str(("material", "材料"))
            if mat_pres:
                geom_updates["material"] = mat_val
            asym_pres, asym_val = _opt_bool(("asymmetric", "非对称"), "asymmetric")
            if asym_pres:
                geom_updates["asymmetric"] = asym_val
            mix_pres, mix_val = _opt_bool(("thermal_mixing", "热混合"), "thermal_mixing")
            if mix_pres:
                geom_updates["thermal_mixing"] = mix_val

            _, etype_raw = _opt_str(("exchanger_type", "类型"))
            etype_low = (etype_raw or "brazed").lower()
            etype = "gasketed" if ("gasket" in etype_low or "垫" in etype_low) else "brazed"

            # Strict 4-state rating field parsing (always validate syntax before commit, R7-02)
            has_duty, duty_val = _opt_str(("duty_tags", "适用工况"))
            has_nmin, nmin_val = _opt_int(("n_min",), "n_min")
            has_nmax, nmax_val = _opt_int(("n_max",), "n_max")
            has_pdes, pdes_val = _opt_float(("P_design_MPa", "设计压力"), "P_design_MPa")
            has_notes, notes_val = _opt_str(("notes", "备注"))

            # Optional calibration fields (for full CSV roundtrip)
            calib_updates: dict[str, Any] = {}
            c_stale_pres, c_stale_val = _opt_bool(("calibration_stale",), "calibration_stale")
            if c_stale_pres:
                calib_updates["calibration_stale"] = c_stale_val
            c_mode_pres, c_mode_val = _opt_str(("calib_mode",))
            if c_mode_pres:
                calib_updates["calib_mode"] = c_mode_val
            for c_attr in (
                "calib_ht_scale", "calib_dp_scale",
                "custom_C", "custom_m", "custom_n", "custom_K1", "custom_n1", "calib_mape_pct",
            ):
                c_pres, c_val = _opt_float((c_attr,), c_attr)
                if c_pres:
                    calib_updates[c_attr] = c_val
            for c_sattr in ("calib_base_corr_hot", "calib_base_corr_cold", "calib_note"):
                cs_pres, cs_val = _opt_str((c_sattr,))
                if cs_pres:
                    calib_updates[c_sattr] = cs_val

            pending.append({
                "row_num": row_num,
                "name": name,
                "etype": etype,
                "geom_updates": geom_updates,
                "rating_updates": {
                    "duty_tags": (has_duty, duty_val),
                    "n_min": (has_nmin, nmin_val),
                    "n_max": (has_nmax, nmax_val),
                    "P_design_MPa": (has_pdes, pdes_val),
                    "notes": (has_notes, notes_val),
                },
                "calib_updates": calib_updates,
            })

        if pending:
            with self._file_lock():
                self._reload_locked()
                previous = copy.deepcopy((self.entries, self.deleted_builtins))
                try:
                    for item in pending:
                        name = item["name"]
                        etype = item["etype"]
                        geom_updates = item["geom_updates"]
                        rating_updates = item["rating_updates"]
                        calib_updates = item["calib_updates"]

                        matched_existing = None
                        for ex in self.entries:
                            if ex.plate.name == name and ex.exchanger_type == etype:
                                matched_existing = ex
                                break

                        if matched_existing is not None and not replace_existing:
                            # Incremental update on existing plate (R7-05): preserve all omitted geometry & ratings
                            entry = copy.deepcopy(matched_existing)
                            for g_key, g_val in geom_updates.items():
                                setattr(entry.plate, g_key, g_val)
                            geom_changed = entry.plate != matched_existing.plate
                            if entry.calib_mode != "generic" and geom_changed:
                                entry.calibration_stale = True
                            # Apply calibration columns if explicitly present in CSV
                            has_explicit_calib = (
                                "calib_mode" in calib_updates and calib_updates["calib_mode"] != "generic"
                            )
                            if has_explicit_calib:
                                for ck, cv in calib_updates.items():
                                    setattr(entry, ck, cv)
                            # Ratings: only overwrite when update_ratings=True AND explicitly provided (R6-01, R7-02)
                            if update_ratings:
                                if rating_updates["P_design_MPa"][0]:
                                    entry.P_design_MPa = rating_updates["P_design_MPa"][1]
                                if rating_updates["n_min"][0]:
                                    entry.n_min = rating_updates["n_min"][1]
                                if rating_updates["n_max"][0]:
                                    entry.n_max = rating_updates["n_max"][1]
                                if rating_updates["duty_tags"][0]:
                                    entry.duty_tags = rating_updates["duty_tags"][1]
                                if rating_updates["notes"][0]:
                                    entry.notes = rating_updates["notes"][1]
                            else:
                                self.last_import_warnings.append(
                                    f"[{name}] 已保留板片库既有额定限值"
                                    f" ({matched_existing.n_min}–{matched_existing.n_max} 片, {matched_existing.P_design_MPa:.2f} MPa)"
                                )
                            preserve_cal = not has_explicit_calib
                        else:
                            # Brand-new plate (or explicit full replacement)
                            comp_p = float(geom_updates.get("comp_pitch_mm", 0.0))
                            delta_v = float(geom_updates.get("delta", 0.45))
                            b_press_raw = float(geom_updates.get("b_press", 0.0))
                            if b_press_raw <= 0.0:
                                b_press_raw = max(0.8, comp_p - delta_v) if comp_p > delta_v + 0.1 else 2.0
                            plate = PlateGeometry(
                                name=name,
                                L_p=float(geom_updates.get("L_p", 526.0)),
                                W_p=float(geom_updates.get("W_p", 246.0)),
                                b_press=b_press_raw,
                                pitch=float(geom_updates.get("pitch", 7.0)),
                                comp_pitch_mm=comp_p,
                                channel_volume_ml=float(geom_updates.get("channel_volume_ml", 0.0)),
                                channel_volume_cold_ml=float(geom_updates.get("channel_volume_cold_ml", 0.0)),
                                beta=float(geom_updates.get("beta", 45.0)),
                                angle_convention=str(geom_updates.get("angle_convention", "flow_axis")),
                                delta=delta_v,
                                D_port=float(geom_updates.get("D_port", 54.0)),
                                w_edge=float(geom_updates.get("w_edge", 3.5)),
                                kb=float(geom_updates.get("kb", 0.90)),
                                material=str(geom_updates.get("material", "SUS316L")),
                                A_plate_override=float(geom_updates.get("A_plate_override", 0.0)),
                                L_eff_override=float(geom_updates.get("L_eff_override", 0.0)),
                                W_eff_override=float(geom_updates.get("W_eff_override", 0.0)),
                                L_v_port=float(geom_updates.get("L_v_port", 0.0)),
                                L_h_port=float(geom_updates.get("L_h_port", 0.0)),
                                asymmetric=bool(geom_updates.get("asymmetric", False)),
                                b_press_cold=float(geom_updates.get("b_press_cold", 0.0)),
                                pitch_cold=float(geom_updates.get("pitch_cold", 0.0)),
                                beta_cold=float(geom_updates.get("beta_cold", 0.0)),
                                kb_cold=float(geom_updates.get("kb_cold", 0.0)),
                                D_port_cold=float(geom_updates.get("D_port_cold", 0.0)),
                                thermal_mixing=bool(geom_updates.get("thermal_mixing", False)),
                                beta_H=float(geom_updates.get("beta_H", 60.0)),
                                beta_L=float(geom_updates.get("beta_L", 30.0)),
                                frac_H=float(geom_updates.get("frac_H", 0.50)),
                                frac_M=float(geom_updates.get("frac_M", 0.0)),
                                frac_L=float(geom_updates.get("frac_L", 0.50)),
                                area_model=str(geom_updates.get("area_model", "core_rect")),
                                port_zone_eta=float(geom_updates.get("port_zone_eta", 0.80)),
                                port_collar_mm=float(geom_updates.get("port_collar_mm", 5.0)),
                            )
                            base_pdes = (
                                matched_existing.P_design_MPa
                                if matched_existing is not None
                                else (3.0 if etype == "brazed" else 1.6)
                            )
                            base_nmin = matched_existing.n_min if matched_existing is not None else 10
                            base_nmax = matched_existing.n_max if matched_existing is not None else 200
                            base_duty = matched_existing.duty_tags if matched_existing is not None else "自定义导入"
                            base_notes = matched_existing.notes if matched_existing is not None else ""
                            use_rat = (matched_existing is None) or update_ratings
                            entry = PlateLibraryEntry(
                                plate=plate,
                                exchanger_type=etype,
                                duty_tags=rating_updates["duty_tags"][1] if (use_rat and rating_updates["duty_tags"][0]) else base_duty,
                                n_min=rating_updates["n_min"][1] if (use_rat and rating_updates["n_min"][0]) else base_nmin,
                                n_max=rating_updates["n_max"][1] if (use_rat and rating_updates["n_max"][0]) else base_nmax,
                                P_design_MPa=rating_updates["P_design_MPa"][1] if (use_rat and rating_updates["P_design_MPa"][0]) else base_pdes,
                                notes=rating_updates["notes"][1] if (use_rat and rating_updates["notes"][0]) else base_notes,
                                is_builtin=matched_existing.is_builtin if matched_existing is not None else False,
                                calibration_stale=bool(calib_updates.get("calibration_stale", False)),
                                calib_mode=str(calib_updates.get("calib_mode", "generic")),
                                calib_ht_scale=float(calib_updates.get("calib_ht_scale", 1.0)),
                                calib_dp_scale=float(calib_updates.get("calib_dp_scale", 1.0)),
                                calib_base_corr_hot=str(calib_updates.get("calib_base_corr_hot", "")),
                                calib_base_corr_cold=str(calib_updates.get("calib_base_corr_cold", "")),
                                custom_C=float(calib_updates.get("custom_C", 0.30)),
                                custom_m=float(calib_updates.get("custom_m", 0.68)),
                                custom_n=float(calib_updates.get("custom_n", 0.333)),
                                custom_K1=float(calib_updates.get("custom_K1", 1.20)),
                                custom_n1=float(calib_updates.get("custom_n1", -0.25)),
                                calib_mape_pct=float(calib_updates.get("calib_mape_pct", 0.0)),
                                calib_note=str(calib_updates.get("calib_note", "通用文献(未标定)")),
                            )
                            preserve_cal = True

                        hard_errs = entry.plate.hard_errors()
                        if hard_errs:
                            raise ValueError(f"CSV 第 {item['row_num']} 行 [{name}] 几何非法: {hard_errs[0]}")
                        entry.n_min, entry.n_max, entry.P_design_MPa = validate_plate_ratings(
                            entry.n_min, entry.n_max, entry.P_design_MPa
                        )
                        for pw in entry.plate.validate():
                            self.last_import_warnings.append(f"[{name}] {pw}")
                        self._merge_entry(copy.deepcopy(entry), preserve_calibration=preserve_cal)
                    self._write_locked()
                except Exception:
                    self.entries, self.deleted_builtins = previous
                    raise
        return len(pending)

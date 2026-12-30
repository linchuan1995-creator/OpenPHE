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
import os
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator

from .plate import PlateGeometry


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
                "custom_C": float(getattr(solver, "custom_C", 0.30)),
                "custom_m": float(getattr(solver, "custom_m", 0.68)),
                "custom_n": float(getattr(solver, "custom_n", 0.333)),
                "custom_K1": float(getattr(solver, "custom_K1", 1.20)),
                "custom_n1": float(getattr(solver, "custom_n1", -0.25)),
            }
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
            ),
            exchanger_type="brazed", duty_tags="小冷量蒸发/冷凝/生活热水", n_min=10, n_max=80, P_design_MPa=3.0,
            notes="通用紧凑型钎焊参考板型（单片约 0.014 m²）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-M310-H (中高角度)",
                L_p=310.0, W_p=112.0, b_press=2.00, pitch=7.00,
                beta=60.0, delta=0.40, D_port=28.0, w_edge=3.2, kb=0.90, material="SUS316L",
            ),
            exchanger_type="brazed", duty_tags="热泵蒸发器/冷凝器/高NTU", n_min=12, n_max=120, P_design_MPa=4.5,
            notes="通用中型高θ角钎焊参考板型（高传热系数，适合两相制冷剂）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-M310-L (中低角度)",
                L_p=310.0, W_p=112.0, b_press=2.10, pitch=7.20,
                beta=35.0, delta=0.40, D_port=28.0, w_edge=3.2, kb=0.92, material="SUS316L",
            ),
            exchanger_type="brazed", duty_tags="液-液/防冻液/低压降", n_min=12, n_max=120, P_design_MPa=3.0,
            notes="通用中型低θ角钎焊参考板型（适合高黏度乙二醇/丙二醇溶液）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-L526-M (中大型通用)",
                L_p=526.0, W_p=246.0, b_press=2.00, pitch=7.00,
                beta=45.0, delta=0.45, D_port=54.0, w_edge=3.5, kb=0.90, material="SUS316L",
            ),
            exchanger_type="brazed", duty_tags="冷水机组/水-丙二醇/蒸发/冷凝", n_min=16, n_max=180, P_design_MPa=3.0,
            notes="通用中大型 45° 钎焊参考板型（单片约 0.12 m²）", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-L526-H (中大型蒸发冷凝)",
                L_p=526.0, W_p=246.0, b_press=2.00, pitch=7.00,
                beta=60.0, delta=0.45, D_port=48.0, w_edge=3.5, kb=0.90, material="SUS316L",
            ),
            exchanger_type="brazed", duty_tags="R410A/R32 蒸发器与冷凝器", n_min=16, n_max=160, P_design_MPa=4.5,
            notes="通用中大型高θ角 4.5 MPa 制冷专用参考板型", is_builtin=True,
        ),
        PlateLibraryEntry(
            plate=PlateGeometry(
                name="Open-BPHE-XL620 (大型大流量)",
                L_p=620.0, W_p=280.0, b_press=2.30, pitch=8.00,
                beta=45.0, delta=0.50, D_port=68.0, w_edge=4.0, kb=0.92, material="SUS316L",
            ),
            exchanger_type="brazed", duty_tags="大型冷水机组/大流量载冷剂", n_min=20, n_max=220, P_design_MPa=3.0,
            notes="通用大型大角孔钎焊参考板型（单片约 0.16 m²）", is_builtin=True,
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

    def upsert_from_payload(
        self,
        payload: dict[str, Any],
        *,
        allow_rating_overwrite: bool = False,
    ) -> tuple[PlateLibraryEntry, bool]:
        """Atomically save a plate from Web/API payload without silently widening existing rating limits (F01).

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
                            if "P_design_MPa" in payload and payload["P_design_MPa"] is not None:
                                updated.P_design_MPa = float(incoming.P_design_MPa)
                            if "n_min" in payload and payload["n_min"] is not None:
                                updated.n_min = int(incoming.n_min)
                            if "n_max" in payload and payload["n_max"] is not None:
                                updated.n_max = int(incoming.n_max)
                            if "duty_tags" in payload and payload["duty_tags"] is not None:
                                updated.duty_tags = str(incoming.duty_tags)
                            if "notes" in payload and payload["notes"] is not None:
                                updated.notes = str(incoming.notes)
                        self.entries[i] = updated
                        self._write_locked()
                        return copy.deepcopy(updated), preserved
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
                "duty_tags", "notes",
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
                    e.duty_tags, e.notes,
                ])
        return out

    def import_csv(self, filepath: str | Path, *, update_ratings: bool = False) -> int:
        """Import plate definitions from CSV (UTF-8 or GBK), supporting SI/British unit conversion & angle conventions."""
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
        pending = []
        for row in reader:
            name = (row.get("name") or row.get("型号") or "").strip()
            if not name:
                continue

            def _num(keys: tuple[str, ...], default: float) -> float:
                for k in keys:
                    v = row.get(k)
                    if v is not None and str(v).strip() != "":
                        try:
                            return float(v)
                        except ValueError:
                            pass
                return default

            us_raw = str(row.get("unit_system") or row.get("单位制") or "SI").strip().lower()
            is_british = us_raw in ("british", "imperial", "in", "inch", "英制", "2")
            len_k = 25.4 if is_british else 1.0
            area_k = 0.09290304 if is_british else 1.0

            ang_conv = str(row.get("angle_convention") or row.get("角度基准") or "flow_axis").strip().lower()
            if ang_conv in ("horizontal", "horiz", "水平", "水平轴", "unisim"):
                ang_conv = "horizontal"
            else:
                ang_conv = "flow_axis"

            asym_raw = str(row.get("asymmetric") or row.get("非对称") or "0").strip().lower()
            is_asym = asym_raw in ("1", "true", "yes", "是")
            mix_raw = str(row.get("thermal_mixing") or row.get("热混合") or "0").strip().lower()
            is_mix = mix_raw in ("1", "true", "yes", "是")

            comp_p = _num(("comp_pitch_mm", "CompPlatePitch", "压紧板间距"), 0.0) * len_k
            delta_v = _num(("delta", "PlateThickness", "板厚"), 0.45 / len_k) * len_k
            b_press_raw = _num(("b_press", "波纹全深", "波高"), 0.0) * len_k
            if b_press_raw <= 0.0:
                b_press_raw = max(0.8, comp_p - delta_v) if comp_p > delta_v + 0.1 else 2.0

            plate = PlateGeometry(
                name=name,
                L_p=_num(("L_p", "板长"), 526.0 / len_k) * len_k,
                W_p=_num(("W_p", "板宽", "FlowWidthBetweengaskets"), 246.0 / len_k) * len_k,
                b_press=b_press_raw,
                pitch=_num(("pitch", "波纹节距", "节距"), 7.0 / len_k) * len_k,
                comp_pitch_mm=comp_p,
                beta=_num(("beta", "ChevronAngle", "波纹角"), 45.0),
                angle_convention=ang_conv,
                delta=delta_v,
                D_port=_num(("D_port", "PortDiameter", "角孔直径"), 54.0 / len_k) * len_k,
                w_edge=_num(("w_edge", "封边宽", "垫片槽宽"), 3.5 / len_k) * len_k,
                kb=_num(("kb", "间隙系数"), 0.90),
                material=(row.get("material") or row.get("材料") or "SUS316L").strip(),
                A_plate_override=_num(("A_plate_override", "Areaofplates", "单片面积"), 0.0) * area_k,
                L_eff_override=_num(("L_eff_override", "有效长度"), 0.0) * len_k,
                W_eff_override=_num(("W_eff_override", "有效宽度"), 0.0) * len_k,
                L_v_port=_num(("L_v_port", "VertPortDistance", "垂直孔距"), 0.0) * len_k,
                L_h_port=_num(("L_h_port", "HorPortdistance", "水平孔距"), 0.0) * len_k,
                asymmetric=is_asym,
                b_press_cold=_num(("b_press_cold", "冷侧波深"), 0.0) * len_k,
                pitch_cold=_num(("pitch_cold", "冷侧节距"), 0.0) * len_k,
                beta_cold=_num(("beta_cold", "冷侧波纹角"), 0.0),
                kb_cold=_num(("kb_cold", "冷侧间隙系数"), 0.0),
                D_port_cold=_num(("D_port_cold", "冷侧角孔"), 0.0) * len_k,
                thermal_mixing=is_mix,
                beta_H=_num(("beta_H",), 60.0),
                beta_L=_num(("beta_L",), 30.0),
                frac_H=_num(("frac_H",), 0.50),
                frac_M=_num(("frac_M",), 0.0),
                frac_L=_num(("frac_L",), 0.50),
            )
            p_warns = plate.validate()
            for pw in p_warns:
                self.last_import_warnings.append(f"[{name}] {pw}")

            etype = (row.get("exchanger_type") or row.get("类型") or "brazed").strip().lower()
            if "gasket" in etype or "垫" in etype:
                etype = "gasketed"
            else:
                etype = "brazed"
            has_duty = bool((row.get("duty_tags") or row.get("适用工况") or "").strip())
            has_nmin = bool((row.get("n_min") or "").strip())
            has_nmax = bool((row.get("n_max") or "").strip())
            has_pdes = bool((row.get("P_design_MPa") or row.get("设计压力") or "").strip())
            has_notes = bool((row.get("notes") or row.get("备注") or "").strip())
            entry = PlateLibraryEntry(
                plate=plate,
                exchanger_type=etype,
                duty_tags=(row.get("duty_tags") or row.get("适用工况") or "自定义导入").strip(),
                n_min=int(_num(("n_min",), 10)),
                n_max=int(_num(("n_max",), 200)),
                P_design_MPa=_num(("P_design_MPa", "设计压力"), 3.0 if etype == "brazed" else 1.6),
                notes=(row.get("notes") or row.get("备注") or "").strip(),
                is_builtin=False,
                calibration_stale=(row.get("calibration_stale") or "").lower() in ("1", "true"),
                calib_mode=(row.get("calib_mode") or "generic").strip(),
                calib_ht_scale=_num(("calib_ht_scale",), 1.0),
                calib_dp_scale=_num(("calib_dp_scale",), 1.0),
                calib_base_corr_hot=(row.get("calib_base_corr_hot") or "").strip(),
                calib_base_corr_cold=(row.get("calib_base_corr_cold") or "").strip(),
                custom_C=_num(("custom_C",), 0.30),
                custom_m=_num(("custom_m",), 0.68),
                custom_n=_num(("custom_n",), 0.333),
                custom_K1=_num(("custom_K1",), 1.20),
                custom_n1=_num(("custom_n1",), -0.25),
                calib_mape_pct=_num(("calib_mape_pct",), 0.0),
                calib_note=(row.get("calib_note") or "通用文献(未标定)").strip(),
            )
            explicit_ratings = {
                "duty_tags": has_duty,
                "n_min": has_nmin,
                "n_max": has_nmax,
                "P_design_MPa": has_pdes,
                "notes": has_notes,
            }
            pending.append((entry, explicit_ratings))
        if pending:
            with self._file_lock():
                self._reload_locked()
                previous = copy.deepcopy((self.entries, self.deleted_builtins))
                try:
                    for entry, explicit_ratings in pending:
                        matched_existing = None
                        for ex in self.entries:
                            if ex.plate.name == entry.plate.name and ex.exchanger_type == entry.exchanger_type:
                                matched_existing = ex
                                break
                        if matched_existing is not None:
                            # Protect existing approved ratings on CSV import (R6-01):
                            # missing columns NEVER overwrite with defaults; even present columns
                            # preserve existing ratings unless update_ratings=True is explicitly requested.
                            if not (update_ratings and explicit_ratings["P_design_MPa"]):
                                entry.P_design_MPa = matched_existing.P_design_MPa
                            if not (update_ratings and explicit_ratings["n_min"]):
                                entry.n_min = matched_existing.n_min
                            if not (update_ratings and explicit_ratings["n_max"]):
                                entry.n_max = matched_existing.n_max
                            if not (update_ratings and explicit_ratings["duty_tags"]):
                                entry.duty_tags = matched_existing.duty_tags
                            if not (update_ratings and explicit_ratings["notes"]):
                                entry.notes = matched_existing.notes
                            entry.is_builtin = matched_existing.is_builtin
                            if not update_ratings:
                                self.last_import_warnings.append(
                                    f"[{entry.plate.name}] 已保留板片库既有额定限值"
                                    f" ({matched_existing.n_min}–{matched_existing.n_max} 片, {matched_existing.P_design_MPa:.2f} MPa)"
                                )
                        self._merge_entry(copy.deepcopy(entry), preserve_calibration=True)
                    self._write_locked()
                except Exception:
                    self.entries, self.deleted_builtins = previous
                    raise
        return len(pending)

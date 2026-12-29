# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for OpenPHE standalone Windows desktop distribution."""

from pathlib import Path

project_root = Path(SPECPATH)

# Only ship factory templates. Never embed the operator's working library.
import json
import sys
sys.path.insert(0, str(project_root / "src"))
from openphe.models.plate_library import default_open_templates
seed = Path(workpath) / "factory" / "plate_library.json"
seed.parent.mkdir(parents=True, exist_ok=True)
seed.write_text(json.dumps({"schema": "openphe.plate_library.v1", "deleted_builtins": [],
                            "plates": [p.to_dict() for p in default_open_templates()]},
                           ensure_ascii=False), encoding="utf-8")

a = Analysis(
    [str(project_root / "src" / "openphe" / "main.py")],
    pathex=[str(project_root / "src")],
    binaries=[],
    datas=[
        (str(project_root / "LICENSE"), "."),
        (str(project_root / "README.md"), "."),
        (str(project_root / "data" / "experimental_benchmarks.json"), "data"),
        (str(seed), "data"),
    ],
    hiddenimports=[
        "ctREFPROP",
        "ctREFPROP.ctREFPROP",
        "CoolProp",
        "CoolProp.CoolProp",
        "scipy.optimize",
        "scipy.interpolate",
        "scipy.special._cdflib",
        "matplotlib.backends.backend_qtagg",
        "mpl_toolkits.mplot3d",
        "openpyxl",
        "openpyxl.cell._writer",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "_tkinter",
        "PyQt5",
        "PyQt6",
        "PySide6.QtWebEngine",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtQuick",
        "PySide6.QtQml",
        "PySide6.Qt3DCore",
        "PySide6.Qt3DRender",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.QtBluetooth",
        "PySide6.QtNfc",
        "PySide6.QtPositioning",
        "PySide6.QtRemoteObjects",
        "PySide6.QtSensors",
        "PySide6.QtSerialPort",
        "PySide6.QtSql",
        "PySide6.QtTest",
        "IPython",
        "jupyter",
        "pytest",
    ],
    noarchive=False,
    optimize=0,
)

for dest, source, _ in a.binaries + a.datas:
    name = Path(dest).name.upper()
    if name.endswith((".FLD", ".MIX", ".BNC", ".PPF")) or name in {"REFPRP64.DLL", "REFPROP.DLL"}:
        raise ValueError(f"Proprietary REFPROP file in build: {dest}")
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OpenPHE",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(project_root / "assets" / "openphe.ico") if (project_root / "assets" / "openphe.ico").is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="OpenPHE",
)

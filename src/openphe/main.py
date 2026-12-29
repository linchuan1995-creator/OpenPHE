"""Application entry point for OpenPHE desktop software."""

from __future__ import annotations

import multiprocessing
import sys
import tempfile
from pathlib import Path


def _run_self_test() -> int:
    """Headless smoke self-test for frozen distributions and CI verification."""
    from openphe import __version__
    from openphe.models.plate import PlateGeometry
    from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
    from openphe.models.project import PHEProject, make_template_project
    from openphe.properties.backend import PropertyEngine
    from openphe.solver.segmented import solve_project

    with tempfile.TemporaryDirectory(prefix="openphe_selftest_") as td:
        td_path = Path(td)
        lib = PlateLibrary(td_path / "plate_library.json")
        if len(lib.entries) < 10:
            print(f"SELF_TEST_FAIL: expected >= 10 default plates, got {len(lib.entries)}", file=sys.stderr)
            return 1
        lib.upsert(
            PlateLibraryEntry(
                plate=PlateGeometry(name="SelfTest-BPHE-300", L_p=300.0, W_p=110.0),
                exchanger_type="brazed",
            )
        )
        lib_reloaded = PlateLibrary(td_path / "plate_library.json")
        if not any(e.plate.name == "SelfTest-BPHE-300" for e in lib_reloaded.entries):
            print("SELF_TEST_FAIL: PlateLibrary upsert/reload failed", file=sys.stderr)
            return 1

        proj = make_template_project("glycol_chiller")
        proj.solver.property_backend = "coolprop"
        proj_path = td_path / "selftest.ophe"
        proj.save(proj_path)
        loaded = PHEProject.load(proj_path)

        eng = PropertyEngine(mode="coolprop")
        res = solve_project(loaded, eng)
        if not res.converged or res.Q_total_kW <= 0.0:
            print(
                f"SELF_TEST_FAIL: converged={res.converged}, Q={res.Q_total_kW:.3f} kW",
                file=sys.stderr,
            )
            return 1
        print(
            f"SELF_TEST_OK v{__version__} | plates={len(lib_reloaded.entries)} | "
            f"Q={res.Q_total_kW:.2f} kW | dP={res.dp_hot.hydraulic_kPa:.2f}/{res.dp_cold.hydraulic_kPa:.2f} kPa"
        )
        return 0


def main() -> int:
    multiprocessing.freeze_support()
    if "--self-test" in sys.argv[1:]:
        return _run_self_test()

    import matplotlib
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    # Configure Matplotlib Chinese font cleanly before importing canvases
    matplotlib.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False

    from openphe.gui.main_window import MainWindow
    from openphe.gui.theme import APP_STYLESHEET, make_app_icon

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei", 9))
    app.setStyleSheet(APP_STYLESHEET)
    app.setWindowIcon(make_app_icon())

    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

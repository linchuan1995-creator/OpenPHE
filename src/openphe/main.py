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

    from openphe.correlations.validation import load_benchmark_datasets
    if not load_benchmark_datasets():
        return 1
    if getattr(sys, "frozen", False):
        data_dir = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "data"
        if not all((data_dir / file).is_file() for file in ("plate_library.json", "experimental_benchmarks.json")):
            return 1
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
    if "--gui-smoke" in sys.argv or "--gui-smoke-coolprop" in sys.argv:
        from PySide6.QtCore import QTimer
        from openphe.models.project import make_template_project

        coolprop_only = "--gui-smoke-coolprop" in sys.argv

        def smoke():
            try:
                project = make_template_project("glycol_chiller")
                project.solver.property_backend = "coolprop" if coolprop_only else "refprop"
                win.load_project(project)
                engine = win._get_engine()
                water = engine.state_TP("Water", 25, 300)
                if coolprop_only:
                    if engine.mode != "coolprop" or not water.backend_used.lower().startswith("coolprop"):
                        raise RuntimeError(
                            f"Expected CoolProp backend, got mode={engine.mode!r}, used={water.backend_used!r}"
                        )
                else:
                    if not water.backend_used.startswith("REFPROP") or engine.mode != "refprop":
                        raise RuntimeError("Expected native REFPROP")
                result = win.run_simulation_sync()
                if not result.converged or result.Q_total_kW <= 0:
                    raise RuntimeError(str(result.warnings))
                prev_seq = getattr(win, "_solve_seq", 0)
                prev_worker = getattr(win, "_worker", None)
                win.run_simulation_async()
                worker = getattr(win, "_worker", None)
                new_seq = getattr(win, "_solve_seq", 0)
                if new_seq <= prev_seq or worker is None or worker is prev_worker:
                    raise RuntimeError(
                        f"Expected new async solve worker (seq {prev_seq}->{new_seq}, worker={worker!r})"
                    )
                if not (worker.isRunning() or worker.isFinished()):
                    app.processEvents()
                if not (worker.isRunning() or worker.isFinished()):
                    raise RuntimeError("Async solve worker failed to start")
                worker.requestInterruption()
                win.close()
                if worker.isRunning():
                    worker.wait(5000)
                if worker.isRunning():
                    raise RuntimeError("Worker did not stop")
                tag = "GUI_SMOKE_COOLPROP_OK" if coolprop_only else "GUI_SMOKE_OK"
                print(tag, water.backend_used, f"Q={result.Q_total_kW:.3f}kW", win.devicePixelRatioF(), flush=True)
                app.exit(0)
            except Exception:
                import traceback
                traceback.print_exc()
                app.exit(1)

        QTimer.singleShot(0, smoke)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

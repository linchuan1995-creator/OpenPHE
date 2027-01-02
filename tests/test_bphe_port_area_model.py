"""Regression and physics tests for BPHE port-surround area model (area_model='bphe_port_net')."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from openphe.io.export import export_result_excel, export_result_summary_csv
from openphe.models.plate import PlateGeometry
from openphe.models.plate_library import PlateLibrary, PlateLibraryEntry
from openphe.models.project import (
    AssemblyConfig,
    FluidStreamSpec,
    OperatingConditions,
    PHEProject,
    SolverSettings,
)
from openphe.solver.segmented import solve_project


def _cb210_plate(
    *,
    area_model: str = "core_rect",
    port_zone_eta: float = 0.80,
    port_collar_mm: float = 5.0,
    A_plate_override: float = 0.0,
) -> PlateGeometry:
    return PlateGeometry(
        name="CB210-H",
        L_p=742.0,
        W_p=324.0,
        b_press=1.83,
        pitch=6.8,
        beta=60.0,
        delta=0.35,
        D_port=100.0,
        w_edge=4.0,
        kb=1.0,
        comp_pitch_mm=2.18,
        L_v_port=597.0,
        L_h_port=179.0,
        area_model=area_model,
        port_zone_eta=port_zone_eta,
        port_collar_mm=port_collar_mm,
        A_plate_override=A_plate_override,
    )


class TestBPHEPortAreaModel(unittest.TestCase):
    def test_legacy_core_rect_invariance_and_digest_stability(self) -> None:
        p_default = _cb210_plate()
        self.assertEqual(p_default.normalized_area_model, "core_rect")
        self.assertAlmostEqual(p_default.A_core_proj_m2, p_default.L_eff_mm * p_default.W_eff_mm * 1e-6, places=12)
        self.assertEqual(p_default.A_port_band_eff_m2, 0.0)
        self.assertAlmostEqual(p_default.A_proj_m2, p_default.A_core_proj_m2, places=12)
        self.assertAlmostEqual(p_default.L_flow_mm, p_default.L_eff_mm, places=12)

        # Changing port_zone_eta / port_collar_mm while core_rect must not disturb legacy geometry_digest
        e1 = PlateLibraryEntry(plate=_cb210_plate(area_model="core_rect", port_zone_eta=0.80, port_collar_mm=5.0))
        e2 = PlateLibraryEntry(plate=_cb210_plate(area_model="core_rect", port_zone_eta=0.65, port_collar_mm=8.0))
        self.assertEqual(e1.geometry_digest(), e2.geometry_digest())

        # Switching to bphe_port_net MUST change geometry_digest to invalidate stale calibrations
        e3 = PlateLibraryEntry(plate=_cb210_plate(area_model="bphe_port_net", port_zone_eta=0.80, port_collar_mm=5.0))
        self.assertNotEqual(e1.geometry_digest(), e3.geometry_digest())

    def test_port_band_geometry_monotonicity_asymmetry_and_validation(self) -> None:
        p0 = _cb210_plate(area_model="bphe_port_net", port_zone_eta=0.0, port_collar_mm=5.0)
        p8 = _cb210_plate(area_model="bphe_port_net", port_zone_eta=0.80, port_collar_mm=5.0)
        p10 = _cb210_plate(area_model="bphe_port_net", port_zone_eta=1.00, port_collar_mm=5.0)
        p10_wide_collar = _cb210_plate(area_model="bphe_port_net", port_zone_eta=1.00, port_collar_mm=10.0)

        self.assertAlmostEqual(p0.A_proj_m2, p0.A_core_proj_m2, places=12)
        self.assertGreater(p8.A_proj_m2, p0.A_proj_m2)
        self.assertGreater(p10.A_proj_m2, p8.A_proj_m2)
        self.assertLess(p10_wide_collar.A_proj_m2, p10.A_proj_m2)

        # Asymmetric smaller cold ports (e.g. liquid inlet smaller than vapor outlet) expose more chevron area
        p_sym = PlateGeometry(
            L_p=570.0, W_p=495.0, L_v_port=430.0, L_h_port=340.0,
            D_port=88.0, w_edge=8.0, area_model="bphe_port_net", port_zone_eta=1.0, port_collar_mm=5.0,
        )
        p_asym = PlateGeometry(
            L_p=570.0, W_p=495.0, L_v_port=430.0, L_h_port=340.0,
            D_port=88.0, D_port_cold=54.0, asymmetric=True, w_edge=8.0,
            area_model="bphe_port_net", port_zone_eta=1.0, port_collar_mm=5.0,
        )
        self.assertGreater(p_asym.A_port_band_net_m2, p_sym.A_port_band_net_m2)

        # Invalid area_model / eta / collar caught by hard_errors & validate
        bad_m = _cb210_plate(area_model="bogus")
        self.assertTrue(any("area_model" in e for e in bad_m.hard_errors()))
        bad_eta = _cb210_plate(area_model="bphe_port_net", port_zone_eta=1.2)
        self.assertTrue(any("port_zone_eta" in e for e in bad_eta.hard_errors()))
        bad_col = _cb210_plate(area_model="bphe_port_net", port_collar_mm=-1.0)
        self.assertTrue(any("port_collar_mm" in e for e in bad_col.hard_errors()))

    def test_cb210_phi_recovery_decoupled_flow_length_and_gphe_warning(self) -> None:
        # Under core_rect, Alfa Laval CB210 catalog area (0.252 m²) looks abnormal (ratio 1.605 > 1.55)
        p_core_ovr = _cb210_plate(area_model="core_rect", A_plate_override=0.252)
        self.assertEqual(p_core_ovr.hot_channel.phi_override, 0.0)
        self.assertTrue(any("比值异常" in w for w in p_core_ovr.validate()))

        # Under bphe_port_net, catalog area falls cleanly inside realistic Phi range (~1.33-1.37)
        p_net_ovr = _cb210_plate(area_model="bphe_port_net", port_zone_eta=0.85, port_collar_mm=5.0, A_plate_override=0.252)
        self.assertGreater(p_net_ovr.hot_channel.phi_override, 1.20)
        self.assertLess(p_net_ovr.hot_channel.phi_override, 1.50)
        self.assertFalse(any("比值异常" in w for w in p_net_ovr.validate()))

        # Hydraulic L_flow_mm stays pinned to L_v_port (597 mm), decoupled from L_th_equiv_mm
        p_net_full = _cb210_plate(area_model="bphe_port_net", port_zone_eta=1.0, port_collar_mm=0.0)
        self.assertAlmostEqual(p_net_full.L_flow_mm, 597.0, places=6)
        self.assertGreater(p_net_full.L_th_equiv_mm, p_net_full.L_flow_mm)

        # Solve CB210-248H-F and verify port-net increases Q closer to catalog 910 kW
        def _solve(plate: PlateGeometry, etype: str = "brazed"):
            proj = PHEProject(
                plate=plate,
                assembly=AssemblyConfig(n_total=248, exchanger_type=etype),
                operating=OperatingConditions(
                    hot=FluidStreamSpec(fluid_id="SOL::MPG", concentration_pct=25.0, flow_value=81.0, flow_unit="m3/h", T_in_C=34.0, P_in_kPa=400.0),
                    cold=FluidStreamSpec(fluid_id="SOL::MPG", concentration_pct=30.0, flow_value=90.72, flow_unit="m3/h", T_in_C=20.0, P_in_kPa=400.0),
                ),
                solver=SolverSettings(n_segments=16, property_backend="coolprop"),
            )
            return proj, solve_project(proj)

        _, r_core = _solve(_cb210_plate(area_model="core_rect"))
        proj_net, r_net = _solve(_cb210_plate(area_model="bphe_port_net", port_zone_eta=0.80, port_collar_mm=5.0))
        self.assertGreater(r_net.Q_total_kW, r_core.Q_total_kW + 30.0)
        self.assertFalse(any("GPHE" in w for w in r_net.warnings))

        # GPHE with bphe_port_net must emit an advisory warning
        _, r_gphe = _solve(_cb210_plate(area_model="bphe_port_net", port_zone_eta=0.80), etype="gasketed")
        self.assertTrue(any("GPHE" in w for w in r_gphe.warnings))

        # Summary CSV & Excel export roundtrip
        with tempfile.TemporaryDirectory() as td:
            csv_p = export_result_summary_csv(proj_net, r_net, Path(td) / "sum.csv")
            with csv_p.open("r", encoding="utf-8-sig") as f:
                rows = {(r["section"], r["key"]): r["value"] for r in csv.DictReader(f)}
            self.assertEqual(rows[("geometry", "area_model")], "bphe_port_net")
            self.assertAlmostEqual(float(rows[("geometry", "L_flow_mm")]), 597.0, places=3)
            self.assertGreater(float(rows[("geometry", "A_port_band_eff_m2")]), 0.02)

            xlsx_p = export_result_excel(proj_net, r_net, Path(td) / "rep.xlsx")
            self.assertTrue(xlsx_p.exists())

    def test_plate_library_csv_qt_and_web_api_roundtrip(self) -> None:
        p = _cb210_plate(area_model="bphe_port_net", port_zone_eta=0.85, port_collar_mm=4.5)
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / "lib.json"
            lib = PlateLibrary(lib_path)
            lib.upsert(PlateLibraryEntry(plate=p, exchanger_type="brazed"))
            csv_path = lib.export_csv(Path(td) / "plates.csv")

            lib2 = PlateLibrary(Path(td) / "lib2.json")
            lib2.import_csv(csv_path)
            imported = next(
                (e for e in lib2.entries if e.plate.name == "CB210-H" and e.exchanger_type == "brazed"),
                None,
            )
            self.assertIsNotNone(imported)
            assert imported is not None
            self.assertEqual(imported.plate.normalized_area_model, "bphe_port_net")
            self.assertAlmostEqual(imported.plate.port_zone_eta, 0.85, places=6)
            self.assertAlmostEqual(imported.plate.port_collar_mm, 4.5, places=6)

        # Web API /api/solve derived_geometry roundtrip
        from fastapi.testclient import TestClient
        from openphe.web.server import create_app

        client = TestClient(create_app())
        proj = PHEProject(
            plate=p,
            assembly=AssemblyConfig(n_total=60, exchanger_type="brazed"),
            operating=OperatingConditions(
                hot=FluidStreamSpec(fluid_id="Water", flow_value=20.0, flow_unit="m3/h", T_in_C=45.0, P_in_kPa=300.0),
                cold=FluidStreamSpec(fluid_id="Water", flow_value=20.0, flow_unit="m3/h", T_in_C=20.0, P_in_kPa=300.0),
            ),
            solver=SolverSettings(n_segments=12, property_backend="coolprop"),
        )
        resp = client.post("/api/solve", json=proj.to_dict())
        self.assertEqual(resp.status_code, 200, resp.text)
        dg = resp.json()["derived_geometry"]
        self.assertEqual(dg["area_model"], "bphe_port_net")
        self.assertAlmostEqual(dg["L_flow_mm"], 597.0, places=1)
        self.assertGreater(dg["A_port_band_eff_m2"], 0.02)
        self.assertAlmostEqual(dg["A_proj_m2"], dg["A_core_proj_m2"] + dg["A_port_band_eff_m2"], delta=1.5e-4)

        # Qt StructurePanel roundtrip
        from PySide6.QtWidgets import QApplication
        from openphe.gui.structure_panel import StructurePanel

        app = QApplication.instance() or QApplication([])
        _ = app
        panel = StructurePanel()
        panel.load_project(proj)
        p_out = panel.get_plate()
        self.assertEqual(p_out.normalized_area_model, "bphe_port_net")
        self.assertAlmostEqual(p_out.port_zone_eta, 0.85, places=4)
        self.assertAlmostEqual(p_out.port_collar_mm, 4.5, places=4)
        self.assertIn("bphe_port_net", panel.lbl_plate_derived.text())

    def test_builtin_bphe_defaults_to_port_net_and_gphe_stays_core_rect(self) -> None:
        from openphe.models.plate_library import default_open_templates
        from openphe.models.project import make_template_project

        for key in ("glycol_chiller", "evaporator", "condenser", "asym_evaporator"):
            proj = make_template_project(key)
            self.assertEqual(proj.plate.normalized_area_model, "bphe_port_net", key)
        gphe = make_template_project("gasketed_water")
        self.assertEqual(gphe.plate.normalized_area_model, "core_rect")

        for entry in default_open_templates():
            expected = "bphe_port_net" if entry.exchanger_type == "brazed" else "core_rect"
            self.assertEqual(entry.plate.normalized_area_model, expected, entry.plate.name)


if __name__ == "__main__":
    unittest.main()

"""Independent balances and endpoint regression checks for 0.1.4rc1."""
import unittest
from unittest.mock import patch
from dataclasses import replace

from openphe.correlations.single_phase import eval_single_phase
from openphe.correlations.two_phase import (
    _liquid_only_state, _vapor_only_state, eval_condensation, eval_evaporation,
)
from openphe.models.project import make_template_project
from openphe.properties.backend import PropertyEngine
from openphe.solver.multipass import build_multipass_topology, solve_multipass_network_detailed
from openphe.solver.segmented import inventory_density, solve_project
from openphe.solver.sizing import SizingRequest, size_single_plate


class TestRC1(unittest.TestCase):
    def test_inventory(self):
        for model in ("homogeneous", "zivi"):
            self.assertEqual(inventory_density(0, 800, 100, model), 800)
            self.assertEqual(inventory_density(1, 800, 100, model), 100)
        self.assertAlmostEqual(inventory_density(.5, 800, 100, "homogeneous"), 1600/9)
        self.assertAlmostEqual(inventory_density(.5, 800, 100, "zivi"), 240)

    def test_network_conductance(self):
        topo = build_multipass_topology(10, 10, 2, 1)
        equal = [1000*b.n_plates/19 for b in topo.blocks]
        baseline = solve_multipass_network_detailed(topo, 1000, 900, 1100)
        alternative = solve_multipass_network_detailed(topo, 1000, 900, 1100, block_ua=equal)
        self.assertAlmostEqual(alternative.eps_net, baseline.eps_net)
        unequal = solve_multipass_network_detailed(topo, 1000, 900, 1100, block_ua=[900,100])
        self.assertTrue(unequal.converged)
        self.assertNotAlmostEqual(unequal.eps_net, baseline.eps_net)
        self.assertLess(unequal.q_imbalance_rel, 1e-5)
        with self.assertRaises(ValueError):
            solve_multipass_network_detailed(topo, 1000, 900, 1100, block_ua=[1000,-1])

    def test_film_limits(self):
        p = make_template_project("evaporator")
        sat = PropertyEngine("coolprop").saturation_P("R134a", 500)
        s = p.solver
        for x, state in [(0, _liquid_only_state(sat)), (1, _vapor_only_state(sat))]:
            for side, corr in [("hot",s.sp_corr_hot), ("cold",s.sp_corr_cold)]:
                limit = eval_single_phase(corr, p.plate, state, 50, s, side=side).h
                self.assertAlmostEqual(eval_condensation(s.cond_corr,p.plate,sat,50,x,s,side),limit)
                self.assertAlmostEqual(eval_evaporation(s.evap_corr,p.plate,sat,50,x,5000,s,side),limit)

    def test_strict_rating(self):
        e = PropertyEngine("coolprop")
        p = make_template_project("glycol_chiller")
        result = solve_project(p,e)
        request = SizingRequest(n_min=50,n_max=50,target_value=100,safety_margin_pct=0,
                                enforce_dp_limit=False)
        with patch("openphe.solver.sizing.solve_project", return_value=replace(result,Q_total_W=99999)):
            self.assertFalse(size_single_plate(p,request,e).feasible)
        request = replace(request,enforce_dp_limit=True,dp_hot_max_kPa=result.dp_hot.hydraulic_kPa*.9999)
        with patch("openphe.solver.sizing.solve_project",return_value=result):
            self.assertFalse(size_single_plate(p,request,e).feasible)


    def test_local_head_and_overlap(self):
        from openphe.solver.pressure_drop import local_losses
        from openphe.solver.segmented import axial_mean_u
        values = local_losses([1,2,3,4,5], 1000, 1000, 500, [800])
        self.assertEqual(list(values.values()), [.5,1,1.875,4,5])
        self.assertAlmostEqual(axial_mean_u([500,1000],[1000]*3,0), (1000/3+500)/2)
        p = make_template_project("glycol_chiller")
        p.passes.n_pass_hot = p.passes.n_pass_cold = 2
        for stream in (p.operating.hot,p.operating.cold):
            stream.local_loss_k = [1,2,3,4,5]
            stream.flow_value = 2
        r = solve_project(p,PropertyEngine("coolprop"))
        for dp in (r.dp_hot,r.dp_cold):
            self.assertIn("turn_1",dp.local_losses_kPa)
            self.assertAlmostEqual(sum(dp.local_losses_kPa.values()),dp.port_kPa)

    def test_refprop_mixture_pcrit_and_condenser_speed(self):
        import time
        eng = PropertyEngine("auto")
        if not eng.refprop_available:
            self.skipTest("NIST REFPROP not installed")
        # True mixture critical pressures (not pure component #1 = 5782 kPa)
        self.assertAlmostEqual(eng._rp.p_crit_kPa("R410A"), 4901.1, delta=30.0)
        self.assertAlmostEqual(eng._rp.p_crit_kPa("R407C"), 4639.4, delta=30.0)
        self.assertAlmostEqual(eng._rp.p_crit_kPa("R454B"), 5266.9, delta=30.0)
        self.assertAlmostEqual(eng._rp.p_crit_kPa("R454C"), 4318.8, delta=30.0)
        # Exact QMASS flash preserved
        st_pq = eng.state_PQ("R454B", 853.0, 0.22)
        st_hp = eng.state_HP("R454B", st_pq.h, 853.0)
        self.assertLess(abs(st_pq.quality - st_hp.quality), 1e-4)
        self.assertLess(abs(st_pq.T_C - st_hp.T_C), 0.01)
        # Condenser N=40 should solve fast (< 15s, down from 80s)
        p = make_template_project("condenser")
        p.plate.area_model = "core_rect"
        t0 = time.perf_counter()
        r = solve_project(p, eng)
        dt = time.perf_counter() - t0
        self.assertTrue(r.converged)
        self.assertLess(dt, 15.0)
        # Updated from RC1 74.97 kW after review/v019-vdi LongoCond2015 exact Eq.6/area_ratio fix
        # (Windows NIST REFPROP 10.0 = 74.3417 kW; CoolProp 8.1.0 = 73.8262 kW)
        self.assertAlmostEqual(r.Q_total_kW, 74.34, delta=0.5)

    def test_excel_sheet2_columns_aligned(self):
        import tempfile
        from pathlib import Path
        import openpyxl
        from openphe.io.export import export_result_excel

        p = make_template_project("glycol_chiller")
        r = solve_project(p, PropertyEngine("coolprop"))
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "report.xlsx"
            export_result_excel(p, r, out)
            wb = openpyxl.load_workbook(out)
            ws2 = wb["沿程分段分布"]
            headers = [c.value for c in ws2[1]]
            row2 = [c.value for c in ws2[2]]
            self.assertEqual(len(headers), 22)
            self.assertEqual(len(row2), 22)
            self.assertIsNotNone(row2[18])  # converged
            self.assertIsNotNone(row2[19])  # domain_valid
            self.assertIsNotNone(row2[20])  # pressure_residual_kPa
            self.assertIsNotNone(row2[21])  # design_limits_ok

    def test_zero_duty_convergence_and_local_losses(self):
        p = make_template_project("glycol_chiller")
        p.operating.hot.T_in_C = 20.0
        p.operating.cold.T_in_C = 20.0
        p.operating.hot.local_loss_k = [1.0, 0.5, 1.0, 0.5, 1.0]
        p.operating.cold.local_loss_k = [1.0, 0.5, 1.0, 0.5, 1.0]
        r = solve_project(p, PropertyEngine("coolprop"))
        self.assertTrue(r.converged)
        self.assertFalse(any("未闭合" in w for w in r.warnings))
        self.assertIn("inlet_port", r.dp_hot.local_losses_kPa)
        self.assertIn("inlet_port", r.dp_cold.local_losses_kPa)

    def test_r515b_coolprop_error_and_mix_alias(self):
        eng_cp = PropertyEngine("coolprop")
        with self.assertRaises(ValueError) as ctx:
            eng_cp.state_TP("R515B", 25.0, 600.0)
        self.assertIn("不受支持", str(ctx.exception))

        eng_rp = PropertyEngine("auto")
        if eng_rp.refprop_available:
            from pathlib import Path
            has_mix = (Path(eng_rp.refprop_dir) / "MIXTURES" / "R515B.MIX").is_file()
            if not has_mix:
                p = make_template_project("evaporator")
                p.operating.cold.fluid_id = "R515B.MIX"
                p.operating.cold.P_in_kPa = 260.0
                p.operating.cold.x_in = 0.25
                p.operating.cold.flow_value = 0.25
                r = solve_project(p, eng_rp)
                self.assertFalse(r.design_limits_ok)
                self.assertTrue(any("R515B" in w for w in r.warnings))

    def test_cross_type_screening_and_legacy_braze_and_brine(self):
        from openphe.models.assembly import AssemblyConfig
        from openphe.models.plate_library import default_open_templates
        from openphe.properties.catalog import checked_solution_id
        from openphe.solver.sizing import screen_plate_library

        # Legacy braze filler normalization
        self.assertEqual(AssemblyConfig(braze_filler="Copper (纯铜钎焊)").braze_filler, "Cu")
        self.assertEqual(AssemblyConfig(braze_filler="Nickel (镍钎焊)").braze_filler, "Ni")

        # Non-vol brine rejects vol%
        with self.assertRaises(ValueError) as ctx:
            checked_solution_id("MNA", 15.0, "vol%")
        self.assertIn("wt%", str(ctx.exception))

        # Cross-type screening from GPHE (1.6 MPa) should not cap BPHE (3.0 MPa) at 1.6 MPa
        base = make_template_project("gasketed_water")
        base.assembly.P_design_MPa = 1.6
        base.operating.hot.P_in_kPa = 2200.0
        base.operating.cold.P_in_kPa = 2200.0
        bphe_entry = next(e for e in default_open_templates() if e.exchanger_type == "brazed" and e.P_design_MPa >= 3.0)
        req = SizingRequest(target_mode="Q_kW", target_value=150.0, safety_margin_pct=0.0, n_min=40, n_max=80, n_step=10, enforce_dp_limit=False)
        cands = screen_plate_library(base, [bphe_entry], req, engine=PropertyEngine("coolprop"), type_filter="brazed")
        self.assertEqual(len(cands), 1)
        self.assertIsNotNone(cands[0].result)
        self.assertFalse(any("超过整机设计压力 1.60 MPa" in w for w in cands[0].result.warnings))

    def test_web_error_passthrough_and_mna_vol(self):
        from fastapi.testclient import TestClient
        from openphe.web.server import create_app

        client = TestClient(create_app())
        r1 = client.post("/api/fluid/convert_conc", json={
            "fluid_id": "SOL::MNA", "sol_key": "MNA", "conc_val": 15.0,
            "basis": "vol%", "T_in_C": 5.0, "P_in_kPa": 300.0,
            "flow_value": 5.0, "flow_unit": "m³/h", "backend": "coolprop",
        })
        self.assertEqual(r1.status_code, 400)
        self.assertIn("wt%", r1.json()["detail"])

        proj = make_template_project("glycol_chiller")
        proj.solver.property_backend = "coolprop"
        proj.operating.cold.T_in_C = -35.0
        r2 = client.post("/api/solve", json=proj.to_dict())
        self.assertEqual(r2.status_code, 400)
        self.assertIn("冰点", r2.json()["detail"])

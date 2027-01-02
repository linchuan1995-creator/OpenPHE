"""Independent formula fixtures; not a declaration of predictive accuracy."""
import math
import unittest
from dataclasses import replace

from openphe.correlations.single_phase import _dovic_2009, _muley_manglik_1999
from openphe.correlations.two_phase import (
    eval_evaporation, eval_condensation, eval_two_phase_dp_multiplier,
    two_phase_dp_for_regime, CONDENSATION_CORRELATIONS,
)
from openphe.correlations.validation import run_experimental_validation
from openphe.models.plate import PlateGeometry
from openphe.models.project import PHEProject, SolverSettings
from openphe.models.fluid_case import FluidStreamSpec
from openphe.properties.backend import PropertyEngine
from openphe.solver.segmented import _local_htc_and_dp

class OriginalCorrelations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.eng = PropertyEngine("coolprop")
        cls.s = SolverSettings(property_backend="coolprop", enable_wall_viscosity=False)

    def test_dovic_author_coefficients(self):
        # p.4559: independently reported rounded C1=.1453, C=10.15, B=.108
        # p.4562: beta 65 degrees, b/lambda=.26, Dh=3.45, Phi=1.19.
        phi=1.19; dh=3.45; gap=dh*phi/2; lam=gap/.26
        # Reference values evaluated previously with authors' coefficient example.
        for re, nu, fd in [(100,8.7902,7.51694),(400,21.5911,5.16013),
                           (1000,41.4122,4.68876),(5000,135.6379,4.43737)]:
            actual = _dovic_2009(re,4.3,65,gap,lam,phi,1)
            self.assertAlmostEqual(actual[0]/nu,1,delta=.02)
            self.assertAlmostEqual(actual[1]/fd,1,delta=.02)

    def test_dovic_low_angle_and_transition(self):
        # Direct geometry relation Eqs. 2, 23, 24; independent check at exact 60.
        gap=2.; lam=7.; phi=1.18; re=1000.; pr=4.3
        values=[_dovic_2009(re,pr,a,gap,lam,phi,1) for a in (30,45,59.99999,60,60.00001,65)]
        self.assertTrue(all(n>0 and f>0 for n,f in values))
        self.assertAlmostEqual(values[2][0],values[4][0],delta=1e-3)
        self.assertAlmostEqual(values[2][1],values[4][1],delta=1e-3)
        with self.assertRaises(ValueError):
            _dovic_2009(re,pr,45,8,7,phi,1)

    def test_muley_original_nu(self):
        # Independent Eq.16 special fit and Eq.18 generalized expression at Phi=1.29.
        nu,_=_muley_manglik_1999(4000,4.3,45,1.29,1)
        self.assertAlmostEqual(nu,86.49817,places=4)
        self.assertLess(abs(nu/86.49345-1),.001)

    def test_huang_author_appendix_G(self):
        # Huang doctoral thesis Eq.7.2 and Appendix G, R134a 28/28 degree.
        # Rounded original properties, measured mean HTC 2181 W/m2K.
        sat=self.eng.saturation_P("R134a",self.eng.saturation_pressure_at_T("R134a",7.418))
        sat=replace(sat,rho_l=1270.,rho_g=18.59,mu_l=.0002467,mu_g=.00001104,
                    cp_l=1362.,k_l=.08876,sigma=.01050,h_g=sat.h_l+193400.,
                    Pr_l=.0002467*1362/.08876,T_bub_C=7.418,T_dew_C=7.418)
        for beta in (28.,45.,60.):
            plate=PlateGeometry(beta=beta,b_press=2,pitch=8.1,kb=1)
            h=eval_evaporation("Huang2012",plate,sat,24.61,.6176/2,6077.,self.s,fluid_id="R134a")
            self.assertAlmostEqual(h,2161.516768,places=4)
            self.assertLess(abs(h/2181.-1),.01)

    def test_longo_both_branches_area_and_solver(self):
        sat=self.eng.saturation_P("R134a",self.eng.saturation_pressure_at_T("R134a",40.))
        # Catalog override and computed-area modes, plus asymmetric side geometry.
        for plate in (
            PlateGeometry(L_eff_override=278,W_eff_override=72,b_press=2,pitch=8,beta=65,kb=1,
                          comp_pitch_mm=2.45,A_plate_override=.278*.072*1.24),
            PlateGeometry(L_eff_override=278,W_eff_override=72,b_press=2,pitch=8,beta=65,kb=1),
            PlateGeometry(L_eff_override=278,W_eff_override=72,b_press=2,pitch=8,beta=65,kb=1,
                          A_plate_override=.278*.072*1.31,asymmetric=True,b_press_cold=2.4),
        ):
            for side in ("hot","cold"):
                D=plate.side_geometry(side).De_mm*.001
                area=plate.A_plate_m2; proj=plate.A_proj_m2; x=.5; dt=5.
                for G in (5.,35.,100.):
                    Re=G*((1-x)+x*math.sqrt(sat.rho_l/sat.rho_g))*D/sat.mu_l
                    # Original projected-area Eqs.6-8; hA is invariant.
                    if Re<1600:
                        h_projected = .943*(sat.rho_l**2*9.81*sat.h_fg*sat.k_l**3/
                                            (sat.mu_l*.278*dt))**.25*area/proj
                    else:
                        h_projected=1.875*(sat.k_l/D)*Re**.445*sat.Pr_l**(1/3)*area/proj
                    h=eval_condensation("LongoCond2015",plate,sat,G,x,self.s,side=side,dT_film_K=dt)
                    self.assertAlmostEqual(h*area,h_projected*proj,places=8)
                    project=PHEProject(plate=plate,solver=replace(self.s,cond_corr="LongoCond2015"))
                    project.operating.duty_mode="condenser"
                    spec=FluidStreamSpec(fluid_id="R134a",phase_mode="cond")
                    st=self.eng.state_PQ("R134a",sat.P_kPa,x)
                    h_solver,_,_=_local_htc_and_dp(side,spec,st,G,.278,10000.,project,self.eng,
                                {("R134a",round(st.P_kPa,1)):sat},T_wall_est=st.T_C-dt)
                    self.assertAlmostEqual(h_solver,h,places=8)

    def test_amalfi_condensation_fallback_and_validation(self):
        self.assertEqual(two_phase_dp_for_regime("Amalfi2016DP",False),"MSH1986")
        self.assertEqual(two_phase_dp_for_regime("Amalfi2016DP",True),"Amalfi2016DP")
        stats=run_experimental_validation(self.eng)
        stat=next(s for s in stats if s.corr_id=="Amalfi2016DP")
        self.assertEqual(stat.n_points,22)
        self.assertTrue(all(p.regime=="evaporation" for p in stat.point_results))
        self.assertFalse(stat.eligible_for_accuracy_claim)
        sat=self.eng.saturation_P("R134a",self.eng.saturation_pressure_at_T("R134a",40.))
        project=PHEProject(solver=replace(self.s,tp_dp_corr="Amalfi2016DP"))
        project.operating.duty_mode="condenser"
        spec=FluidStreamSpec(fluid_id="R134a",phase_mode="cond")
        st=self.eng.state_PQ("R134a",sat.P_kPa,.5)
        args=("hot",spec,st,35.,.278,10000.,project,self.eng,
              {("R134a",round(st.P_kPa,1)):sat})
        _,dp,_=_local_htc_and_dp(*args)
        project.solver.tp_dp_corr="MSH1986"
        _,dp_msh,_=_local_htc_and_dp(*args)
        self.assertAlmostEqual(dp,dp_msh,places=10)

    def test_amalfi_primary_branches(self):
        sat=self.eng.saturation_P("R134a",self.eng.saturation_pressure_at_T("R134a",10.))
        for gap,h_ref,dp_ref in ((.6,5551.775,136935.2871),(2.,2998.9201,48034.7187),
                                  (3.,2962.0166,36611.6227)):
            plate=PlateGeometry(beta=65,b_press=gap,pitch=8,kb=1)
            h=eval_evaporation("Amalfi2016",plate,sat,50,.5,10000.,self.s,fluid_id="R134a")
            mul,f=eval_two_phase_dp_multiplier("Amalfi2016DP",plate,sat,50,.5,self.s)
            dp=mul*f*50**2/(2*sat.rho_l*plate.De_mm*.001)
            self.assertAlmostEqual(h/h_ref,1.,delta=.002)
            self.assertAlmostEqual(dp/dp_ref,1.,delta=.002)

    def test_validation_area_basis_normalization(self):
        # Two encodings of the same measured heat rate/temperature difference.
        L=.278; W=.072; area=L*W*1.24
        point=dict(id="basis",fluid="R134a",T_sat_C=40.,G=35.,x=.5,
                   L_eff_mm=L*1000,W_eff_mm=W*1000,b_press=2.,pitch=8.,
                   beta=65.,kb=1.,comp_pitch_mm=2.45,A_plate_m2=area,
                   q_kW_m2=12.4,h_exp=2480.)
        ds=dict(id="basis_projected",regime="condensation",source_kind="synthetic",
                citation="synthetic area-invariance test",area_basis="projected",points=[point])
        proj=run_experimental_validation(self.eng,[ds])
        p2=dict(point,q_kW_m2=10.,h_exp=2000.)
        dev=run_experimental_validation(self.eng,[dict(ds,area_basis="developed",points=[p2])])
        for left,right in zip(proj,dev):
            if left.category=="condensation":
                self.assertAlmostEqual(left.point_results[0].exp_val,2000.)
                self.assertAlmostEqual(left.point_results[0].pred_val,right.point_results[0].pred_val)
                self.assertAlmostEqual(left.mape_pct,right.mape_pct)
                self.assertFalse(left.eligible_for_accuracy_claim)

    def test_web_and_desktop_share_labels(self):
        from fastapi.testclient import TestClient
        from openphe.web.server import create_app
        with TestClient(create_app()) as client:
            response=client.get("/api/meta")
            self.assertEqual(response.status_code,200)
            self.assertEqual(response.json()["correlations"]["condensation"],
                             [list(item) for item in CONDENSATION_CORRELATIONS])

    def test_shah_legacy_name_no_formula_change(self):
        label=dict(CONDENSATION_CORRELATIONS)["Shah2016"]
        self.assertIn("1979",label)
        self.assertIn("非2016",label)
        sat=self.eng.saturation_P("R134a",self.eng.saturation_pressure_at_T("R134a",40.))
        self.assertEqual(eval_condensation("Shah2016",PlateGeometry(),sat,35,.5,self.s),
                         eval_condensation("Shah1979",PlateGeometry(),sat,35,.5,self.s))

if __name__=="__main__":
    unittest.main()

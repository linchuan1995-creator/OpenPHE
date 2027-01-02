"""Offline Zhang et al. full-condensation comparison. Never a local accuracy claim."""
import argparse
import csv
import hashlib
import io
import math
from collections import defaultdict
from pathlib import Path

import CoolProp

from openphe.correlations.two_phase import condensation_core, eval_two_phase_dp_multiplier
from openphe.models.plate import PlateGeometry
from openphe.models.project import SolverSettings
from openphe.properties.backend import PropertyEngine

SOURCE = "10.17632/3p98gydw9s.1"
DIGEST = "190289123b542fe6fe37f2db80a67fb796ccf5dec3d7846bb995bcbd02fcd511"
DATA = Path(__file__).resolve().parents[1] / "data" / "zhang2018_condensation.csv"
HTC = "h_W_m2K"
DP = "friction_kPa_m"
MODELS = {HTC: ("HanLeeKimCond2003Core", "YanLioLin1999Core", "Zhang2018Eq36"),
          DP: ("Friedel1979", "MSH1986", "Homogeneous", "LockhartMartinelli")}


def extract(path):
    """Recreate the CC0 subset from the publisher's exact V1 workbook."""
    from openpyxl import load_workbook
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != DIGEST:
        raise ValueError("Expected Experimental Data.xlsx, Mendeley V1")
    sheet = load_workbook(io.BytesIO(raw), data_only=True)["Sheet1"]
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["doi", "figure", "cells", "fluid", "T_sat_C", "Re_l", "metric", "value"])
    for base, fluid, panel in [(1, "R134a", "a"), (10, "R1234zeE", "b")]:
        for offset, metric, fig in [(0, HTC, "6"), (20, DP, "7")]:
            for col in range(base, base+8, 2):
                temp = int(sheet.cell(offset+2, col).value.split()[0])
                for row in range(offset+4, offset+20):
                    x, y = sheet.cell(row, col), sheet.cell(row, col+1)
                    if x.value is None and y.value is None:
                        continue
                    if x.value is None or y.value is None:
                        raise ValueError(x.coordinate)
                    writer.writerow([SOURCE, fig+panel, f"Sheet1!{x.coordinate}:{y.coordinate}",
                                     fluid, temp, x.value, metric, y.value])
    return out.getvalue()


def geometry():
    # Table 2 and Eqs. 5–7: b is amplitude. Port spacing is not a friction length here.
    return PlateGeometry(L_p=317, W_p=76, D_port=18, L_v_port=278, L_h_port=40,
                         b_press=2., kb=1., pitch=7., beta=65., angle_convention="flow_axis")


def evaluate():
    engine = PropertyEngine("coolprop")
    plate = geometry()
    dh = plate.De_mm / 1000
    settings = SolverSettings(sp_corr_hot="Martin1996", enable_wall_viscosity=False)
    states = {}
    with DATA.open(encoding="utf-8") as src:
        for row in csv.DictReader(src):
            fluid, temp = row["fluid"], int(row["T_sat_C"])
            if (fluid, temp) not in states:
                states[fluid, temp] = engine.saturation_P(
                    fluid, engine.saturation_pressure_at_T(fluid, temp))
            sat = states[fluid, temp]
            # Eqs. 24 and 28. Re_l is not the liquid-only Reynolds number.
            flux = float(row["Re_l"]) * sat.mu_l / (.5 * dh)
            obs = float(row["value"])
            if sat.sigma_estimated or not math.isfinite(sat.sigma) or sat.sigma <= 0:
                raise ValueError(f"Missing surface tension: {fluid} {temp}")
            for model in MODELS[row["metric"]]:
                if model == "Zhang2018Eq36":
                    # In-sample author fit, Table 7. Diagnostic only.
                    req = float(row["Re_l"]) * (1 + math.sqrt(sat.rho_l/sat.rho_g))
                    bond = 9.81 * (sat.rho_l-sat.rho_g) * dh**2 / sat.sigma
                    pred = 4.3375 * req**.5383 * sat.Pr_l**(1/3) * bond**(-.3872) * sat.k_l/dh
                elif row["metric"] == HTC:
                    pred = condensation_core(model, plate, sat, flux, .5)
                else:
                    phi2, f = eval_two_phase_dp_multiplier(model, plate, sat, flux, .5, settings)
                    pred = phi2 * f * flux**2 / (2 * sat.rho_l * dh) / 1000
                if not all(math.isfinite(v) and v > 0 for v in (obs, flux, pred)):
                    raise ValueError(row["cells"])
                yield dict(**row, model=model, G_inferred_kg_m2s=flux, pred_x05=pred,
                           in_abstract_G_range=16 <= flux <= 90,
                           err_pct=100*(pred-obs)/obs, eligible_for_accuracy_claim=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--verify-xlsx", type=Path)
    args = parser.parse_args()
    if args.output.resolve() in {DATA.resolve(), args.verify_xlsx and args.verify_xlsx.resolve()}:
        parser.error("Choose a separate output file")
    if args.verify_xlsx and extract(args.verify_xlsx) != DATA.read_text(encoding="utf-8"):
        parser.error("Workbook and CSV disagree")
    print(f"CoolProp {CoolProp.__version__}, Dh={geometry().De_mm:.6f} mm, x=0.5 proxy only")
    rows = list(evaluate())
    groups = defaultdict(list)
    with args.output.open("w", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
            groups[row["fluid"], row["model"], "all"].append(row["err_pct"])
            if row["in_abstract_G_range"]:
                groups[row["fluid"], row["model"], "G16-90"].append(row["err_pct"])
    print("Fluid Model Scope N MAPE% Bias%")
    for key, errors in groups.items():
        print(*key, len(errors), round(sum(map(abs, errors))/len(errors), 2),
              round(sum(errors)/len(errors), 2))


if __name__ == "__main__":
    main()

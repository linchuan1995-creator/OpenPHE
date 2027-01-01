"""Compare local evaporation friction. Can also run against the pre-gradient package."""
import argparse
import csv
import sys

from openphe.correlations import two_phase as tp
from openphe.models.plate import PlateGeometry
from openphe.models.project import SolverSettings
from openphe.properties.backend import PropertyEngine


def rows():
    engine = PropertyEngine("coolprop")
    settings = SolverSettings()
    plate = PlateGeometry(beta=60., b_press=2.01, kb=.9, delta=.4,
                          L_eff_override=570., W_eff_override=495.,
                          channel_volume_ml=567.1215, A_plate_override=.495*.570*1.24)
    for fluid in ("R1234ze(E)", "R134a", "R410A", "R32", "CO2"):
        sat = engine.saturation_P(fluid, engine.saturation_pressure_at_T(fluid, 5))
        for G in (25, 50, 100):
            for model, _ in tp.TWO_PHASE_DP_CORRELATIONS:
                for i in range(101):
                    args = model, plate, sat, G, i/100, settings
                    if hasattr(tp, "eval_two_phase_dp_gradient"):
                        value = tp.eval_two_phase_dp_gradient(*args)
                    else:
                        multiplier, f = tp.eval_two_phase_dp_multiplier(*args)
                        value = multiplier*f*G**2/(2*sat.rho_l*plate.De_mm*.001)
                    yield fluid, G, model, i/100, value/1000


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plot", help="Save five panels with matplotlib (optional)")
    args = parser.parse_args()
    data = list(rows())
    writer = csv.writer(sys.stdout)
    writer.writerow(("fluid", "G_kg_m2s", "model", "x", "friction_kPa_m"))
    writer.writerows(data)
    if args.plot:
        import matplotlib.pyplot as plt
        plt.rcParams.update({"svg.fonttype": "none", "svg.hashsalt": "openphe",
                             "path.simplify_threshold": .05})
        fig, axes = plt.subplots(5, 3, figsize=(12, 13), sharex=True, sharey="row")
        panels = {}
        for fluid, G, model, x, gradient in data:
            panels.setdefault((fluid, G), {}).setdefault(model, []).append((x, gradient))
        for ax, ((fluid, G), series) in zip(axes.flat, panels.items()):
            for model, points in series.items():
                line, = ax.plot(*zip(*points), label=model)
                line.get_path().should_simplify = True
            ax.set_title(f"{fluid}    G = {G} kg/(m² s)")
            ax.grid(alpha=.25)
        fig.legend(*axes[0, 0].get_legend_handles_labels(), loc="upper center", ncol=5)
        fig.supxlabel("Vapor mass quality")
        fig.supylabel("Local friction gradient (kPa/m), saturation reference 5 °C")
        fig.tight_layout(rect=(.025, .03, 1, .965))
        fig.savefig(args.plot)


if __name__ == "__main__":
    main()

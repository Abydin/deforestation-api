"""Run the check, with the WorldCover comparison, on a few real plots and print a table.

Run from the project root:  .venv/bin/python scripts/real_plots.py
These are rough 2 km boxes picked by hand, not surveyed plots. Treat the output as a spot check
of how Hansen and WorldCover disagree, not as accuracy.
"""
import sys
import time

sys.path.insert(0, ".")
from shapely.geometry import box  # noqa: E402

from app import hansen  # noqa: E402

PLOTS = {
    "Cross River (Oban hills)": (8.60, 5.40, 8.62, 5.42),
    "Omo Forest Reserve": (4.40, 6.85, 4.42, 6.87),
    "Ondo cocoa belt": (5.00, 7.20, 5.02, 7.22),
    "Osun cocoa (Ife area)": (4.55, 7.45, 4.57, 7.47),
    "Rondonia": (-62.50, -10.80, -62.49, -10.79),
    "Nigeria timing plot": (9.99, 8.00, 10.01, 8.02),
}
only = sys.argv[1:]
for name, bb in PLOTS.items():
    if only and not any(o.lower() in name.lower() for o in only):
        continue
    t = time.time()
    r = hansen.analyse(box(*bb), 30, 2020, 2025, "worldcover2020")
    w = r["worldcover"]
    print(f"{name} {bb} {time.time() - t:.1f}s")
    print(f"  area {r['area_ha']:.1f} ha | hansen forest2000 {r['forest_ha_2000']:.1f} | hansen forest2020 {w['hansen_forest_ha_2020']:.1f}"
          f" | worldcover forest2020 {w['worldcover_forest_ha_2020']:.1f}")
    print(f"  both {w['both_forest_ha_2020']:.1f} | hansen only {w['hansen_only_forest_ha_2020']:.1f} | wc only {w['worldcover_only_forest_ha_2020']:.1f}")
    print(f"  loss 2021-25: all {r['loss_ha_between']:.2f} | in WC forest {w['loss_ha_after_2020_in_worldcover_forest']:.2f} | outside {w['loss_ha_after_2020_outside_worldcover_forest']:.2f}", flush=True)

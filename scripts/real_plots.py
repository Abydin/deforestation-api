"""Run the check, with the WorldCover comparison, on a few real plots from several continents and print a table.

Run from the project root:  .venv/bin/python scripts/real_plots.py [name fragment ...]
These are rough boxes picked by hand, not surveyed plots. Treat the output as a spot check
of how Hansen and WorldCover disagree, not as accuracy. Tiles not in the local cache are read over
HTTP, so the first run is slow; this script does not fill the cache (use scripts/fetch_tiles.py).
"""
import os
import sys
import time

os.environ.setdefault("HANSEN_AUTOCACHE", "0")

sys.path.insert(0, ".")
from shapely.geometry import box  # noqa: E402

from deforestation_engine import hansen  # noqa: E402

PLOTS = {
    # South America
    "Brazil, Rondonia (deforestation frontier)": (-62.50, -10.80, -62.49, -10.79),
    "Brazil, Cerrado (savanna)": (-47.00, -15.00, -46.98, -14.98),
    "Bolivia, Chiquitania (dry forest)": (-61.50, -16.50, -61.48, -16.48),
    # Africa
    "DR Congo, Congo basin": (24.00, 0.50, 24.02, 0.52),
    "Cote d'Ivoire (West Africa)": (-6.00, 6.50, -5.98, 6.52),
    "Nigeria, Cross River (Oban hills)": (8.60, 5.40, 8.62, 5.42),
    "Nigeria, Omo Forest Reserve": (4.40, 6.85, 4.42, 6.87),
    "Nigeria, Ondo (forest and tree-crop mosaic)": (5.00, 7.20, 5.02, 7.22),
    "Nigeria, Osun (farmland mosaic)": (4.55, 7.45, 4.57, 7.47),
    "Nigeria, northern savanna": (9.99, 8.00, 10.01, 8.02),
    "Madagascar, east coast": (49.00, -16.00, 49.02, -15.98),
    # Asia and Oceania
    "Indonesia, Borneo": (114.00, 1.00, 114.02, 1.02),
    "Indonesia, Sumatra": (102.00, -1.50, 102.02, -1.48),
    "Papua New Guinea": (145.00, -6.00, 145.02, -5.98),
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

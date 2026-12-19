"""Probe which near-real-time alert sources return data around a set of sites, and print a table.

Run from the project root:  .venv/bin/python scripts/alert_coverage.py [lon,lat ...]
Without arguments it checks a built-in list across the tropics plus a few places outside them. For each
site and each GFW source it reads one coarse tile (about 150 km) around the point. "no data" means no alert
pixel at all in that tile: outside the source's coverage, or an area with nothing flagged. The numbers are
alert pixels in that one tile and the freshest alert date seen in it, not a measure of forest loss.
"""
import sys

sys.path.insert(0, ".")
from shapely.geometry import Point  # noqa: E402

from deforestation_engine import gfwalerts, nasa  # noqa: E402

SITES = [
    ("Brazil, Rondonia", -62.5, -10.8), ("Brazil, central Amazon", -60.0, -3.0), ("Peru, Madre de Dios", -70.5, -12.5),
    ("Colombia, Caqueta", -74.0, 1.5), ("Bolivia, Chiquitania (dry forest)", -61.5, -16.5), ("Mexico, Chiapas", -91.5, 16.5),
    ("DR Congo, Congo basin", 24.0, 0.5), ("Cameroon, southeast", 14.5, 3.5), ("Gabon", 12.0, -0.5),
    ("Cote d'Ivoire", -6.0, 6.5), ("Nigeria, Cross River", 8.6, 5.4), ("Madagascar, east", 49.0, -16.0), ("Ethiopia highlands", 37.0, 8.0),
    ("Indonesia, Borneo", 114.0, 1.0), ("Indonesia, Sumatra", 102.0, -1.5), ("Malaysia, Sarawak", 113.0, 3.0),
    ("Papua New Guinea", 145.0, -6.0), ("Myanmar, north", 97.0, 25.0), ("Cambodia", 105.0, 13.5), ("Laos", 103.0, 19.5),
    ("India, Western Ghats", 75.5, 13.0), ("Australia, Queensland", 146.0, -18.0),
    ("Germany", 8.0, 48.0), ("Canada, boreal", -100.0, 55.0), ("Russia, Siberia", 100.0, 60.0),
]


def main(argv):
    sites = [(a, *map(float, a.split(","))) for a in argv] if argv else SITES
    print(f"{'site':36}{'gfw_integrated_alerts':>28}{'wur_radd_alerts':>28}")
    for name, lon, lat in sites:
        row = []
        for ds in gfwalerts.SOURCES:
            try:
                n, d = gfwalerts.probe(ds, Point(lon, lat))
                row.append(f"{n} px, {d}" if n else "no data")
            except nasa.UpstreamError as e:
                row.append(f"error: {e}")
        print(f"{name:36}{row[0]:>28}{row[1]:>28}", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:])

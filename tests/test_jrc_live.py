"""Live reads of the real JRC GFC2020 file. Skipped unless JRC_LIVE=1 (needs network; the file is read by window, never downloaded)."""
import os
import time

import pytest

from deforestation_engine import jrc

REAL_READ = jrc.read_forest_fraction  # conftest replaces the module attribute for every test
pytestmark = pytest.mark.skipif(os.environ.get("JRC_LIVE") != "1", reason="set JRC_LIVE=1 to read the real JRC map")

P = 0.00025


def window(lon, lat, side_deg):
    n = int(round(side_deg / P))
    return round(lon / P) * P, round(lat / P) * P, n


@pytest.mark.parametrize(
    "name,lon,lat,lo,hi",
    [
        ("humid tropics, Rondonia", -62.80, -10.14, 0.15, 0.95),
        ("savanna, Cerrado", -47.50, -12.45, 0.05, 0.95),
        ("no forest, Sahara", 25.00, 25.05, 0.0, 0.0),
    ],
)
def test_live_plot_reads(name, lon, lat, lo, hi, monkeypatch):
    monkeypatch.setattr(jrc, "JRC_URL", os.environ.get("JRC_GFC2020_URL", jrc.JRC_URL))
    x, y, n = window(lon, lat, 0.05)  # about 5.5 km
    t = time.time()
    frac, decimated = REAL_READ(x, y, n, n)
    took = time.time() - t
    print(f"{name}: {n}x{n} Hansen px, forest fraction {frac.mean():.3f}, decimated={decimated}, {took:.1f}s")
    assert frac.shape == (n, n) and decimated is False
    assert lo <= frac.mean() <= hi
    assert took < 20

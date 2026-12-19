"""Live reads of the real Natural Forests of the World bucket. Skipped unless NATURAL_FOREST_LIVE=1 (needs network; tiles are read by window,
never downloaded). Not part of the default suite."""
import os
import time

import pytest

from deforestation_engine import natural_forest as nf

REAL_READ = nf.read_natural_fraction  # conftest replaces the module attribute for every test
pytestmark = pytest.mark.skipif(os.environ.get("NATURAL_FOREST_LIVE") != "1", reason="set NATURAL_FOREST_LIVE=1 to read the real map")

P = 0.00025


@pytest.mark.parametrize(
    "name,lon,lat,lo,hi",
    [
        ("humid tropics, primary forest, western Amazon", -62.00, -8.00, 0.90, 1.0),
        ("oil palm, Carey Island, Malaysia", 101.40, 2.86, 0.0, 0.25),
        ("no forest, Sahara", 25.00, 25.05, 0.0, 0.0),
    ],
)
def test_live_plot_reads(name, lon, lat, lo, hi):
    n = 200  # 5 km
    x, y = round(lon / P) * P, round(lat / P) * P
    t = time.time()
    natural, no_data, decimated = REAL_READ(x, y, n, n)
    took = time.time() - t
    print(f"{name}: {n}x{n} Hansen px, natural fraction {natural.mean():.3f}, no data {no_data.mean():.3f}, decimated={decimated}, {took:.1f}s")
    assert natural.shape == (n, n) and no_data.shape == (n, n) and decimated is False
    assert lo <= natural.mean() <= hi
    assert took < 30

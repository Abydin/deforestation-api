"""Live reads of the real Forest Typology v2 beta bucket. Skipped unless FOREST_TYPOLOGY_LIVE=1 (needs network; tiles are read by window,
never downloaded). Not part of the default suite."""
import os
import time

import numpy as np
import pytest

from deforestation_engine import forest_typology as ft

REAL_READ = ft.read_labels  # conftest replaces the module attribute for every test
pytestmark = pytest.mark.skipif(os.environ.get("FOREST_TYPOLOGY_LIVE") != "1", reason="set FOREST_TYPOLOGY_LIVE=1 to read the real map")

P = 0.00025


def share(labels, codes):
    return float(np.isin(labels, codes).mean())


@pytest.mark.parametrize(
    "name,lon,lat,check",
    [
        ("humid tropics, western Amazon", -62.00, -8.00, lambda lab: share(lab, ft.NATURAL_CODES) >= 0.85),
        ("oil palm, Carey Island, Malaysia", 101.40, 2.86, lambda lab: share(lab, ft.NATURAL_CODES) <= 0.35 and share(lab, ft.MANAGED_CODES) >= 0.30),
        ("no forest, Sahara", 25.00, 25.05, lambda lab: share(lab, ft.NATURAL_CODES) == 0.0 and share(lab, [5]) >= 0.9),
    ],
)
def test_live_plot_reads_two_years(monkeypatch, name, lon, lat, check):
    monkeypatch.setattr(ft, "read_labels", REAL_READ)
    n = 200  # 5 km
    x, y = round(lon / P) * P, round(lat / P) * P
    t = time.time()
    labs, decimated = ft.read_years([2020, 2025], x, y, n, n)
    took = time.time() - t
    for year, lab in labs.items():
        frac = {key: round(float((lab == (c if c < 7 else 255)).mean()), 3) for c, key in enumerate(ft.AREA_KEYS)}
        print(f"{name} {year}: {n}x{n} Hansen px, {frac}, decimated={decimated}, {took:.1f}s for both years")
        assert lab.shape == (n * 3, n * 3) and decimated is False
        assert check(lab), (name, year, frac)
    assert took < 60

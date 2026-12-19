import pytest

from deforestation_engine import forest_typology, jrc, keys, limits, nasa, natural_forest, tilecache, worldcover


@pytest.fixture(autouse=True)
def fresh_limits():
    limits.limiter.hits.clear()
    limits.imagery_limiter.hits.clear()
    limits.bad_key_limiter.hits.clear()
    limits.bad_key_hard_limiter.hits.clear()
    keys._negative.clear()
    limits.limiter.limit = 1000
    limits.imagery_limiter.limit = 1000
    yield
    limits.bad_key_limiter.hits.clear()
    limits.bad_key_hard_limiter.hits.clear()
    keys._negative.clear()
    limits.limiter.hits.clear()
    limits.imagery_limiter.hits.clear()
    limits.limiter.limit = None
    limits.imagery_limiter.limit = None


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """/v1/check now reaches for WorldCover, FIRMS and DIST-ALERT by default. Tests never touch the network:
    the default here is 'every extra is down'. Tests that want data monkeypatch these again."""

    def down(*a, **k):
        raise OSError("network blocked in tests")

    def wc_down(*a, **k):
        raise worldcover.WorldCoverUnavailable("blocked in tests")

    def jrc_down(*a, **k):
        raise jrc.JrcUnavailable("blocked in tests")

    def nf_down(*a, **k):
        raise natural_forest.NaturalForestUnavailable("blocked in tests")

    def ft_down(*a, **k):
        raise forest_typology.ForestTypologyUnavailable("blocked in tests")

    monkeypatch.setattr(forest_typology, "read_labels", ft_down)
    monkeypatch.setattr(nasa.urllib.request, "urlopen", down)
    monkeypatch.setattr(jrc, "read_forest_fraction", jrc_down)
    monkeypatch.setattr(natural_forest, "read_natural_fraction", nf_down)
    monkeypatch.setattr(worldcover, "read_classes", wc_down)


@pytest.fixture(autouse=True)
def no_background_tile_cache(monkeypatch):
    """Reading a tile over HTTP queues a background download. Tests never start one; test_tilecache re-enables it."""
    monkeypatch.setattr(tilecache, "ENABLED", False)
    tilecache._inflight.clear()
    tilecache._failed.clear()


@pytest.fixture(autouse=True)
def isolated_keys(monkeypatch, tmp_path):
    """Every test gets its own empty key database, billing off, and a fresh per-key rate bucket. Nothing touches data/keys.db."""
    monkeypatch.setenv("KEYS_DB_PATH", str(tmp_path / "keys.db"))
    for name in ("BILLING_ENABLED", "BILLING_PACKS", "PAYSTACK_SECRET_KEY", "BILLING_CALLBACK_URL", "BILLING_BUY_URL", "KEY_RATE_LIMIT_PER_MIN", "KEYED_MAX_BATCH_PLOTS"):
        monkeypatch.delenv(name, raising=False)
    limits.key_limiter.hits.clear()
    limits.key_limiter.limit = None
    yield
    limits.key_limiter.hits.clear()

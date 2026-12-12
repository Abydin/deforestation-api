import pytest

from app import limits, nasa, worldcover


@pytest.fixture(autouse=True)
def fresh_limits():
    limits.limiter.hits.clear()
    limits.limiter.limit = 1000
    yield
    limits.limiter.hits.clear()
    limits.limiter.limit = None


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """/v1/check now reaches for WorldCover, FIRMS and DIST-ALERT by default. Tests never touch the network:
    the default here is 'every extra is down'. Tests that want data monkeypatch these again."""

    def down(*a, **k):
        raise OSError("network blocked in tests")

    def wc_down(*a, **k):
        raise worldcover.WorldCoverUnavailable("blocked in tests")

    monkeypatch.setattr(nasa.urllib.request, "urlopen", down)
    monkeypatch.setattr(worldcover, "read_classes", wc_down)

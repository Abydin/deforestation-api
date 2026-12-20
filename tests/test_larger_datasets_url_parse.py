"""A malformed LARGER_DATASETS_URL is an unset one: it must never turn a response into a 500."""
import pytest
from fastapi.testclient import TestClient

from deforestation_engine import config, hansen, limits
from deforestation_engine.main import create_app

SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
BAD = ["https://[bad", "http://[::1", "http://host:notaport", "http://[::1]:x", "https://[", "http://host:99999999999999999999", "https://]"]


@pytest.mark.parametrize("bad", BAD)
def test_an_unparseable_url_is_treated_as_unset(monkeypatch, bad):
    monkeypatch.setenv("LARGER_DATASETS_URL", bad)
    assert config.larger_datasets_url() is None


@pytest.mark.parametrize("bad", BAD)
def test_web_config_wrong_host_and_daily_limit_still_answer_normally(monkeypatch, bad):
    monkeypatch.setenv("LARGER_DATASETS_URL", bad)
    monkeypatch.setenv("PUBLIC_MODE", "true")
    monkeypatch.setenv("ANON_DAILY_PLOTS_PER_IP", "1")
    monkeypatch.setattr(hansen, "read_window", lambda tid, bbox: (_ for _ in ()).throw(RuntimeError("no data needed")))
    limits.daily_plots.counts.clear()
    c = TestClient(create_app(), raise_server_exceptions=False)
    r = c.get("/v1/web-config")
    assert r.status_code == 200 and r.json()["larger_datasets_url"] is None
    r = c.post("/v1/check", json={"geometry": SQUARE}, headers={"X-API-Key": "dfk_" + "a" * 30})
    assert r.status_code == 400 and r.json()["error"]["code"] == "wrong_host" and "http" not in r.json()["detail"]
    limits.daily_plots.counts.clear()
    limits.daily_plots.check("testclient", 1)  # the day is used up
    r = c.post("/v1/check", json={"geometry": SQUARE})
    assert r.status_code == 429 and r.json()["error"]["code"] == "daily_limit" and "http" not in r.json()["detail"]
    limits.daily_plots.counts.clear()


def test_a_good_url_still_works(monkeypatch):
    monkeypatch.setenv("LARGER_DATASETS_URL", "https://[2001:db8::1]:8443/x")
    assert config.larger_datasets_url() == "https://[2001:db8::1]:8443/x"

"""A request that carries an API key (dfk_...) is answered 400 wrong_host by the plain engine. The key is never kept, logged or echoed."""
import logging

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import limits
from deforestation_engine.errors import ERROR_CODES
from deforestation_engine.main import create_app

SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
SECRET = "dfk_" + "SECRETSECRET0123456789" * 2
ROUTES = [
    ("/v1/check", {"geometry": SQUARE}),
    ("/v1/check-batch", {"csv": "id,lat,lon\na,6.0,7.0\n"}),
    ("/v1/report", {"geometry": SQUARE}),
    ("/v1/fires", {"geometry": SQUARE}),
    ("/v1/imagery-dates", {"geometry": SQUARE, "date": "2025-08-01"}),
]


@pytest.fixture(autouse=True)
def no_link(monkeypatch):
    monkeypatch.delenv("LARGER_DATASETS_URL", raising=False)
    limits.daily_plots.counts.clear()


def api():
    return TestClient(create_app(), raise_server_exceptions=False)


@pytest.mark.parametrize("path,body", ROUTES)
@pytest.mark.parametrize("headers", [{"X-API-Key": SECRET}, {"Authorization": f"Bearer {SECRET}"}, {"authorization": f"bearer  {SECRET}"}, {"x-api-key": f" {SECRET} "}])
def test_a_key_on_any_compute_route_is_400_wrong_host(path, body, headers):
    r = api().post(path, json=body, headers=headers)
    assert r.status_code == 400, r.text
    assert r.json()["error"]["code"] == "wrong_host" and r.json()["error"]["hint"] == ERROR_CODES["wrong_host"]


def test_the_key_is_never_echoed_logged_or_counted(caplog):
    with caplog.at_level(logging.DEBUG):
        r = api().post("/v1/check", json={"geometry": SQUARE}, headers={"X-API-Key": SECRET})
    assert r.status_code == 400
    assert SECRET not in r.text and SECRET not in "".join(f"{k}{v}" for k, v in r.headers.items())
    assert "SECRETSECRET" not in caplog.text
    assert not limits.limiter.hits.get("testclient") and not limits.key_limiter.hits  # no hit of any bucket was spent, no per-key bucket made
    assert not limits.daily_plots.counts


def test_the_key_is_not_in_the_422_of_an_invalid_body_either():
    r = api().post("/v1/check", json={"geometry": 5}, headers={"X-API-Key": SECRET})
    assert SECRET not in r.text


def test_the_message_points_at_the_larger_datasets_link_when_set(monkeypatch):
    monkeypatch.setenv("LARGER_DATASETS_URL", "https://larger.example/")
    r = api().post("/v1/check", json={"geometry": SQUARE}, headers={"X-API-Key": SECRET})
    assert r.status_code == 400 and "https://larger.example/" in r.json()["detail"]
    assert "https://larger.example/" in r.json()["error"]["message"]


def test_the_message_has_no_url_when_the_link_is_unset():
    r = api().post("/v1/check", json={"geometry": SQUARE}, headers={"X-API-Key": SECRET})
    assert r.status_code == 400 and "http" not in r.json()["detail"]
    assert "does not take API keys" in r.json()["detail"]


def test_an_unsafe_link_is_never_put_in_the_message(monkeypatch):
    monkeypatch.setenv("LARGER_DATASETS_URL", "javascript:alert(1)")
    r = api().post("/v1/check", json={"geometry": SQUARE}, headers={"X-API-Key": SECRET})
    assert r.status_code == 400 and "javascript" not in r.text


@pytest.mark.parametrize("headers", [{"X-API-Key": "not-ours"}, {"Authorization": "Bearer some.jwt.token"}, {"Authorization": "Basic dXNlcjpwdw=="}, {"X-API-Key": ""}, {"X-API-Key": "xdfk_abc"}])
def test_anything_that_is_not_a_dfk_key_is_just_an_anonymous_request(headers):
    r = api().post("/v1/check", json={"geometry": 5}, headers=headers)
    assert r.status_code == 422  # reached the route as an anonymous caller


def test_a_key_on_a_non_compute_route_changes_nothing():
    c = api()
    assert c.get("/health", headers={"X-API-Key": SECRET}).status_code == 200
    assert c.get("/llms.txt", headers={"X-API-Key": SECRET}).status_code == 200


def test_no_credit_header_is_ever_sent():
    r = api().post("/v1/check", json={"geometry": SQUARE}, headers={"X-API-Key": SECRET})
    assert "x-credits-remaining" not in r.headers

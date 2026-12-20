"""POST /v1/imagery goes to the meter like every other route: a dfk_ key there is 400 wrong_host, and spends no bucket."""
import pytest
from fastapi.testclient import TestClient

from deforestation_engine import limits
from deforestation_engine.main import create_app

KEY = "dfk_" + "k" * 30
BODY = {"geometry": {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}}


def api():
    return TestClient(create_app(), raise_server_exceptions=False)


@pytest.mark.parametrize("headers", [{"X-API-Key": KEY}, {"Authorization": f"Bearer {KEY}"}])
def test_a_key_on_v1_imagery_is_400_wrong_host_and_spends_no_bucket(headers, monkeypatch):
    monkeypatch.delenv("LARGER_DATASETS_URL", raising=False)
    limits.imagery_limiter.hits.clear()
    limits.limiter.hits.clear()
    r = api().post("/v1/imagery", json=BODY, headers=headers)
    assert r.status_code == 400 and r.json()["error"]["code"] == "wrong_host" and KEY not in r.text
    assert not limits.imagery_limiter.hits.get("testclient") and not limits.limiter.hits.get("testclient")


def test_an_anonymous_v1_imagery_call_still_works_and_spends_the_imagery_bucket_only():
    limits.imagery_limiter.hits.clear()
    limits.limiter.hits.clear()
    r = api().post("/v1/imagery", json=BODY)
    assert r.status_code == 200
    assert len(limits.imagery_limiter.hits["testclient"]) == 1 and not limits.limiter.hits.get("testclient")


def test_the_imagery_bucket_keeps_its_own_limit(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    monkeypatch.setattr(limits.imagery_limiter, "limit", None)
    limits.imagery_limiter.hits.clear()
    c = api()
    codes = [c.post("/v1/imagery", json=BODY).status_code for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429  # 60 a minute in public mode, as before
    assert limits.limiter.hits.get("testclient") is None


def test_the_other_imagery_route_and_the_check_route_still_refuse_a_key_the_same_way():
    for path, body in (("/v1/imagery-dates", {**BODY, "date": "2025-08-01"}), ("/v1/check", BODY)):
        r = api().post(path, json=body, headers={"X-API-Key": KEY})
        assert r.status_code == 400 and r.json()["error"]["code"] == "wrong_host", path

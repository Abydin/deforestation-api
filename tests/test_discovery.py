"""HTTP discovery and machine-readable errors."""
from fastapi.testclient import TestClient

from deforestation_engine import hansen, limits
from test_api import fake_read
from deforestation_engine.discovery import ERROR_CODES
from deforestation_engine.main import app

client = TestClient(app)
SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}


def test_llms_txt_is_served_with_caveats_limits_and_attribution():
    r = client.get("/llms.txt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    t = r.text
    assert t.startswith("# ")
    assert "NOT legal deforestation" in t and "NOT enough alone for EUDR" in t
    assert "/v1/check" in t and "/openapi.json" in t and "mcp_server" in t
    assert f"{limits.RATE_LIMIT_PER_MIN} requests per minute" in t
    assert str(hansen.LATEST_YEAR) in t
    assert "Hansen" in t and "ESA WorldCover" in t and "CC BY 4.0" in t
    assert "deforestation-free" in t  # only inside the "never say this" instruction
    assert "http://testserver/v1/check" in t  # built from the request, not hardcoded


def test_well_known_paths():
    assert client.get("/.well-known/llms.txt").text == client.get("/llms.txt").text
    cat = client.get("/.well-known/api-catalog")
    assert cat.status_code == 200 and cat.headers["content-type"].startswith("application/linkset+json")
    link = cat.json()["linkset"][0]
    assert link["service-desc"][0]["href"].endswith("/openapi.json")


def test_openapi_is_rich():
    spec = client.get("/openapi.json").json()
    check = spec["paths"]["/v1/check"]["post"]
    assert "not legal deforestation" in check["description"].lower() or "not legal deforestation" in check["description"]
    assert check["summary"] and check["tags"] == ["check"]
    assert {"200", "422", "429", "503", "504"} <= set(check["responses"])
    props = spec["components"]["schemas"]["CheckRequest"]["properties"]
    assert props["alert_source"]["enum"][0] == "auto"
    assert props["from_year"]["examples"] == [2020] and props["min_canopy"]["description"]
    assert "examples" in spec["components"]["schemas"]["CheckRequest"]
    err = spec["components"]["schemas"]["ErrorBody"]["properties"]
    assert set(err) == {"code", "message", "hint"}


def test_error_codes_and_hints():
    big = {"type": "Polygon", "coordinates": [[[0, 0], [5, 0], [5, 5], [0, 5], [0, 0]]]}
    cases = [
        ({"geometry": big}, 422, "area_too_large"),
        ({"geometry": {"type": "Point", "coordinates": [7, 6]}}, 422, "invalid_geometry"),
        ({"geometry": SQUARE, "from_year": 2025, "to_year": 2021}, 422, "invalid_years"),
        ({"geometry": SQUARE, "from_year": 2010, "to_year": 2015, "baseline": "worldcover2020"}, 422, "invalid_baseline"),
        ({"geometry": {"type": "Polygon", "coordinates": [[[7, 95], [7.1, 95], [7.1, 95.1], [7, 95]]]}}, 422, "out_of_coverage"),
        ({"from_year": 2020}, 422, "invalid_input"),
    ]
    for body, status, code in cases:
        r = client.post("/v1/check", json=body)
        j = r.json()
        assert r.status_code == status, body
        assert j["error"]["code"] == code, (body, j)
        assert j["error"]["code"] in ERROR_CODES
        assert j["error"]["message"] and j["error"]["hint"]
        assert "detail" in j  # old clients keep working


def test_rate_limit_error_has_code_and_retry_after(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    limits.limiter.limit = 1
    client.get("/health")  # health is not limited
    assert client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False}).status_code != 429
    r = client.post("/v1/check", json={"geometry": SQUARE})
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited" and "Retry-After" in r.headers


def test_unknown_path_has_code():
    # the static mount answers unknown paths; the error still carries a code
    r = client.get("/nope-not-here")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"

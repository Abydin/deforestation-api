"""POST /v1/imagery: the imagery block alone, for the plots of an uploaded batch. Same validation and limits as /v1/check, no raster reads."""
import os
import re

import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from deforestation_engine import apidocs, config, discovery, errors, hansen, limits
from deforestation_engine.main import app

client = TestClient(app)
WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
ROOT = os.path.dirname(WEB)
SQUARE = {"type": "Polygon", "coordinates": [[[-62.80, -10.20], [-62.79, -10.20], [-62.79, -10.19], [-62.80, -10.19], [-62.80, -10.20]]]}
NORTH = {"type": "Polygon", "coordinates": [[[2.0, 48.0], [2.01, 48.0], [2.01, 48.01], [2.0, 48.01], [2.0, 48.0]]]}


@pytest.fixture
def no_raster(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("/v1/imagery must not read a raster")
    monkeypatch.setattr(hansen, "read_window", boom)
    monkeypatch.setattr(hansen, "analyse", boom)


def test_valid_polygon_returns_the_imagery_block_without_any_raster_read(no_raster):
    r = client.post("/v1/imagery", json={"geometry": SQUARE, "from_year": 2020, "to_year": 2025})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["season"] == "southern_tropics" and j["before"]["suggested_date"] == "2020-08-01" and j["after"]["suggested_date"] == "2025-08-01"
    assert j["years"][0]["year"] == 2013 and j["search_days"] == 15 and "gibs_hls_s30" in j["layers"]
    assert j["before"]["url_template"].startswith("https://gibs.earthdata.nasa.gov/") and "{date}" in j["before"]["url_template"]
    assert set(j) >= {"provider", "season", "season_rule", "rule", "before", "after", "years", "layers", "acknowledgement", "note"}


def test_defaults_match_the_check_and_the_northern_rule_follows_latitude(no_raster):
    j = client.post("/v1/imagery", json={"geometry": NORTH}).json()
    assert j["season"] == "northern_extratropics" and j["before"]["year"] == 2020 and j["after"]["year"] == hansen.LATEST_YEAR
    assert j["before"]["suggested_date"] == "2020-07-15"


def test_response_equals_the_imagery_block_of_a_real_check(monkeypatch):
    def read(tid, bbox):
        return np.zeros((100, 100), dtype="uint8"), np.full((100, 100), 80, dtype="uint8"), from_origin(bbox[0], bbox[3], 0.0001, 0.0001)

    monkeypatch.setattr(hansen, "read_window", read)
    body = {"geometry": SQUARE, "from_year": 2018, "to_year": 2024}
    check = client.post("/v1/check", json={**body, "baseline": "none", "jrc_baseline": False, "natural_forest_baseline": False,
                                           "forest_typology_baseline": False, "recent_activity": False}).json()
    assert client.post("/v1/imagery", json=body).json() == check["imagery"]


@pytest.mark.parametrize("body, status, code", [
    ({"geometry": {"type": "Point", "coordinates": [7, 6]}}, 422, "invalid_geometry"),
    ({"geometry": {"type": "Polygon", "coordinates": [[[0, 0], [1.5, 0], [1.5, 1.5], [0, 1.5], [0, 0]]]}}, 422, "area_too_large"),
    ({"geometry": {"type": "Polygon", "coordinates": [[[7, 95], [7.1, 95], [7.1, 95.1], [7, 95]]]}}, 422, "out_of_coverage"),
    ({"geometry": SQUARE, "from_year": 2025, "to_year": 2021}, 422, "invalid_years"),
    ({"geometry": SQUARE, "from_year": 1990}, 422, "invalid_input"),
    ({"from_year": 2020}, 422, "invalid_input"),
])
def test_same_validation_and_error_shape_as_check(body, status, code):
    r = client.post("/v1/imagery", json=body)
    j = r.json()
    assert r.status_code == status and j["error"]["code"] == code and j["error"]["code"] in errors.ERROR_CODES
    assert j["error"]["message"] and j["error"]["hint"] and "detail" in j


def test_get_is_405_with_allow():
    r = client.get("/v1/imagery")
    assert r.status_code == 405 and r.headers.get("allow") == "POST"


def test_it_has_its_own_rate_limit_bucket_and_the_public_default_is_sixty_a_minute(monkeypatch):
    limits.imagery_limiter.limit = 2
    assert [client.post("/v1/imagery", json={"geometry": SQUARE}).status_code for _ in range(3)] == [200, 200, 429]
    r = client.post("/v1/imagery", json={"geometry": SQUARE})
    assert r.json()["error"]["code"] == "rate_limited" and "Retry-After" in r.headers
    limits.imagery_limiter.hits.clear()
    monkeypatch.setenv("PUBLIC_MODE", "true")
    monkeypatch.delenv("IMAGERY_RATE_LIMIT_PER_MIN", raising=False)
    limits.imagery_limiter.limit = None
    assert config.imagery_rate_limit_per_min() == config.PUBLIC_IMAGERY_RATE_LIMIT_PER_MIN == 60
    codes = [client.post("/v1/imagery", json={"geometry": SQUARE}).status_code for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429
    monkeypatch.setenv("IMAGERY_RATE_LIMIT_PER_MIN", "7")
    assert config.imagery_rate_limit_per_min() == 7
    monkeypatch.delenv("PUBLIC_MODE")
    monkeypatch.delenv("IMAGERY_RATE_LIMIT_PER_MIN")
    assert config.imagery_rate_limit_per_min() == config.LOCAL_IMAGERY_RATE_LIMIT_PER_MIN


def test_a_full_check_bucket_does_not_block_imagery_and_imagery_does_not_spend_check_hits():
    limits.limiter.limit = 10
    assert limits.limiter.check("testclient", 10) == 0  # a public batch of 10 plots
    assert limits.limiter.check("testclient") > 0
    assert client.post("/v1/imagery", json={"geometry": SQUARE}).status_code == 200
    limits.limiter.hits.clear()
    for _ in range(5):
        assert client.post("/v1/imagery", json={"geometry": SQUARE}).status_code == 200
    assert sum(len(q) for q in limits.limiter.hits.values()) == 0


def test_the_imagery_429_does_not_claim_a_satellite_read(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    limits.imagery_limiter.limit = 1
    client.post("/v1/imagery", json={"geometry": SQUARE})
    msg = client.post("/v1/imagery", json={"geometry": SQUARE}).json()["error"]["message"]
    assert "imagery" in msg and "satellite" not in msg and "5 to 20 seconds" not in msg and "per minute per client" in msg
    limits.limiter.limit = 1
    client.post("/v1/check", json={"geometry": SQUARE})
    assert "reads satellite data" in client.post("/v1/check", json={"geometry": SQUARE}).json()["error"]["message"]


def test_public_mode_still_enforces_the_smaller_polygon_cap(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    wide = {"type": "Polygon", "coordinates": [[[0, 0], [0.5, 0], [0.5, 0.5], [0, 0.5], [0, 0]]]}
    assert client.post("/v1/imagery", json={"geometry": wide}).json()["error"]["code"] == "area_too_large"


def test_openapi_documents_the_endpoint_with_an_example():
    spec = client.get("/openapi.json").json()
    op = spec["paths"]["/v1/imagery"]["post"]
    assert "imagery" in op["description"] and "reads no satellite raster" in op["description"]
    assert op["responses"]["200"]["content"]["application/json"]["example"]["years"]
    assert "url_template" not in str(op["responses"]["200"]["content"]["application/json"]["example"])
    schema = spec["components"]["schemas"]["ImageryRequest"]
    assert set(schema["properties"]) == {"geometry", "from_year", "to_year"} and schema["required"] == ["geometry"]
    assert schema["properties"]["from_year"]["description"].startswith("The year of the BEFORE image")
    for f in ("geometry", "from_year", "to_year"):
        d = schema["properties"][f]["description"]
        assert d == discovery.IMAGERY_FIELD_DOCS[f] and "loss" not in d.lower() and "forest_ha" not in d
    assert schema["examples"] == [discovery.IMAGERY_EXAMPLE_REQUEST]


def test_api_docs_readme_and_llms_list_the_endpoint():
    html = client.get("/api-docs").text
    assert 'id="ref-v1-imagery"' in html and 'href="#ref-v1-imagery"' in html and "POST /v1/imagery" in html
    section = html.split('id="ref-v1-imagery"')[1].split('id="ref-v1-report"')[0]
    assert "curl -X POST" in section and "/v1/imagery" in section and "no tree cover data" in section
    for name, _, _ in apidocs.IMAGERY_FIELDS:
        assert f'<code class="field">{name}</code>' in section, name
    assert {"years", "layers", "search_days", "before", "after"} <= {f[0] for f in apidocs.IMAGERY_FIELDS}
    assert "[POST http://testserver/v1/imagery]" in client.get("/llms.txt").text
    assert "| `POST /v1/imagery` |" in open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()


def test_the_batch_table_wires_a_keyboard_operable_compare_button():
    js = open(os.path.join(WEB, "app.js"), encoding="utf-8").read()
    for needle in ("'Compare imagery'", "`Compare imagery for plot ${p.id}`", "/v1/imagery", "compareImagery", "batchImgToken", "plainError(j, r.status)", "readApi(r)",
                   "Loading imagery for plot", "holder.replaceChildren", "imageryBox(j, p.geometry)", "baClear()", "plotLayers", "fitBounds(hit.layer.getBounds()", "'Imagery'"):
        assert needle in js, needle
    assert "innerHTML" not in js and "<script" not in js
    for handler in ("gobatch", "go"):  # a new check or batch cancels any pending imagery load
        assert re.search(r"\$\('" + handler + r"'\)\.onclick = async \(\) => \{\n  batchImgToken\+\+;", js)
    assert "status(''); baClear(); render(j);" in js
    assert re.search(r"\$\('clear'\)\.onclick = \(\) => \{ batchImgToken\+\+; baClear\(\);", js)  # Clear cancels a pending load and removes the box
    assert js.count("bindTooltip") == 1  # the existing tooltip is kept, not duplicated
    page = client.get("/").text
    assert ".batch button" in page and "<script>" not in page and "onclick=" not in page
    csp = client.get("/").headers["content-security-policy"]
    assert "connect-src 'self'" in csp and "script-src 'self'" in csp

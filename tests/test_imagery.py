"""Before and after imagery: the date and coverage rules (pure), the /v1/check response shape and the browser-side helpers (node)."""
import json
import os
import shutil
import subprocess
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import hansen, imagery, overlays
from app.main import app

TODAY = date(2026, 12, 14)
WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
NODE = shutil.which("node")


@pytest.mark.parametrize("lat, season, target", [
    (-10.5, "southern_tropics", "08-01"),   # Rondonia
    (6.5, "northern_tropics", "02-01"),     # Ghana
    (48.0, "northern_extratropics", "07-15"),
    (-34.0, "southern_extratropics", "01-15"),
    (0.0, "northern_tropics", "02-01"),     # the equator belongs to the northern rule, deterministic
    (23.5, "northern_extratropics", "07-15"),
    (-23.5, "southern_tropics", "08-01"),
])
def test_suggested_date_follows_the_latitude(lat, season, target):
    r = imagery.suggest(lat, 2020, 2025, today=TODAY)
    assert r["season"] == season
    assert r["before"]["suggested_date"] == f"2020-{target}" and r["after"]["suggested_date"] == f"2025-{target}"
    assert r["before"]["season"] == season


def test_layer_choice_and_coverage_start():
    r = imagery.suggest(-10.5, 2020, 2025, today=TODAY)
    for side in ("before", "after"):
        p = r[side]
        assert p["available"] and p["layer_id"] == "gibs_hls_s30" and p["coverage_start"] == "2016-01-01" and p["resolution_m"] == 30
    r = imagery.suggest(-10.5, 2014, 2025, today=TODAY)
    assert r["before"]["layer_id"] == "gibs_hls_l30" and r["before"]["coverage_start"] == "2013-03-22"


def test_url_template_comes_from_the_overlays_config_not_a_copy():
    layers = overlays.imagery_layers()
    p = imagery.suggest(6.5, 2020, 2025, today=TODAY)["before"]
    assert p["url_template"] == layers["gibs_hls_s30"]["url"] and "{date}" in p["url_template"] and "{z}/{y}/{x}" in p["url_template"]
    assert p["attribution"] == layers["gibs_hls_s30"]["attribution"] and "GIBS" in p["attribution"]
    assert p["layer"] == layers["gibs_hls_s30"]["layer"]


def test_year_before_coverage_has_no_imagery_and_says_why():
    r = imagery.suggest(-10.5, 2005, 2025, today=TODAY)
    b = r["before"]
    assert b["available"] is False and b["layer_id"] is None and "url_template" not in b
    assert "2013-03-22" in b["reason"] and "before" in b["reason"]
    assert r["after"]["available"] is True


def test_first_landsat_year_depends_on_the_season_date():
    # 2013 in the southern tropics: 1 August is after 2013-03-22, so there is imagery; in the northern tropics 1 February is before it
    assert imagery.suggest(-10.5, 2013, 2025, today=TODAY)["before"]["available"] is True
    n = imagery.suggest(6.5, 2013, 2025, today=TODAY)["before"]
    assert n["available"] is False and "2013-03-22" in n["reason"]
    assert imagery.suggest(6.5, 2014, 2025, today=TODAY)["before"]["available"] is True


def test_to_year_is_the_current_year_uses_the_newest_date_gibs_can_have():
    # southern tropics, 14 December 2026: 1 August 2026 has passed, so no clamp
    p = imagery.suggest(-10.5, 2020, 2026, today=TODAY)["after"]
    assert p["suggested_date"] == "2026-08-01" and p["date_is_newest_available"] is False
    # northern extratropics on 1 March 2026: mid July has not happened, so use today minus the 3 day latency
    q = imagery.suggest(48.0, 2020, 2026, today=date(2026, 3, 1))["after"]
    assert q["available"] and q["suggested_date"] == "2026-02-26" and q["date_is_newest_available"] is True


def test_a_future_year_has_no_imagery():
    p = imagery.suggest(48.0, 2020, 2027, today=TODAY)["after"]
    assert p["available"] is False and "future" in p["reason"]


def test_block_states_the_honest_limits():
    r = imagery.suggest(6.5, 2020, 2025, today=TODAY)
    text = r["note"] + r["rule"]
    for needle in ("cloud", "30 m", "Hansen", "not proof", "dry"):
        assert needle in text, needle
    assert "GIBS" in r["acknowledgement"] and "ESDIS" in r["acknowledgement"]
    assert "gibs.earthdata.nasa.gov" not in json.dumps({k: v for k, v in r.items() if k not in ("before", "after")})  # URLs live only in the periods


# ---- the HTTP response ----

@pytest.fixture
def client(monkeypatch):
    import numpy as np
    from rasterio.transform import from_origin

    def read(tid, bbox):
        return np.zeros((100, 100), dtype="uint8"), np.full((100, 100), 80, dtype="uint8"), from_origin(bbox[0], bbox[3], 0.01 / 100, 0.01 / 100)

    monkeypatch.setattr(hansen, "read_window", read)
    return TestClient(app)


def body(**kw):
    poly = {"type": "Polygon", "coordinates": [[[-62.80, -10.20], [-62.79, -10.20], [-62.79, -10.19], [-62.80, -10.19], [-62.80, -10.20]]]}
    return {"geometry": poly, "from_year": 2020, "to_year": 2025, "baseline": "none", "jrc_baseline": False, "natural_forest_baseline": False,
            "forest_typology_baseline": False, "recent_activity": False, **kw}


def test_check_response_has_the_imagery_block(client):
    r = client.post("/v1/check", json=body())
    assert r.status_code == 200, r.text
    im = r.json()["imagery"]
    assert im["season"] == "southern_tropics"  # the plot sits at about 10.2 S
    assert im["before"]["suggested_date"] == "2020-08-01" and im["after"]["suggested_date"] == "2025-08-01"
    assert im["before"]["layer_id"] == "gibs_hls_s30"
    assert set(im) >= {"provider", "season", "season_rule", "rule", "before", "after", "acknowledgement", "note"}


def test_batch_and_report_leave_the_imagery_block_out(client):
    r = client.post("/v1/check-batch", json={"csv": "id,lat,lon,radius_m\nfarm-a,-10.195,-62.795,150", "from_year": 2020, "to_year": 2025,
                                              "baseline": "none", "jrc_baseline": False, "natural_forest_baseline": False,
                                              "forest_typology_baseline": False, "recent_activity": False})
    assert r.status_code == 200, r.text
    assert "imagery" not in r.json()["plots"][0]["result"]
    rep = client.post("/v1/report", json={**body(), "format": "json"})
    assert rep.status_code == 200 and "imagery" not in rep.text


def test_openapi_and_docs_describe_the_imagery_block(client):
    spec = client.get("/openapi.json").json()
    ok = spec["paths"]["/v1/check"]["post"]["responses"]["200"]["content"]["application/json"]["example"]
    assert "imagery" in ok and "url_template" not in json.dumps(ok["imagery"])
    assert "imagery" in spec["paths"]["/v1/check"]["post"]["description"]
    from app import apidocs
    assert "imagery.before" in {f[0] for f in apidocs.CHECK_FIELDS}
    docs = client.get("/api-docs").text
    assert "imagery.suggested_date" in docs and "imagery" in client.get("/llms.txt").text
    assert "check-batch" in client.get("/llms.txt").text.split("`imagery`")[1][:1500]


def test_the_web_page_loads_the_imagery_script_from_this_server(client):
    page = client.get("/").text
    assert '<script src="imagery.js"></script>' in page and "<script>" not in page
    assert client.get("/imagery.js").status_code == 200
    csp = client.get("/").headers["content-security-policy"]
    assert "script-src 'self'" in csp and "https://gibs.earthdata.nasa.gov" in csp.split("img-src")[1].split(";")[0]


# ---- browser-side helpers, run in node ----

def run_node(script):
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, cwd=WEB)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_candidate_dates_start_at_the_suggestion_and_respect_the_bounds():
    r = run_node("""
      const m = require('./imagery.js');
      console.log(JSON.stringify({
        a: m.candidateDates('2020-08-01', 2, '2016-01-01', '2026-12-11'),
        edge: m.candidateDates('2016-01-01', 2, '2016-01-01', '2026-12-11'),
        newest: m.candidateDates('2026-12-10', 3, '2016-01-01', '2026-12-11'),
      }));""")
    assert r["a"] == ["2020-08-01", "2020-07-31", "2020-08-02", "2020-07-30", "2020-08-03"]
    assert r["edge"] == ["2016-01-01", "2016-01-02", "2016-01-03"]  # nothing before coverage starts
    assert r["newest"] == ["2026-12-10", "2026-12-09", "2026-12-11", "2026-12-08", "2026-12-07"]  # nothing after the newest day


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_tile_url_data_check_and_clip():
    r = run_node("""
      const m = require('./imagery.js');
      const t = m.tileForLatLon(-10.5, -63.0, 11);
      const empty = new Uint8ClampedArray(64 * 4);
      const some = new Uint8ClampedArray(64 * 4); for (let i = 0; i < 8; i++) some[i * 4 + 3] = 255;
      console.log(JSON.stringify({
        t, url: m.fillTemplate('https://h/{date}/L/{z}/{y}/{x}.png', {date: '2020-08-01', z: 11, x: t.x, y: t.y}),
        empty: m.hasData(empty), some: m.hasData(some), clip: m.clipRects({x: -100, y: -50}, {x: 300, y: 450}, 0.25),
        none: m.unavailableText({year: 2005, reason: 'no 30 m imagery before 2013-03-22'}, 'Before'),
      }));""")
    assert r["t"] == {"x": 665, "y": 1084}
    assert r["url"] == f"https://h/2020-08-01/L/11/{r['t']['y']}/{r['t']['x']}.png"
    assert r["empty"] is False and r["some"] is True
    assert r["clip"] == {"before": "rect(-50px,0px,450px,-100px)", "after": "rect(-50px,300px,450px,0px)"}
    assert r["none"] == "Before (2005): no 30 m imagery before 2013-03-22."

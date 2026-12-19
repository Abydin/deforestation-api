"""Before and after imagery: the date and coverage rules (pure), the /v1/check response shape and the browser-side helpers (node)."""
import json
import os
import shutil
import subprocess
from datetime import date

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import hansen, imagery, overlays
from deforestation_engine.main import app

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
    assert "gibs.earthdata.nasa.gov" not in json.dumps({k: v for k, v in r.items() if k not in ("before", "after", "layers")})  # URLs live only in the periods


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
    from deforestation_engine import apidocs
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


# ---- every year, for the year dropdown and slider ----

def test_years_list_covers_every_year_with_coverage_oldest_first():
    s = imagery.suggest(-10.5, 2020, 2025, today=TODAY)
    ys = [y["year"] for y in s["years"]]
    assert ys == list(range(2013, 2027))  # southern tropics: 1 August 2013 is after the Landsat start
    by = {y["year"]: y for y in s["years"]}
    assert by[2013]["layer_id"] == "gibs_hls_l30" and by[2015]["layer_id"] == "gibs_hls_l30" and by[2016]["layer_id"] == "gibs_hls_s30"
    assert by[2020]["suggested_date"] == "2020-08-01" and s["before"]["suggested_date"] == by[2020]["suggested_date"]
    assert s["after"]["suggested_date"] == by[2025]["suggested_date"] and by[2026]["suggested_date"] == "2026-08-01"


def test_years_list_leaves_out_years_without_coverage_and_follows_the_season():
    n = imagery.suggest(6.5, 2020, 2025, today=TODAY)  # northern tropics: 1 February 2013 is before 2013-03-22
    assert [y["year"] for y in n["years"]][0] == 2014 and 2013 not in [y["year"] for y in n["years"]]
    assert {y["suggested_date"][5:] for y in n["years"]} == {"02-01"}
    t = imagery.suggest(48.0, 2020, 2025, today=date(2026, 3, 1))  # this year's mid July has not happened: newest date, flagged
    last = t["years"][-1]
    assert last["year"] == 2026 and last["suggested_date"] == "2026-02-26" and last["date_is_newest_available"] is True
    assert imagery.suggest(48.0, 2020, 2025, today=date(2027, 6, 1))["years"][-1]["year"] == 2027


def test_each_year_agrees_with_what_before_and_after_would_say_for_it():
    for lat in (-34.0, -10.5, 6.5, 48.0):
        s = imagery.suggest(lat, 2016, 2025, today=TODAY)
        by = {y["year"]: y for y in s["years"]}
        for side in ("before", "after"):
            p = s[side]
            assert by[p["year"]]["suggested_date"] == p["suggested_date"] and by[p["year"]]["layer_id"] == p["layer_id"]


def test_layers_table_holds_each_url_once_and_search_days_is_exposed():
    s = imagery.suggest(-10.5, 2020, 2025, today=TODAY)
    layers = overlays.imagery_layers()
    assert set(s["layers"]) == {"gibs_hls_l30", "gibs_hls_s30"} and s["search_days"] == imagery.SEARCH_DAYS == 15
    for lid, t in s["layers"].items():
        assert t["url_template"] == layers[lid]["url"] and "{date}" in t["url_template"] and t["max_native_zoom"] == 12
    assert all("url_template" not in y and "attribution" not in y for y in s["years"])  # not repeated per year
    assert s["layers"]["gibs_hls_s30"]["coverage_start"] == "2016-01-01" and s["layers"]["gibs_hls_l30"]["coverage_start"] == "2013-03-22"


def test_check_response_and_docs_carry_the_years(client):
    j = client.post("/v1/check", json=body()).json()
    im = j["imagery"]
    assert [y["year"] for y in im["years"]][:2] == [2013, 2014] and im["search_days"] == 15 and set(im["layers"]) >= {"gibs_hls_s30"}
    from deforestation_engine import apidocs, discovery
    assert {"imagery.years", "imagery.layers", "imagery.search_days"} <= {f[0] for f in apidocs.CHECK_FIELDS}
    ex = client.get("/openapi.json").json()["paths"]["/v1/check"]["post"]["responses"]["200"]["content"]["application/json"]["example"]["imagery"]
    assert ex["years"] and "url_template" not in json.dumps(ex) and ex["search_days"] == 15
    assert "`years` lists the same suggestion for every year" in client.get("/llms.txt").text
    assert "year dropdown and a year slider" in open(os.path.join(os.path.dirname(WEB), "README.md"), encoding="utf-8").read()
    assert "imagery.years" in client.get("/api-docs").text
    assert "years" in discovery.CHECK_DESCRIPTION


def test_page_script_wires_the_year_controls_accessibly_without_inline_script(client):
    js = open(os.path.join(WEB, "app.js"), encoding="utf-8").read()
    for needle in ("ba-year-slider", "aria-valuetext", "'ba-year-' + side", "'ba-date-' + side", "ba-date-year", "htmlFor", "Imagery.noTileText", "role', 'status'", "periodForYear"):
        assert needle in js, needle
    assert js.count("htmlFor") >= 6  # every control built in the script has a label
    page = client.get("/").text
    assert "<script>" not in page and "onclick=" not in page and client.get("/imagery.js").status_code == 200


# ---- the pure helpers behind the year controls, run in node ----

YEAR_IM = """
  const m = require('./imagery.js');
  const im = { search_days: 15,
    years: [{year: 2014, layer_id: 'L', suggested_date: '2014-02-01', date_is_newest_available: false},
            {year: 2016, layer_id: 'S', suggested_date: '2016-02-01', date_is_newest_available: false},
            {year: 2017, layer_id: 'S', suggested_date: '2017-02-01', date_is_newest_available: true}],
    layers: {L: {layer: 'HLS_L30', name: 'Landsat', resolution_m: 30, max_native_zoom: 12, url_template: 'u/L/{date}', attribution: 'a', coverage_start: '2013-03-22'},
             S: {layer: 'HLS_S30', name: 'Sentinel', resolution_m: 30, max_native_zoom: 12, url_template: 'u/S/{date}', attribution: 'a', coverage_start: '2016-01-01'}} };
"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_year_helpers_build_periods_and_keep_the_slider_on_listed_years():
    r = run_node(YEAR_IM + """
      const years = m.yearList(im);
      console.log(JSON.stringify({
        years, p2016: m.periodForYear(im, '2016'), p2014: m.periodForYear(im, 2014), none: m.periodForYear(im, 2015), none2: m.periodForYear(im, 2005),
        at: [m.yearAt(years, -3), m.yearAt(years, 1), m.yearAt(years, 99)],
        idx: [m.indexOfYear(years, 2016), m.indexOfYear(years, 2015), m.indexOfYear(years, 1990), m.indexOfYear(years, 2030)],
        vt: [m.yearValueText(2016, '2016-02-01'), m.yearValueText(2016)],
        nt: m.noTileText(15, '2016-02-01'),
      }));""")
    assert r["years"] == [2014, 2016, 2017]
    assert r["p2016"]["url_template"] == "u/S/{date}" and r["p2016"]["suggested_date"] == "2016-02-01" and r["p2016"]["search_days"] == 15
    assert r["p2016"]["coverage_start"] == "2016-01-01" and r["p2016"]["available"] is True and r["p2014"]["layer"] == "HLS_L30"
    assert r["none"] is None and r["none2"] is None  # a year without coverage cannot be chosen
    assert r["at"] == [2014, 2016, 2017] and r["idx"] == [1, 0, 0, 2]
    assert r["vt"] == ["2016, starting from 2016-02-01", "2016"]
    assert r["nt"] == "no tile found within 15 days of 2016-02-01, try another date."


# ---- compare years side by side ----

YEARS_14 = "[2014,2015,2016,2017,2018,2019,2020,2021,2022,2023,2024,2025,2026]"


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_compare_helpers_default_years_pane_count_grid_and_dates():
    r = run_node(f"""
      const m = require('./imagery.js'); const Y = {YEARS_14};
      console.log(JSON.stringify({{
        panes: [m.clampPanes(undefined), m.clampPanes('x'), m.clampPanes(1), m.clampPanes(9), m.clampPanes(2), m.clampPanes('4'), m.clampPanes(3.4)],
        s2: m.spreadYears(Y, 2, 2020, 2025), s3: m.spreadYears(Y, 3, 2020, 2025), s4: m.spreadYears(Y, 4, 2014, 2026),
        outside: m.spreadYears(Y, 3, 1990, 2090), gap: m.spreadYears([2014, 2016, 2017], 3, 2015, 2017), none: m.spreadYears([], 3, 2020, 2025),
        cols: [m.gridColumns(3, 280, 320), m.gridColumns(3, 700, 320), m.gridColumns(3, 1100, 320), m.gridColumns(4, 700, 320), m.gridColumns(4, 1000, 320), m.gridColumns(4, 1400, 320), m.gridColumns(2, 900, 320), m.gridColumns(4, 0, 320)],
        dates: [m.safeDate('2020-08-01'), m.safeDate('2020-02-30'), m.safeDate('2020-8-1'), m.safeDate("2020-08-01'><x"), m.safeDate(''), m.safeDate(null), m.safeDate('2020-08-01T00:00')],
        label: m.paneLabel(2020, '2020-08-01'),
        sync: [m.needsSync({{lat: 1, lng: 2, zoom: 9}}, {{lat: 1, lng: 2, zoom: 9}}), m.needsSync({{lat: 1, lng: 2, zoom: 9}}, {{lat: 1, lng: 2, zoom: 10}}), m.needsSync({{lat: 1, lng: 2, zoom: 9}}, {{lat: 1.001, lng: 2, zoom: 9}})],
      }}));""")
    assert r["panes"] == [3, 3, 2, 4, 2, 4, 3]  # 2 to 4, three by default
    assert r["s2"] == [2020, 2025] and r["s3"] == [2020, 2023, 2025]  # from_year, a middle year, to_year
    assert r["s4"][0] == 2014 and r["s4"][-1] == 2026 and r["s4"] == sorted(r["s4"]) and len(set(r["s4"])) == 4
    assert r["outside"] == [2014, 2020, 2026]  # a from or to year outside coverage snaps to the nearest listed year
    assert r["gap"] == [2014, 2016, 2017] and r["none"] == []  # only listed years are ever chosen
    assert r["cols"] == [1, 2, 3, 2, 3 - 1, 4, 2, 1]  # one column when narrow, never a lopsided 3 + 1 for four panes
    assert r["dates"] == ["2020-08-01", None, None, None, None, None, None]  # nothing but a real YYYY-MM-DD reaches a tile URL
    assert r["label"] == "Year 2020: 2020-08-01" and r["sync"] == [False, True, True]


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_js_limiter_never_runs_more_than_max_at_once_and_finishes_everything():
    r = run_node("""
      const m = require('./imagery.js'); const limit = m.makeLimiter(6);
      let active = 0, peak = 0, done = 0;
      const job = () => limit(() => new Promise((res) => { active++; peak = Math.max(peak, active); setTimeout(() => { active--; done++; res(done); }, 5); }));
      Promise.all(Array.from({length: 32}, job)).then((r) => console.log(JSON.stringify({ peak, done, last: r.length })));""")
    assert r == {"peak": 6, "done": 32, "last": 32}


def test_compare_mode_is_wired_accessibly_and_csp_safe(client):
    js = open(os.path.join(WEB, "app.js"), encoding="utf-8").read()
    for needle in ("Compare years side by side", "openCompare", "Imagery.spreadYears", "Imagery.gridColumns", "Imagery.needsSync", "Imagery.safeDate", "Imagery.makeLimiter(6)",
                   "Back to swipe", "'Full width'", "aria-pressed", "role', 'dialog'", "aria-live", "'cmp-year-' + i", "'cmp-date-' + i", "e.key === 'Escape'",
                   "no tile found within", "p.tok", "invalidateSize"):
        assert needle in js, needle
    assert "innerHTML" not in js and "outerHTML" not in js
    page = client.get("/").text
    assert ".cmp-panel" in page and "grid-auto-rows:minmax(300px" in page and "min-height:260px" in page  # at least 260 px per pane
    assert "<script>" not in page and "onclick=" not in page
    csp = client.get("/").headers["content-security-policy"]
    assert "script-src 'self'" in csp and "connect-src 'self'" in csp  # no new origin for the panel: its tiles are images from GIBS
    readme = open(os.path.join(os.path.dirname(WEB), "README.md"), encoding="utf-8").read()
    assert "Compare years side by side" in readme and "at most 6 tile probes" in readme and "Back to swipe" in readme
    assert "compare up to four years side by side" in client.get("/llms.txt").text
    assert "compare 2 to 4 years side by side panel" in client.get("/api-docs").text

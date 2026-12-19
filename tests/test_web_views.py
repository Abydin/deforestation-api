"""The About view, the coverage explanation, the Compare pane layer list and the less cloudy day suggestions: static wiring and the node-side helpers.
The behaviour in a real browser was checked by hand (see the commit messages); these tests stop the wiring and the honest wording from being lost."""
import json
import os
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from deforestation_engine.main import app

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
ROOT = os.path.dirname(WEB)
NODE = shutil.which("node")
client = TestClient(app)


def read(name):
    return open(os.path.join(WEB, name), encoding="utf-8").read()


def test_about_dialog_has_six_sections_each_with_a_nav_button_and_an_opener():
    html = client.get("/").text
    assert '<dialog id="about"' in html and 'aria-labelledby="about-title"' in html
    navs = re.findall(r'<button type="button" data-sec="([a-z]+)">', html)
    assert navs == ["what", "where", "data", "limits", "read", "api"]
    for sec in navs:
        assert f'<section class="about-sec" id="about-{sec}"' in html, sec
    openers = set(re.findall(r'data-about="([a-z]+)"', html))
    assert {"what", "where", "data", "limits"} <= openers and openers <= set(navs)
    # one click from the map even when the side panel is collapsed, and one next to the title
    assert re.search(r'<div class="maptools" id="maptools">\s*<button id="sidetoggle".*?<button id="abouttoggle"', html, re.S)
    assert re.search(r'<div class="titlebar"><h1>.*?</h1><button[^>]*data-about="what"', html)


def test_about_keeps_every_existing_caveat_and_credit():
    html = client.get("/").text
    dialog = html.split('<dialog id="about"')[1].split("</dialog>")[0]
    for text in ("not legal deforestation", "Plantation harvest and fire count as loss", "tree cover gain is ignored", "EUDR", "Dry savanna, tree crops and agroforestry",
                 "hints, not proof", "DIST-ALERT status mapping (last-resort source) is unverified", "Hansen/UMD/Google/USGS/NASA, Global Forest Change v1.13 (CC BY 4.0)",
                 "Neumann, M., et al. (2025)", "licence terms unresolved", "licence UNVERIFIED at source", "JRC.3KATEH8", "ESA WorldCover 2020 v100", "RADD alerts",
                 "NASA FIRMS", "OPERA DIST-ALERT", "OpenStreetMap contributors", "Global Imagery Browse Services", "does not endorse this site", "Global Nature Watch Horizon",
                 "Example from a real check, run on 2026-12-14", "id=\"osmcredit\""):
        assert text in dialog, text
    for banned in ("deforestation-free", "deforestation free", "compliant"):
        assert banned not in html.lower().replace("non-compliant", ""), banned
    assert 'id="osmcredit"' in html and "Method: " not in html.split("</aside>")[0]  # the long Method and Data notes moved into the dialog


def test_coverage_explanation_is_short_under_the_title_and_long_in_the_about_view():
    html = client.get("/").text
    side = html.split('<aside')[1].split("</aside>")[0]
    line = re.search(r'<p class="coverage">(.*?)</p>', side, re.S).group(1)
    assert "60&deg;S to 80&deg;N" in line and "refused" in line and 'data-about="where"' in line and len(re.sub(r"<[^>]+>", "", line).split()) < 40
    where = html.split('id="about-where"')[1].split("</section>")[0]
    for text in ("Hansen Global Forest Change tiles", "80&deg;N to 60&deg;S", "out_of_coverage", "HTTP 422", "Antarctica", "Greenland", "Svalbard", "latitude and longitude are swapped", "one at a time" if False else "fails on its own"):
        assert text in where, text
    # the claims are what the code does: whole bounding box inside -60..80, the same message
    r = client.post("/v1/check", json={"geometry": {"type": "Polygon", "coordinates": [[[10, 79.95], [10.05, 79.95], [10.05, 80.05], [10, 80.05], [10, 79.95]]]}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "out_of_coverage"
    assert "lat -60..80" in r.json()["error"]["message"] and "lat -60..80" in where


def test_about_script_is_accessible_and_keeps_the_compare_panel_open_on_escape():
    js = read("about.js")
    for needle in ("showModal", "e.key !== 'Escape'", "e.stopPropagation()", "back.focus()", "aria-current", "ArrowDown", "layout.inert", "location.hash", "mousedown"):
        assert needle in js, needle
    assert "innerHTML" not in js and "eval(" not in js
    css = read("about.css")
    assert "@media (max-width: 800px)" in css and "100dvh" in css and "prefers-reduced-motion" in css and "::backdrop" in css


def test_side_panel_toggle_behaviour_is_unchanged():
    html = client.get("/").text
    assert 'id="sidetoggle"' in html and 'aria-controls="sidepanel"' in html and ".layout.side-collapsed" in html
    assert "'sidepanel-collapsed'" in read("app.js") and "classList.toggle('side-collapsed'" in read("app.js")


def test_compare_panes_get_the_same_layer_choices_through_one_helper_without_sharing_layers():
    js = read("app.js")
    for needle in ("function addPaneLayerControl(p)", "function lazyLayer(make)", "makeImageryLayer(i, p.when)", "makeLossLayer(overlayCfg.loss)", "makeAlertLayer(a)", "paneStreetLayer(webCfg.basemap)",
                   "addPaneLayerControl(p);", "p.dated.forEach((g) => g.rebuild())", "m.on('moveend', () => follow(m))"):
        assert needle in js, needle
    # the main map and the panes build layers with the same factories
    assert "const l = makeImageryLayer(i, currentDate());" in js and "lossLayer = makeLossLayer(lc);" in js and "const l = makeAlertLayer(a);" in js
    # a layer is built only when picked: the control gets lazy groups, never a ready tile layer per pane
    helper = js.split("function addPaneLayerControl(p)")[1].split("\n}\n")[0]
    assert "L.tileLayer(" in helper and helper.count("lazyLayer(") >= 5 and "addBaseLayer(L.tileLayer" not in helper


def test_cloud_suggestions_call_the_server_endpoint_serially_and_say_what_the_percentage_means():
    js = read("app.js")
    assert "'/v1/imagery-dates'" in js and "Imagery.makeLimiter(1)" in js and "function cloudPanel(opts)" in js
    assert "Imagery.CLOUD_NOTE" in js and "Imagery.periodForLayerId" in js
    for needle in ("onPick: (row) => pickSideDay(side, label, row)", "onPick: (row) => pickPaneDay(p, i, row)", "onPick: (row) => pickYearDay(row)"):
        assert needle in js, needle
    assert "whole satellite scene" in read("imagery.js") and "not for your plot" in read("imagery.js")
    csp = client.get("/").headers["content-security-policy"]
    assert "connect-src 'self'" in csp and "cmr.earthdata.nasa.gov" not in csp  # the page never talks to NASA CMR itself


def test_no_em_dash_in_the_files_this_work_added():
    for path in ("web/about.js", "web/about.css", "web/imagery.css", "deforestation_engine/cloudcover.py", "tests/test_imagery_dates.py", "tests/test_web_views.py"):
        assert chr(0x2014) not in open(os.path.join(ROOT, path), encoding="utf-8").read(), path


def run_node(script):
    r = subprocess.run([NODE, "-e", script], cwd=WEB, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


IM = """{layers: {gibs_hls_s30: {layer: 'S', name: 'Sentinel', resolution_m: 30, max_native_zoom: 12, url_template: 'https://g/{date}/{z}/{x}/{y}.png', attribution: 'a', coverage_start: '2016-01-01'},
         gibs_hls_l30: {layer: 'L', name: 'Landsat', resolution_m: 30, max_native_zoom: 12, url_template: 'https://l/{date}/{z}/{x}/{y}.png', attribution: 'b', coverage_start: '2013-03-22'}}, search_days: 15}"""


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_cloud_day_helpers_in_node():
    out = run_node(f"""
      const m = require('./imagery.js'); const im = {IM};
      const rows = [{{date: '2025-08-05', cloud_cover: 0, layer_id: 'gibs_hls_l30', sensor: 'Landsat 8 and 9', days_from_centre: 4}},
                    {{date: '2025-08-05', cloud_cover: 0, layer_id: 'nope', sensor: 'x', days_from_centre: 4}},
                    {{date: '2025-13-45', cloud_cover: 0, layer_id: 'gibs_hls_s30', sensor: 'x', days_from_centre: 1}},
                    {{date: '2025-07-30', cloud_cover: '5', layer_id: 'gibs_hls_s30', sensor: 'x', days_from_centre: -2}}];
      const p = m.periodForLayerId(im, 'gibs_hls_l30', '2025-08-05', 2025);
      console.log(JSON.stringify({{
        usable: m.usableCloudDays(im, rows).length, layer: p.layer, url: p.url_template, suggested: p.suggested_date, year: p.year, start: p.coverage_start,
        missing: m.periodForLayerId(im, 'nope', '2025-08-05', 2025), badDate: m.periodForLayerId(im, 'gibs_hls_s30', '2025-02-30', 2025),
        off: [m.offsetText(-2), m.offsetText(1), m.offsetText(0), m.offsetText(-1)], text: m.cloudDayText(rows[0]),
        none: m.noCloudDaysText({{max_cloud: 10, window_days: 45, centre_date: '2025-08-01'}}), note: m.CLOUD_NOTE
      }}));""")
    assert out["usable"] == 1 and out["layer"] == "L" and out["url"].startswith("https://l/") and out["suggested"] == "2025-08-05" and out["year"] == 2025
    assert out["start"] == "2013-03-22" and out["missing"] is None and out["badDate"] is None
    assert out["off"] == ["2 days before", "1 day after", "same day", "1 day before"]
    assert out["text"] == "2025-08-05 · 0% cloud · Landsat 8 and 9"
    assert "at or below 10% cloud within 45 days of 2025-08-01" in out["none"] and "whole satellite scene" in out["note"] and "not for your plot" in out["note"]


def test_a_truncated_cloud_search_is_flagged_not_shown_as_nearest_first():
    """Codex review finding: the server sets `truncated` when NASA matched more scenes than one page; the page must say the list is partial."""
    js = read("app.js")
    img = read("imagery.js")
    assert "res.truncated" in js and "Imagery.TRUNCATED_NOTE" in js
    assert "var TRUNCATED_NOTE" in img and "partial" in img and "TRUNCATED_NOTE: TRUNCATED_NOTE" in img
    # the 'Nearest first.' claim is only used when the search was complete
    assert js.index("res.truncated") < js.index("'Nearest first. '")

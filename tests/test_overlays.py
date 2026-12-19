"""Map layers for the web page: config endpoint and the pure-JS tile decoders. No network."""
import json
import os
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import gfwalerts, nasa, overlays
from deforestation_engine.main import app
from webpage import page_source

client = TestClient(app)
HERE = os.path.dirname(__file__)
WEB = os.path.join(os.path.dirname(HERE), "web")


@pytest.fixture(autouse=True)
def fresh_latest_cache():
    gfwalerts._latest_cache.clear()


def fake_latest(dataset):
    return {"gfw_integrated_alerts": ("v20261212", "2026-12-12"), "wur_radd_alerts": ("v20261206", "2026-12-06")}[dataset]


def test_overlays_config_lists_imagery_loss_and_alert_layers(monkeypatch):
    monkeypatch.setattr(gfwalerts, "latest", fake_latest)
    j = client.get("/v1/overlays").json()
    ids = [i["id"] for i in j["imagery"]]
    assert ids == ["gibs_viirs_noaa21", "gibs_modis_aqua", "gibs_hls_s30", "gibs_hls_l30"]
    for i in j["imagery"]:
        assert "{date}" in i["url"] and i["url"].startswith("https://gibs.earthdata.nasa.gov/")
        assert "NASA" in i["attribution"] and "GIBS" in i["attribution"]
    loss = j["loss"]
    assert loss["version"] == "v1.13" and loss["year_offset"] == 2000
    assert "{z}/{x}/{y}" in loss["url"] and loss["url"].startswith("https://tiles.globalforestwatch.org/")
    alerts = {a["id"]: a for a in j["alerts"]}
    assert alerts["gfw_integrated_alerts"]["version"] == "v20261212"
    assert alerts["gfw_integrated_alerts"]["content_date"] == "2026-12-12"
    assert "v20261212" in alerts["gfw_integrated_alerts"]["url"]
    assert alerts["wur_radd_alerts"]["version"] == "v20261206"
    assert "not legal deforestation" in loss["note"] and "hint" in alerts["gfw_integrated_alerts"]["note"]


def test_overlays_config_fails_soft_when_gfw_is_down(monkeypatch):
    def down(dataset):
        raise nasa.UpstreamError("GFW data API request failed")

    monkeypatch.setattr(gfwalerts, "latest", down)
    r = client.get("/v1/overlays")
    assert r.status_code == 200
    a = r.json()["alerts"][0]
    assert a["available"] is False and a["content_date"] is None
    assert "/latest/" in a["url"]  # falls back to GFW's own redirect to the newest version
    assert r.json()["loss"]["url"]


def test_web_page_has_basemap_switcher_overlays_and_attribution():
    t = page_source()
    for needle in ("NASA", "GIBS", "Earth Science Data and Information System", "Hansen", "overlays.js", "/v1/overlays", "Satellite"):
        assert needle in t, needle
    assert "OpenStreetMap" in t
    assert client.get("/overlays.js").status_code == 200


NODE = shutil.which("node")


def run_node(script):
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, cwd=WEB)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_decode_loss_filters_by_year_and_paints_only_loss():
    # four pixels RGBA: no loss, loss 2019, loss 2022, loss 2025 (blue = year - 2000, alpha 255 where tree cover exists)
    res = run_node("""
      const o = require('./overlays.js');
      const px = new Uint8ClampedArray([ 40,0,0,255,  40,0,19,255,  40,0,22,255,  40,0,25,255 ]);
      o.decodeLoss(px, {fromYear: 2020, toYear: 2024});
      console.log(JSON.stringify(Array.from(px)));
    """)
    alphas = [res[3], res[7], res[11], res[15]]
    assert alphas[0] == 0 and alphas[1] == 0 and alphas[2] > 0 and alphas[3] == 0  # only 2022 is inside 2021..2024


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_decode_alerts_window_and_confidence():
    # day = r*255 + g. day 4360 is inside a window [4340, 4364]; day 4000 is old; day 0 is no alert.
    res = run_node("""
      const o = require('./overlays.js');
      const d = (day, blue) => [Math.floor(day / 255), day % 255, blue, 255];
      const px = new Uint8ClampedArray([ ...d(4360, 230), ...d(4360, 150), ...d(4000, 230), ...d(0, 230) ]);
      o.decodeAlerts(px, {minDay: 4340, maxDay: 4364, highOnly: false});
      const hi = new Uint8ClampedArray([ ...d(4360, 230), ...d(4360, 150) ]);
      o.decodeAlerts(hi, {minDay: 4340, maxDay: 4364, highOnly: true});
      console.log(JSON.stringify({all: Array.from(px), hi: Array.from(hi)}));
    """)
    a = res["all"]
    assert a[3] > 0 and a[7] > 0 and a[11] == 0 and a[15] == 0
    assert a[0] != a[4]  # high and low confidence get different colours
    assert res["hi"][3] > 0 and res["hi"][7] == 0

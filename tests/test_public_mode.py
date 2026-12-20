"""PUBLIC_MODE: the switch for an instance anyone can reach. Default off, so every local behaviour stays as before."""
import os

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import config, forest_typology, gfwalerts, hansen, jrc, limits, nasa, natural_forest, overlays, recent, report
from deforestation_engine.main import app
from webpage import page_source
from test_api import fake_read

client = TestClient(app)
WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
WIDE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.5, 6.0], [7.5, 6.5], [7.0, 6.5], [7.0, 6.0]]]}  # 0.5 degree sides
REASON_NF = config.NATURAL_FOREST_PUBLIC_REASON
REASON_FT = config.FOREST_TYPOLOGY_PUBLIC_REASON
ENV = ("PUBLIC_MODE", "CORS_ORIGINS", "BASEMAP_URL", "BASEMAP_ATTRIBUTION", "RATE_LIMIT_PER_MIN", "MAX_SIDE_DEG", "MAX_BATCH_PLOTS",
       "MAX_BODY_BYTES", "NATURAL_FOREST_ENABLED", "FOREST_TYPOLOGY_ENABLED", "PUBLIC_ALLOW_SHARED_KEYS", "PUBLIC_ALLOW_GFW",
       "PUBLIC_ALLOW_NATURAL_FOREST", "PUBLIC_ALLOW_FOREST_TYPOLOGY")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def public(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")


def check(**kw):
    return client.post("/v1/check", json={"geometry": SQUARE, "from_year": 2020, "to_year": 2025, **kw})


# ---- default (local) behaviour is unchanged ----

def test_default_is_not_public_and_changes_nothing(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    assert config.public_mode() is False
    r = check()
    assert r.status_code == 200 and "x-public-mode" not in r.headers
    assert r.json()["natural_forest_2020"]["reason"] != REASON_NF
    cfg = client.get("/v1/web-config").json()
    assert cfg["public_mode"] is False and cfg["layers"] == {"natural_forest": True, "forest_typology": True, "gfw": True, "shared_keys": True, "recent_activity": True}
    assert cfg["basemap"]["url"] == "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    pre = client.options("/health", headers={"Origin": "https://any.example", "Access-Control-Request-Method": "GET"})
    assert pre.headers["access-control-allow-origin"] == "*"
    assert config.rate_limit_per_min() == 30 and config.max_side_deg() == 1.0 and config.max_body_bytes() == 0


@pytest.mark.parametrize("value,expected", [("1", True), ("true", True), ("YES", True), ("on", True), ("0", False), ("false", False), ("", False), ("maybe", False)])
def test_public_mode_parsing(monkeypatch, value, expected):
    monkeypatch.setenv("PUBLIC_MODE", value)
    assert config.public_mode() is expected


# ---- (a) layers with unresolved licences ----

def test_unresolved_layers_are_off_by_default_in_public_mode_whatever_the_request_or_env(public, monkeypatch):
    monkeypatch.setenv("NATURAL_FOREST_ENABLED", "true")
    monkeypatch.setenv("FOREST_TYPOLOGY_ENABLED", "true")
    monkeypatch.setattr(hansen, "read_window", fake_read)
    reads = []
    monkeypatch.setattr(natural_forest, "read_natural_fraction", lambda *a, **k: reads.append("nf"))
    monkeypatch.setattr(forest_typology, "read_labels", lambda *a, **k: reads.append("ft"))
    for body in ({}, {"natural_forest_baseline": True, "forest_typology_baseline": True, "typology_years": [2017, 2020]}, {"from_year": 2018, "to_year": 2020}):
        j = check(**body).json()
        assert j["natural_forest_2020"]["available"] is False and j["natural_forest_2020"]["reason"] == REASON_NF
        assert j["forest_typology"]["available"] is False and j["forest_typology"]["reason"] == REASON_FT
    assert reads == []  # not even attempted
    assert natural_forest.enabled() is False and forest_typology.enabled() is False
    assert "PUBLIC_ALLOW_NATURAL_FOREST" in REASON_NF and "PUBLIC_ALLOW_FOREST_TYPOLOGY" in REASON_FT
    assert "licence terms are confirmed" in REASON_NF and "DATA-LICENCES.md" in REASON_FT


def test_operator_opt_in_turns_each_layer_on_in_public_mode_and_reads_are_attempted(public, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    reads = []

    def failing_nf(*a, **k):
        reads.append("nf")
        raise natural_forest.NaturalForestUnavailable("test read failure")

    def failing_ft(*a, **k):
        reads.append("ft")
        raise forest_typology.ForestTypologyUnavailable("test read failure")

    monkeypatch.setattr(natural_forest, "read_natural_fraction", failing_nf)
    monkeypatch.setattr(forest_typology, "read_labels", failing_ft)
    monkeypatch.setenv("PUBLIC_ALLOW_NATURAL_FOREST", "true")  # only the first opt-in: the other layer stays off
    assert natural_forest.enabled() is True and forest_typology.enabled() is False
    j = check().json()
    assert j["natural_forest_2020"]["reason"] != REASON_NF and "test read failure" in j["natural_forest_2020"]["reason"]
    assert j["forest_typology"]["reason"] == REASON_FT and reads == ["nf"]
    monkeypatch.setenv("PUBLIC_ALLOW_FOREST_TYPOLOGY", "yes")
    j = check().json()
    assert j["forest_typology"]["reason"] != REASON_FT and "ft" in reads
    for block, licence in (("natural_forest_2020", "Licence terms unresolved"), ("forest_typology", "UNVERIFIED")):
        assert licence in j[block]["attribution"] + j[block]["licence_status"]  # the licence lines stay printed
    assert client.get("/v1/web-config").json()["layers"]["natural_forest"] is True
    assert client.get("/v1/web-config").json()["layers"]["forest_typology"] is True


def test_opt_in_does_not_remove_the_operators_kill_switch(public, monkeypatch):
    monkeypatch.setenv("PUBLIC_ALLOW_NATURAL_FOREST", "true")
    monkeypatch.setenv("PUBLIC_ALLOW_FOREST_TYPOLOGY", "true")
    monkeypatch.setenv("NATURAL_FOREST_ENABLED", "false")
    monkeypatch.setenv("FOREST_TYPOLOGY_ENABLED", "0")
    assert natural_forest.enabled() is False and forest_typology.enabled() is False
    assert natural_forest.disabled_reason() == natural_forest.DISABLED_REASON and forest_typology.disabled_reason() == forest_typology.DISABLED_REASON
    monkeypatch.setattr(hansen, "read_window", fake_read)
    j = check().json()
    assert j["natural_forest_2020"]["available"] is False and "NATURAL_FOREST_ENABLED" in j["natural_forest_2020"]["reason"]


def test_only_a_true_value_opts_in(public, monkeypatch):
    for value in ("", "false", "0", "no", "maybe"):
        monkeypatch.setenv("PUBLIC_ALLOW_NATURAL_FOREST", value)
        monkeypatch.setenv("PUBLIC_ALLOW_FOREST_TYPOLOGY", value)
        assert config.natural_forest_allowed() is False and config.forest_typology_allowed() is False
    for value in ("1", "true", "YES", "on"):
        monkeypatch.setenv("PUBLIC_ALLOW_NATURAL_FOREST", value)
        assert config.natural_forest_allowed() is True


def test_locally_the_opt_ins_change_nothing(monkeypatch):
    assert config.natural_forest_allowed() is True and config.forest_typology_allowed() is True
    assert natural_forest.enabled() is True and forest_typology.enabled() is True


def test_api_docs_capability_table_follows_the_opt_ins(public, monkeypatch):
    off = client.get("/api-docs").text
    assert "off in public mode until the operator opts in (PUBLIC_ALLOW_NATURAL_FOREST)" in off
    monkeypatch.setenv("PUBLIC_ALLOW_NATURAL_FOREST", "true")
    monkeypatch.setenv("PUBLIC_ALLOW_FOREST_TYPOLOGY", "true")
    on = client.get("/api-docs").text
    assert "on by operator opt-in (PUBLIC_ALLOW_NATURAL_FOREST), licence unresolved, accepted risk" in on
    assert "on by operator opt-in (PUBLIC_ALLOW_FOREST_TYPOLOGY), licence unverified at source, accepted risk" in on


def test_render_yaml_and_docs_record_the_operator_decision():
    root = os.path.dirname(WEB)
    yml = open(os.path.join(root, "render.yaml")).read()
    for var in ("PUBLIC_ALLOW_NATURAL_FOREST", "PUBLIC_ALLOW_FOREST_TYPOLOGY"):
        assert f"- key: {var}\n        value: \"true\"" in yml, var
    assert "operator decision 2026-12-14, until stated otherwise" in yml
    lic = open(os.path.join(root, "DATA-LICENCES.md")).read()
    assert lic.count("| ON on the official public instance") >= 4  # GFW alerts, GFW overlays, Natural Forests, Typology
    assert lic.count("ON on the official public instance by operator opt-in, OFF by default") == 2  # the two layers added 2026-12-14
    assert "https://github.com/google-deepmind/forest_typology/issues/3" in lic
    readme = open(os.path.join(root, "README.md")).read()
    assert "`PUBLIC_ALLOW_NATURAL_FOREST` | false" in readme and "`PUBLIC_ALLOW_FOREST_TYPOLOGY` | false" in readme


def test_opting_out_still_omits_the_blocks_in_public_mode(public, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    j = check(natural_forest_baseline=False, forest_typology_baseline=False).json()
    assert "natural_forest_2020" not in j and "forest_typology" not in j


def test_web_config_hides_the_layer_checkboxes_in_public_mode_unless_opted_in(public):
    assert client.get("/v1/web-config").json()["layers"] == {
        "natural_forest": False, "forest_typology": False, "gfw": False, "shared_keys": False, "recent_activity": False,
    }


# ---- (b) basemap ----

def test_public_mode_uses_the_openfreemap_vector_basemap_until_configured(public, monkeypatch):
    bm = client.get("/v1/web-config").json()["basemap"]
    assert bm == {"url": "https://tiles.openfreemap.org/styles/positron", "attribution": config.OPENFREEMAP_ATTRIBUTION, "type": "vector"}
    assert "OpenFreeMap" in bm["attribution"] and "OpenMapTiles" in bm["attribution"] and "OpenStreetMap" in bm["attribution"]
    monkeypatch.setenv("BASEMAP_URL", "https://tiles.example.org/{z}/{x}/{y}.png")
    monkeypatch.setenv("BASEMAP_ATTRIBUTION", "Tiles by Example")
    assert client.get("/v1/web-config").json()["basemap"] == {"url": "https://tiles.example.org/{z}/{x}/{y}.png", "attribution": "Tiles by Example", "type": "raster"}


def test_local_mode_keeps_the_osm_raster_basemap():
    bm = client.get("/v1/web-config").json()["basemap"]
    assert bm["url"] == "https://tile.openstreetmap.org/{z}/{x}/{y}.png" and bm["type"] == "raster"


def test_basemap_url_also_overrides_the_local_default(monkeypatch):
    monkeypatch.setenv("BASEMAP_URL", "https://tiles.example.org/{z}/{x}/{y}.png")
    assert client.get("/v1/web-config").json()["basemap"]["url"].startswith("https://tiles.example.org/")


def test_page_never_hardcodes_osm_and_waits_for_the_server_config():
    html = page_source()
    assert "tile.openstreetmap.org" not in html and "tiles.openfreemap.org" not in html  # basemap URLs live server side, in config.basemap()
    assert "/v1/web-config" in html and "cfg.basemap && cfg.basemap.url" in html
    assert html.index("cfg.basemap && cfg.basemap.url") < html.index("L.tileLayer(cfg.basemap.url")
    assert "L.tileLayer(" not in html.split("function applyWebConfig")[0]  # no layer is built before the config answer
    assert "L.maplibreGL(" not in html.split("function applyWebConfig")[0].split("function vectorStreetLayer")[0]


def test_page_falls_back_to_a_plain_background_when_webgl_or_the_style_fails():
    html = page_source()
    assert "webglAvailable()" in html and html.index("webglAvailable()) throw") < html.index("street.addTo(map)")  # checked before any layer is added
    assert "catch (e)" in html.split("cfg.basemap.type === 'vector'")[1].split("} else {")[0]  # no WebGL: the constructor throws
    assert "gl.on('error'" in html and "plainBackground(" in html  # style fetch failure before first load drops the layer
    assert "cfg.basemap.type === 'vector'" in html and "L.tileLayer(cfg.basemap.url" in html  # raster path kept for OSM and BASEMAP_URL


# ---- (c) limits ----

def test_public_default_rate_limit_is_lower_with_a_polite_message(public, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    limits.limiter.limit = None
    codes = [check().status_code for _ in range(config.PUBLIC_RATE_LIMIT_PER_MIN + 1)]
    assert codes == [200] * 10 + [429]
    r = check()
    assert "5 to 20 seconds" in r.json()["error"]["message"] and r.headers["retry-after"]
    assert config.rate_limit_per_min() == 10


def test_rate_limit_env_wins_over_the_public_default(public, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "3")
    assert config.rate_limit_per_min() == 3
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "not-a-number")
    assert config.rate_limit_per_min() == 10


def test_public_polygon_cap_is_smaller(public, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    r = client.post("/v1/check", json={"geometry": WIDE})
    assert r.status_code == 422 and r.json()["error"]["code"] == "area_too_large" and "0.25" in r.json()["error"]["message"]
    assert "0.25" in r.json()["error"]["hint"]
    monkeypatch.setenv("MAX_SIDE_DEG", "0.6")
    assert client.post("/v1/check", json={"geometry": WIDE}).status_code == 200


def test_local_mode_still_accepts_the_wide_polygon(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    assert client.post("/v1/check", json={"geometry": WIDE}).status_code == 200


def test_public_batch_cap(public):
    assert config.PUBLIC_MAX_BATCH_PLOTS == 3
    rows = "\n".join(f"p{i},6.0,7.0" for i in range(config.PUBLIC_MAX_BATCH_PLOTS + 1))
    r = client.post("/v1/check-batch", json={"csv": rows})
    assert r.status_code == 422 and r.json()["error"]["code"] == "too_many_plots" and f"limit is {config.PUBLIC_MAX_BATCH_PLOTS}" in r.json()["detail"]


def test_request_body_cap_by_content_length_and_by_stream(public):
    big = b'{"geometry": "' + b"x" * 300000 + b'"}'
    r = client.post("/v1/check", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"

    def chunks():
        for _ in range(40):
            yield b"x" * 10000

    r = client.post("/v1/check", content=chunks(), headers={"Content-Type": "application/json"})  # no Content-Length
    assert r.status_code == 413 and r.headers["x-public-mode"] == "1"


def test_small_bodies_pass_the_cap(public, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    assert check().status_code == 200


def test_no_body_cap_locally():
    big = b'{"geometry": "' + b"x" * 300000 + b'"}'
    assert client.post("/v1/check", content=big, headers={"Content-Type": "application/json"}).status_code == 422


# ---- (d) CORS ----

def preflight(origin):
    return client.options("/v1/check", headers={"Origin": origin, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})


def test_public_cors_default_allows_no_origin(public):
    for r in (preflight("https://other.example"), client.get("/health", headers={"Origin": "https://other.example"})):
        assert "access-control-allow-origin" not in r.headers


def test_public_cors_allow_list(public, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example, https://b.example")
    assert preflight("https://a.example").headers["access-control-allow-origin"] == "https://a.example"
    assert "access-control-allow-origin" not in preflight("https://evil.example").headers
    assert client.get("/health", headers={"Origin": "https://b.example"}).headers["access-control-allow-origin"] == "https://b.example"


def test_public_cors_empty_string_means_none(public, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "")
    assert config.cors_origins() == []


# ---- (e) header ----

def test_header_on_every_response_kind(public, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    responses = [
        client.get("/health"), client.get("/llms.txt"), client.get("/openapi.json"), client.get("/nope"), check(),
        client.post("/v1/check", json={"geometry": "bad"}), client.get("/"), preflight("https://x.example"),
    ]
    limits.limiter.limit = 1
    responses += [check(), check()]  # the second is a 429
    assert responses[-1].status_code == 429
    assert [r.headers.get("x-public-mode") for r in responses] == ["1"] * len(responses)


def test_header_absent_when_public_mode_is_off():
    assert "x-public-mode" not in client.get("/health").headers


# ---- (f) credentials are optional and server side only ----

def test_tokens_are_never_echoed(public, monkeypatch):
    secrets = {"FIRMS_MAP_KEY": "firms-SECRET-0001", "EARTHDATA_TOKEN": "edl-SECRET-0002", "GFW_API_KEY": "gfw-SECRET-0003"}
    for k, v in secrets.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(hansen, "read_window", fake_read)
    bodies = [client.get(p).text for p in ("/v1/web-config", "/llms.txt", "/openapi.json", "/health", "/v1/overlays")]
    bodies += [check().text, client.post("/v1/fires", json={"geometry": SQUARE}).text, client.post("/v1/dist-alerts", json={"geometry": SQUARE}).text]
    for text in bodies:
        assert not any(v in text for v in secrets.values())


def test_app_starts_with_no_tokens_at_all(public, monkeypatch):
    for k in ("FIRMS_MAP_KEY", "EARTHDATA_TOKEN", "GFW_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert client.get("/health").json() == {"ok": True}


# ---- (g) shared-key paths and GFW tiles are off by default in public mode ----

SHARED = "PUBLIC_ALLOW_SHARED_KEYS"


@pytest.fixture
def net(monkeypatch):
    """Counts every attempt to open a URL through the NASA and GFW modules (conftest already makes each one fail)."""
    calls = []

    def counting(*a, **k):
        calls.append(a)
        raise OSError("network blocked in tests")

    monkeypatch.setattr(nasa.urllib.request, "urlopen", counting)
    monkeypatch.setattr(gfwalerts.urllib.request, "urlopen", counting)
    monkeypatch.setenv("FIRMS_MAP_KEY", "fake-firms-key-for-tests")
    monkeypatch.setenv("EARTHDATA_TOKEN", "fake-earthdata-token-for-tests")
    return calls


def test_flags_default_to_off_in_public_mode_and_on_locally(monkeypatch):
    assert config.shared_keys_allowed() and config.gfw_allowed() and config.recent_allowed()
    monkeypatch.setenv("PUBLIC_MODE", "true")
    assert not config.shared_keys_allowed() and not config.gfw_allowed() and not config.recent_allowed()
    monkeypatch.setenv(SHARED, "true")
    assert config.shared_keys_allowed() and not config.gfw_allowed() and config.recent_allowed()
    monkeypatch.delenv(SHARED)
    monkeypatch.setenv("PUBLIC_ALLOW_GFW", "yes")
    assert config.gfw_allowed() and not config.shared_keys_allowed() and config.recent_allowed()
    monkeypatch.setenv(SHARED, "maybe")  # not a true value
    assert not config.shared_keys_allowed()


def test_fires_and_dist_alerts_are_refused_in_public_mode_without_touching_the_network(public, net):
    for path in ("/v1/fires", "/v1/dist-alerts"):
        r = client.post(path, json={"geometry": SQUARE})
        assert r.status_code == 403 and r.json()["error"]["code"] == "disabled_in_public_mode", path
        assert "PUBLIC_ALLOW_SHARED_KEYS" in r.json()["error"]["message"]
    assert net == []


def test_the_operator_can_opt_the_shared_key_paths_back_in(public, net, monkeypatch):
    monkeypatch.setenv(SHARED, "true")
    r = client.post("/v1/fires", json={"geometry": SQUARE})
    assert r.status_code == 502 and r.json()["error"]["code"] == "upstream_unavailable"  # it tried the (blocked) network
    assert len(net) == 1


def test_gfw_tile_reads_are_refused_in_public_mode_and_allowed_by_opt_in(public, net, monkeypatch):
    for call in (lambda: gfwalerts._get("https://tiles.globalforestwatch.org/x"), lambda: gfwalerts.latest("gfw_integrated_alerts")):
        with pytest.raises(nasa.DisabledInPublicMode):
            call()
    assert net == []
    monkeypatch.setenv("PUBLIC_ALLOW_GFW", "true")
    with pytest.raises(nasa.UpstreamError):
        gfwalerts._get("https://tiles.globalforestwatch.org/x")
    assert len(net) == 1


def test_public_check_skips_recent_activity_without_taking_a_worker_slot(public, monkeypatch, net):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    monkeypatch.setattr(recent, "build", lambda *a, **k: pytest.fail("recent.build must not run"))
    j = check().json()
    ra = j["recent_activity"]
    assert ra["available"] is False and ra["reason"] == config.RECENT_DISABLED_REASON and "DATA-LICENCES.md" in ra["reason"]
    assert net == []


def test_one_source_enabled_reports_the_other_as_disabled_with_the_operator_switch(public, monkeypatch, net):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    monkeypatch.setenv("PUBLIC_ALLOW_GFW", "true")
    monkeypatch.setattr(gfwalerts, "probe", lambda dataset, geom: (0, None))  # GFW answers: no alerts here
    ra = check().json()["recent_activity"]
    assert "PUBLIC_ALLOW_SHARED_KEYS" in ra["fires"]["reason"] and "PUBLIC_ALLOW_SHARED_KEYS" in ra["dist_alert"]["reason"]
    assert net == []


def test_overlays_offer_only_nasa_imagery_in_public_mode(public, net):
    body = client.get("/v1/overlays")
    j = body.json()
    assert body.status_code == 200 and j["loss"] is None and j["alerts"] == [] and len(j["imagery"]) == 4
    assert "globalforestwatch" not in body.text and "DATA-LICENCES.md" in j["gfw_disabled"]
    assert net == []


def test_overlays_with_gfw_opt_in_or_locally_still_list_the_gfw_layers(monkeypatch, net):
    assert client.get("/v1/overlays").json()["loss"]["url"].startswith("https://tiles.globalforestwatch.org/")
    monkeypatch.setenv("PUBLIC_MODE", "true")
    monkeypatch.setenv("PUBLIC_ALLOW_GFW", "true")
    assert overlays.build()["loss"] is not None and len(overlays.build()["alerts"]) == 2


def test_page_hides_the_controls_of_disabled_features():
    html = page_source()
    for needle in ("cfg.layers.gfw", "alertdaysrow", "cfg.layers.recent_activity", "norecentrow", "gfwnote", "if (lc) {"):
        assert needle in html, needle
    assert "$('norecent').checked = true" in html and "$('alertdaysrow').hidden = true" in html


def test_jrc_licence_line_says_where_the_claim_comes_from_everywhere_it_is_printed(public, monkeypatch):
    qualified = "CC BY 4.0 per JRC copyright.txt, not independently verified"
    assert jrc.LICENCE == qualified and jrc.ATTRIBUTION.endswith(qualified)
    assert [d["licence"] for d in report._DATASETS if d["id"] == "jrc_gfc2020"] == [qualified]
    for text in (client.get("/llms.txt").text, open(os.path.join(WEB, "index.html")).read(), open(os.path.join(os.path.dirname(WEB), "DATA-LICENCES.md")).read()):
        assert "JRC.3KATEH8, CC BY 4.0" in text and "JRC.3KATEH8, CC BY 4.0 per JRC copyright.txt, not independently verified" in text
        assert text.count("JRC.3KATEH8, CC BY 4.0") == text.count("JRC.3KATEH8, CC BY 4.0 per JRC copyright.txt, not independently verified")


def test_jrc_stays_on_in_public_mode(public, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    j = check().json()
    assert "jrc_gfc2020" in j  # on by default, unlike the layers with unresolved terms


# ---- BASEMAP_ATTRIBUTION is operator text rendered as HTML by the map: it is cut down to a strict allowlist ----

HOSTILE = (
    '<img src=x onerror=alert(1)><script>alert(2)</script>Tiles by <b>Ex</b> '
    '<a href="javascript:alert(3)" onclick="alert(4)" target="_blank">bad</a> '
    '<a href="  JaVaScRiPt:alert(5)">bad2</a> <a href="data:text/html,x">bad3</a> '
    '<a href="https://example.org/c?a=1&b=2" onmouseover="alert(6)" rel="opener" style="x">good</a> <a href=//evil.test>rel</a>'
)


def test_operator_attribution_is_sanitised_to_links_and_text(monkeypatch):
    monkeypatch.setenv("BASEMAP_URL", "https://tiles.example.org/{z}/{x}/{y}.png")
    monkeypatch.setenv("BASEMAP_ATTRIBUTION", HOSTILE)
    out = client.get("/v1/web-config").json()["basemap"]["attribution"]
    low = out.lower()
    for bad in ("<img", "<script", "<b>", "onerror", "onclick", "onmouseover", "javascript:", "data:", "style=", "target=", "//evil", 'rel="opener"'):
        assert bad not in low, (bad, out)
    assert '<a href="https://example.org/c?a=1&amp;b=2" rel="noopener noreferrer">good</a>' in out
    assert "Tiles by" in out and "Ex" in out and "alert(2)" not in out  # plain text stays, script contents are dropped
    assert out.count("<a ") == out.count("</a>") == 1  # the one safe link, balanced
    import re
    assert set(re.findall(r"</?([a-z]+)", out)) == {"a"}


def test_plain_and_entity_attribution_stay_readable(monkeypatch):
    monkeypatch.setenv("BASEMAP_URL", "https://tiles.example.org/{z}/{x}/{y}.png")
    monkeypatch.setenv("BASEMAP_ATTRIBUTION", "Tiles &copy; Example & <Partners>")
    assert config.basemap()[1] == "Tiles © Example &amp;"


def test_builtin_attributions_are_trusted_constants_and_keep_their_links(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    out = client.get("/v1/web-config").json()["basemap"]["attribution"]
    assert out == config.OPENFREEMAP_ATTRIBUTION and out.count("<a ") == 3 and 'href="https://openfreemap.org"' in out
    monkeypatch.delenv("PUBLIC_MODE")
    assert 'href="https://www.openstreetmap.org/copyright"' in client.get("/v1/web-config").json()["basemap"]["attribution"]

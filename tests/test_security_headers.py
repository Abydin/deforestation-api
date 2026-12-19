"""Browser hardening headers, the page's Content-Security-Policy, and the Host header not being echoed."""
import os
import re
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import config, hansen, overlays
from deforestation_engine.main import app
from test_api import SQUARE, fake_read
from webpage import WEB, page_source

client = TestClient(app)
ENV = ("PUBLIC_MODE", "BASEMAP_URL", "BASEMAP_ATTRIBUTION", "PUBLIC_BASE_URL", "PUBLIC_ALLOW_GFW", "PUBLIC_ALLOW_SHARED_KEYS")
# Referrer policies that still send the page's origin in the Referer of a cross-origin tile request (what OpenStreetMap asks for).
SENDS_ORIGIN_CROSS_SITE = {"strict-origin-when-cross-origin", "origin-when-cross-origin", "origin", "strict-origin", "no-referrer-when-downgrade", "unsafe-url"}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)


def csp_of(response):
    return dict((d.split(" ", 1) + [""])[:2] for d in response.headers["content-security-policy"].split("; "))


# ---- headers ----

def test_every_kind_of_response_has_nosniff_and_the_referrer_policy(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    responses = [
        client.get("/"), client.get("/app.js"), client.get("/health"), client.get("/llms.txt"), client.get("/openapi.json"), client.get("/nope"),
        client.post("/v1/check", json={"geometry": SQUARE}), client.post("/v1/check", json={"geometry": "bad"}),
        client.post("/v1/report", json={"geometry": SQUARE, "format": "html"}), client.get("/vendor/leaflet/leaflet.js"),
    ]
    for r in responses:
        assert r.headers["x-content-type-options"] == "nosniff", r.url
        assert r.headers["referrer-policy"] == config.REFERRER_POLICY, r.url


def test_html_responses_cannot_be_framed_and_json_does_not_need_to_be():
    assert client.get("/").headers["x-frame-options"] == "DENY"
    assert client.get("/docs").headers["x-frame-options"] == "DENY"
    assert "x-frame-options" not in client.get("/health").headers


def test_the_report_page_keeps_its_stricter_csp(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    r = client.post("/v1/report", json={"geometry": SQUARE, "format": "html", "recent_activity": False})
    assert r.headers["content-security-policy"] == "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers.get_list("x-content-type-options") == ["nosniff"]  # set once, not doubled by the route and the middleware


def test_only_the_drawing_page_gets_the_page_csp():
    assert "content-security-policy" in client.get("/").headers and "content-security-policy" in client.get("/index.html").headers
    assert "content-security-policy" not in client.get("/health").headers
    assert "content-security-policy" not in client.get("/docs").headers  # Swagger needs its CDN script; it is off in public mode anyway


# ---- the referrer policy and the OSM tile Referer requirement ----

def test_referrer_policy_keeps_an_origin_referer_on_tile_requests_and_matches_the_tile_layer():
    assert config.REFERRER_POLICY in SENDS_ORIGIN_CROSS_SITE
    tile_policy = re.search(r"referrerPolicy:\s*'([a-z-]+)'", page_source()).group(1)
    assert tile_policy == config.REFERRER_POLICY  # the header and the tile layer agree, so neither one weakens the other
    assert client.get("/").headers["referrer-policy"] == tile_policy


# ---- the page's CSP ----

def test_page_still_loads_and_its_csp_allows_only_what_it_needs():
    r = client.get("/")
    assert r.status_code == 200 and "Global deforestation check" in r.text
    csp = csp_of(r)
    assert csp["script-src"] == "'self'"  # no inline, no eval, no CDN
    assert csp["default-src"] == "'self'" and csp["connect-src"] == "'self'"
    assert "worker-src" not in csp and "child-src" not in csp  # local mode draws raster tiles, no MapLibre worker
    assert csp["frame-ancestors"] == "'none'" and csp["object-src"] == "'none'" and csp["base-uri"] == "'self'"
    assert "'unsafe-eval'" not in r.headers["content-security-policy"]
    img = csp["img-src"].split()
    assert {"'self'", "data:", "blob:", config.GIBS_ORIGIN, "https://tile.openstreetmap.org", config.GFW_TILE_ORIGIN} <= set(img)


def test_page_has_no_inline_script_or_event_handler_attribute():
    html = open(os.path.join(WEB, "index.html")).read()
    assert all('src="' in tag for tag in re.findall(r"<script\b[^>]*>", html))
    assert all(not body.strip() for body in re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S))
    assert not re.search(r"\son[a-z]+\s*=", html), "an inline event handler would be blocked by script-src 'self'"
    assert "javascript:" not in html


def test_public_mode_csp_for_the_openfreemap_vector_basemap_is_exact(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    r = client.get("/")
    csp = csp_of(r)
    assert csp["connect-src"] == "'self' https://tiles.openfreemap.org"  # style, tiles, glyphs and sprite: one host (checked 2026-12-13)
    assert csp["worker-src"] == "blob:" and csp["child-src"] == "blob:"
    assert csp["script-src"] == "'self'" and csp["default-src"] == "'self'"
    assert "'unsafe-eval'" not in r.headers["content-security-policy"]
    assert "unsafe-inline" not in csp["script-src"]
    img = csp["img-src"].split()
    assert {"'self'", "data:", "blob:", config.GIBS_ORIGIN} <= set(img)
    assert "https://tile.openstreetmap.org" not in img and config.GFW_TILE_ORIGIN not in img


def test_public_mode_csp_drops_osm_and_gfw_and_names_the_operators_basemap(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    img = csp_of(client.get("/"))["img-src"].split()
    assert "https://tile.openstreetmap.org" not in img and config.GFW_TILE_ORIGIN not in img and config.GIBS_ORIGIN in img
    monkeypatch.setenv("BASEMAP_URL", "https://{s}.tiles.example.org/{z}/{x}/{y}.png")
    csp = csp_of(client.get("/"))
    assert "https://*.tiles.example.org" in csp["img-src"].split()
    assert csp["connect-src"] == "'self'" and "worker-src" not in csp  # an operator raster basemap needs neither
    monkeypatch.setenv("PUBLIC_ALLOW_GFW", "true")
    assert config.GFW_TILE_ORIGIN in csp_of(client.get("/"))["img-src"].split()


@pytest.mark.parametrize("url", ["http://insecure.example/{z}/{x}/{y}.png", "javascript:alert(1)", "https://bad host/{z}", "https://x.example; script-src *", ""])
def test_a_bad_basemap_url_never_widens_the_csp(monkeypatch, url):
    monkeypatch.setenv("BASEMAP_URL", url)
    csp = client.get("/").headers["content-security-policy"]
    assert "script-src 'self';" in csp and "*" not in csp and "alert" not in csp and "insecure" not in csp and "bad host" not in csp


def test_every_tile_host_the_server_tells_the_page_to_use_is_allowed_by_the_csp():
    img = set(csp_of(client.get("/"))["img-src"].split())
    cfg = overlays.build()
    urls = [i["url"] for i in cfg["imagery"]] + [cfg["loss"]["url"]] + [a["url"] for a in cfg["alerts"]] + [config.basemap()[0]]
    for u in urls:
        u = u.replace("{s}", "a")
        parts = urlsplit(u)
        assert f"{parts.scheme}://{parts.netloc}" in img, u


def test_in_public_mode_the_basemap_style_host_is_allowed_by_connect_src(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    connect = csp_of(client.get("/"))["connect-src"].split()
    parts = urlsplit(config.basemap()[0])
    assert f"{parts.scheme}://{parts.netloc}" in connect


# ---- Host header ----

def test_host_header_is_echoed_only_when_it_looks_like_a_host():
    ok = client.get("/llms.txt", headers={"Host": "api.example.org:8080"}).text
    assert "http://api.example.org:8080/v1/check" in ok
    for bad in ('evil.example"><script>x</script>', "a b", "evil.example/path", "evil.example\\x", "@evil.example", "-bad-.example"):
        r = client.get("/llms.txt", headers={"Host": bad})
        assert r.status_code == 200
        assert "evil" not in r.text and "script" not in r.text.lower().split("attribution")[0] and "](/v1/check)" in r.text, bad
        cat = client.get("/.well-known/api-catalog", headers={"Host": bad}).json()
        assert cat["linkset"][0]["anchor"] == "/v1/check", bad


def test_public_base_url_wins_over_the_host_header(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://deforestation.example.org/")
    t = client.get("/llms.txt", headers={"Host": "attacker.example"}).text
    assert "https://deforestation.example.org/v1/check" in t and "attacker" not in t
    cat = client.get("/.well-known/api-catalog", headers={"Host": "attacker.example"}).json()
    assert cat["linkset"][0]["anchor"] == "https://deforestation.example.org/v1/check"
    assert cat["linkset"][0]["service-desc"][0]["href"] == "https://deforestation.example.org/openapi.json"


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "https://x.example/?q=1", "ftp://x.example", "https://x.example/a b", "https://", "x.example"])
def test_a_malformed_public_base_url_is_ignored(monkeypatch, bad):
    monkeypatch.setenv("PUBLIC_BASE_URL", bad)
    assert config.configured_base_url() is None
    assert "http://testserver/v1/check" in client.get("/llms.txt").text


def test_public_base_url_may_carry_a_path(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.org/deforestation")
    assert "https://example.org/deforestation/v1/check" in client.get("/llms.txt").text


def test_the_docs_link_is_left_out_of_llms_txt_and_the_catalog_in_public_mode(monkeypatch):
    assert "/docs" in client.get("/llms.txt").text
    monkeypatch.setenv("PUBLIC_MODE", "true")
    assert "/docs" not in client.get("/llms.txt").text
    hrefs = [h["href"] for h in client.get("/.well-known/api-catalog").json()["linkset"][0]["service-doc"]]
    assert all(not h.endswith("/docs") for h in hrefs)

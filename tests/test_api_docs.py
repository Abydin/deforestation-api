"""The human-readable API docs page at /api-docs: served in public mode, same-origin only, numbers and field tables read from the code."""
import json
import os
import re
from html import unescape

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import apidocs, config, discovery, forest_typology, hansen, limits, nasa
from deforestation_engine.errors import ERROR_CODES
from deforestation_engine.main import BatchRequest, CheckRequest, DistRequest, FiresRequest, ImageryRequest, ReportRequest, app
from test_api import SQUARE, fake_read
from webpage import WEB

client = TestClient(app)
ENV = ("PUBLIC_MODE", "PUBLIC_BASE_URL", "RATE_LIMIT_PER_MIN", "MAX_SIDE_DEG", "MAX_BATCH_PLOTS", "MAX_BODY_BYTES", "PUBLIC_ALLOW_GFW", "PUBLIC_ALLOW_SHARED_KEYS")
SITE = "https://docs.example.org"
EM_DASH = chr(0x2014)
MODELS = {"/v1/check": CheckRequest, "/v1/check-batch": BatchRequest, "/v1/report": ReportRequest, "/v1/fires": FiresRequest, "/v1/dist-alerts": DistRequest, "/v1/imagery": ImageryRequest}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)


def page(monkeypatch=None, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    r = client.get("/api-docs")
    assert r.status_code == 200
    return r


def text_of(html):
    return unescape(re.sub(r"<[^>]+>", " ", html))


def section(html, sid):
    return html.split(f'id="{sid}"', 1)[1].split("</section>", 1)[0]


# ---- served, in both modes, with security headers ----

@pytest.mark.parametrize("public", [False, True])
def test_api_docs_is_served_as_html_in_both_modes(monkeypatch, public):
    r = page(monkeypatch, **({"PUBLIC_MODE": "true"} if public else {}))
    assert r.headers["content-type"].startswith("text/html")
    assert "<h1" in r.text and "POST /v1/check" in r.text
    assert (r.headers.get("x-public-mode") == "1") is public


def test_the_interactive_docs_stay_off_in_public_mode_while_api_docs_is_on(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    assert client.get("/docs").status_code == 404 and client.get("/redoc").status_code == 404
    assert client.get("/api-docs").status_code == 200


def test_api_docs_has_a_strict_csp_and_the_same_hardening_headers_as_the_other_pages():
    r = client.get("/api-docs")
    csp = dict((d.split(" ", 1) + [""])[:2] for d in r.headers["content-security-policy"].split("; "))
    assert csp["default-src"] == "'none'" and csp["style-src"] == "'self'" and csp["script-src"] == "'self'" and csp["connect-src"] == "'self'"
    assert csp["frame-ancestors"] == "'none'" and csp["base-uri"] == "'none'" and csp["form-action"] == "'none'"
    assert "unsafe-inline" not in r.headers["content-security-policy"] and "unsafe-eval" not in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"] == config.REFERRER_POLICY
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers.get_list("content-security-policy") == [r.headers["content-security-policy"]]  # set once


def test_stylesheet_and_script_are_same_origin_files_that_are_served():
    html = client.get("/api-docs").text
    assert re.findall(r'<link\b[^>]*rel="stylesheet"[^>]*href="([^"]+)"', html) == ["/api-docs.css"]
    css = client.get("/api-docs.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert "@import" not in css.text and "url(http" not in css.text and "prefers-color-scheme: dark" in css.text
    scripts = [x for x in re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.S) if 'type="application/ld+json"' not in x[0]]  # JSON-LD is data, see test_seo.py
    assert scripts == [(' src="/api-docs.js" defer', "")]
    js = client.get("/api-docs.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function", js.text)


def test_the_page_works_without_javascript_so_the_script_only_adds_things():
    html = client.get("/api-docs").text
    assert "<noscript" not in html and "<button" not in html  # every button is made by the script, so none is dead without it
    js = open(os.path.join(WEB, "api-docs.js"), encoding="utf-8").read()
    assert "createElement" in js and "textContent" in js and "clipboard" in js  # copy buttons are created by the script, none are dead without it


# ---- no inline script or style, no third party ----

def test_no_inline_style_event_handler_form_or_frame():
    html = page().text
    assert not re.search(r"<style\b|<iframe\b|<object\b|<embed\b|<form\b", html, re.I)
    assert not re.search(r"\sstyle\s*=", html, re.I) and not re.search(r"\son[a-z]+\s*=", html, re.I)
    assert "javascript:" not in html.lower()


@pytest.mark.parametrize("env", [{}, {"PUBLIC_MODE": "true", "PUBLIC_BASE_URL": SITE}])
def test_the_only_absolute_urls_are_this_server_and_the_projects_github_repo(monkeypatch, env):
    html = page(monkeypatch, **env).text
    html = re.sub(r'<script type="application/ld\+json">.*?</script>', lambda m: m.group(0).replace("https://schema.org", ""), html, flags=re.S)  # the JSON-LD vocabulary name, not a request
    urls = re.findall(r"https?://[^\s\"'<>)]+", html)
    assert urls
    bad = [u for u in urls if not u.startswith(("https://github.com/Abydin/", "http://testserver", SITE))]
    assert bad == []
    assert not re.search(r"""(?:src|href)\s*=\s*["']//""", html)
    assert 'href="https://github.com/Abydin/deforestation-api"' in html
    assert 'href="https://github.com/Abydin/deforestation-api/blob/main/DATA-LICENCES.md"' in html


def test_every_link_target_is_an_anchor_on_the_page_or_a_known_path(monkeypatch):
    html = page(monkeypatch, PUBLIC_BASE_URL=SITE).text
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), "duplicate id"
    for href in re.findall(r'href="([^"]+)"', html):
        if href.startswith("#"):
            assert href[1:] in ids, href
        else:
            assert href.startswith(("/", "https://github.com/Abydin/", SITE)), href


def test_accessibility_basics_landmarks_one_h1_labelled_nav_and_anchor_on_every_heading():
    html = page().text
    assert len(re.findall(r"<h1\b", html)) == 1 and 'lang="en"' in html and "<main" in html and re.search(r'<nav[^>]*aria-label="[^"]+"', html)
    assert 'class="skip"' in html and 'name="viewport"' in html
    for tag, hid, body in re.findall(r'<h([2-4]) id="([^"]+)"[^>]*>(.*?)</h\1>', html, re.S):
        assert f'href="#{hid}"' in body, hid
    assert len(re.findall(r"<h[2-4]\b", html)) == len(re.findall(r'<h[2-4] id="', html))
    for table in re.findall(r"<table\b.*?</table>", html, re.S):
        assert "<caption" in table and "<th scope=\"col\"" in table
    css = open(os.path.join(WEB, "api-docs.css"), encoding="utf-8").read()
    assert ":focus-visible" in css and "@media (max-width" in css and "position: sticky" in css


# ---- numbers come from the modules, not from the page ----

def test_public_defaults_are_read_from_the_modules_that_own_them(monkeypatch):
    html = text_of(page(monkeypatch, PUBLIC_MODE="true").text)
    for n in (config.PUBLIC_RATE_LIMIT_PER_MIN, config.PUBLIC_MAX_BATCH_PLOTS, config.PUBLIC_MAX_SIDE_DEG, config.PUBLIC_MAX_BODY_BYTES,
              limits.MAX_CONCURRENT, int(limits.REQUEST_TIMEOUT_S), nasa.FIRMS_MAX_DAYS, hansen.LATEST_YEAR, forest_typology.MAX_YEARS):
        assert f"{n:g}" in html or str(n) in html, n


def test_self_hosted_defaults_are_read_from_the_modules_too():
    html = text_of(page().text)
    for n in (config.LOCAL_RATE_LIMIT_PER_MIN, config.LOCAL_MAX_BATCH_PLOTS, config.LOCAL_MAX_SIDE_DEG):
        assert f"{n:g}" in html, n
    assert config.rate_limit_per_min() == config.LOCAL_RATE_LIMIT_PER_MIN  # the constants the page prints are the ones the code uses
    assert config.max_side_deg() == config.LOCAL_MAX_SIDE_DEG and config.max_batch_plots() == config.LOCAL_MAX_BATCH_PLOTS


def test_a_changed_setting_shows_up_on_the_page_without_a_code_change(monkeypatch):
    live = section(page(monkeypatch, PUBLIC_MODE="true", RATE_LIMIT_PER_MIN="7", MAX_SIDE_DEG="0.37", MAX_BATCH_PLOTS="13").text, "this-server")
    assert "7 requests per minute" in live and "0.37" in live and "13 plots" in live


def test_the_latest_year_and_the_example_polygon_come_from_discovery(monkeypatch):
    monkeypatch.setattr(hansen, "LATEST_YEAR", 2031)
    monkeypatch.setattr(discovery, "CHECK_EXAMPLE_REQUEST", {**discovery.CHECK_EXAMPLE_REQUEST, "to_year": 2031})
    html = unescape(client.get("/api-docs").text)
    assert "2031" in html and '"to_year": 2031' in html
    assert json.dumps(discovery.EXAMPLE_POLYGON["coordinates"][0][0]) in html


def test_what_is_off_here_follows_the_server_switches(monkeypatch):
    public = text_of(section(page(monkeypatch, PUBLIC_MODE="true").text, "this-server")).lower()
    assert "public mode" in public and "off" in public and "natural forests" in public
    monkeypatch.delenv("PUBLIC_MODE")
    local = text_of(section(page().text, "this-server")).lower()
    assert "running in public mode" not in local and "self-hosted" in local


# ---- every request field and every error code is on the page ----

@pytest.mark.parametrize("path", sorted(MODELS))
def test_every_field_of_every_request_model_is_in_that_endpoints_table(path):
    html = unescape(page().text)
    sid = "ref-" + path.strip("/").replace("/", "-")
    block = section(html, sid)
    for name, prop in MODELS[path].model_json_schema()["properties"].items():
        assert f'<code class="field">{name}</code>' in block, f"{path}: field {name} missing from the docs"


def test_the_table_generator_reads_a_models_fields_so_a_new_field_needs_no_page_edit():
    from pydantic import BaseModel, Field

    class Probe(BaseModel):
        zz_probe: int = Field(7, ge=1, le=9, description="probe field")
        zz_needed: dict

    table = unescape(apidocs.field_table(Probe, "Probe"))
    assert '<code class="field">zz_probe</code>' in table and "minimum 1" in table and "maximum 9" in table and "<code>7</code>" in table and "probe field" in table
    assert re.search(r'zz_needed</code>.*?<strong>required</strong>', table, re.S)


def test_required_default_and_limits_are_shown_for_check_fields():
    block = unescape(section(page().text, "ref-v1-check"))
    row = lambda name: re.search(rf'<code class="field">{name}</code>.*?</tr>', block, re.S).group(0)  # noqa: E731
    assert "required" in row("geometry") and "optional" in row("from_year")
    assert "2000" in row("from_year") and "100" in row("min_canopy") and "30" in row("min_canopy")
    assert "worldcover2020" in row("baseline") and "gfw_integrated_alerts" in row("alert_source") and "VIIRS_NOAA21_NRT" in row("fires_source")
    assert str(hansen.LATEST_YEAR) in row("to_year")
    assert f"{forest_typology.MAX_YEARS}" in row("typology_years")


def test_every_error_code_has_an_explanation_a_hint_and_an_example():
    html = page().text
    text = unescape(html)
    assert set(apidocs.ERROR_EXAMPLES) == set(ERROR_CODES)
    block = unescape(section(html, "errors"))
    for code, hint in ERROR_CODES.items():
        assert f"<code>{code}</code>" in text and hint in block, code
        assert f'id="err-{code}"' in html, code
        status, message, fix = apidocs.ERROR_EXAMPLES[code]
        assert f'"code": "{code}"' in block and str(status) in block and fix in block, code


def test_a_new_error_code_appears_without_touching_the_page_except_for_its_example(monkeypatch):
    monkeypatch.setitem(ERROR_CODES, "brand_new_code", "Do the new thing.")
    html = client.get("/api-docs").text
    assert "<code>brand_new_code</code>" in html and "Do the new thing." in html


# ---- content ----

def test_it_says_what_it_does_and_does_not_do_and_stays_global(monkeypatch):
    text = text_of(page(monkeypatch).text)
    assert "tree cover loss" in text and "not legal deforestation" in text.lower() and "EUDR" in text
    assert "60" in text and "80" in text and "any plot" in text.lower()
    for narrow in ("only for cocoa", "only cocoa", "Nigeria only", "only in Brazil"):
        assert narrow not in text


@pytest.mark.parametrize("needle", [
    "POST /v1/check", "POST /v1/check-batch", "POST /v1/imagery", "POST /v1/report", "POST /v1/fires", "POST /v1/dist-alerts", "GET /health",
    "loss_ha_by_year", "datasets_disagree", "recent_activity", "/llms.txt", "/openapi.json", "python -m mcp_server", "check_deforestation",
    "curl ", "import requests", "fetch(", "MultiPolygon", "id,lat,lon,radius_m", "Retry-After", "X-Public-Mode", "disabled_in_public_mode",
    "id=\"try-it\"", "id=\"summary\"",
])
def test_every_endpoint_and_key_idea_is_documented(monkeypatch, needle):
    assert needle in page(monkeypatch).text


def test_the_page_has_no_em_dash_and_no_unfilled_placeholder(monkeypatch):
    for env in ({}, {"PUBLIC_MODE": "true"}):
        html = page(monkeypatch, **env).text
        assert EM_DASH not in html and "{{" not in html and "}}" not in html
    for name in ("api-docs.css", "api-docs.js", "index.html"):
        assert EM_DASH not in open(os.path.join(WEB, name), encoding="utf-8").read(), name


def test_the_curl_example_is_valid_and_the_documented_response_fields_exist_in_a_real_response(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    html = unescape(page(monkeypatch, PUBLIC_BASE_URL=SITE).text)
    cmd = re.search(r"<pre[^>]*id=\"curl-check\"[^>]*>(.*?)</pre>", html, re.S).group(1)
    assert f"curl -X POST {SITE}/v1/check" in cmd
    body = json.loads(re.search(r"-d '(.*?)'\s*$", cmd.strip(), re.S).group(1))
    assert body["geometry"] == discovery.EXAMPLE_POLYGON and body["to_year"] == hansen.LATEST_YEAR
    r = client.post("/v1/check", json={**body, "geometry": SQUARE})  # same request shape; the fake tile reader only needs a plot with data
    assert r.status_code == 200
    top = r.json()
    block = section(html, "response-check")
    documented = re.findall(r'<code class="field">([a-z_0-9.]+)</code>', block)
    assert {"summary", "loss_ha_between", "loss_ha_by_year", "forest_ha_at_from_year", "datasets_disagree", "recent_activity", "recent_activity.available"} <= set(documented)
    sources = " ".join(open(os.path.join(os.path.dirname(WEB), "deforestation_engine", f), encoding="utf-8").read() for f in os.listdir(os.path.join(os.path.dirname(WEB), "deforestation_engine")) if f.endswith(".py") and f != "apidocs.py")
    conditional = {"sub_pixel_plot"}  # documented, but present only for a plot smaller than one pixel (see tests/test_small_plots.py)
    for name in documented:
        if name in conditional:
            continue
        if "." not in name:
            assert name in top, f"documented top-level field {name} is not in a real /v1/check response"
        else:  # a field inside a block: it must at least be a key the code builds
            assert f'"{name.split(".")[-1]}"' in sources or f"{name.split('.')[-1]}=" in sources, name


def test_batch_cost_is_stated_the_way_the_code_charges_it(monkeypatch):
    assert limits.batch_cost(7) == min(7, limits.limiter.effective_limit())
    text = text_of(page(monkeypatch).text)
    assert "one request per plot" in text and "ceil" not in text
    assert "ceil" not in discovery.render_llms_txt("")


def test_response_headers_that_matter_are_the_ones_the_app_really_sends():
    html = page().text
    assert "Retry-After" in html and "X-Public-Mode" in html and "Content-Disposition" in html
    assert "X-RateLimit" not in html  # the app sends no such header, so the page must not promise one


# ---- discovery and the home page ----

def test_discovery_documents_point_at_the_page_in_both_modes(monkeypatch):
    for env in ({}, {"PUBLIC_MODE": "true"}):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        assert "/api-docs" in client.get("/llms.txt").text
        hrefs = [h["href"] for h in client.get("/.well-known/api-catalog").json()["linkset"][0]["service-doc"]]
        assert any(h.endswith("/api-docs") for h in hrefs)


def test_the_home_page_links_the_docs_as_a_visible_button_and_keeps_the_other_links():
    html = open(os.path.join(WEB, "index.html"), encoding="utf-8").read()
    assert 'href="/openapi.json"' in html and 'href="/llms.txt"' in html
    assert 'href="https://github.com/Abydin/deforestation-api"' in html  # the AGPL source link stays
    btn = re.search(r'<a [^>]*class="docs-btn"[^>]*href="/api-docs"[^>]*>API docs</a>', html) or re.search(r'<a [^>]*href="/api-docs"[^>]*class="docs-btn"[^>]*>API docs</a>', html)
    assert btn
    hidden_item = re.search(r'<span id="docsitem">.*?</span>', html, re.S).group(0)
    assert "/api-docs" not in hidden_item  # app.js hides docsitem in public mode; the new link must not live inside it
    assert html.index("docs-btn") < html.index('id="from"')  # near the top, above the form
    assert ".docs-btn" in html and ":focus-visible" in html

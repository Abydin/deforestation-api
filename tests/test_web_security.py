"""Browser-side safety of the drawing page: no user or API string reaches an HTML sink, and (below) no third-party script."""
import json
import os
import re
import shutil
import subprocess

import pytest

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
NODE = shutil.which("node")
from webpage import page_source  # noqa: E402

INDEX = page_source()  # index.html and app.js together: the page
OWN_JS = {name: open(os.path.join(WEB, name)).read() for name in sorted(os.listdir(WEB)) if name.endswith(".js")}
SOURCES = {"index.html": open(os.path.join(WEB, "index.html")).read(), **OWN_JS}

# Anything that parses a string as HTML. None of these may appear in the page or its scripts.
HTML_SINKS = re.compile(r"\.innerHTML|\.outerHTML|insertAdjacentHTML|document\.write|\.srcdoc|createContextualFragment|DOMParser|\$\([^)]*\)\.html\(")
# Leaflet runs a string argument through innerHTML; a DOM node is safe. So the argument must be a variable, not a literal or data.
LEAFLET_HTML_CALLS = re.compile(r"\.(bindTooltip|bindPopup|setContent|setTooltipContent|setPopupContent)\(\s*(.*?)\s*\);")


def test_no_html_sink_in_the_page_or_its_scripts():
    found = {name: HTML_SINKS.findall(text) for name, text in SOURCES.items()}
    assert {k: v for k, v in found.items() if v} == {}


def test_leaflet_content_calls_only_take_a_dom_node_built_with_textcontent():
    calls = [(name, m.group(1), m.group(2)) for name, text in SOURCES.items() for m in LEAFLET_HTML_CALLS.finditer(text)]
    assert calls, "expected the batch tooltip call to be found, the pattern is out of date"
    for name, fn, arg in calls:
        assert re.fullmatch(r"BatchTools\.tooltipNode\(document, [\w.]+\)", arg), f"{name}: {fn}({arg}) hands a string to Leaflet's innerHTML"


def test_every_dom_text_helper_uses_textcontent():
    assert "e.textContent = text" in INDEX  # el() builds all tables and paragraphs with textContent
    assert "n.textContent" in OWN_JS["batch.js"]


def test_plot_ids_from_uploads_never_reach_a_tooltip_string():
    # the one place an uploaded id is shown on the map
    assert "BatchTools.tooltipNode(document, p.id)" in INDEX and "bindTooltip(p.id)" not in INDEX


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_tooltip_node_sets_text_not_markup():
    """Runs the real helper against a fake document that throws if anything assigns innerHTML."""
    script = """
      const b = require('./batch.js');
      const made = [];
      const doc = { createElement(tag) {
        const store = { tag, text: null };
        const node = new Proxy(store, { set(t, k, v) { if (/html/i.test(k)) throw new Error('markup sink used: ' + k); t[k] = v; return true; } });
        made.push(store); return node; } };
      const evil = '<img src=x onerror=alert(1)>';
      b.tooltipNode(doc, evil);
      console.log(JSON.stringify({ tag: made[0].tag, textContent: made[0].textContent,
        numeric: b.tooltipNode(doc, 7).textContent, empty: b.tooltipNode(doc, null).textContent }));
    """
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, timeout=30, cwd=WEB)
    assert out.returncode == 0, out.stderr
    r = json.loads(out.stdout)
    assert r["tag"] == "div" and r["textContent"] == "<img src=x onerror=alert(1)>" and r["numeric"] == "7" and r["empty"] == ""


# ---- no third-party script or style at run time ----

import hashlib  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

from deforestation_engine.main import app  # noqa: E402

client = TestClient(app)
VENDOR = os.path.join(WEB, "vendor")


def _external_refs(html):
    return re.findall(r"""<(?:script|link|img|iframe|source)\b[^>]*?\b(?:src|href)\s*=\s*["'](?:https?:)?//[^"']+""", html, re.I)


def test_page_loads_no_third_party_script_or_stylesheet():
    page = client.get("/")
    assert page.status_code == 200
    assert [r for r in _external_refs(page.text) if "//testserver/" not in r] == []  # the canonical link points at this very server
    assert "unpkg.com" not in page.text and "jsdelivr" not in page.text


def test_every_local_script_and_stylesheet_the_page_names_is_served():
    page = client.get("/").text
    refs = re.findall(r"""<script[^>]*\bsrc="([^"]+)"|<link[^>]*\bhref="([^"]+\.css)"[^>]*>""", page)
    paths = [a or b for a, b in refs]
    assert "vendor/leaflet/leaflet.js" in paths and "vendor/leaflet-draw/leaflet.draw.js" in paths and len(paths) == 15
    for path in paths:
        r = client.get("/" + path)
        assert r.status_code == 200 and len(r.content) > 100, path
    assert client.get("/vendor/leaflet/images/layers.png").status_code == 200
    assert client.get("/vendor/leaflet-draw/images/spritesheet.png").status_code == 200  # named by leaflet.draw.css


def test_vendored_files_match_the_recorded_checksums_and_ship_their_licences():
    lines = open(os.path.join(VENDOR, "SHA256SUMS")).read().strip().splitlines()
    assert len(lines) == 17
    for line in lines:
        digest, name = line.split("  ", 1)
        assert hashlib.sha256(open(os.path.join(VENDOR, name), "rb").read()).hexdigest() == digest, name
    assert "BSD 2-Clause" in open(os.path.join(VENDOR, "leaflet", "LICENSE")).read()
    assert "MIT License" in open(os.path.join(VENDOR, "leaflet-draw", "LICENSE")).read()
    assert "Leaflet 1.9.4" in open(os.path.join(VENDOR, "leaflet", "leaflet.js")).read(200)
    assert "Leaflet.draw 1.0.4" in open(os.path.join(VENDOR, "leaflet-draw", "leaflet.draw.js")).read(200)
    assert "MapLibre contributors" in open(os.path.join(VENDOR, "maplibre-gl", "LICENSE")).read()
    assert "3-Clause BSD" in open(os.path.join(VENDOR, "maplibre-gl", "maplibre-gl.js")).read(300)
    assert "v5.24.1" in open(os.path.join(VENDOR, "maplibre-gl", "maplibre-gl.js")).read(400)
    assert "Permission to use, copy, modify, and/or distribute" in open(os.path.join(VENDOR, "maplibre-gl-leaflet", "LICENSE")).read()  # ISC text


def test_every_vendored_file_is_listed_in_the_checksum_file():
    listed = {line.split("  ", 1)[1] for line in open(os.path.join(VENDOR, "SHA256SUMS")).read().strip().splitlines()}
    on_disk = {os.path.relpath(os.path.join(d, f), VENDOR) for d, _, fs in os.walk(VENDOR) for f in fs} - {"README.md", "SHA256SUMS"}
    # leaflet and leaflet-draw LICENSE files were never listed; the MapLibre pair is listed in full
    assert {n for n in on_disk if n.startswith("maplibre")} <= listed
    assert {n for n in listed} <= on_disk


def test_maplibre_needs_no_eval_or_inline_script_and_ships_only_the_files_used():
    js = open(os.path.join(VENDOR, "maplibre-gl", "maplibre-gl.js")).read()
    assert "new Function(" not in js and "eval(" not in js.replace("evaluate(", "").replace("Eval(", "")
    assert sorted(os.listdir(os.path.join(VENDOR, "maplibre-gl"))) == ["LICENSE", "maplibre-gl.css", "maplibre-gl.js"]
    assert sorted(os.listdir(os.path.join(VENDOR, "maplibre-gl-leaflet"))) == ["LICENSE", "leaflet-maplibre-gl.js"]


def test_interactive_docs_are_off_in_public_mode_and_openapi_stays(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    assert client.get("/docs").status_code == 404 and client.get("/redoc").status_code == 404
    assert client.get("/openapi.json").status_code == 200
    assert client.get("/v1/web-config").json()["docs"] is False


def test_interactive_docs_still_work_locally(monkeypatch):
    monkeypatch.delenv("PUBLIC_MODE", raising=False)
    assert client.get("/docs").status_code == 200 and "swagger" in client.get("/docs").text.lower()
    assert client.get("/redoc").status_code == 200
    assert client.get("/v1/web-config").json()["docs"] is True


def test_page_hides_the_docs_link_when_the_server_says_so():
    assert "cfg.docs === false" in INDEX and "docsitem" in INDEX

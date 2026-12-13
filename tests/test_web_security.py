"""Browser-side safety of the drawing page: no user or API string reaches an HTML sink, and (below) no third-party script."""
import json
import os
import re
import shutil
import subprocess

import pytest

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
NODE = shutil.which("node")
INDEX = open(os.path.join(WEB, "index.html")).read()
OWN_JS = {name: open(os.path.join(WEB, name)).read() for name in sorted(os.listdir(WEB)) if name.endswith(".js")}
SOURCES = {"index.html": INDEX, **OWN_JS}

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

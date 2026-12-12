"""The pure JS helpers behind the batch upload on the web page, run in node (skipped when node is missing)."""
import json
import os
import shutil
import subprocess

import pytest

WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def run_node(script):
    out = subprocess.run([NODE, "-e", "const b = require('./batch.js');" + script], capture_output=True, text=True, timeout=30, cwd=WEB)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_parse_upload_detects_csv_geojson_and_wraps_single_geometries():
    r = run_node("""
      const poly = {type: 'Polygon', coordinates: [[[0,0],[1,0],[1,1],[0,0]]]};
      console.log(JSON.stringify([
        b.parseUpload('plots.csv', 'id,lat,lon\\na,1,2'),
        b.parseUpload('noext', 'a,1,2'),
        b.parseUpload('x.geojson', JSON.stringify({type: 'FeatureCollection', features: []})),
        b.parseUpload('x.json', JSON.stringify(poly)).geojson.features[0].geometry.type,
        b.parseUpload('x.json', JSON.stringify({type: 'Feature', geometry: poly})).geojson.features.length,
      ]));
    """)
    assert r[0] == {"csv": "id,lat,lon\na,1,2"} and r[1] == {"csv": "a,1,2"}
    assert r[2] == {"geojson": {"type": "FeatureCollection", "features": []}} and r[3] == "Polygon" and r[4] == 1


def test_parse_upload_errors_are_plain_messages():
    r = run_node("""
      const out = [];
      for (const [n, t] of [['a.csv', '  '], ['a.json', '{broken'], ['a.json', '{"type":"Topology"}']]) {
        try { b.parseUpload(n, t); out.push('no error'); } catch (e) { out.push(e.message); }
      }
      console.log(JSON.stringify(out));
    """)
    assert r == ["The file is empty.", "That file is not valid JSON or CSV.", "GeoJSON must be a FeatureCollection, a Feature or a Polygon."]


def test_csv_cells_are_quoted_and_formulas_defused():
    r = run_node("""
      console.log(JSON.stringify([b.csvCell('plain'), b.csvCell('a,b'), b.csvCell('say "hi"'), b.csvCell('=HYPERLINK("x")'),
        b.csvCell('+1+1'), b.csvCell('@sum'), b.csvCell(-3.5), b.csvCell('-3.5'), b.csvCell(null), b.csvCell('-cmd')]));
    """)
    assert r == ["plain", '"a,b"', '"say ""hi"""', "\"'=HYPERLINK(\"\"x\"\")\"", "'+1+1", "'@sum", "-3.5", "-3.5", "", "'-cmd"]


def test_results_csv_has_one_row_per_plot_including_failures():
    r = run_node("""
      const ok = {id: 'a', ok: true, result: {area_ha: 3.1, forest_ha_at_from_year: 2.0, loss_ha_between: 0.5, datasets_disagree: null,
                  recent_activity: {alert_source: 'gfw_integrated_alerts', alert_freshest_date: '2026-12-02'}}};
      const bad = {id: 'b,1', ok: false, error: {code: 'area_too_large', message: 'too big'}};
      console.log(JSON.stringify(b.resultsToCsv([ok, bad])));
    """)
    lines = r.split("\r\n")
    assert lines[0].startswith("id,status,area_ha") and len(lines) == 4 and lines[3] == ""
    assert lines[1] == "a,ok,3.1,2,0.5,25.0,unknown,gfw_integrated_alerts,2026-12-02,,"
    assert lines[2].startswith('"b,1",failed,') and lines[2].endswith("area_too_large,too big")

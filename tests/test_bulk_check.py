"""scripts/bulk_check.py against a fake local server. Offline: the script runs as a subprocess, the server is a thread on 127.0.0.1."""
import csv
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "bulk_check.py")


@pytest.fixture
def fake_api():
    """Answers /v1/check-batch like the real one. Plot ids in `fail` come back ok:false; `sent` records the ids of every request."""
    state = {"sent": [], "fail": set()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            ids = [str(f["id"]) for f in body["geojson"]["features"]]
            state["sent"].append(ids)
            plots = []
            for i, pid in enumerate(ids):
                if pid in state["fail"]:
                    plots.append({"index": i, "id": pid, "ok": False, "error": {"code": "read_failed", "message": "boom"}})
                else:
                    plots.append({"index": i, "id": pid, "ok": True, "result": {"area_ha": 1.0, "loss_ha_between": 0.1, "loss_ha_by_year": {"2022": 0.1}, "datasets_disagree": False, "summary": "x"}})
            data = json.dumps({"plots": plots}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = "http://127.0.0.1:%d" % server.server_port
    yield state
    server.shutdown()
    server.server_close()


def plots_file(tmp_path, n, ids=None):
    square = lambda x: {"type": "Polygon", "coordinates": [[[x, 0], [x + .01, 0], [x + .01, .01], [x, .01], [x, 0]]]}
    feats = [{"type": "Feature", "properties": {"pid": (ids or {}).get(i, "P%d" % i), "grp": "G%d" % (i % 2)}, "geometry": square(i * .02)} for i in range(n)]
    path = tmp_path / "plots.geojson"
    path.write_text(json.dumps({"type": "FeatureCollection", "features": feats}))
    return str(path)


def run(*args):
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, timeout=60)


def test_chunks_keep_and_resume_retries_only_failed(fake_api, tmp_path):
    src, out = plots_file(tmp_path, 23), str(tmp_path / "r")
    fake_api["fail"] = {"P4"}
    r = run(src, "--url", fake_api["url"], "--id-field", "pid", "--keep", "grp", "--chunk", "10", "--out", out)
    assert r.returncode == 0, r.stderr
    assert [len(c) for c in fake_api["sent"]] == [10, 10, 3]
    rows = {x["id"]: x for x in csv.DictReader(open(out + ".csv"))}
    assert len(rows) == 23 and rows["P4"]["ok"] == "False" and rows["P4"]["error_code"] == "read_failed"
    assert rows["P1"]["prop_grp"] == "G1" and rows["P1"]["loss_ha_by_year"] == "2022:0.1"

    fake_api["sent"].clear()
    fake_api["fail"] = set()
    r = run(src, "--url", fake_api["url"], "--id-field", "pid", "--keep", "grp", "--out", out, "--resume")
    assert r.returncode == 0, r.stderr
    assert fake_api["sent"] == [["P4"]]  # the ok plots are not sent again
    rows = {x["id"]: x for x in csv.DictReader(open(out + ".csv"))}
    assert len(rows) == 23 and all(x["ok"] == "True" for x in rows.values())


def test_refusals(fake_api, tmp_path):
    out = str(tmp_path / "r")
    dup = plots_file(tmp_path, 3, ids={1: "P0"})
    assert "share an id" in run(dup, "--url", fake_api["url"], "--id-field", "pid", "--out", out).stderr
    ok = plots_file(tmp_path, 3)
    r = run(ok, "--url", "https://example.com", "--id-field", "pid", "--out", out)
    assert r.returncode != 0 and "is not this machine" in r.stderr and not os.path.exists(out + ".jsonl")
    assert run(ok, "--url", fake_api["url"], "--id-field", "pid", "--out", out).returncode == 0
    r = run(ok, "--url", fake_api["url"], "--id-field", "pid", "--out", out)
    assert r.returncode != 0 and "already exists" in r.stderr

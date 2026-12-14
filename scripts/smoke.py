"""Smoke test against a running server: one real check on a small plot, reading the real satellite data.

Usage: python scripts/smoke.py http://127.0.0.1:8000
Retries a few times because the upstream data host can be slow or briefly unavailable.
Exit code 0 means the server answered a real check correctly.
"""
import json
import sys
import time
import urllib.request

PLOT = {"type": "Polygon", "coordinates": [[[-62.8, -10.2], [-62.79, -10.2], [-62.79, -10.21], [-62.8, -10.21], [-62.8, -10.2]]]}
NEEDED = ("summary", "area_ha", "forest_ha_2000", "loss_ha_between", "loss_ha_by_year")


def call(url, body=None, timeout=150):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, json.loads(r.read())


def main(base):
    base = base.rstrip("/")
    last = "no attempt"
    for attempt in range(1, 5):
        try:
            status, health = call(base + "/health", timeout=60)
            assert status == 200, f"/health {status}"
            status, out = call(base + "/v1/check", {"geometry": PLOT, "from_year": 2020, "to_year": 2025, "skip_recent_activity": True})
            assert status == 200, f"/v1/check {status}"
            missing = [k for k in NEEDED if k not in out]
            assert not missing, f"missing keys {missing}"
            assert out["area_ha"] > 0, "area_ha is not positive"
            print(f"smoke ok on attempt {attempt}: area_ha={out['area_ha']} loss_ha_between={out['loss_ha_between']}")
            return 0
        except Exception as exc:  # noqa: BLE001 - report and retry
            last = f"{type(exc).__name__}: {exc}"
            print(f"attempt {attempt} failed: {last}", flush=True)
            time.sleep(10)
    print("smoke FAILED: " + last)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"))

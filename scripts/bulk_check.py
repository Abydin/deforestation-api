"""Check thousands of plots in one run, by sending them to POST /v1/check-batch in small chunks.

Input is a GeoJSON FeatureCollection (Polygon, MultiPolygon or Point features) or a CSV with the columns
id,lat,lon,radius_m. Output is two files next to each other, named after --out:

  <out>.jsonl   one line per plot with the full API result (the source of truth, also what --resume reads)
  <out>.csv     one row per plot with the headline numbers, ready for a spreadsheet

Standard library only, so it runs anywhere Python 3.9+ does:

  python3 scripts/bulk_check.py plots.geojson --id-field field_2 --keep field_1 --out results/run1
  python3 scripts/bulk_check.py plots.geojson --id-field field_2 --limit 20 --out results/sample   # try 20 first
  python3 scripts/bulk_check.py plots.geojson --id-field field_2 --out results/run1 --resume        # after a stop

By default it talks to a server on this machine (http://127.0.0.1:7860), where a batch may hold up to 50 plots and the
default limit is 30 plots a minute (start the server with RATE_LIMIT_PER_MIN=<n> to raise it). A hosted copy in public
mode takes 3 plots a call, 10 plots a minute and 30 plots a day, so 6000 plots would take 200 days; the script refuses a non-local --url unless you pass --allow-remote, which also keeps private
plot files from being sent to a server you did not mean to.
"""
import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
CSV_COLUMNS = [
    "id", "ok", "area_ha", "forest_ha_2000", "forest_ha_at_from_year", "loss_ha_between",
    "loss_ha_by_year", "datasets_disagree", "disagreement_note", "summary", "error_code", "error_message",
]


def load_input(path, id_field):
    """Return (kind, items, csv_header). Each item is one plot: a GeoJSON feature (with its id set) or a CSV row string."""
    with open(path, encoding="utf-8-sig") as fh:
        text = fh.read()
    if path.lower().endswith((".csv", ".txt")):
        rows = [r for r in text.splitlines() if r.strip()]
        header = rows[0].lower().replace(" ", "")
        if header.startswith(("id,", "plot,", "plot_id,", "name,")):
            return "csv", rows[1:], rows[0]
        return "csv", rows, "id,lat,lon,radius_m"
    data = json.loads(text)
    if data.get("type") == "FeatureCollection":
        features = data.get("features") or []
    elif data.get("type") == "Feature":
        features = [data]
    else:
        raise SystemExit("The file is not a GeoJSON FeatureCollection.")
    items = []
    for i, f in enumerate(features):
        props = f.get("properties") or {}
        if id_field:
            if id_field not in props:
                raise SystemExit(f"Feature {i} has no property {id_field!r}. Properties: {', '.join(list(props)[:12])}")
            pid = str(props[id_field])
        else:
            pid = str(f.get("id") or props.get("id") or props.get("name") or f"plot-{i + 1}")
        items.append({"type": "Feature", "id": pid, "properties": props, "geometry": f.get("geometry")})
    return "geojson", items, None


def post(url, body, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read())


def send_chunk(url, body, timeout, retries):
    """POST one chunk. A 429 waits as long as the server asks; a 5xx or a dropped connection backs off and retries."""
    for attempt in range(retries + 1):
        try:
            return post(url, body, timeout)[1], None
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            if e.code == 429 and attempt < retries:
                try:
                    wait = float(e.headers.get("Retry-After") or 15)
                except ValueError:  # an HTTP date instead of seconds
                    wait = 15.0
                print(f"  rate limited, waiting {wait:.0f}s", file=sys.stderr)
                time.sleep(wait)
                continue
            if e.code >= 500 and attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            return None, f"HTTP {e.code}: {detail}"
        except (OSError, json.JSONDecodeError) as e:  # URLError, timeouts and dropped connections are all OSError (also on Python 3.9)
            if attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            return None, f"{type(e).__name__}: {e}"
    return None, "gave up"


def done_ids(jsonl_path):
    """Ids already answered ok in an earlier run. A plot that failed is tried again."""
    ids = set()
    if os.path.exists(jsonl_path):
        with open(jsonl_path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("ok"):
                    ids.add(str(rec["id"]))
    return ids


def flat_row(rec, keep):
    r = rec.get("result") or {}
    err = rec.get("error") or {}
    by_year = r.get("loss_ha_by_year") or {}
    row = {
        "id": rec["id"], "ok": rec.get("ok"),
        "area_ha": r.get("area_ha"), "forest_ha_2000": r.get("forest_ha_2000"),
        "forest_ha_at_from_year": r.get("forest_ha_at_from_year"), "loss_ha_between": r.get("loss_ha_between"),
        "loss_ha_by_year": ";".join(f"{y}:{v}" for y, v in sorted(by_year.items())),
        "datasets_disagree": r.get("datasets_disagree"), "disagreement_note": r.get("disagreement_note"),
        "summary": r.get("summary"), "error_code": err.get("code"), "error_message": err.get("message"),
    }
    for k in keep:
        row["prop_" + k] = (rec.get("props") or {}).get(k)
    return row


def write_csv(jsonl_path, csv_path, keep):
    latest = {}
    with open(jsonl_path, encoding="utf-8") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            latest[str(rec["id"])] = rec  # a later line (a retry) replaces an earlier failure
    cols = CSV_COLUMNS + ["prop_" + k for k in keep]
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for rec in latest.values():
            w.writerow(flat_row(rec, keep))
    return len(latest), sum(1 for r in latest.values() if r.get("ok"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="GeoJSON FeatureCollection or CSV (id,lat,lon,radius_m)")
    ap.add_argument("--out", default="bulk-results", help="output path without extension (default: bulk-results)")
    ap.add_argument("--url", default="http://127.0.0.1:7860", help="API base URL (default: a server on this machine)")
    ap.add_argument("--allow-remote", action="store_true", help="allow a URL that is not this machine (hosted copies are rate limited)")
    ap.add_argument("--id-field", help="GeoJSON property that holds the plot id (default: feature id, then id, then name)")
    ap.add_argument("--keep", default="", help="comma list of GeoJSON properties to copy into the CSV as prop_<name>")
    ap.add_argument("--chunk", type=int, default=10, help="plots per request (default 10; a local server takes up to 50)")
    ap.add_argument("--limit", type=int, help="only the first N plots, to try a run before the full one")
    ap.add_argument("--resume", action="store_true", help="skip plots already answered ok in <out>.jsonl")
    ap.add_argument("--from-year", type=int, default=2020)
    ap.add_argument("--to-year", type=int)
    ap.add_argument("--min-canopy", type=int, default=30)
    ap.add_argument("--fast", action="store_true", help="skip recent alerts and the forest typology layer (fewer remote reads per plot)")
    ap.add_argument("--pause", type=float, default=0.0, help="seconds to wait between requests (be kind to the data servers)")
    ap.add_argument("--timeout", type=float, default=900, help="seconds to wait for one request")
    ap.add_argument("--retries", type=int, default=3)
    a = ap.parse_args()

    host = urlparse(a.url).hostname
    if host not in LOCAL_HOSTS and not a.allow_remote:
        raise SystemExit(f"{a.url} is not this machine. A hosted copy is rate limited and may not be where your plot file should go. "
                         "Start the API locally, or pass --allow-remote if you mean it.")

    kind, items, csv_header = load_input(a.input, a.id_field)
    keep = [k for k in a.keep.split(",") if k]
    props_by_id = {}
    if kind == "geojson":
        props_by_id = {f["id"]: f["properties"] for f in items}
        if len(props_by_id) != len(items):
            raise SystemExit(f"{len(items) - len(props_by_id)} plots share an id. Pick an --id-field whose values are all different.")
    else:
        ids = [r.split(",")[0].strip() for r in items]
        if len(set(ids)) != len(ids):
            raise SystemExit(f"{len(ids) - len(set(ids))} rows share an id. Every row needs its own id.")
    if a.limit:
        items = items[: a.limit]

    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    jsonl_path, csv_path = a.out + ".jsonl", a.out + ".csv"
    if not a.resume and os.path.exists(jsonl_path):
        raise SystemExit(f"{jsonl_path} already exists. Pass --resume to continue it, or choose another --out.")
    skip = done_ids(jsonl_path) if a.resume else set()
    if kind == "geojson":
        todo = [f for f in items if f["id"] not in skip]
    else:
        todo = [r for r in items if r.split(",")[0].strip() not in skip]

    options = {"from_year": a.from_year, "min_canopy": a.min_canopy}
    if a.to_year:
        options["to_year"] = a.to_year
    if a.fast:
        options.update(recent_activity=False, forest_typology_baseline=False)

    print(f"{len(items)} plots in the file, {len(skip)} already done, {len(todo)} to run, {a.chunk} per request -> {a.url}", file=sys.stderr)
    started, ok_n, bad_n = time.time(), 0, 0
    with open(jsonl_path, "a", encoding="utf-8") as out:
        for start in range(0, len(todo), a.chunk):
            chunk = todo[start:start + a.chunk]
            body = dict(options)
            if kind == "geojson":
                body["geojson"] = {"type": "FeatureCollection", "features": chunk}
            else:
                body["csv"] = "\n".join([csv_header] + chunk)
            resp, failure = send_chunk(a.url.rstrip("/") + "/v1/check-batch", body, a.timeout, a.retries)
            if resp is None:
                # The whole chunk failed (server down, timeout). Record each plot so a resume retries it.
                for f in chunk:
                    pid = f["id"] if kind == "geojson" else f.split(",")[0].strip()
                    out.write(json.dumps({"id": pid, "ok": False, "error": {"code": "request_failed", "message": failure},
                                          "props": props_by_id.get(pid)}) + "\n")
                    bad_n += 1
            else:
                for p in resp.get("plots", []):
                    rec = {"id": p.get("id"), "ok": bool(p.get("ok")), "result": p.get("result"), "error": p.get("error"),
                           "props": props_by_id.get(str(p.get("id")))}
                    out.write(json.dumps(rec) + "\n")
                    ok_n, bad_n = (ok_n + 1, bad_n) if rec["ok"] else (ok_n, bad_n + 1)
            out.flush()
            n = start + len(chunk)
            rate = n / max(time.time() - started, 1e-9)
            print(f"  {n}/{len(todo)} sent, {ok_n} ok, {bad_n} failed, {rate:.2f} plots/s, about {(len(todo) - n) / max(rate, 1e-9) / 60:.0f} min left", file=sys.stderr)
            if a.pause:
                time.sleep(a.pause)

    total, good = write_csv(jsonl_path, csv_path, keep)
    print(f"done: {good} of {total} plots ok. Wrote {csv_path} and {jsonl_path}", file=sys.stderr)
    if good < total:
        print("Some plots failed. Run the same command with --resume to try them again.", file=sys.stderr)


if __name__ == "__main__":
    main()

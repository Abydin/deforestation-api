"""Downloadable reports for one check or a batch: a versioned JSON document and a printable HTML page.

The HTML has no external dependency (no scripts, fonts, images or network calls) and its stylesheet has a print layout, so
the browser's "Save as PDF" is the PDF export. Every dynamic string is escaped; plot ids come from the user's file.

The server computes the numbers itself. A report is never built from numbers a client sends back, because a report that
carries this service's name must not be forgeable. A short in-memory cache (REPORT_CACHE_TTL_S) lets "Download report" reuse
the check that was just run instead of running it twice.
"""
import copy
import hashlib
import html
import json
import os
import threading
import time
from datetime import datetime, timezone

from . import forest_typology, hansen, jrc, natural_forest

REPORT_VERSION = "1.0"
CACHE_TTL_S = float(os.environ.get("REPORT_CACHE_TTL_S", "600"))
CACHE_MAX = 32

EUDR_NOTE = (
    "This report is not sufficient on its own for EU Deforestation Regulation (EUDR) due diligence. EUDR uses the FAO forest "
    "definition and the EU JRC 2020 forest map, and needs supply-chain evidence, legality and geolocation records that satellite "
    "tree cover data cannot provide. Use it as one input to a due diligence process, not as a conclusion."
)

CAVEATS = (
    "Hansen/UMD measures tree cover loss, not legal deforestation. Plantation harvest, fire and natural disturbance count as loss, and tree cover gain after 2000 is ignored.",
    "Forest here means canopy of at least min_canopy percent in 2000. Results change a lot with that threshold, and Hansen is weak in dry savanna, tree crops and agroforestry.",
    "The newest loss year is partial evidence. Loss is annual, so it says nothing about what happened this month.",
    "ESA WorldCover 2020 is an optional comparison, not ground truth. When the two datasets disagree, look at the plot before relying on either number.",
    "The EU JRC Global Forest Cover 2020 map (the EUDR reference map) is a risk reference, not legal proof. It overestimates forest in smallholder oil palm, cocoa agroforestry and coffee, can confuse plantations with forest, and may miss recently burned or clear-cut forest. Absence of forest on it does not mean a plot is compliant.",
    "The Natural Forests of the World 2020 map (Google DeepMind and WRI) is a model-based probability map for 2020, not legal proof and not an EUDR forest definition. Accuracy varies by region, shaded tree crops such as cocoa agroforestry and smallholder mosaics can be hard to tell from natural forest, and Hansen forest that it does not call natural forest is a prompt to look at the plot, not a finding of plantation. Its licence terms are unresolved, see DATA-LICENCES.md.",
    "The Forest Typology (ForTy) v2 beta annual series (Google DeepMind and WRI) is a BETA. No accuracy statement is published for the series, the licence is unverified at source, planted forest was the weakest class in the 2020 validation, and a change of class between two years is not validated change. It is not legal proof and not an EUDR forest definition.",
    "Forest alerts and fires are hints. Alerts exist for the tropics only; 'unavailable' means unknown, not clean. Absence of an alert or a fire is not proof that nothing happened.",
    "No result in this report means a plot is deforestation-free, compliant or safe.",
)

# Static licence table, mirrored from DATA-LICENCES.md. Versions that depend on the run are added by _datasets().
_DATASETS = (
    {"id": "hansen_gfc", "name": "UMD/Hansen Global Forest Change", "role": "tree cover and tree cover loss",
     "version": f"v1.13, 2000 to {hansen.LATEST_YEAR}, 30 m", "licence": "CC BY 4.0",
     "attribution": "Source: Hansen/UMD/Google/USGS/NASA. Hansen, M. C., et al. 2013. High-Resolution Global Maps of 21st-Century Forest Cover Change. Science 342: 850-53.",
     "url": "https://glad.earthengine.app/view/global-forest-change"},
    {"id": "worldcover", "name": "ESA WorldCover", "role": "2020 tree cover baseline for comparison",
     "version": "2020 v100, 10 m", "licence": "CC BY 4.0",
     "attribution": "© ESA WorldCover project 2020 / Contains modified Copernicus Sentinel data (2020) processed by ESA WorldCover consortium. Zanaga, D., et al., 2021, https://doi.org/10.5281/zenodo.5571936.",
     "url": "https://esa-worldcover.org/en/data-access"},
    {"id": "jrc_gfc2020", "name": "EU JRC Global Forest Cover 2020 (GFC2020)", "role": "EUDR reference forest map, 2020 baseline for comparison",
     "version": "v4, about 9.3 m", "licence": jrc.LICENCE,
     "attribution": jrc.ATTRIBUTION,
     "url": "https://forobs.jrc.ec.europa.eu/GFC"},
    {"id": "natural_forest_2020", "name": "Natural Forests of the World 2020 (Google DeepMind and WRI)", "role": "plantation versus natural forest check, 2020 model estimate",
     "version": "v1.0, 10 m", "licence": "UNRESOLVED, see DATA-LICENCES.md",
     "attribution": natural_forest.ATTRIBUTION,
     "url": "https://github.com/google-deepmind/forest_typology/blob/main/natural_forests/README.md"},
    {"id": "forest_typology", "name": "Forest Typology (ForTy) v2 beta, annual series (Google DeepMind and WRI)", "role": "forest type by year and natural forest classed as plantation, tree crops or other land, BETA",
     "version": "v2 beta, 2017 to 2025, 10 m", "licence": "UNVERIFIED at source, see DATA-LICENCES.md",
     "attribution": f"This dataset is produced by Google. {forest_typology.CITATION}. Forest Typology (ForTy) v2 beta.",
     "url": "https://source.coop/epoch/forest-typology-2020"},
    {"id": "gfw_integrated_alerts", "name": "GFW integrated deforestation alerts", "role": "recent forest alerts (first choice)",
     "version": None, "licence": "CC BY 4.0",
     "attribution": 'Source: "Integrated Deforestation Alerts". UMD/GLAD and WUR, accessed through Global Nature Watch.',
     "url": "https://data-api.globalforestwatch.org/dataset/gfw_integrated_alerts"},
    {"id": "wur_radd_alerts", "name": "RADD forest disturbance alerts", "role": "recent forest alerts (second choice)",
     "version": None, "licence": "CC BY 4.0",
     "attribution": 'Source: "RADD alerts". WUR, accessed through Global Nature Watch. Reiche, J., et al. 2021, https://doi.org/10.1088/1748-9326/abd0a8.',
     "url": "https://data-api.globalforestwatch.org/dataset/wur_radd_alerts"},
    {"id": "firms", "name": "NASA FIRMS VIIRS active fires", "role": "recent fire detections",
     "version": None, "licence": "NASA open data (citation wording not verified, see DATA-LICENCES.md)",
     "attribution": "NASA FIRMS, https://firms.modaps.eosdis.nasa.gov/",
     "url": "https://firms.modaps.eosdis.nasa.gov/"},
    {"id": "opera_dist_alert", "name": "NASA OPERA DIST-ALERT (HLS)", "role": "recent alerts, last resort",
     "version": None, "licence": "NASA Earthdata data use policy (text not verified, see DATA-LICENCES.md)",
     "attribution": "NASA LP DAAC, OPERA DIST-ALERT-HLS V1, https://doi.org/10.5067/SNWG/OPERA_L3_DIST-ALERT-HLS_V1.001. Contains modified Copernicus Sentinel data (2020-2025).",
     "url": "https://doi.org/10.5067/SNWG/OPERA_L3_DIST-ALERT-HLS_V1.001"},
)


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _used_datasets(plots):
    """The datasets that actually contributed to these plots, with the data version each one reported."""
    ver = {d["id"]: d["version"] for d in _DATASETS}
    used = {"hansen_gfc": ver["hansen_gfc"]}
    for p in plots:
        if not p["ok"]:
            continue
        r = p["result"]
        if (r.get("worldcover2020") or {}).get("available"):
            used["worldcover"] = ver["worldcover"]
        if (r.get("jrc_gfc2020") or {}).get("available"):
            used["jrc_gfc2020"] = ver["jrc_gfc2020"]
        if (r.get("natural_forest_2020") or {}).get("available"):
            used["natural_forest_2020"] = ver["natural_forest_2020"]
        ft = r.get("forest_typology") or {}
        if ft.get("available"):
            used["forest_typology"] = f"{ver['forest_typology']}, years {', '.join(str(y) for y in ft['years']['years'])}"
        ra = r.get("recent_activity") or {}
        al = ra.get("alerts") or {}
        if al.get("available") and al.get("source") in ("gfw_integrated_alerts", "wur_radd_alerts"):
            used[al["source"]] = f"{al['dataset_version']}, content date {al['dataset_content_date']}"
        if al.get("available") and al.get("source") == "opera_dist_alert":
            used["opera_dist_alert"] = "V1, 30 m"
        if (ra.get("fires") or {}).get("available"):
            used["firms"] = ra["fires"]["source"]
    out = []
    for d in _DATASETS:
        if d["id"] in used:
            out.append({**d, "version": used[d["id"]]})
    return out


def _geometry_facts(geom):
    from shapely.geometry import shape

    if not geom:
        return None
    try:
        g = shape(geom)
    except Exception:  # noqa: BLE001
        return None
    minx, miny, maxx, maxy = g.bounds
    c = g.centroid
    polys = list(g.geoms) if g.geom_type == "MultiPolygon" else [g]
    n = sum(len(p.exterior.coords) for p in polys) if g.geom_type in ("Polygon", "MultiPolygon") else 0
    return {"type": g.geom_type, "vertices": n, "bbox": [round(v, 6) for v in (minx, miny, maxx, maxy)], "centroid": [round(c.x, 6), round(c.y, 6)]}


def build(kind, request, plots, method, summary=None, summary_text=None, computed_at=None):
    """The versioned report document. `plots` are batch-style rows: {id, ok, geometry, input, result | error}."""
    rows = []
    for p in plots:
        row = {k: p[k] for k in ("id", "ok", "geometry", "input") if k in p}
        row["geometry_facts"] = _geometry_facts(p.get("geometry"))
        if p["ok"]:
            r = p["result"]
            row["result"] = r
            row["flags"] = {"loss_detected": r["loss_ha_between"] > 0, "datasets_disagree": r.get("datasets_disagree")}
        else:
            row["error"] = p["error"]
        rows.append(row)
    return {
        "report_version": REPORT_VERSION,
        "kind": kind,
        "generated_at": _now(),
        "analysis_computed_at": computed_at or _now(),
        "generator": {"name": "deforestation-api", "licence": "AGPL-3.0-only", "source": "https://github.com/Abydin/deforestation-api"},
        "request": request,
        "summary": summary,
        "summary_text": summary_text,
        "plots": rows,
        "data_used": _used_datasets(plots),
        "method": method,
        "disagreement_rule": method.get("disagreement_rule"),
        "caveats": list(CAVEATS),
        "eudr_note": EUDR_NOTE,
        "json_schema_note": "report_version changes only when a field is removed or changes meaning; new fields can appear in any version.",
    }


# ---- short-lived cache so a report button does not run the check twice ----

_cache = {}
_cache_lock = threading.Lock()


def cache_key(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


TRANSIENT_ERROR_CODES = ("server_busy", "too_many_concurrent", "timeout", "http_error")


def has_transient_failure(plots):
    """True when a plot failed for a reason that says nothing about the plot (busy server, timeout, unexpected error)."""
    return any(not p.get("ok") and (p.get("error") or {}).get("code") in TRANSIENT_ERROR_CODES for p in plots)


def cache_get(key, now=None):
    now = time.monotonic() if now is None else now
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL_S:
            return copy.deepcopy(hit[1])
        _cache.pop(key, None)
    return None


def cache_put(key, value, now=None):
    now = time.monotonic() if now is None else now
    with _cache_lock:
        if len(_cache) >= CACHE_MAX:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[: len(_cache) - CACHE_MAX + 1]:
                del _cache[k]
        _cache[key] = (now, copy.deepcopy(value))


def cache_clear():
    with _cache_lock:
        _cache.clear()


# ---- HTML ----

_CSS = """
body{font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;color:#1d2b24;margin:0;background:#f6f8f6}
main{max-width:900px;margin:0 auto;padding:24px 28px;background:#fff}
h1{font-size:24px;margin:0 0 2px}h2{font-size:17px;margin:26px 0 6px;border-bottom:1px solid #d7ded9;padding-bottom:3px}h3{font-size:15px;margin:16px 0 4px}
.meta,.note{color:#5b6b62;font-size:12.5px}table{border-collapse:collapse;width:100%;margin:6px 0}
th,td{text-align:left;padding:4px 8px 4px 0;border-bottom:1px solid #e3e8e5;vertical-align:top}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.box{border:1px solid #d7ded9;border-radius:6px;padding:8px 12px;margin:10px 0;background:#f6f8f6}
.warn{border-color:#8a3b12;background:#fbf1ea}.warn b{color:#8a3b12}.eudr{border:2px solid #1d2b24;background:#fff}
.bar{display:inline-block;height:9px;background:#1f6b45;vertical-align:middle}.plot{page-break-inside:avoid;margin-top:18px}
pre{white-space:pre-wrap;word-break:break-all;font:11px/1.3 ui-monospace,Menlo,monospace;background:#f6f8f6;padding:6px;border-radius:4px}
.fail{color:#8a3b12}.noprint{margin:0 0 14px}button{font:inherit;padding:6px 12px}
@media print{body{background:#fff}main{padding:0;max-width:none}.noprint{display:none}h2{page-break-after:avoid}a{color:inherit;text-decoration:none}}
"""


def _e(v):
    return html.escape("" if v is None else str(v), quote=True)


def _n(v, digits=2):
    return "-" if v is None else f"{v:,.{digits}f}"


def _rows(pairs, text=False):
    cls = "" if text else " class='n'"
    return "<table>" + "".join(f"<tr><th>{_e(k)}</th><td{cls}>{_e(v)}</td></tr>" for k, v in pairs) + "</table>"


def _recent_html(ra):
    if not ra or not ra.get("requested"):
        return "<p class='note'>Recent alerts and fires were not requested for this report.</p>"
    out = [f"<p class='note'>Checked {_e(ra.get('as_of') or 'unknown')} (UTC). {_e(ra.get('note'))}</p>"]
    al = ra.get("alerts") or {}
    if al.get("available") and al.get("source") != "opera_dist_alert":
        out.append(_rows([
            ("Alert source", al.get("source_label") or al.get("source")),
            ("Dataset version (content date)", f"{al.get('dataset_version')} ({al.get('dataset_content_date')})"),
            ("Window", f"{al.get('window_start')} to {al.get('window_end')}"),
            ("Alert area in window (ha)", _n(al.get("alert_ha_in_window"))),
            ("of which high confidence (ha)", _n(al.get("alert_ha_high_confidence_in_window"))),
            ("Freshest alert date in plot", al.get("freshest_alert_date") or "none seen"),
            ("Newest alert around the plot (about 150 km)", al.get("area_freshest_alert_date") or "none"),
        ]))
    elif al.get("available"):
        d = ra.get("dist_alert") or {}
        out.append(_rows([("Alert source", "NASA OPERA DIST-ALERT (last resort, unverified)"), ("Window", f"{d.get('window_start')} to {d.get('window_end')}"),
                          ("Alert area in window (ha)", _n(d.get("alert_ha_in_window"))), ("Freshest alert date", d.get("latest_alert_date") or "none seen")]))
    else:
        out.append(f"<p>No forest alert source returned data for this plot, so near real time alert status is <b>unknown</b> (that is not the same as no clearing). {_e(al.get('reason'))}</p>")
    f = ra.get("fires") or {}
    if f.get("available"):
        out.append(_rows([("Active fire source", f.get("source")), ("Window", f"{f.get('window_start')} to {f.get('window_end')}"),
                          ("Fire detections in plot", f.get("count")), ("Freshest detection date", f.get("latest_detection_date") or "none in this window")]))
    elif f:
        out.append(f"<p>Active fire data was not available ({_e(f.get('reason'))}), so fire status is <b>unknown</b>.</p>")
    return "".join(out)


def _forest_typology_html(ft):
    """The forest_typology block as printable HTML. Every string that comes from the data is escaped."""
    yrs = sorted(ft["area_ha_by_year"])
    labels = {"primary_forest": "Primary forest", "naturally_regenerating_forest": "Naturally regenerating forest", "planted_forest": "Planted forest",
              "plantation_forest": "Plantation forest", "tree_crops_agroforestry": "Tree crops and agroforestry", "other_land": "Other land",
              "uncertain": "Uncertain (no class reached 0.5)", "no_data": "No data"}
    head = "<tr><th>Class (ha)</th>" + "".join(f"<th class='n'>{_e(y)}</th>" for y in yrs) + "</tr>"
    rows = "".join(
        f"<tr><td>{_e(label)}</td>" + "".join(f"<td class='n'>{_n(ft['area_ha_by_year'][y].get(k))}</td>" for y in yrs) + "</tr>" for k, label in labels.items())
    out = [
        "<h3>Forest Typology (ForTy) v2 beta: forest type by year (BETA, change not validated)</h3>",
        f"<table>{head}{rows}</table>",
    ]
    tr = ft.get("transition")
    yy = ft.get("years") or {}
    if tr:
        to, back = tr["natural_forest_to_ha"], tr["regrowth_to_natural_forest_from_ha"]
        out.append(_rows([
            (f"Natural forest in {yy.get('from_year_used')} (ha)", _n(tr["natural_forest_ha_at_from_year"])),
            (f"of which still natural forest in {yy.get('to_year_used')} (ha)", _n(tr["natural_forest_stayed_ha"])),
            ("now planted forest (ha)", _n(to["planted_forest"])), ("now plantation forest (ha)", _n(to["plantation_forest"])),
            ("now tree crops and agroforestry (ha)", _n(to["tree_crops_agroforestry"])), ("now other land (ha)", _n(to["other_land"])),
            ("now uncertain (ha)", _n(to["uncertain"])), ("now no data (ha)", _n(to["no_data"])),
            ("Natural forest classed as planted, plantation or tree crops (ha)", _n(tr["natural_forest_to_planted_plantation_or_tree_crops_ha"])),
            (f"Regrowth: not natural forest in {yy.get('from_year_used')}, natural forest in {yy.get('to_year_used')} (ha)", _n(tr["regrowth_to_natural_forest_ha"])),
        ]))
    else:
        out.append(f"<p class='note'>{_e(ft.get('transition_note') or 'No transition was computed.')}</p>")
    ov = ft.get("hansen_overlap")
    if ov:
        out.append("<p class='note'>Against Hansen at the baseline year:</p>" + _rows([
            ("Typology natural forest (ha)", _n(ov["natural_forest_ha"])), ("Hansen forest (ha)", _n(ov["hansen_forest_ha"])),
            ("Hansen forest that is natural forest (ha)", _n(ov["both_forest_ha"])),
            ("Hansen forest not natural forest (ha)", _n(ov["hansen_forest_not_natural_ha"])),
            ("Hansen forest where the map has no data (ha)", _n(ov["hansen_forest_no_data_ha"])),
            ("Hansen loss after the baseline year on natural forest (ha)", _n(ov["loss_ha_after_year_on_natural_forest"])),
            ("Hansen loss after the baseline year outside natural forest (ha)", _n(ov["loss_ha_after_year_outside_natural_forest"])),
        ]))
    n = ft.get("note") or {}
    out.append(f"<div class='box warn'><b>Beta, change not validated.</b> {_e(n.get('known_issues'))} {_e(n.get('not_legal_proof'))}</div>")
    out.append(f"<p class='note'>{_e(ft.get('years_note') or '')} {_e(ft.get('attribution'))}</p>")
    if ft.get("decimated_read"):
        out.append("<p class='note'>This plot was large, so the map was read from overviews and the class edges and the split are approximate.</p>")
    return "".join(out)


def _plot_html(p, request):
    head = f"<div class='plot'><h3>Plot: {_e(p['id'])}</h3>"
    facts = p.get("geometry_facts")
    geo = ""
    if facts:
        geo = _rows([
            ("Geometry", f"{facts['type']}, {facts['vertices']} vertices"),
            ("Bounding box (min lon, min lat, max lon, max lat)", ", ".join(str(v) for v in facts["bbox"])),
            ("Centroid (lon, lat)", ", ".join(str(v) for v in facts["centroid"])),
        ])
    if p.get("input"):
        i = p["input"]
        geo += f"<p class='note'>Made from the point {_e(i['lat'])}, {_e(i['lon'])} as a {_e(i['shape'])} of {_e(i['radius_m'])} m.</p>"
    gj = json.dumps(p["geometry"], separators=(",", ":")) if p.get("geometry") else ""
    geo += f"<details open><summary class='note'>Plot geometry (GeoJSON, lon/lat)</summary><pre>{_e(gj[:3000])}{'... (cut here, the full geometry is in the JSON report)' if len(gj) > 3000 else ''}</pre></details>" if gj else ""
    if not p["ok"]:
        e = p["error"]
        return head + geo + f"<div class='box warn'><b class='fail'>This plot could not be checked.</b> {_e(e['code'])}: {_e(e['message'])}. {_e(e.get('hint'))}</div></div>"
    r = p["result"]
    body = [
        f"<p>{_e(r.get('summary'))}</p>",
        f"<h3>Results, {_e(r['from_year'])} to {_e(r['to_year'])} (forest = canopy of {_e(r['min_canopy'])} percent or more in 2000)</h3>",
        _rows([
            ("Plot area (ha)", _n(r["area_ha"])), ("Forest in 2000 (ha)", _n(r["forest_ha_2000"])),
            (f"Forest at {r['from_year']} (ha)", _n(r["forest_ha_at_from_year"])),
            (f"Tree cover loss {r['from_year'] + 1} to {r['to_year']} (ha)", _n(r["loss_ha_between"])),
        ]),
    ]
    by = r.get("loss_ha_by_year") or {}
    if by:
        top = max(by.values()) or 1
        body.append(f"<p class='note'>Loss by year, every year Hansen records in this plot. The headline figure above counts only {r['from_year'] + 1} to {r['to_year']}.</p><table><tr><th>Year</th><th class='n'>ha</th><th></th></tr>" + "".join(
            f"<tr><td>{_e(y)}</td><td class='n'>{_n(v, 3)}</td><td><span class='bar' style='width:{max(1, int(160 * v / top))}px'></span></td></tr>" for y, v in sorted(by.items())) + "</table>")
    else:
        body.append("<p class='note'>No tree cover loss was detected in this plot in these years.</p>")
    if r.get("datasets_disagree"):
        body.append(f"<div class='box warn'><b>Datasets disagree.</b> {_e(r.get('disagreement_note'))}</div>")
    wc = r.get("worldcover2020")
    if wc and wc.get("available"):
        body.append("<h3>ESA WorldCover 2020 comparison</h3>" + _rows([
            ("WorldCover forest 2020 (ha)", _n(wc["worldcover_forest_ha_2020"])), ("Hansen forest 2020 (ha)", _n(wc["hansen_forest_ha_2020"])),
            ("Both agree forest (ha)", _n(wc["both_forest_ha_2020"])),
            ("Hansen loss after 2020 inside WorldCover forest (ha)", _n(wc["loss_ha_after_2020_in_worldcover_forest"])),
            ("Hansen loss after 2020 outside WorldCover forest (ha)", _n(wc["loss_ha_after_2020_outside_worldcover_forest"])),
        ]))
        if r.get("datasets_disagree") is False:
            body.append("<p class='note'>The two datasets agree within the warning threshold, which does not make either one ground truth.</p>")
    elif wc:
        body.append(f"<h3>ESA WorldCover 2020 comparison</h3><p class='note'>Not available: {_e(wc.get('reason'))}. There is no second dataset to compare with.</p>")
    j = r.get("jrc_gfc2020")
    if j and j.get("available"):
        body.append("<h3>EU JRC Global Forest Cover 2020 comparison (EUDR reference map)</h3>" + _rows([
            ("JRC forest 2020 (ha)", _n(j["jrc_forest_ha_2020"])), ("Hansen forest 2020 (ha)", _n(j["hansen_forest_ha_2020"])),
            ("Both agree forest (ha)", _n(j["both_forest_ha_2020"])), ("Hansen only (ha)", _n(j["hansen_only_forest_ha_2020"])),
            ("JRC only (ha)", _n(j["jrc_only_forest_ha_2020"])),
            ("Hansen loss after 2020 on JRC forest (ha)", _n(j["loss_ha_after_2020_on_jrc_forest"])),
            ("Hansen loss after 2020 outside JRC forest (ha)", _n(j["loss_ha_after_2020_outside_jrc_forest"])),
        ]))
        if j.get("datasets_disagree"):
            body.append(f"<div class='box warn'><b>Hansen and the JRC map disagree.</b> {_e(j.get('disagreement_note'))}</div>")
        n = j.get("note") or {}
        body.append(f"<p class='note'>{_e(n.get('known_issues'))} {_e(n.get('not_legal_proof'))} {_e(j.get('attribution'))}</p>")
        if j.get("decimated_read"):
            body.append("<p class='note'>This plot was large, so the JRC map was read with area averaging and the pixel-level split is approximate.</p>")
    elif j:
        body.append(f"<h3>EU JRC Global Forest Cover 2020 comparison</h3><p class='note'>Not available: {_e(j.get('reason'))}. There is no EUDR reference map result for this plot.</p>")
    nf = r.get("natural_forest_2020")
    if nf and nf.get("available"):
        pct = nf.get("hansen_forest_not_natural_pct")
        body.append("<h3>Natural Forests of the World 2020 (plantation versus natural forest check)</h3>" + _rows([
            ("Natural forest 2020 (ha)", _n(nf["natural_forest_ha_2020"])), ("Hansen forest 2020 (ha)", _n(nf["hansen_forest_ha_2020"])),
            ("Hansen forest that is natural forest (ha)", _n(nf["both_forest_ha_2020"])),
            ("Hansen forest not natural forest, possible plantation, tree crop or other use (ha)", _n(nf["hansen_forest_not_natural_ha_2020"])),
            ("Share of Hansen forest not natural forest (percent)", "unknown" if pct is None else _n(pct)),
            ("Hansen forest where the map has no data (ha)", _n(nf["hansen_forest_no_data_ha_2020"])),
            ("Natural forest where Hansen sees no forest (ha)", _n(nf["natural_only_forest_ha_2020"])),
            ("Hansen loss after 2020 on natural forest (ha)", _n(nf["loss_ha_after_2020_on_natural_forest"])),
            ("Hansen loss after 2020 outside natural forest (ha)", _n(nf["loss_ha_after_2020_outside_natural_forest"])),
            ("Probability threshold for natural forest", nf.get("threshold")),
        ]))
        n = nf.get("note") or {}
        body.append(f"<p class='note'>{_e(n.get('known_issues'))} {_e(n.get('not_legal_proof'))} {_e(nf.get('attribution'))}</p>")
        if nf.get("decimated_read"):
            body.append("<p class='note'>This plot was large, so the Natural Forests map was read with area averaging and the pixel-level split is approximate.</p>")
    elif nf:
        body.append(f"<h3>Natural Forests of the World 2020 check</h3><p class='note'>Not available: {_e(nf.get('reason'))}. There is no plantation versus natural forest result for this plot.</p>")
    ft = r.get("forest_typology")
    if ft and ft.get("available"):
        body.append(_forest_typology_html(ft))
    elif ft:
        body.append(f"<h3>Forest Typology (ForTy) v2 beta</h3><p class='note'>Not available: {_e(ft.get('reason'))}. There is no forest type by year result for this plot.</p>")
    body.append("<h3>Recent activity (near real time)</h3>" + _recent_html(r.get("recent_activity")))
    return head + geo + "".join(body) + "</div>"


def render_html(rep):
    """The printable page. `rep` is a build() document. No scripts, no external resources."""
    req = rep["request"]
    kind = "Batch of plots" if rep["kind"] == "batch" else "Single plot"
    parts = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<meta http-equiv='Content-Security-Policy' content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:\">"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Tree cover loss report ({_e(rep['generated_at'])})</title><style>{_CSS}</style></head><body><main>",
        "<p class='noprint note'>To save a PDF, use your browser's Print command and choose Save as PDF.</p>",
        f"<h1>Tree cover loss report</h1><p class='meta'>{_e(kind)} · generated {_e(rep['generated_at'])} · analysis run {_e(rep['analysis_computed_at'])} · report format v{_e(rep['report_version'])}</p>",
        f"<div class='box eudr'><b>Not sufficient alone for EUDR.</b> {_e(rep['eudr_note'])}</div>",
        "<h2>What was asked</h2>" + _rows([
            ("Years", f"loss after {req['from_year']} up to {req['to_year']}"), ("Canopy threshold (percent in 2000)", req["min_canopy"]),
            ("WorldCover baseline", req.get("baseline") or "worldcover2020 (default)"),
            ("EU JRC GFC2020 baseline", "on" if req.get("jrc_baseline", True) else "off"),
            ("Natural Forests of the World 2020 check", "on" if req.get("natural_forest_baseline", True) else "off"),
            ("Forest Typology v2 beta check", "on" if req.get("forest_typology_baseline", True) else "off"), ("Recent alerts and fires", "requested" if req.get("recent_activity") else "not requested"),
        ]),
    ]
    if rep.get("summary"):
        s = rep["summary"]
        parts.append("<h2>Combined result</h2>" + _rows([
            ("Plots submitted", s["plots_submitted"]), ("Plots checked", s["plots_checked"]), ("Plots that failed", s["plots_failed"]),
            ("Plots with tree cover loss", s["plots_with_loss"]), ("Plots where the datasets disagree", s["plots_datasets_disagree"]),
            ("Total tree cover loss (ha)", _n(s["total_loss_ha"])), ("Area checked (ha)", _n(s["total_area_ha"])),
        ]) + f"<p>{_e(rep.get('summary_text'))}</p><p class='note'>{_e(s['note'])}</p>")
        if s["plots_datasets_disagree"]:
            parts.append(f"<div class='box warn'><b>Datasets disagree in {_e(s['plots_datasets_disagree'])} plot(s).</b> {_e(rep.get('disagreement_rule'))}</div>")
    parts.append("<h2>Plots</h2>")
    parts.extend(_plot_html(p, req) for p in rep["plots"])
    parts.append("<h2>Data used, versions and licences</h2><table><tr><th>Dataset</th><th>Version</th><th>Licence</th></tr>" + "".join(
        f"<tr><td><b>{_e(d['name'])}</b><br><span class='note'>{_e(d['role'])}</span></td><td>{_e(d['version'])}</td><td>{_e(d['licence'])}</td></tr>"
        f"<tr><td colspan='3' class='note'>{_e(d['attribution'])} {_e(d['url'])}</td></tr>" for d in rep["data_used"]) + "</table>"
        "<p class='note'>Changes made here: pixel counts converted to hectares inside the plot and a canopy threshold; alert pixels decoded to dates and counted. Full licence notes, including what could not be verified: DATA-LICENCES.md in the repository.</p>")
    m = rep["method"]
    parts.append("<h2>Method</h2>" + _rows([("Tree cover loss dataset", m["dataset"]), ("Measures", m["measures"]), ("Forest definition", m["forest_definition"]),
                                            ("Not for", m["not_for"]), ("Disagreement rule", m["disagreement_rule"]),
                                            ("JRC disagreement rule", m.get("jrc_disagreement_rule") or ""),
                                            ("Natural forest check", m.get("natural_forest") or ""), ("Forest typology check", m.get("forest_typology") or "")], text=True))
    parts.append("<h2>Caveats</h2><ul>" + "".join(f"<li>{_e(c)}</li>" for c in rep["caveats"]) + "</ul>")
    parts.append("<p class='note'>Generated by deforestation-api (AGPL-3.0, source: https://github.com/Abydin/deforestation-api). Hansen is tree cover loss, not legal deforestation; alerts are hints.</p></main></body></html>")
    return "".join(parts)

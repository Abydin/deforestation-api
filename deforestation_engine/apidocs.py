"""The human-readable API docs page served at /api-docs.

It is rendered per request, never stored, so it cannot drift from the code:
- request field tables come from the Pydantic models' JSON schema (name, type, required, default, limits, description);
- limits come from config, limits, batch, hansen, nasa and forest_typology, the modules that own them;
- the error table comes from errors.ERROR_CODES (ERROR_EXAMPLES here only adds a status and an example message per code);
- the example request is discovery.CHECK_EXAMPLE_REQUEST, the example response is the one already in the OpenAPI document.
Response field tables are written by hand below; tests/test_api_docs.py checks every documented field against a real response or the code.

Safe by construction: every value goes through html.escape, the page has no inline script or style, and it loads one same-origin
stylesheet (web/api-docs.css) and one same-origin script (web/api-docs.js, copy buttons and a run button, nothing else).
"""
import json
import pprint
import re
from html import escape

from . import batch, config, discovery, forest_typology, hansen, limits, nasa, natural_forest, optiondocs, recent, seo, worldcover
from .errors import ERROR_CODES, INTERNAL_MESSAGE, TIMEOUT_MESSAGE

REPO = "https://github.com/Abydin/deforestation-api"
FALLBACK_BASE = "http://localhost:8000"
SECOND_POLYGON = [[-62.78, -10.20], [-62.77, -10.20], [-62.77, -10.19], [-62.78, -10.19], [-62.78, -10.20]]

# code -> (HTTP status, an example message with {placeholders}, what usually went wrong). The hint is ERROR_CODES (the code's own).
ERROR_EXAMPLES = {
    "invalid_input": (422, "geometry: Field required", "A required field is missing, a field has the wrong type or is out of range, or you sent both geojson and csv (send exactly one)."),
    "invalid_geometry": (422, "geometry is empty or self-intersecting", "The shape is not a Polygon or MultiPolygon, is empty, or its edges cross each other."),
    "area_too_large": (422, "polygon bounding box is larger than {side} degrees; split it", "The plot is wider or taller than this server allows (one degree is about 110 km)."),
    "out_of_coverage": (422, "coordinates must be lon -180..180, lat -60..80 (Hansen coverage)", "A coordinate is outside the data coverage, often because latitude and longitude are swapped."),
    "invalid_years": (422, "need 2000 <= from_year < to_year <= {latest}", "from_year is not before to_year, or a year is outside the supported range."),
    "invalid_baseline": (422, "baseline worldcover2020 needs to_year > 2020", "You asked for the WorldCover 2020 baseline but to_year is 2020 or earlier."),
    "too_many_plots": (422, "{plots_over} plots sent; the limit is {plots} per request", "A batch or report holds more plots than one request may carry."),
    "payload_too_large": (413, "request body is larger than {body} bytes; send fewer or smaller plots", "The request body is bigger than this server accepts (public mode only)."),
    "rate_limited": (429, "rate limit exceeded, slow down", "You sent more requests in a minute than this server allows (a batch counts one request per plot)."),
    "invalid_api_key": (401, "the API key is missing, unknown or revoked", "You sent an X-API-Key or Authorization: Bearer header that is not a live key. Fix it, or drop the header to use the free anonymous limits."),
    "credits_exhausted": (402, "this API key has no credits left", "The key has fewer credits than the request needs. The body also carries credits_remaining and buy_url (null when this server sells no credits)."),
    "billing_not_configured": (503, "billing is not configured on this server", "This server does not sell credits (or is not set up to yet). Only the billing endpoints answer this."),
    "payment_failed": (502, "the payment provider could not be reached, try again", "Starting or confirming a payment with the payment provider failed. Nothing was added to your credits."),
    "server_busy": (503, "server is busy, retry shortly", "Every analysis slot is taken right now. Nothing is wrong with your request."),
    "disabled_in_public_mode": (403, "{shared_reason}", "This feature is switched off on this public server. Your request was fine."),
    "too_many_concurrent": (429, "too many of your checks are running at once (at most {inflight} per client); wait for one to finish and retry", "You started more checks at the same time than one client may run."),
    "timeout": (504, TIMEOUT_MESSAGE, "A satellite data source was slow to answer, so the check did not finish. It is usually temporary and not caused by the plot: try again, the repeat is usually much faster. Retry-After is set."),
    "upstream_unavailable": (502, "a data provider did not answer", "A satellite data provider was down or refused the request. The wording varies by provider."),
    "credentials_missing": (503, "FIRMS_MAP_KEY is not configured on the server", "The server operator has not set the key this feature needs. You cannot fix it from the request."),
    "not_found": (404, "Not Found", "The path does not exist. Check the spelling against the endpoint list."),
    "internal_error": (500, INTERNAL_MESSAGE, "A fault on the server, not in your request. The reply is always this JSON shape, never plain text. Try again; if it keeps happening, report it with the request body."),
    "http_error": (405, "Method Not Allowed", "Any other HTTP error. For example GET on a POST endpoint answers 405 with an Allow: POST header. Read the message."),
}

CHECK_FIELDS = [
    ("summary", "string", "A short paragraph that is safe to quote. It states only what the data measured and always ends with the due-diligence caveat."),
    ("from_year", "integer", "The baseline year you asked for (echo)."),
    ("to_year", "integer", "The end year you asked for (echo)."),
    ("min_canopy", "integer", "The canopy percent that counted as forest (echo)."),
    ("area_ha", "number", "Area of your polygon in hectares."),
    ("sub_pixel_plot", "boolean", "Present and true only when the plot is smaller than one 30 m pixel. Then forest and loss come from the pixel(s) the plot touches (or holds its centre), scaled to the plot's own area, so treat them as a rough indication. Absent for ordinary plots."),
    ("forest_ha_2000", "number", "Hectares inside the polygon with at least min_canopy percent tree canopy in the year 2000."),
    ("forest_ha_at_from_year", "number", "That forest minus the loss up to and including from_year: the forest left at your baseline."),
    ("loss_ha_between", "number", "Hectares of tree cover loss after from_year, up to and including to_year. 0 means none was detected, not that none happened."),
    ("loss_ha_by_year", "object", "Year (as a string) to hectares lost that year. Years with no loss are left out. The newest year is partial evidence."),
    ("imagery", "object", "A suggestion for a before and after satellite view of the plot, from NASA GIBS only. Nothing is fetched, rendered or stored by the API. Left out of /v1/check-batch and /v1/report."),
    ("imagery.before", "object", "For from_year. available true with layer_id, layer, name, resolution_m (30), max_native_zoom, url_template (a GIBS tile URL with a {date} placeholder), attribution, suggested_date, season, coverage_start, date_is_newest_available and search_days. available false with a reason when the year has no 30 m imagery."),
    ("imagery.after", "object", "The same for to_year. When this year's dry season has not happened yet, suggested_date is the newest date GIBS can have and date_is_newest_available is true."),
    ("imagery.years", "array", "Every year with 30 m coverage for this plot, oldest first: year, layer_id, suggested_date (same dry-season rule as before and after) and date_is_newest_available. Years without coverage are left out. The web page uses it for its year dropdown and slider, for the year dropdown of each before and after side, and for its compare 2 to 4 years side by side panel."),
    ("imagery.layers", "object", "The layers that imagery.years refers to, by layer_id, each with its tile URL template, attribution, max_native_zoom and coverage_start. URLs are given once here, never per year."),
    ("imagery.search_days", "integer", "How many days either side of a suggested date a client should look for a day that has a tile."),
    ("imagery.suggested_date", "string", "Inside the local dry or leaf-on season, from the latitude of the plot centre. Only a starting point: a layer has data on some days only (look up to search_days either side), and single-day images can be cloudy."),
    ("imagery.season_rule", "string", "Which season rule applied, for example 23.5 S to 0 means 1 August. The full rule is in imagery.rule."),
    ("imagery.note", "string", "The honest limits: clouds, 30 m, and that tree cover loss is measured from Hansen, not from these images."),
    ("datasets_disagree", "boolean or null", "true when Hansen and WorldCover forest at 2020 differ by more than the disagreement rule. null when the WorldCover comparison was not run or not available."),
    ("disagreement_note", "string or null", "The reason in plain words when datasets_disagree is true, otherwise null."),
    ("worldcover2020", "object", "ESA WorldCover 2020 comparison. Absent when you sent baseline none."),
    ("worldcover2020.available", "boolean", "false when the comparison was skipped or the data could not be read; then reason says why and the Hansen numbers are unaffected."),
    ("worldcover2020.worldcover_forest_ha_2020", "number", "Hectares WorldCover calls tree cover in 2020 (only when available)."),
    ("worldcover2020.hansen_forest_ha_2020", "number", "Hectares Hansen calls forest at 2020, for comparison (only when available)."),
    ("worldcover2020.loss_ha_after_2020_in_worldcover_forest", "number", "Hansen loss after 2020 on pixels WorldCover calls forest (only when available)."),
    ("worldcover2020.loss_ha_after_2020_outside_worldcover_forest", "number", "Hansen loss after 2020 on pixels WorldCover does not call forest (only when available)."),
    ("worldcover2020.reason", "string", "Why available is false."),
    ("jrc_gfc2020", "object", "EU JRC Global Forest Cover 2020 (the EUDR reference map) comparison. Absent when you sent jrc_baseline false."),
    ("jrc_gfc2020.available", "boolean", "false when skipped (to_year not after 2020) or unreadable; reason says why."),
    ("jrc_gfc2020.jrc_forest_ha_2020", "number", "Hectares the JRC map calls forest (only when available)."),
    ("jrc_gfc2020.loss_ha_after_2020_on_jrc_forest", "number", "Hansen loss after 2020 on JRC forest: the main EUDR-style signal, still not legal proof (only when available)."),
    ("jrc_gfc2020.loss_ha_after_2020_outside_jrc_forest", "number", "Hansen loss after 2020 outside JRC forest (only when available)."),
    ("jrc_gfc2020.datasets_disagree", "boolean", "Its own disagreement flag, same rule against the JRC map. It never changes the top-level flag."),
    ("jrc_gfc2020.reason", "string", "Why available is false."),
    ("natural_forest_2020", "object", "Natural Forests of the World 2020 plantation-versus-natural check. Absent when you sent natural_forest_baseline false."),
    ("natural_forest_2020.available", "boolean", "false when skipped, switched off by the operator, or off in public mode unless the operator opted in (PUBLIC_ALLOW_NATURAL_FOREST); reason says which."),
    ("natural_forest_2020.natural_forest_ha_2020", "number", "Hectares the model calls natural forest at the fixed 0.52 probability threshold (only when available)."),
    ("natural_forest_2020.hansen_forest_not_natural_ha_2020", "number", "Hansen forest the model does not call natural: possible plantation, tree crop, other use, or a model miss (only when available)."),
    ("natural_forest_2020.loss_ha_after_2020_on_natural_forest", "number", "Hansen loss after 2020 on natural forest (only when available)."),
    ("natural_forest_2020.reason", "string", "Why available is false."),
    ("forest_typology", "object", "Forest Typology v2 BETA annual check. Absent when you sent forest_typology_baseline false."),
    ("forest_typology.available", "boolean", "false when switched off (in public mode unless the operator opted in with PUBLIC_ALLOW_FOREST_TYPOLOGY) or unreadable; reason says why."),
    ("forest_typology.beta", "boolean", "Always true: no accuracy statement exists for the annual series."),
    ("forest_typology.change_validated", "boolean", "Always false: a class change between two years is a hint, not validated change."),
    ("forest_typology.years", "object", "Which typology years were requested, which were actually read (clamped into 2017 to 2025) and whether clamping happened."),
    ("forest_typology.transition", "object or null", "Natural forest that became planted, plantation, tree crops or other land between the two years, and regrowth the other way. null when both years clamp to the same year."),
    ("recent_activity", "object", "Forest alerts and active fires. Always present; check available before reading it."),
    ("recent_activity.requested", "boolean", "false when you sent recent_activity false."),
    ("recent_activity.available", "boolean", "false when not requested, when every alert and fire source is off on this server (public mode), or when the lookup failed. Not available is NOT the same as nothing found."),
    ("recent_activity.reason", "string", "Why available is false."),
    ("recent_activity.alert_source", "string or null", "The alert source that returned data: gfw_integrated_alerts, wur_radd_alerts or opera_dist_alert."),
    ("recent_activity.alert_freshest_date", "string or null", "Date (YYYY-MM-DD) of the newest alert from that source."),
    ("recent_activity.fires", "object", "Active fire detections for the polygon (only when fires are allowed and were read)."),
    ("method", "object", "What the numbers are and are not: dataset, forest definition, disagreement rules, freshness of each source. Quote it with the numbers."),
]

IMAGERY_DATES_FIELDS = [
    ("provider", "string", "Where the cloud figures come from: NASA CMR granule search, HLS v2.0."),
    ("centre_date, window_days, max_cloud", "echo", "The values searched, as understood by the server."),
    ("searched_from, searched_to", "string", "The first and last day searched. The window is cut at the start of HLS (2013-03-22) and at about three days ago."),
    ("bbox", "array", "west, south, east, north of the polygon, the box NASA was asked about."),
    ("dates", "array", "Nearest first. Each row: date (the satellite pass, UTC), cloud_cover (percent of the whole scene, the clearest scene of that day and sensor), sensor, layer_id (gibs_hls_s30 or gibs_hls_l30, the ids of imagery.layers) and days_from_centre (negative is before). Can be empty."),
    ("scenes_matching", "integer", "How many scenes matched in NASA's search, before they were grouped by day."),
    ("truncated", "boolean", "True when NASA had more matching scenes than one page holds; the list is then built from the earliest ones in the window."),
    ("note", "string", "The honest limit: cloud_cover is for the whole scene, not the plot."),
]
IMAGERY_FIELDS = [(n[len("imagery."):], t, d) for n, t, d in CHECK_FIELDS if n.startswith("imagery.")]

BATCH_FIELDS = [
    ("summary", "object", "Combined numbers over the plots that were checked: plots_submitted, plots_checked, plots_failed, plots_with_loss, plots_datasets_disagree, total_area_ha, total_loss_ha and more. A failed plot is counted only in plots_failed."),
    ("summary_text", "string", "One quotable paragraph for the whole batch."),
    ("options", "object", "The options the batch ran with (echo)."),
    ("plots", "array", "One row per plot, in the order sent. Each row has index, id, ok, geometry, input and either result or error."),
    ("plots[].ok", "boolean", "true: result holds exactly what /v1/check returns (without method). false: error holds code, message and hint. One bad plot never fails the others."),
    ("plots[].input", "object or null", "For a point from a CSV or a Point feature: the lat, lon, radius_m and shape that were turned into the polygon."),
    ("method", "object", "The same method block as /v1/check, sent once."),
]

REPORT_FIELDS = [
    ("report_version", "string", "Changes only when a field is removed or changes meaning; new fields can appear in any version."),
    ("kind", "string", "check for one plot (geometry), batch for several (geojson or csv)."),
    ("generated_at", "string", "When the report was made (UTC)."),
    ("analysis_computed_at", "string", "When the numbers were computed. The same request made again within a few minutes reuses the earlier result."),
    ("request", "object", "The options used."),
    ("summary / summary_text", "object / string", "Batch totals and a quotable paragraph (null for a single plot)."),
    ("plots", "array", "One row per plot with its geometry, results, flags and warnings."),
    ("data_used", "array", "Each dataset used, with version, licence and the attribution you must show."),
    ("method, disagreement_rule, caveats, eudr_note", "object, string, array, string", "How to read the numbers and what they do not prove."),
]

FIRES_FIELDS = [
    ("source", "string", "The FIRMS satellite source used."),
    ("days", "integer", "The look-back window used."),
    ("count", "integer", "Detections inside the polygon."),
    ("fires", "array", "Each detection: latitude, longitude, acq_date, acq_time, satellite, confidence, frp_mw (fire radiative power) and daynight."),
    ("method", "object", "What a fire detection means and does not mean."),
]

DIST_FIELDS = [
    ("latest_alert_date", "string or null", "Date of the newest disturbance alert inside the polygon."),
    ("alert_ha_in_window", "number", "Hectares flagged inside the look-back window."),
    ("alert_ha_any_date", "number", "Hectares flagged at any date in the granules read."),
    ("pixels_by_status", "object", "Pixel counts by DIST-ALERT status code. The code mapping is from the product spec and was not verified."),
    ("method", "object", "Dataset and caveats. This endpoint is UNVERIFIED."),
]


# ---- small HTML helpers ----

e = escape


def _plain(html):
    return re.sub(r"<[^>]+>", "", html)


def _heading(level, hid, title):
    return f'<h{level} id="{hid}">{title}<a class="anchor" href="#{hid}" aria-label="Link to this section: {e(_plain(title))}">#</a></h{level}>'


def _section(sid, level, title, body):
    return f'<section id="{sid}" aria-labelledby="{sid}-h">{_heading(level, sid + "-h", title)}{body}</section>'


def _json(obj):
    """json.dumps with two-space indent, but arrays of plain numbers or strings kept on one line ([-62.8, -10.2])."""
    text = json.dumps(obj, indent=2)
    return re.sub(r"\[\s+([^\[\]{}]*?)\s+\]", lambda m: "[" + re.sub(r"\s*\n\s*", " ", m.group(1)) + "]", text)


def _sample(label, text, sid=None):
    ident = f' id="{sid}"' if sid else ""
    return f'<figure class="sample"><figcaption>{e(label)}</figcaption><pre{ident} tabindex="0">{e(text)}</pre></figure>'


def _pair(left, right):
    return f'<div class="pair">{left}{right}</div>'


def _table(caption, headers, rows, cls=""):
    head = "".join(f'<th scope="col">{h}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return (f'<div class="table-wrap" tabindex="0" role="region" aria-label="{e(caption)}"><table class="{cls}">'
            f'<caption>{e(caption)}</caption><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>')


def _fields_table(caption, fields):
    rows = [[f'<code class="field">{e(name)}</code>', e(typ), e(text)] for name, typ, text in fields]
    return _table(caption, ["Field", "Type", "What it means"], rows)


def _kind(prop):
    """(type text, list of limit phrases) for one JSON-schema property."""
    if "anyOf" in prop:
        parts = [_kind(p) for p in prop["anyOf"]]
        real = [p for p in parts if p[0] != "null"]
        limits_ = [x for p in real for x in p[1]]
        typ = " or ".join(p[0] for p in real) or "null"
        return (typ + " or null" if len(real) < len(parts) else typ), limits_
    typ, lim = prop.get("type", "any"), []
    if typ == "array":
        inner = _kind(prop.get("items", {}))[0]
        typ = f"array of {inner}"
        if "maxItems" in prop:
            lim.append(f"at most {prop['maxItems']} items")
    if "enum" in prop:
        lim.append("one of " + ", ".join(f'"{v}"' for v in prop["enum"]))
    for key, word in (("minimum", "minimum"), ("maximum", "maximum"), ("exclusiveMinimum", "greater than"), ("exclusiveMaximum", "less than")):
        if key in prop:
            lim.append(f"{word} {prop[key]:g}" if isinstance(prop[key], (int, float)) else f"{word} {prop[key]}")
    return typ, lim


def field_table(model, caption, overrides=None):
    """A request table built from a Pydantic model: every field, its type, whether required, default, limits, description."""
    schema = model.model_json_schema()
    required = set(schema.get("required", []))
    rows = []
    for name, prop in schema["properties"].items():
        typ, lim = _kind(prop)
        default = "none" if name in required else e(json.dumps(prop.get("default")))
        text = (overrides or {}).get(name) or prop.get("description", "")
        rows.append([
            f'<code class="field">{e(name)}</code>', e(typ),
            '<strong>required</strong>' if name in required else "optional",
            f"<code>{default}</code>" if name not in required else "none",
            e("; ".join(lim)) or "none", e(text),
        ])
    return _table(caption, ["Field", "Type", "Required", "Default", "Limits", "What it does"], rows, "fields")


def _py(obj):
    return pprint.pformat(obj, sort_dicts=False, width=92)


# ---- the page ----

def _live_values():
    return {
        "side": f"{config.max_side_deg():g}", "latest": hansen.LATEST_YEAR, "plots": config.max_batch_plots(), "plots_over": config.max_batch_plots() + 1,
        "body": config.max_body_bytes(), "rate": config.rate_limit_per_min(), "inflight": limits.inflight_cap(),
        "shared_reason": config.SHARED_KEYS_DISABLED_REASON,
    }


def _this_server():
    pub = config.public_mode()
    side, plots, rate = config.max_side_deg(), config.max_batch_plots(), config.rate_limit_per_min()
    body_cap = config.max_body_bytes()
    onoff = lambda on: "on" if on else "off"  # noqa: E731
    cors = config.cors_origins()
    mode = ("This server is running in public mode (PUBLIC_MODE). Some data layers are off and the limits are stricter, as listed below."
            if pub else "This server is self-hosted (not in public mode), so every layer is on unless its switch says otherwise.")
    live = [
        f"<li><strong>{rate} requests per minute</strong> per client. A batch of n plots costs one request per plot.</li>",
        f"<li>Plot bounding box at most <strong>{side:g} degrees</strong> wide and tall (1 degree is about 110 km).</li>",
        f"<li>At most <strong>{plots} plots</strong> in one batch or report.</li>",
        f"<li>Request body: {'at most ' + str(body_cap) + ' bytes' if body_cap else 'no size cap'}.</li>",
        f"<li>{limits.MAX_CONCURRENT} analyses run at once on the whole server, at most {limits.inflight_cap()} per client. A check times out after {int(limits.REQUEST_TIMEOUT_S)} seconds.</li>",
        f"<li>Latest tree cover loss year: <strong>{hansen.LATEST_YEAR}</strong> (loss years 2001 to {hansen.LATEST_YEAR}).</li>",
        f"<li>Browser calls from other sites (CORS): {'allowed from ' + e(', '.join(cors)) if cors else 'not allowed. Call the API from your own server or script, not from a web page on another site'}.</li>",
    ]
    def _layer_note(pub, allowed, allow_var, switch_var, licence):
        if not pub:
            return f"switch {switch_var}"
        if not allowed:
            return f"off in public mode until the operator opts in ({allow_var}); {licence}"
        return f"on by operator opt-in ({allow_var}), {licence}, accepted risk; {switch_var}=false switches it off"

    layers = [
        ("Hansen tree cover loss, ESA WorldCover, EU JRC forest map", True, ""),
        ("Natural Forests of the World check (natural_forest_2020)", natural_forest.enabled(), _layer_note(pub, config.natural_forest_allowed(), "PUBLIC_ALLOW_NATURAL_FOREST", "NATURAL_FOREST_ENABLED", "licence unresolved")),
        ("Forest Typology v2 beta (forest_typology)", forest_typology.enabled(), _layer_note(pub, config.forest_typology_allowed(), "PUBLIC_ALLOW_FOREST_TYPOLOGY", "FOREST_TYPOLOGY_ENABLED", "licence unverified at source")),
        ("Forest alerts from Global Forest Watch tiles (recent_activity)", config.gfw_allowed(), "off in public mode unless the operator opts in (PUBLIC_ALLOW_GFW)" if pub else ""),
        ("NASA FIRMS fires and DIST-ALERT (/v1/fires, /v1/dist-alerts)", config.shared_keys_allowed(), "answer 403 disabled_in_public_mode unless the operator opts in (PUBLIC_ALLOW_SHARED_KEYS)" if pub else "needs the operator's FIRMS and Earthdata keys"),
    ]
    rows = [[e(name), f"<strong>{onoff(on)}</strong>", e(why)] for name, on, why in layers]
    body = (f"<p>{e(mode)}</p><ul>{''.join(live)}</ul>"
            + _table("What is on and off on this server right now", ["Layer", "State", "Note"], rows)
            + "<p>A layer that is off does not fail your request: its block comes back with <code>\"available\": false</code> and a <code>reason</code>, "
              "and everything else is still computed. For recent activity that means <code>recent_activity.available</code> is false and the "
              "<code>reason</code> says it is off on this server. That is not the same as \"nothing found\".</p>")
    return _section("this-server", 2, "Limits on this server (live)", body)


def _limits_compare():
    rows = [
        ["Requests per minute per client", str(config.PUBLIC_RATE_LIMIT_PER_MIN), str(config.LOCAL_RATE_LIMIT_PER_MIN), "RATE_LIMIT_PER_MIN"],
        ["Imagery requests per minute per client (POST /v1/imagery and /v1/imagery-dates, its own bucket)", str(config.PUBLIC_IMAGERY_RATE_LIMIT_PER_MIN), str(config.LOCAL_IMAGERY_RATE_LIMIT_PER_MIN), "IMAGERY_RATE_LIMIT_PER_MIN"],
        ["Plot bounding box, degrees per side", f"{config.PUBLIC_MAX_SIDE_DEG:g}", f"{config.LOCAL_MAX_SIDE_DEG:g}", "MAX_SIDE_DEG"],
        ["Plots per batch or report", str(config.PUBLIC_MAX_BATCH_PLOTS), str(config.LOCAL_MAX_BATCH_PLOTS), "MAX_BATCH_PLOTS"],
        ["Request body size", f"{config.PUBLIC_MAX_BODY_BYTES} bytes", "no cap", "MAX_BODY_BYTES"],
        ["Analyses at once (whole server)", str(limits.MAX_CONCURRENT), str(limits.MAX_CONCURRENT), "MAX_CONCURRENT"],
        ["Seconds before one check times out", f"{int(limits.REQUEST_TIMEOUT_S)}", f"{int(limits.REQUEST_TIMEOUT_S)}", "REQUEST_TIMEOUT_S"],
        ["FIRMS look-back for /v1/fires, days", f"1 to {nasa.FIRMS_MAX_DAYS}", f"1 to {nasa.FIRMS_MAX_DAYS}", "none"],
        ["Typology years in one request", f"0 to {forest_typology.MAX_YEARS}", f"0 to {forest_typology.MAX_YEARS}", "none"],
    ]
    return _table("Defaults: the public server against a copy you run yourself", ["Limit", "Public server default", "Self-hosted default", "Setting"], rows)


def _error_section():
    vals = _live_values()
    codes = list(ERROR_CODES)
    summary_rows = []
    for code in codes:
        status = ERROR_EXAMPLES.get(code, (None,))[0]
        summary_rows.append([f"<code>{e(code)}</code>", str(status) if status else "varies", e(ERROR_CODES[code])])
    parts = [
        "<p>Every error has the same shape. Branch on <code>error.code</code> (it is stable), show <code>error.hint</code> to the person, and keep "
        "<code>detail</code> only for old clients. The messages below are examples: the wording can change, the codes do not.</p>",
        _sample("Error body (HTTP status 4xx or 5xx)", _json({"detail": "<message>", "error": {"code": "<code>", "message": "<message>", "hint": "<what to do next>"}})),
        _table("Error codes, HTTP status and the fix", ["Code", "HTTP", "Fix"], summary_rows),
        _heading(3, "error-examples", "An example for each code"),
    ]
    for code in codes:
        status, message, cause = ERROR_EXAMPLES.get(code, (500, "see the message", "A newer error code. Read the hint."))
        message = message.format(**vals)
        body = {"detail": message, "error": {"code": code, "message": message, "hint": ERROR_CODES[code]}}
        parts.append(
            f'<div class="err">{_heading(4, "err-" + code, "<code>" + e(code) + "</code> (HTTP " + str(status) + ")")}'
            f'<p><strong>What went wrong:</strong> {e(cause)}</p><p><strong>How to fix it:</strong> {e(ERROR_CODES[code])}</p>'
            f'{_sample("HTTP " + str(status), _json(body))}</div>'
        )
    return _section("errors", 2, "Errors and how to fix them", "".join(parts))


def faq_items():
    """(question, answer) pairs, plain text. The same strings are shown on the page and sent as FAQPage JSON-LD, so they cannot differ."""
    latest = hansen.LATEST_YEAR
    return [
        ("What does this API measure?",
         f"It measures satellite-detected tree cover loss from the UMD/Hansen Global Forest Change data (30 m pixels, loss years 2001 to {latest}) "
         "inside a polygon you send, between two years you choose. Forest means tree canopy of at least min_canopy percent (default 30) in the year 2000. "
         "It works for any plot between 60S and 80N and compares the plot with other forest maps."),
        ("What does it not tell me?",
         "It does not tell you whether clearing was legal. Plantation harvest, fire and storm damage count as loss, tree cover gain is ignored, and the newest year "
         "is partial evidence. A result of 0 hectares means no loss was detected in this dataset, not that a plot is deforestation-free."),
        ("Is it enough for EUDR due diligence?",
         "No, not on its own. It shows the EU JRC 2020 forest map, the EUDR reference map, next to Hansen loss after 2020 as a risk signal, but it does not apply "
         "the FAO forest definition and is not legal proof. Use it to find plots that need a closer look."),
        ("What are the rate limits?",
         f"On this server: {config.rate_limit_per_min()} requests per minute per client, plots up to {config.max_side_deg():g} degree wide and tall, and up to "
         f"{config.max_batch_plots()} plots per batch. A batch counts one request per plot. Run your own copy to change the limits."),
        ("How accurate are the results?",
         "Accuracy varies by biome. Hansen is weaker in dry savanna, tree crops and agroforestry, and results change with the min_canopy threshold. "
         "The datasets_disagree flag tells you when Hansen and ESA WorldCover differ a lot for a plot, so you can look at it before trusting the numbers. "
         "No accuracy guarantee is given."),
        ("Which data sources does it use, and can I reuse the results?",
         "UMD/Hansen Global Forest Change, ESA WorldCover 2020 and the EU JRC Global Forest Cover 2020 map, plus optional layers such as Natural Forests of the World, "
         "Forest Typology (beta), forest alerts and NASA FIRMS fires where the server allows them. Licences and the attribution to show are in DATA-LICENCES.md "
         "and in each response."),
    ]


def _faq_section():
    parts = []
    for n, (q, a) in enumerate(faq_items(), 1):
        parts.append(_heading(3, f"faq-{n}", e(q)) + f"<p>{e(a)}</p>")
    return _section("faq", 2, "Frequently asked questions", "".join(parts))


def render(base_url, models):
    """The whole page as a string. `models` maps endpoint names to the Pydantic request models (see main.py)."""
    base = base_url or FALLBACK_BASE
    latest = hansen.LATEST_YEAR
    example = discovery.CHECK_EXAMPLE_REQUEST
    polygon = discovery.EXAMPLE_POLYGON
    geom_text = f"GeoJSON Polygon or MultiPolygon in lon/lat order (EPSG:4326). On this server the bounding box may be at most {config.max_side_deg():g} degree wide and tall, and latitudes must be between -60 and 80."
    geom_override = {"geometry": geom_text}
    check_response = discovery.CHECK_RESPONSES[200]["content"]["application/json"]["example"]

    curl_check = f"curl -X POST {base}/v1/check \\\n  -H 'Content-Type: application/json' \\\n  -d '{_json(example)}'"
    py_check = (f'import requests\n\nbody = {_py(example)}\n\nresp = requests.post("{base}/v1/check", json=body, timeout=120)\ndata = resp.json()\n\n'
                'if resp.ok:\n    print(data["summary"])\n    print(data["loss_ha_between"], "ha lost;", "datasets disagree:", data["datasets_disagree"])\n'
                'else:\n    print(data["error"]["code"], "-", data["error"]["hint"])')
    js_check = (f'const body = {_json(example)};\n\nconst resp = await fetch("{base}/v1/check", {{\n  method: "POST",\n  headers: {{ "Content-Type": "application/json" }},\n'
                '  body: JSON.stringify(body),\n});\nconst data = await resp.json();\n\nif (resp.ok) {\n  console.log(data.summary);\n  console.log(data.loss_ha_between, "ha lost");\n'
                '} else {\n  console.error(data.error.code, "-", data.error.hint);\n}')

    multi = {"geometry": {"type": "MultiPolygon", "coordinates": [polygon["coordinates"], [SECOND_POLYGON]]}, "from_year": 2020, "to_year": latest}
    fast = {"geometry": polygon, "from_year": 2020, "to_year": latest, "baseline": "none", "jrc_baseline": False, "natural_forest_baseline": False,
            "forest_typology_baseline": False, "recent_activity": False}
    minimal = {"geometry": polygon}
    csv_req = discovery.BATCH_EXAMPLE_REQUEST
    geojson_req = {
        "geojson": {"type": "FeatureCollection", "features": [
            {"type": "Feature", "id": "block-1", "properties": {}, "geometry": polygon},
            {"type": "Feature", "properties": {"id": "farm-b", "radius_m": 200}, "geometry": {"type": "Point", "coordinates": [9.50, 4.20]}},
        ]},
        "default_radius_m": 100, "shape": "square", "from_year": 2020, "to_year": latest, "recent_activity": False,
    }
    batch_resp = {
        "summary": {"plots_submitted": 2, "plots_checked": 2, "plots_failed": 0, "plots_with_loss": 1, "plots_datasets_disagree": 0, "total_area_ha": 13.4, "total_loss_ha": 1.2},
        "summary_text": "2 of 2 plots were checked for tree cover loss between 2020 and %d. ..." % latest,
        "options": {"from_year": 2020, "to_year": latest, "min_canopy": 30, "shape": "circle", "default_radius_m": 100.0, "recent_activity": False},
        "plots": [
            {"index": 0, "id": "farm-a", "ok": True, "geometry": {"type": "Polygon", "coordinates": ["..."]},
             "input": {"lat": -10.195, "lon": -62.795, "radius_m": 150.0, "shape": "circle"},
             "result": {"summary": "...", "area_ha": 7.1, "loss_ha_between": 1.2, "loss_ha_by_year": {"2022": 1.2}, "datasets_disagree": False, "...": "same fields as /v1/check"}},
            {"index": 1, "id": "farm-b", "ok": False, "geometry": None, "input": None,
             "error": {"code": "out_of_coverage", "message": "...", "hint": ERROR_CODES["out_of_coverage"]}},
        ],
        "method": {"...": "same as /v1/check"},
    }
    report_req = discovery.REPORT_EXAMPLE_REQUEST
    fires_req = {"geometry": polygon, "days": nasa.FIRMS_MAX_DAYS}
    fires_resp = {"source": nasa.FIRMS_SOURCE, "days": nasa.FIRMS_MAX_DAYS, "count": 1,
                  "fires": [{"latitude": -10.195, "longitude": -62.795, "acq_date": "2026-12-10", "acq_time": "1742", "satellite": "N21", "confidence": "n", "frp_mw": 3.4, "daynight": "D"}],
                  "method": {"dataset": "NASA FIRMS VIIRS active fire detections", "measures": "..."}}
    dist_resp = {"latest_alert_date": "2026-11-28", "alert_ha_in_window": 0.9, "alert_ha_any_date": 1.4, "pixels_by_status": {"1": 12}, "method": {"dataset": "NASA OPERA DIST-ALERT", "measures": "..."}}

    def post(path, body):
        return _sample(f"Request: POST {path}", f"curl -X POST {base}{path} \\\n  -H 'Content-Type: application/json' \\\n  -d '{_json(body)}'")

    # ---- sections ----
    summary = (
        '<section id="summary" aria-labelledby="summary-h">'
        '<h1 id="summary-h">Global deforestation check: API documentation</h1>'
        "<p class=\"lead\">Send a plot of land, anywhere between 60&deg;S and 80&deg;N, and get back how much satellite-detected <strong>tree cover loss</strong> "
        "happened inside it between two years, plus comparisons with other forest maps and recent alerts. Free to call, no key, JSON in and out.</p>"
        '<ul class="facts"><li>One call: <code>POST /v1/check</code> with a GeoJSON polygon.</li>'
        f"<li>Years 2000 to {latest}. Default comparison: from 2020 to {latest}.</li>"
        "<li>It measures tree cover loss. It does not prove deforestation is legal or illegal.</li></ul>"
        '<p class="buttons"><a class="btn" href="#try-it">Try it now</a> <a class="btn alt" href="#quickstart">Quick start</a> '
        '<a class="btn alt" href="/openapi.json">OpenAPI (build a client)</a> <a class="btn alt" href="/llms.txt">llms.txt (AI agents)</a> '
        f'<a class="btn alt" href="{REPO}">Source on GitHub</a></p></section>'
    )

    what = _section("what-it-does", 2, "What it does and does not do", (
        "<p>It answers one question for any plot, anywhere on Earth from 60&deg;S to 80&deg;N: <em>how much tree cover was lost inside this shape between year A and year B, "
        "and do other datasets agree?</em> It is not tied to one crop, commodity or country.</p>"
        "<div class=\"two\"><div><h3 id=\"does-h\">It does<a class=\"anchor\" href=\"#does-h\" aria-label=\"Link to this section: It does\">#</a></h3><ul>"
        f"<li>Count hectares of UMD/Hansen tree cover loss per year, 2001 to {latest} (30 m pixels, forest means canopy of at least <code>min_canopy</code> percent in 2000).</li>"
        "<li>Compare the plot with ESA WorldCover 2020 and the EU JRC 2020 forest map (the EUDR reference map), and flag when they disagree.</li>"
        "<li>Where available, separate natural forest from plantations (Natural Forests of the World) and show forest type by year (Forest Typology, BETA).</li>"
        "<li>Add recent forest alerts and active fires as hints (tropics only for alerts).</li>"
        "<li>Check up to a batch of plots at once and make a printable report.</li></ul></div>"
        "<div><h3 id=\"doesnt-h\">It does not<a class=\"anchor\" href=\"#doesnt-h\" aria-label=\"Link to this section: It does not\">#</a></h3><ul>"
        "<li><strong>Prove legal deforestation.</strong> Plantation harvest, fire and natural disturbance count as loss; tree cover gain is ignored. It measures tree cover loss, not legal deforestation.</li>"
        "<li><strong>Replace EUDR due diligence.</strong> It is not enough on its own: it does not apply the FAO forest definition and is not legal proof.</li>"
        "<li>Turn zero into \"deforestation-free\" or \"compliant\". 0 hectares means none was detected in this dataset.</li>"
        "<li>Treat an alert or a fire as proof, or absence of one as proof of none.</li></ul></div></div>"
    ))

    quick = _section("quickstart", 2, "Quick start", (
        "<p>Copy one of these. The example plot is about 1.2 hectares in Rond&ocirc;nia, Brazil, only because it is small and fast; use any polygon in range. "
        f"On this server the bounding box may be at most {config.max_side_deg():g} degree wide and tall. A first call can take 5 to 20 seconds because it reads satellite tiles.</p>"
        + _sample("curl", curl_check, "curl-check") + _sample("Python (requests)", py_check, "python-check") + _sample("JavaScript (fetch, Node 18+ or a server)", js_check, "js-check")
        + _heading(3, "quickstart-response", "What comes back")
        + _pair(_sample("Response 200 (trimmed, illustrative values)", _json(check_response)),
                "<div class=\"explain\"><p>The fields you will use most:</p><ul>"
                "<li><code>summary</code>: a sentence you can quote as it is.</li>"
                "<li><code>loss_ha_between</code>: hectares of tree cover loss after <code>from_year</code> up to <code>to_year</code>.</li>"
                "<li><code>loss_ha_by_year</code>: the same, year by year (years with no loss are missing).</li>"
                "<li><code>forest_ha_at_from_year</code>: forest left at your baseline, to put the loss in proportion.</li>"
                "<li><code>datasets_disagree</code>: true means Hansen and WorldCover differ a lot here. Look at the plot before trusting any number.</li>"
                "<li><code>recent_activity</code>: alerts and fires. It can say <code>available: false</code>, see below.</li></ul>"
                "<p>Every field is described in the <a href=\"#response-check\">response reference</a>.</p></div>")
    ))

    try_it = _section("try-it", 2, "Try it", (
        "<p>The smallest valid request is just a polygon. Everything else has a default. This sends it to this server and shows the answer; "
        "it counts toward the rate limit and can take up to a minute on a cold start.</p>"
        + _sample("Smallest valid body for POST /v1/check", _json(minimal), "try-body")
        + '<div id="try-run" data-endpoint="/v1/check" data-body="try-body"></div>'
        "<p>To make a check much faster while you experiment, switch off what you do not need:</p>"
        + _sample("A fast check: Hansen loss only", _json(fast), "fast-body")
        + "<p>Without JavaScript, copy the curl command above and run it in a terminal. A quick liveness check: "
          f"<code>curl {e(base)}/health</code> returns <code>{{\"ok\": true}}</code>.</p>"
    ))

    # reference
    def ref(sid, title, intro, table, extra=""):
        return _section(sid, 3, title, intro + table + extra)

    ref_check = ref(
        "ref-v1-check", "POST /v1/check",
        "<p>One plot in, one result out. Rate limit: 1 request. Body: JSON.</p>",
        field_table(models["check"], "Request fields for POST /v1/check", geom_override),
        _heading(4, "check-multipolygon", "A MultiPolygon (several pieces, one result)") + post("/v1/check", multi)
        + "<p>The response has the same shape as for a Polygon; the numbers are summed over the pieces. The bounding box limit applies to all pieces together.</p>"
        + _heading(4, "check-fast", "Skip what you do not need") + post("/v1/check", fast),
    )
    ref_batch = ref(
        "ref-v1-check-batch", "POST /v1/check-batch",
        "<p>Many plots in one call, from a GeoJSON FeatureCollection <em>or</em> a CSV (send exactly one). "
        f"At most {config.max_batch_plots()} plots here. A batch of n plots costs <strong>one request per plot</strong> against the rate limit (never more than the whole per-minute limit), "
        "and is refused whole with 429 if it does not fit. One bad plot never fails the others: it comes back with <code>ok: false</code> and its own error.</p>",
        field_table(models["batch"], "Request fields for POST /v1/check-batch"),
        _heading(4, "batch-csv", "CSV input: points become circles")
        + "<p>Columns are exactly <code>id,lat,lon,radius_m</code>: latitude first, then longitude. <code>radius_m</code> is optional per row (default is <code>default_radius_m</code>, "
          f"{batch.MIN_RADIUS_M:g} to {batch.MAX_RADIUS_M:g} metres). The header row is optional; if present the first cell must be <code>id</code>, <code>plot</code>, <code>plot_id</code> or <code>name</code> "
          "and it must contain <code>lat</code> and <code>lon</code>. <code>shape</code> picks a circle or a square around each point.</p>"
        + _pair(post("/v1/check-batch", csv_req), _sample("Response 200 (trimmed)", _json(batch_resp)))
        + _heading(4, "batch-geojson", "GeoJSON input: polygons and points")
        + "<p>Polygon and MultiPolygon features are used as drawn. Point features become a circle or square of <code>properties.radius_m</code> metres (else <code>default_radius_m</code>). "
          "The plot id is the feature <code>id</code>, or <code>properties.id</code>, or <code>properties.name</code>.</p>" + post("/v1/check-batch", geojson_req)
        + _fields_table("Response fields for POST /v1/check-batch", BATCH_FIELDS),
    )
    ref_report = ref(
        "ref-v1-report", "POST /v1/report",
        "<p>A downloadable report for one plot (<code>geometry</code>) or many (<code>geojson</code> or <code>csv</code>): send exactly one of the three. It takes every option of the check and "
        "the batch, plus <code>format</code>. The numbers are always computed by this server, never taken from the caller. The same request made again within a few minutes reuses the earlier result. "
        "A batch report costs like a batch.</p>",
        field_table(models["report"], "Request fields for POST /v1/report"),
        post("/v1/report", report_req)
        + "<p><code>format: \"html\"</code> returns a self-contained printable page (no scripts or external resources): open it, use the browser's Print command and choose Save as PDF. "
          "<code>format: \"json\"</code> (the default) returns a versioned document and sends <code>Content-Disposition: attachment</code>. Both are sent with <code>Cache-Control: no-store</code>.</p>"
        + _fields_table("Top-level fields of the JSON report", REPORT_FIELDS),
    )
    ref_imagery = ref(
        "ref-v1-imagery", "POST /v1/imagery",
        "<p>Just the <code>imagery</code> block of <code>/v1/check</code> for one polygon: NASA GIBS layers, tile URL templates, suggested dry-season dates and the list of years with 30 m coverage. "
        "It reads no tree cover data, so it answers fast, but the geometry is validated like a check and it counts as one request against the rate limit. "
        "The web page calls it for each plot of an uploaded batch (the batch response leaves <code>imagery</code> out to stay small). "
        "Imagery is context, not evidence: single-day images can be cloudy, 30 m cannot show small clearings, and the loss numbers are measured from Hansen, not from these images.</p>",
        field_table(models["imagery"], "Request fields for POST /v1/imagery", {"geometry": discovery.IMAGERY_FIELD_DOCS["geometry"] + f" On this server the bounding box may be at most {config.max_side_deg():g} degree wide and tall."}),
        post("/v1/imagery", discovery.IMAGERY_EXAMPLE_REQUEST)
        + _sample("Response 200 (the imagery block, URLs left out here)", _json(discovery._imagery_example()))
        + _fields_table("Response fields for POST /v1/imagery (same as imagery.* in the check response)", IMAGERY_FIELDS),
    )
    ref_imagery_dates = ref(
        "ref-v1-imagery-dates", "POST /v1/imagery-dates",
        "<p>The nearest days with a less cloudy NASA HLS satellite scene over one polygon, around a date you send, so a map can offer days to load. The server asks NASA's public CMR granule "
        "search (no key) for Sentinel-2 (S30) and Landsat 8 and 9 (L30) scenes whose <code>cloud_cover</code> is at or below <code>max_cloud</code>, and returns one row per day and sensor. "
        "It reads no image. It counts as one request against the same per-minute bucket as <code>/v1/imagery</code>, runs in the light overlay slots (it never waits behind a check), and answers "
        "<code>upstream_unavailable</code> (502) if NASA does not respond in time.</p>"
        "<p><strong>Read the percentage carefully:</strong> <code>cloud_cover</code> is for the whole satellite scene, an area roughly 110 km square, not for your plot. A listed day can still be cloudy over the plot, "
        "and a day left out could have been clear over it. Use the list as a shortlist to try. Days from the last few days are left out because the map imagery arrives later.</p>",
        field_table(models["imagery_dates"], "Request fields for POST /v1/imagery-dates", {"geometry": discovery.IMAGERY_DATES_FIELD_DOCS["geometry"] + f" On this server the bounding box may be at most {config.max_side_deg():g} degree wide and tall."}),
        post("/v1/imagery-dates", discovery.IMAGERY_DATES_EXAMPLE_REQUEST)
        + _sample("Response 200", _json(discovery.IMAGERY_DATES_EXAMPLE_RESPONSE))
        + _fields_table("Response fields for POST /v1/imagery-dates", IMAGERY_DATES_FIELDS),
    )
    ref_fires = ref(
        "ref-v1-fires", "POST /v1/fires",
        "<p>NASA FIRMS active fire detections inside the polygon for the last few days. A fire is a hint, not proof of clearing, and clearing without fire is not seen. "
        "It uses the server operator's own FIRMS key, so on a public server it answers <code>403 disabled_in_public_mode</code> unless the operator opted in, and "
        "<code>503 credentials_missing</code> when no key is set.</p>",
        field_table(models["fires"], "Request fields for POST /v1/fires", geom_override),
        _pair(post("/v1/fires", fires_req), _sample("Response 200 (trimmed)", _json(fires_resp))) + _fields_table("Response fields for POST /v1/fires", FIRES_FIELDS),
    )
    ref_dist = ref(
        "ref-v1-dist-alerts", "POST /v1/dist-alerts",
        "<p>NASA OPERA DIST-ALERT vegetation disturbance alerts from Landsat and Sentinel-2. <strong>UNVERIFIED</strong>: the status code mapping comes from the product spec and was not verified against live data. "
        "Same availability rules as fires (needs the operator's Earthdata login).</p>",
        field_table(models["dist"], "Request fields for POST /v1/dist-alerts", geom_override),
        _pair(post("/v1/dist-alerts", {"geometry": polygon, "days": 30}), _sample("Response 200 (trimmed)", _json(dist_resp))) + _fields_table("Response fields for POST /v1/dist-alerts", DIST_FIELDS),
    )
    ref_health = ref(
        "ref-health", "GET /health", "<p>Liveness. No rate limit cost. Returns <code>{\"ok\": true}</code>. On a free host that sleeps, the first call after a quiet period can take about a minute while it wakes.</p>",
        _sample("curl", f"curl {base}/health"),
    )
    ref_other = ref(
        "ref-other", "Other endpoints",
        "<p>Not needed to check a plot.</p>",
        _table("Other endpoints", ["Endpoint", "What it is"], [
            ["<code>GET /openapi.json</code>", "The full machine-readable OpenAPI schema. Use it to generate a client in any language."],
            ["<code>GET /llms.txt</code>", "A plain-text brief for AI agents, also at <code>/.well-known/llms.txt</code>."],
            ["<code>GET /.well-known/api-catalog</code>", "RFC 9727 catalog that points machines at the OpenAPI document and the docs."],
            ["<code>GET /v1/overlays</code>", "Tile URLs, versions and credit text for the web map layers. For people building a map."],
            ["<code>GET /v1/web-config</code>", "What the drawing page needs: basemap, which layers are on, the polygon size cap."],
            ["<code>GET /api-docs</code>", "This page."],
        ]),
    )
    reference = (
        '<section id="reference" aria-labelledby="reference-h">' + _heading(2, "reference-h", "Endpoint reference")
        + "<p>All POST endpoints take and return JSON (<code>Content-Type: application/json</code>). Every field of every request is listed with its type, whether it is required, its default and its limits. "
          "These tables are generated from the server's own request models, so they cannot be out of date.</p></section>"
        + ref_check + _section("response-check", 3, "Response of POST /v1/check", (
            "<p>Blocks you switch off with a <code>*_baseline: false</code> flag are left out. Blocks that are on but cannot be computed are still present with "
            "<code>available: false</code> and a <code>reason</code>. Numbers are rounded to 3 decimals. New fields can appear at any time, so ignore fields you do not know.</p>"
            + _fields_table("Response fields for POST /v1/check", CHECK_FIELDS)))
        + ref_batch + ref_imagery + ref_imagery_dates + ref_report + ref_fires + ref_dist + ref_health + ref_other
    )

    choosing = _section("choosing", 2, "Choosing your options", (
        _heading(3, "opt-years", "Years and canopy")
        + f"<p><code>from_year</code> is your baseline and loss is counted <em>after</em> it, up to and including <code>to_year</code>. Use 2020 for the EUDR cut-off date (31 December 2020). "
          f"Allowed: 2000 &le; <code>from_year</code> &lt; <code>to_year</code> &le; {latest}. The newest year is partial evidence, so treat a loss there as provisional.</p>"
          "<p><code>min_canopy</code> is explained in the next subsection. Keep it the same when you compare plots, and say which value you used.</p>"
        + _heading(3, "opt-canopy", "Canopy threshold (min_canopy)")
        + "<p>" + e(discovery.MIN_CANOPY_PARAGRAPH) + "</p>"
          "<p><strong>Effect on results.</strong> <code>forest_ha_2000</code> is the area of pixels at or above the threshold, and loss is counted only inside it. "
          "Raising the threshold shrinks both, and a stricter value can make a plot of scattered trees or tree crops look almost empty of forest. "
          "Lowering it grows both, and starts to count savanna, farmland trees and plantations. A plot of dense continuous forest barely changes; "
          "a mosaic changes a lot.</p>"
          "<p><strong>Real example, from the README spot checks.</strong> In one real box of about 490 ha (Omo, Nigeria) the forest at 2020 was 489 ha at canopy 10, 402 at 30 and 12 at 50. "
          "In another (Osun, Nigeria) it was 339, 12 and 1. Same box, same years, only <code>min_canopy</code> changed. These are examples, not accuracy measurements.</p>"
          "<p><strong>How to choose.</strong> Use the default 30 unless you have a reason. Use a lower value (10 or 15) if the definition you work to counts sparse cover, "
          "and a higher one to look at dense forest only. Run the same plot at two values if you are unsure: a big gap means the answer depends on the definition, so look at the plot before trusting any number. "
          "This API applies no legal forest definition. The loss layer on the web map is not filtered by canopy, so it can show more than the numbers count, and the result is tree cover loss, not deforestation.</p>"
        + post("/v1/check", {"geometry": polygon, "from_year": 2020, "to_year": latest, "min_canopy": 10})
        + _heading(3, "opt-baselines", "Comparison switches")
        + "<ul><li><code>baseline</code>: <code>\"worldcover2020\"</code> (default) or <code>\"none\"</code>/<code>null</code> to skip the ESA WorldCover comparison. Asking for it explicitly needs <code>to_year</code> after 2020 (else <code>invalid_baseline</code>).</li>"
          "<li><code>jrc_baseline</code>: the EU JRC 2020 forest map, the EUDR reference map. On by default; <code>false</code> skips it.</li>"
          "<li><code>natural_forest_baseline</code>: separates natural forest from plantations and tree crops. On by default; <code>false</code> skips it. Off on public servers unless the operator opted in (see Limits on this server).</li>"
          "<li><code>forest_typology_baseline</code>: forest type by year (BETA). On by default; <code>false</code> skips it. Off on public servers unless the operator opted in (see Limits on this server).</li></ul>"
          "<p>Each comparison reads more satellite tiles. For a quick answer or a big batch, switch off the ones you do not need (see the fast example). Comparisons are skipped on their own when <code>to_year</code> is 2020 or earlier.</p>"
        + _heading(3, "opt-typology", "Typology years")
        + f"<p><code>typology_years</code> is a list of up to {forest_typology.MAX_YEARS} years between {forest_typology.YEAR_MIN} and {forest_typology.YEAR_MAX} (no repeats) for a year-by-year table of area per forest type. "
          "By default only <code>from_year</code> and <code>to_year</code> are read, clamped into that range. Each extra year is one more set of tiles, so leave it off unless you need the series.</p>"
        + _heading(3, "opt-recent", "Alerts and fires")
        + f"<p><code>recent_activity</code> (default true) adds forest alerts and fires; send <code>false</code> to skip them and go faster. <code>alert_days</code> (1 to 365, default {recent.DEFAULT_ALERT_DAYS}) is the alert look-back, "
          f"<code>fires_days</code> (1 to {nasa.RECENT_FIRES_MAX_DAYS}, default {recent.DEFAULT_FIRES_DAYS}) the fire look-back, <code>dist_days</code> (1 to 90) the DIST-ALERT look-back. "
          "<code>alert_source</code> <code>auto</code> tries GFW integrated alerts, then RADD, then DIST-ALERT and uses the first with data; name one to use only that. Alerts exist for the tropics only. "
          "On a public server these sources are off, so <code>recent_activity.available</code> is false with a reason: that means unknown, not clean.</p>"
        + _heading(3, "opt-batch", "Batch and report input")
        + "<p>Use GeoJSON when you already have polygons, CSV when you have points (farm gates, sample sites). For points choose a <code>shape</code> and a radius that matches the real plot: "
          "a 100 m circle is about 3.1 ha, a 100 m square (half side 100 m) is 4 ha. For a report, <code>geometry</code> is one plot, <code>geojson</code> or <code>csv</code> are many; "
          "<code>format</code> is <code>html</code> to print or <code>json</code> to store.</p>"
    ))

    options_explained = _section("options-explained", 2, "Every option in plain words", (
        f"<p>{e(optiondocs.OPTIONS_INTRO)} The same wording is in the request tables above, in <code>/openapi.json</code>, in <code>/llms.txt</code> and on the web form.</p>"
        + _table("Request options", ["Option", "What it is", "When to change it", "What it changes in the result"],
                 [[f'<code class="field">{e(n)}</code>', e(w), e(when), e(ch)] for n, w, when, ch in optiondocs.rows()], "options")
        + "<p>On the web form the <em>Skip ...</em> tick boxes send the matching switch as <code>false</code> (<code>baseline: \"none\"</code> for WorldCover). "
          "The date and the alert days under the layers button only change the map, not the result.</p>"
    ))

    result_fields = _section("result-fields", 2, "What each result field means, and what it does not", (
        "<p>Read this table with the results. The left column is what the field is; the right column is the mistake people make with it. "
        "Fields inside a block are listed in the response tables above.</p>"
        + _table("Result fields of POST /v1/check", ["Field", "What it means", "What it does NOT mean"],
                 [[f'<code class="field">{e(n)}</code>', e(m), e(no)] for n, m, no in optiondocs.RESULT_MEANINGS], "results")
    ))

    reading = _section("reading-results", 2, "How to read the results", (
        "<ul><li><strong>Loss is not deforestation.</strong> It includes plantation harvest, fire and storm damage, and ignores regrowth. Quote the <code>summary</code>, which claims no more than the data shows.</li>"
        "<li><strong>Disagreement flags.</strong> <code>datasets_disagree</code> (Hansen against WorldCover) and <code>jrc_gfc2020.datasets_disagree</code> are true when the forest areas differ by more than " + f"{int(worldcover.DISAGREE_REL * 100)} percent of the larger figure and more than {worldcover.DISAGREE_ABS_HA:g} hectare(s). "
        "It is a warning to look at the plot, not a verdict on which dataset is right.</li>"
        "<li><strong><code>loss_ha_by_year</code>.</strong> Keys are years as strings. A missing year means no loss was detected that year. The newest year is partial.</li>"
        "<li><strong>Unavailable blocks.</strong> <code>available: false</code> with a <code>reason</code> means the block was skipped, switched off or could not be read. It does not mean zero. "
        "On a public server <code>natural_forest_2020</code>, <code>forest_typology</code> and <code>recent_activity</code> can be unavailable, depending on what the operator switched on (the live table under Limits on this server says which).</li>"
        "<li><strong>Zero.</strong> Never turn 0 ha into \"deforestation-free\" or \"compliant\". It means none was detected in this dataset.</li></ul>"
    ))

    headers = _section("headers", 2, "Response headers worth knowing", _table("Headers this server sends", ["Header", "When", "What to do"], [
        ["<code>Retry-After</code>", "429 (rate_limited, too_many_concurrent), 502 (upstream_unavailable on a check), 503 (server_busy) and 504 (timeout)", "Wait that many seconds, then retry the same request."],
        ["<code>X-Credits-Remaining</code>", "Successful POST /v1/check, /v1/check-batch and /v1/report made with an API key", "Your balance after this call, failed plots already refunded."],
        ["<code>Allow</code>", "405, for example GET on a POST endpoint", "Use one of the listed methods."],
        ["<code>X-Public-Mode: 1</code>", "Every response, error responses included, when the server runs in public mode", "Expect stricter limits and some layers off (see Limits)."],
        ["<code>Content-Disposition</code>", "POST /v1/report with format json", "The body is a file download named tree-cover-loss-report.json."],
        ["<code>Cache-Control: no-store</code>", "POST /v1/report", "Do not cache a report in a shared cache."],
    ]) + "<p>The server does not send per-request rate-limit counters. Count your own requests, or read <code>Retry-After</code> when you are told to wait.</p>")

    credits = _section("api-keys", 2, "API keys and credits", (
        "<p>Anonymous use needs no key and keeps the per-IP limits above. A server operator may also issue API keys that carry prepaid credits. "
        "Send the key in the <code>X-API-Key</code> header, or as <code>Authorization: Bearer &lt;key&gt;</code>. Keys start with <code>dfk_</code>. "
        "A request with a valid key is not counted against the per-IP limit; it has its own per-key limit, and a batch or report may hold more plots "
        "(the operator sets both; unless changed they are 120 requests per minute per key and 50 plots per batch).</p>"
        "<ul><li><strong>Cost.</strong> One credit per plot that comes back <code>ok</code>. <code>POST /v1/check</code> costs 1. <code>POST /v1/check-batch</code> and "
        "<code>POST /v1/report</code> cost 1 per plot. A plot that fails (for any reason, including a server fault or a bad shape) is refunded, so you are charged only for plots that returned a result. "
        "A report served from the short report cache is charged the same, because you still receive a report of those plots. Other endpoints do not charge credits, but a key with no credits is refused with 402 on every endpoint that has a rate limit.</li>"
        "<li><strong>401</strong> <code>invalid_api_key</code>: the key is unknown or revoked.</li>"
        "<li><strong>402</strong> <code>credits_exhausted</code>: not enough credits. The body carries <code>credits_remaining</code> and <code>buy_url</code> "
        "(<code>buy_url</code> is null when this server sells no credits). A batch is all or nothing: it is refused whole if the balance is below the plots it holds.</li>"
        "<li><strong><code>X-Credits-Remaining</code></strong> is sent on successful keyed calls to the three endpoints above.</li></ul>"
        "<p>Buying credits works only on servers whose operator has switched billing on; whether this one has is shown by <code>buy_url</code> in a 402 and by "
        "<code>GET /v1/billing/packs</code> (404 when billing is off). The key is shown once after payment; the server keeps only a hash of it.</p>"
        "<p>People can buy without code on the <a href=\"/buy.html\">Buy credits page</a>, which does the checkout and claim steps below in the browser (only when this server sells credits).</p>"
        "<p>Claiming the key: <code>POST /v1/billing/checkout</code> returns a one-time <code>claim_token</code> next to the payment <code>reference</code>. Keep the token on the buyer's side "
        "(for example in <code>sessionStorage</code>) before sending them to Paystack, because the callback URL carries only the reference. After paying, the callback page sends "
        "<code>POST /v1/billing/claim</code> with <code>{\"reference\", \"claim_token\"}</code> and receives the key once (<code>202</code> until the payment is confirmed, <code>410</code> after it was claimed). "
        "The reference alone cannot claim a key. A wrong token answers <code>404</code>, the same as an unknown reference, and does not use up the claim. "
        "If the token is lost the key cannot be claimed; ask the operator.</p>"
    ))

    agents = _section("agents", 2, "For AI agents and MCP", (
        "<p><a href=\"/llms.txt\">/llms.txt</a> is a plain-text brief of this API in the llms.txt layout, written so an agent states results honestly. "
        "<a href=\"/openapi.json\">/openapi.json</a> is the schema for generating clients. The repository also ships a stdio MCP server: run <code>python -m mcp_server</code> "
        "and it exposes the tools <code>check_deforestation</code>, <code>check_many</code>, <code>recent_alerts</code> and <code>coverage_info</code>. Setup is in the README section "
        f"\"Use from agents and LLMs\" in the <a href=\"{REPO}\">repository</a>.</p>"
    ))

    links = _section("links", 2, "Licence, data and source", (
        f"<p>Open source under AGPL-3.0: <a href=\"{REPO}\">github.com/Abydin/deforestation-api</a>. The data sources, their licences and the attribution to show are listed in "
        f"<a href=\"{REPO}/blob/main/DATA-LICENCES.md\">DATA-LICENCES.md</a>. If you show results to people, show the attribution that comes in the response. Raw schema: <a href=\"/openapi.json\">/openapi.json</a>.</p>"
    ))

    limits_sec = _this_server() + _section("limits-compare", 2, "Public server and self-hosted limits", _limits_compare()
        + "<p>Run your own copy to change them: set the matching environment variable (see the README). Limits are per process, so run one worker.</p>")

    toc_items = [
        ("summary", "Overview"), ("what-it-does", "What it does"), ("quickstart", "Quick start"), ("try-it", "Try it"),
        ("reference", "Endpoint reference"), ("ref-v1-check", "POST /v1/check"), ("response-check", "Check response"), ("ref-v1-check-batch", "POST /v1/check-batch"),
        ("ref-v1-imagery", "POST /v1/imagery"), ("ref-v1-imagery-dates", "POST /v1/imagery-dates"), ("ref-v1-report", "POST /v1/report"), ("ref-v1-fires", "POST /v1/fires"), ("ref-v1-dist-alerts", "POST /v1/dist-alerts"), ("ref-health", "GET /health"),
        ("choosing", "Choosing options"), ("options-explained", "Every option"), ("result-fields", "Every result field"), ("reading-results", "Reading results"), ("this-server", "Limits (live)"), ("errors", "Errors"),
        ("headers", "Headers"), ("api-keys", "API keys and credits"), ("agents", "AI agents and MCP"), ("faq", "FAQ"), ("links", "Licence and source"),
    ]
    toc = "".join(f'<li><a href="#{i}">{e(t)}</a></li>' for i, t in toc_items)

    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">\n'
        + seo.head(base_url, "/api-docs", seo.DOCS_TITLE, seo.DOCS_DESC, seo.docs_graph(base_url, faq_items())) + "\n"
        '<link rel="stylesheet" href="/api-docs.css">\n<script src="/api-docs.js" defer></script>\n</head>\n<body>\n'
        '<a class="skip" href="#main">Skip to the documentation</a>\n'
        '<header class="top"><a class="brand" href="/">Global deforestation check</a><span class="spacer"></span><a href="/">Map and form</a><a href="/openapi.json">OpenAPI</a>'
        f'<a href="{REPO}">GitHub</a></header>\n'
        f'<div class="page"><nav class="toc" aria-label="On this page"><p class="toc-title">On this page</p><ol>{toc}</ol></nav>\n'
        f'<main id="main">{summary}{what}{quick}{try_it}{reference}{choosing}{options_explained}{result_fields}{reading}{limits_sec}{_error_section()}{headers}{credits}{agents}{_faq_section()}{links}'
        '<footer><p>Tree cover loss from satellite data, not a legal finding of deforestation, and not enough on its own for EUDR or other due diligence.</p></footer></main></div>\n'
        '</body>\n</html>\n'
    )

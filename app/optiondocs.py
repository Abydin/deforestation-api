"""The plain-language explanation of every request option and every result field, in ONE place.

The web form and its help block, /api-docs, the request models (so /openapi.json), llms.txt and the README all read the same strings from
here, so they cannot drift. Each option has three parts: what it is, when you would change it, and what it changes in the result.
Defaults and limits are read from the modules that own them. Nothing here is computed from a request.
"""
from . import batch, forest_typology, hansen, nasa, recent

LATEST = hansen.LATEST_YEAR
MAX_SIDE = hansen.MAX_SIDE_DEG

MIN_CANOPY_FIELD = (
    "Canopy threshold, percent (1 to 100, default 30). A 30 m pixel counts as forest only if Hansen's tree cover in the year 2000 was at least this "
    "high, and loss is counted only on those pixels. Higher is stricter (only dense forest, smaller forest_ha_2000 and usually less loss); lower also "
    "counts sparse trees, savanna and tree crops. 30 is a common default, 10 or 15 are also used. Keep it the same when you compare plots and say which you used."
)

MIN_CANOPY_PARAGRAPH = (
    "min_canopy is the tree canopy closure, in percent, that a 30 m pixel needed in the year 2000 (Hansen treecover2000) to count as forest. "
    "Loss is counted only on pixels at or above it, so forest_ha_2000, forest_ha_at_from_year and loss_ha_between all change with it. "
    "Higher is stricter: only dense forest counts. Lower also counts sparse tree cover, savanna and tree crops. 30 is the common default and other "
    "values such as 10 or 15 are used too; this API applies no legal definition. Pick one value, use it for every plot you compare, and say which "
    "you used. The map overlay on the web page is not filtered by canopy, and the result is gross tree cover loss, not deforestation."
)

# name -> (what it is, when you would change it, what it changes in the result)
OPTIONS = {
    "geometry": (
        "The plot to check, as a GeoJSON Polygon or MultiPolygon in longitude, latitude order (EPSG:4326).",
        f"Draw it on the map or paste it; split a big area into pieces, because the bounding box may be at most {MAX_SIDE:g} degree wide and tall (a public server may allow less) and latitudes must be between -60 and 80.",
        "Everything in the result is measured inside this shape, so a loose outline pulls in neighbouring land and a tight one misses the edges.",
    ),
    "from_year": (
        "The baseline year: loss is counted after it, so 2020 counts loss from 2021 on (2000 or later, and before to_year).",
        "Set it to the year your question starts from, for example 2020 for the EUDR cut-off of 31 December 2020.",
        "forest_ha_at_from_year (the forest still standing at that year) and loss_ha_between, which counts only years after it.",
    ),
    "to_year": (
        f"The last year to count loss in, at most {LATEST}.",
        "Lower it to ask what had happened by an earlier year; leave it at the latest year to see everything the data holds.",
        "loss_ha_between, and which comparisons run: those built on 2020 maps are skipped when to_year is 2020 or earlier. The newest year is partial evidence.",
    ),
    "min_canopy": (MIN_CANOPY_FIELD, "", ""),
    "baseline": (
        'Compares Hansen forest with the ESA WorldCover 2020 tree cover map: "worldcover2020" (the default) or "none" to skip it.',
        "Skip it for a faster answer or a big batch; keep it when you want to know whether a second, independent map agrees.",
        "Adds the worldcover2020 block, datasets_disagree and disagreement_note. It is skipped on its own when to_year is 2020 or earlier, and asking for it explicitly then is an error (invalid_baseline).",
    ),
    "jrc_baseline": (
        "Compares Hansen forest with the EU JRC Global Forest Cover 2020 map, the reference map for EUDR, on by default; false skips it.",
        "Keep it for EUDR style screening; skip it for speed or when you only need the Hansen numbers.",
        "Adds or removes the jrc_gfc2020 block (forest area on that map and Hansen loss after 2020 on and outside it). Skipped when to_year is 2020 or earlier. It is a risk reference, not legal proof.",
    ),
    "natural_forest_baseline": (
        "Checks which Hansen forest is natural forest and which may be plantation or tree crop, using the Natural Forests of the World 2020 map; on by default, false skips it.",
        "Keep it when plantations or tree crops are likely on the plot; skip it for speed. On a public server it is off unless the operator opted in (licence terms unresolved), and the operator can switch it off at any time; then the block says so.",
        "Adds or removes the natural_forest_2020 block, including the Hansen forest it does not call natural. Skipped when to_year is 2020 or earlier.",
    ),
    "forest_typology_baseline": (
        "Adds the Forest Typology v2 BETA: area by forest type (primary, regenerating, planted, plantation, tree crops) in from_year and to_year; on by default, false skips it.",
        "Keep it for a rough view of what kind of forest changed; skip it for speed. It is a beta with no published accuracy for the annual series, its licence is unverified at source, and a class change is not validated change. On a public server it is off unless the operator opted in.",
        "Adds or removes the forest_typology block. The years it reads are clamped into 2017 to 2025 and the block says when that happened.",
    ),
    "typology_years": (
        f"An optional list of years ({forest_typology.YEAR_MIN} to {forest_typology.YEAR_MAX}, at most {forest_typology.MAX_YEARS}, no repeats) for a year-by-year table of area per forest type.",
        "Use it only when you want the whole series; by default only from_year and to_year are read.",
        "Adds one column per year to forest_typology.area_ha_by_year. Each extra year is another set of tiles to read, so it is slower.",
    ),
    "recent_activity": (
        "Adds forest alerts and active fires for the plot; on by default, false skips them.",
        "Set it to false for a faster answer or a big batch, or when you only want the yearly Hansen numbers. On a public server these sources may be off anyway.",
        "Adds or removes the recent_activity block. Alerts and fires are hints, not proof, and a block that is unavailable means unknown, not clean.",
    ),
    "alert_days": (
        f"How many days back to look for forest alerts (1 to 365, default {recent.DEFAULT_ALERT_DAYS}).",
        "Raise it to catch older alerts, lower it to see only the newest.",
        "recent_activity.alerts: the alert area counted in the window (alert_ha_in_window). It does not change the yearly loss numbers.",
    ),
    "alert_source": (
        "Which alert dataset to use: auto (the default), gfw_integrated_alerts, wur_radd_alerts or opera_dist_alert.",
        "Leave it on auto; name one only to compare sources or to use the one that covers your region.",
        "recent_activity.alert_source and the alerts block. With auto the first source that returns data is used: GFW integrated alerts, then RADD, then DIST-ALERT. Alerts exist for the tropics only.",
    ),
    "dist_days": (
        f"How many days back to look when DIST-ALERT is the alert source (1 to 90, default {recent.DEFAULT_DIST_DAYS}).",
        "Only matters when DIST-ALERT is used, which is the last resort and unverified.",
        "recent_activity.dist_alert: the window for its alert area.",
    ),
    "fires_days": (
        f"How many days back to look for active fires (1 to {nasa.RECENT_FIRES_MAX_DAYS}, default {recent.DEFAULT_FIRES_DAYS}).",
        "Raise it to see fires from further back, lower it to see only the latest.",
        "recent_activity.fires: the count of detections inside the plot in the window.",
    ),
    "fires_source": (
        f"Which NASA FIRMS satellite source to read fires from (default {nasa.FIRMS_SOURCE}).",
        "Leave it unset unless you need a specific sensor.",
        "recent_activity.fires.source and the detections returned. Needs a FIRMS key on the server.",
    ),
    "geojson": (
        f"For a batch: a GeoJSON FeatureCollection of up to {batch.MAX_PLOTS} Polygon, MultiPolygon or Point features. Send this or csv, not both.",
        "Use it when you already have polygons for your plots; a Point becomes a circle or square (see shape and default_radius_m).",
        "One result per feature, in the order sent. The feature id, or properties.id or name, becomes the plot id. One bad plot does not fail the others.",
    ),
    "csv": (
        f"For a batch: CSV text with columns id,lat,lon and an optional radius_m (latitude before longitude, header row optional), up to {batch.MAX_PLOTS} rows. Send this or geojson, not both.",
        "Use it when you have points such as farm gates or sample sites and no outlines.",
        "Each row becomes a circle or square around the point, then one result per row. Rows that cannot be read are reported as failed plots.",
    ),
    "shape": (
        "What a point becomes: a circle (radius_m is the radius) or a square (radius_m is half the side).",
        "Match the real plot: a 100 m circle is about 3.1 ha, a 100 m square is 4 ha.",
        "The area checked around each point, so area_ha and every hectare figure for it.",
    ),
    "default_radius_m": (
        f"The radius in metres used for a point that carries none ({batch.MIN_RADIUS_M:g} to {batch.MAX_RADIUS_M:g}, default {batch.DEFAULT_RADIUS_M:g}).",
        "Set it to the typical size of your plots; a radius_m on a row or feature overrides it for that one.",
        "The area checked around points without their own radius, so their hectare figures.",
    ),
}

WEB_ONLY = {  # the web form has two controls that are not request fields
    "imgdate": "The date of the single-day satellite picture on the map (NASA GIBS). Change it to look for a cloud-free day. It only changes the map picture, not the result numbers.",
    "alertdays_layer": "The alert map layer shows alerts from the last N days. It changes the map overlay only; the alert_days option above is what the check uses.",
}


def what(name):
    return OPTIONS[name][0]


def text(name):
    """One paragraph for the request model description (so /openapi.json): what it is, when to change it, what it changes."""
    w, when, changes = OPTIONS[name]
    if not when:
        return w
    return f"{w} When to change it: {when} What it changes: {changes}"


def rows():
    """(name, what, when, changes) for every option, for the docs table and llms.txt. min_canopy is expanded from its own paragraph."""
    out = []
    for name, (w, when, changes) in OPTIONS.items():
        if name == "min_canopy":
            w, when, changes = (
                "The tree canopy percent a 30 m pixel needed in the year 2000 to count as forest (1 to 100, default 30).",
                "Raise it to look at dense forest only, lower it (10 or 15) to count sparse cover, savanna and tree crops. Keep it the same across plots you compare.",
                "forest_ha_2000, forest_ha_at_from_year and loss_ha_between, because loss is counted only on pixels at or above it. It is not a legal definition.",
            )
        out.append((name, w, when, changes))
    return out


# field -> (what it means, what it does NOT mean). Every field named here exists in the /v1/check response (tests/test_option_docs.py checks).
RESULT_MEANINGS = (
    ("summary", "A short paragraph you can quote: the loss, the forest it is measured against, and how the comparison map agrees.",
     "A finding of deforestation or legality. It always ends with the due diligence caveat; quote it whole."),
    ("area_ha", "The area of your polygon in hectares.", "The area of forest. Most of a plot is often not forest."),
    ("forest_ha_2000", "Hectares inside the plot whose tree canopy in the year 2000 was at least min_canopy percent. This is the starting forest.",
     "The forest that exists today. Trees lost since, and trees that grew after 2000, are not reflected."),
    ("forest_ha_at_from_year", "forest_ha_2000 minus the loss up to and including from_year: the forest left standing at your baseline year.",
     "The forest on the ground at from_year in any other sense. It is Hansen's estimate, and tree cover gain after 2000 is ignored."),
    ("loss_ha_between", "Hectares of that forest with tree cover loss detected after from_year, up to and including to_year. This is the headline number.",
     "Proven deforestation. It counts plantation harvest, fire and storm damage too. 0 means none was detected in this dataset, not that nothing happened."),
    ("loss_ha_by_year", "The same loss split by the year it was detected, keyed by year as a string. It covers every year since 2001, including years before from_year.",
     "A total for your period: its sum is larger than loss_ha_between when it holds years up to from_year. A missing year means no loss detected, and the newest year is partial."),
    ("sub_pixel_plot", "Present and true only when the plot is smaller than one 30 m pixel; forest and loss then come from the pixel it touches, scaled to the plot area.",
     "A precise measurement. Treat it as a rough indication. It is absent for ordinary plots."),
    ("datasets_disagree", "true when Hansen and ESA WorldCover forest at 2020 differ by more than half of the larger figure and by more than 1 ha; null when the comparison did not run.",
     "A verdict on which map is right. It is a prompt to look at the plot before trusting the numbers."),
    ("disagreement_note", "The reason in plain words when datasets_disagree is true, otherwise null.", "An explanation of the cause. It states the two figures, not why they differ."),
    ("worldcover2020", "The ESA WorldCover 2020 comparison: its tree cover, how much overlaps Hansen forest, and Hansen loss after 2020 on and outside it.",
     "Ground truth. It is a 2020 snapshot at 10 m with different definitions and sensors. available: false means skipped or unreadable, not zero."),
    ("jrc_gfc2020", "The EU JRC 2020 forest map (the EUDR reference map) compared with Hansen: JRC forest area and Hansen loss after 2020 on and outside it.",
     "EUDR compliance or proof. It is a risk reference with known weak spots (smallholder oil palm, cocoa, coffee). It has its own disagreement flag that never changes the top level one."),
    ("natural_forest_2020", "A model estimate of which Hansen forest is natural forest and which may be plantation or tree crop (hansen_forest_not_natural_ha_2020).",
     "A finding that something is a plantation. It is a 2020 probability map, accuracy varies by region, and licence terms are unresolved."),
    ("forest_typology", "A BETA forest type by year (primary, regenerating, planted, plantation, tree crops, other land) in from_year and to_year.",
     "Validated change. A class change between two years can be model noise, and no accuracy is published for the annual series."),
    ("recent_activity", "Forest alerts and active fires for the plot over the look-back windows, with the source used and the freshest alert date.",
     "Proof of clearing, or of nothing. An alert or fire is a hint, alerts exist for the tropics only, and available: false means unknown, not clean."),
    ("imagery", "Suggested layers, tile URLs and dry-season dates for a before and after satellite view (NASA GIBS, 30 m), plus the same suggestion for every year with coverage (imagery.years) so a page can step through any year, or a reason when a year has no imagery.",
     "Evidence. Single-day images can be cloudy and 30 m cannot show small clearings. The loss numbers come from Hansen, not from these images."),
    ("method", "What the numbers are and are not: dataset, forest definition, disagreement rules.", "Optional reading. Quote it with the numbers."),
)

OPTIONS_INTRO = "Every option you can send, in plain words: what it is, when you would change it, and what it changes in the result."


def web_options_html():
    """The 'Explain every option' list for the web page, escaped. Built here so the page shows the same strings as /api-docs and /openapi.json."""
    from html import escape as e
    items = []
    for name, w, when, ch in rows():
        items.append(f"<dt><code>{e(name)}</code></dt><dd>{e(w)} <b>When to change it:</b> {e(when)} <b>What it changes:</b> {e(ch)}</dd>")
    for name, w in WEB_ONLY.items():
        items.append(f"<dt><code>{e(name.replace('_layer', ''))}</code> (map only)</dt><dd>{e(w)}</dd>")
    return "<dl>" + "".join(items) + "</dl>"


def web_markers(html):
    """Fill the <!--what:NAME-->, <!--web:NAME--> and <!--options--> markers of web/index.html."""
    import re
    from html import escape as e
    html = re.sub(r"<!--what:([a-z_]+)-->", lambda m: e(what(m.group(1))), html)
    html = re.sub(r"<!--web:([a-z_]+)-->", lambda m: e(WEB_ONLY[m.group(1)]), html)
    return html.replace("<!--options-->", web_options_html())

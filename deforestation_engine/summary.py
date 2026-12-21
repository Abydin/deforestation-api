"""Plain-language summary of a /v1/check result, safe for an LLM to quote.

Rules this module keeps (tests enforce them):
- It reports what the data measured (tree cover loss, alerts, fires), never a legal conclusion.
- It never says "deforestation-free", "compliant", "safe" or "clean". Zero loss is "no tree cover loss
  was detected in this dataset", and missing data is "unknown", not "none".
- Every summary ends with the due-diligence caveat.
"""
from . import hansen

SMALL_PLOT_HA = 1.0  # under this, say what the 30 m pixel size means for the figures

# Shared by /api-docs, /llms.txt and the README (tests keep the three in sync).
SMALL_PLOT_GUIDE = (
    "A Hansen pixel is about 30 m (roughly 0.08 ha near the equator), so a plot under 1 ha is only a handful of pixels, and a plot "
    "smaller than one pixel is read from the pixel it touches (`sub_pixel_plot` is true). One pixel can then be a large share of the plot, "
    "so a single loss pixel moves the loss figure a lot. For these plots the `summary` adds one sentence saying how many pixels the plot is "
    "and what share one pixel is. Treat the loss figure as a flag to look at, not a measurement, and check the plot against imagery. "
    "The EU JRC comparison block can be `available: false` for a plot of any size when its data host is slow or erroring; "
    "that block's `reason` names the cause (slow or erroring), and retrying later usually works. Other comparison blocks give a shorter reason."
)

CAVEAT = (
    "This is tree cover loss from satellite data, not a legal finding of deforestation, "
    "and it is not enough on its own for EUDR or other due diligence."
)


def _ha(v):
    return f"{v:,.1f}" if v >= 0.1 or v == 0 else f"{v:.2f}"


def _loss_sentence(out):
    area, forest, loss = out["area_ha"], out["forest_ha_at_from_year"], out["loss_ha_between"]
    y0, y1, canopy = out["from_year"], out["to_year"], out["min_canopy"]
    if forest <= 0:
        return (
            f"Hansen found no tree cover of at least {canopy} percent canopy in this {_ha(area)} ha area at {y0}, "
            f"so there was no forest at that threshold to lose. A different min_canopy may give another answer."
        )
    pct = 100.0 * loss / forest
    if loss <= 0:
        return (
            f"Hansen detected no tree cover loss between {y0} and {y1} in this {_ha(area)} ha area "
            f"({_ha(forest)} ha of tree cover at {canopy} percent canopy or more at {y0})."
        )
    return (
        f"Hansen detected {_ha(loss)} ha of tree cover loss between {y0} and {y1} in this {_ha(area)} ha area, "
        f"{pct:.1f} percent of the {_ha(forest)} ha of tree cover (canopy {canopy} percent or more) present at {y0}."
    )


def _small_plot_sentence(out, lat):
    """One plain sentence for a plot under 1 ha, from the real area and the Hansen pixel area at this latitude."""
    if lat is None:
        return None
    area = out["area_ha"]
    if not 0 < area < SMALL_PLOT_HA:
        return None
    px = hansen.pixel_area_ha(lat)
    n = area / px
    if n >= 1 and out.get("sub_pixel_plot"):
        # Over one pixel in area, yet sub_pixel_plot is set. The flag comes from one clipped piece (a plot crossing a tile edge is
        # analysed in pieces and combine() promotes it), so it proves nothing about the whole plot: say "part of this plot".
        return (
            "Part of this plot is thin enough that some of its figures come from the pixels it touches rather than from pixel centres "
            f"(about {n:.1f} Hansen pixels in total); treat the loss figure as a flag to look at, not a measurement."
        )
    if n < 1:
        return (
            f"This plot is smaller than one Hansen pixel (30 m, about {_ha(px)} ha) and covers about {100 * n:.0f} percent of one pixel, "
            "so its figures come from the pixel it touches; treat the loss figure as a flag to look at, not a measurement."
        )
    return (
        f"This plot is about {n:.1f} Hansen pixels (30 m); one pixel is {100 / n:.0f} percent of it, "
        "so treat the loss figure as a flag to look at, not a measurement."
    )


def _baseline_sentence(out):
    wc = out.get("worldcover2020")
    if wc is None:
        return None
    if not wc.get("available"):
        return f"The ESA WorldCover 2020 comparison was not available ({wc.get('reason', 'no reason given')})."
    base = (
        f"ESA WorldCover 2020 counts {_ha(wc['worldcover_forest_ha_2020'])} ha of tree cover against "
        f"Hansen's {_ha(wc['hansen_forest_ha_2020'])} ha in 2020."
    )
    flag = out.get("datasets_disagree")
    if flag:
        return base + " The two datasets disagree by more than the warning threshold, so inspect this plot before relying on either number."
    if flag is False:
        return base + " They agree within the warning threshold, which does not make either one ground truth."
    return base


def _jrc_sentence(out):
    j = out.get("jrc_gfc2020")
    if j is None:
        return None
    if not j.get("available"):
        return f"The EU JRC 2020 forest map comparison was not available ({j.get('reason', 'no reason given')})."
    on = j["loss_ha_after_2020_on_jrc_forest"]
    s = (
        f"The EU JRC 2020 forest map, the EUDR reference map, shows {_ha(j['jrc_forest_ha_2020'])} ha of forest here against "
        f"Hansen's {_ha(j['hansen_forest_ha_2020'])} ha, and {_ha(on)} ha of the Hansen tree cover loss after 2020 falls on pixels it maps as forest"
    )
    if j.get("datasets_disagree"):
        s += "; the two disagree by more than the warning threshold, so inspect this plot"
    return s + " (that map overestimates forest in some tree crops and is a risk reference, not legal proof)."


def _natural_forest_sentence(out):
    nf = out.get("natural_forest_2020")
    if nf is None:
        return None
    if not nf.get("available"):
        return f"The Natural Forests of the World 2020 check was not available ({nf.get('reason', 'no reason given')})."
    hansen_ha, on = nf["hansen_forest_ha_2020"], nf["loss_ha_after_2020_on_natural_forest"]
    if hansen_ha > 0:
        s = (
            f"The Google DeepMind and WRI Natural Forests of the World 2020 map, a model estimate, calls {_ha(nf['both_forest_ha_2020'])} ha of the "
            f"{_ha(hansen_ha)} ha of Hansen forest at 2020 natural forest and {_ha(nf['hansen_forest_not_natural_ha_2020'])} ha not natural forest "
            f"(possibly plantation, tree crops or other land use), and {_ha(on)} ha of the Hansen loss after 2020 falls on natural forest"
        )
    else:
        s = (
            f"The Google DeepMind and WRI Natural Forests of the World 2020 map, a model estimate, shows {_ha(nf['natural_forest_ha_2020'])} ha of natural "
            f"forest here where Hansen shows no forest at 2020, and {_ha(on)} ha of the Hansen loss after 2020 falls on natural forest"
        )
    return s + " (accuracy varies by region, and it is not legal proof or an EUDR forest definition)."


def _forest_typology_sentence(out):
    ft = out.get("forest_typology")
    if ft is None:
        return None
    if not ft.get("available"):
        return f"The Forest Typology v2 beta check was not available ({ft.get('reason', 'no reason given')})."
    y0, y1 = ft["years"]["from_year_used"], ft["years"]["to_year_used"]
    areas = ft["area_ha_by_year"]

    def natural(y):
        a = areas[str(y)]
        return a["primary_forest"] + a["naturally_regenerating_forest"]

    s = (
        "The Forest Typology (ForTy) v2 beta, an early-release model estimate with no published accuracy for its annual series, "
        f"classes {_ha(natural(y0))} ha of this area as natural forest in {y0}"
    )
    tr = ft.get("transition")
    if tr:
        to = tr["natural_forest_to_ha"]
        s += (
            f" and {_ha(natural(y1))} ha in {y1}; {_ha(tr['natural_forest_to_planted_plantation_or_tree_crops_ha'])} ha classed as natural forest in {y0} is classed as "
            f"planted forest, plantation or tree crops in {y1} and {_ha(to['other_land'])} ha as other land"
        )
    return s + " (a change of class between years is not validated change, and this is not legal proof or an EUDR forest definition)."


def _recent_sentences(out):
    ra = out.get("recent_activity") or {}
    if not ra.get("requested", False):
        return ["Recent alerts and fires were not requested."]
    parts = []
    alerts = ra.get("alerts") or {}
    if alerts.get("available"):
        src = ra.get("alert_source")
        if "alert_ha_in_window" in alerts:
            s = f"{src} reported {_ha(alerts['alert_ha_in_window'])} ha of alerts in the last {alerts.get('days', '?')} days"
            if ra.get("alert_freshest_date"):
                s += f", newest on {ra['alert_freshest_date']}"
            parts.append(s + ". Alerts are hints, and no alert does not prove nothing happened.")
        else:
            parts.append(f"{src} returned data; the newest alert in the area was on {ra.get('alert_freshest_date')}. Alerts are hints, not proof.")
    else:
        parts.append(
            "No forest alert source returned data for this area, so near real time alert status is unknown. "
            "That is different from no clearing."
        )
    fires = ra.get("fires") or {}
    if fires.get("available"):
        n = fires.get("count", 0)
        parts.append(
            f"NASA FIRMS saw {n} active fire detection{'s' if n != 1 else ''} in the last {fires.get('days', '?')} days. "
            "A fire is not proof of clearing, and clearing without fire is not seen."
        )
    else:
        parts.append("Active fire data was not available, so fire status is unknown.")
    return parts


def summarize_check(out, lat=None):
    """One paragraph. `out` is the /v1/check response dict (before or after the summary key is added).
    `lat` is the plot's latitude; without it the pixel size is unknown and the small-plot sentence is left out."""
    sentences = [_loss_sentence(out), _small_plot_sentence(out, lat), _baseline_sentence(out), _jrc_sentence(out), _natural_forest_sentence(out), _forest_typology_sentence(out), *_recent_sentences(out), CAVEAT]
    return " ".join(s for s in sentences if s)

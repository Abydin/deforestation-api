"""Before and after satellite imagery suggestions for a check, from NASA GIBS only. Pure functions, no network.

Nothing here fetches, renders or stores an image. For a plot's latitude and the two years of a check it says which GIBS layer to
show, the tile URL template (taken from deforestation_engine.overlays, never repeated here), the credit text and a suggested date inside the local
dry season, or why a year has no imagery. The web page then loads the tiles straight from NASA.

Facts checked live against the GIBS WMTS capabilities (https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/1.0.0/WMTSCapabilities.xml)
and by fetching tiles on 2026-12-14:
- HLS_S30_Nadir_BRDF_Adjusted_Reflectance (Sentinel-2, 30 m): dates 2015-11-28 to the present, daily dimension. Tiles exist only where a pass
  was processed that day. In 30-day dry-season samples of three 10 km tiles, 2015 had no data, 2016 had 2 to 5 days with data, 2020 and 2025 had
  6 to 14. So, in those samples, it was usable from 2016 only (a small sample, not a coverage guarantee).
- HLS_L30_Nadir_BRDF_Adjusted_Reflectance (Landsat 8 and 9, 30 m): dates 2013-03-22 to the present, same daily dimension, 2 to 8 days with data
  in 30 (about one pass in 16 days per path).
An empty day is served as a small transparent PNG, so a missing day looks like a blank map, not an error. That is why the suggested date is only
a starting point and the page looks for the nearest day with data.
"""
from datetime import date, timedelta

from . import overlays

S30 = "gibs_hls_s30"
L30 = "gibs_hls_l30"
S30_FIRST_USABLE = date(2016, 1, 1)  # GIBS dates start 2015-11-28 but the first full year with usable coverage is 2016
L30_FIRST = date(2013, 3, 22)  # first date of HLS_L30 in GIBS
LATENCY_DAYS = 3  # HLS reaches GIBS a few days after the pass; later dates would be blank
SEARCH_DAYS = 15  # the page looks this many days either side of the suggested date for a day that has data
TROPIC = 23.5

# (id, latitude test, month, day, label). Chosen by the latitude of the plot centre, so no country or crop is hard coded.
SEASONS = (
    ("northern_extratropics", "latitude above 23.5 N", 7, 15, "northern summer, leaves on and snow free (mid July)"),
    ("northern_tropics", "latitude 0 to 23.5 N", 2, 1, "northern tropics dry season (December to March), 1 February"),
    ("southern_tropics", "latitude 23.5 S to 0", 8, 1, "southern tropics dry season (June to September), 1 August"),
    ("southern_extratropics", "latitude below 23.5 S", 1, 15, "southern summer, leaves on (mid January)"),
)

RULE = (
    "The suggested date is in the local dry or leaf-on season, chosen from the latitude of the plot centre: above 23.5 N mid July, 0 to 23.5 N "
    "1 February, 23.5 S to 0 1 August, below 23.5 S mid January. Near the equator (within 5 degrees) there is no reliable dry season, so expect more cloud. "
    f"Each layer only has data on some days at any spot, so look up to {SEARCH_DAYS} days either side."
)
NOTE = (
    "Single-day satellite images can be cloudy, and each day only covers part of the map, so a blank area can mean no pass that day, not no land. "
    "Imagery is 30 m per pixel (NASA HLS), too coarse to see individual trees or small clearings. It is for context only: tree cover loss in the "
    "result is measured from the Hansen dataset, not from these images, and a visible change is not proof of deforestation."
)


def season_for(lat):
    """(id, rule text, month, day, label) for a plot centre latitude."""
    if lat >= TROPIC:
        return SEASONS[0]
    if lat >= 0:
        return SEASONS[1]
    if lat >= -TROPIC:
        return SEASONS[2]
    return SEASONS[3]


def _layer_for(target):
    """The layer id to use for a target date, or None when GIBS has no usable 30 m data that early."""
    if target >= S30_FIRST_USABLE:
        return S30
    if target >= L30_FIRST:
        return L30
    return None


def _period(year, lat, today, layers):
    season_id, _, month, day, label = season_for(lat)
    target = date(year, month, day)
    cutoff = today - timedelta(days=LATENCY_DAYS)
    base = {"year": year}
    if year > today.year or (year == today.year and date(year, 1, 1) > cutoff):
        return {**base, "available": False, "layer_id": None, "reason": f"no imagery yet for {year}: it is in the future"}
    clamped = target > cutoff
    if clamped:
        target = cutoff  # this year's best season has not happened yet (or is too new): use the newest day GIBS can have
    layer_id = _layer_for(target)
    if layer_id is None:
        return {**base, "available": False, "layer_id": None,
                "reason": f"no 30 m imagery before {L30_FIRST.isoformat()} (NASA HLS Landsat starts then), so none for the {season_id.replace('_', ' ')} season of {year}"}
    layer = layers[layer_id]
    return {
        **base, "available": True, "layer_id": layer_id, "layer": layer["layer"], "name": layer["name"],
        "resolution_m": 30, "max_native_zoom": layer["max_native_zoom"], "url_template": layer["url"],
        "attribution": layer["attribution"], "suggested_date": target.isoformat(), "season": season_id,
        "date_is_newest_available": clamped, "search_days": SEARCH_DAYS,
        "coverage_start": (S30_FIRST_USABLE if layer_id == S30 else L30_FIRST).isoformat(),
    }


def _years(lat, today, layers):
    """Every year the page can offer, oldest first: the layer and the suggested date for that year. Years with no coverage are left out."""
    out = []
    for year in range(L30_FIRST.year, today.year + 1):
        p = _period(year, lat, today, layers)
        if p["available"]:
            out.append({"year": year, "layer_id": p["layer_id"], "suggested_date": p["suggested_date"], "date_is_newest_available": p["date_is_newest_available"]})
    return out


def _layer_table(used, layers):
    """The layers the years use, once each, so a year entry does not repeat a URL."""
    return {i: {"layer": layers[i]["layer"], "name": layers[i]["name"], "resolution_m": 30, "max_native_zoom": layers[i]["max_native_zoom"],
                "url_template": layers[i]["url"], "attribution": layers[i]["attribution"],
                "coverage_start": (S30_FIRST_USABLE if i == S30 else L30_FIRST).isoformat()} for i in used}


def suggest(lat, from_year, to_year, today=None):
    """The `imagery` block of a /v1/check response. lat is the plot centre latitude, today is only for tests."""
    today = today or date.today()
    layers = overlays.imagery_layers()
    season_id, test, _, _, label = season_for(lat)
    years = _years(lat, today, layers)
    return {
        "provider": "NASA GIBS (HLS Sentinel-2 and Landsat, 30 m)",
        "season": season_id, "season_rule": f"{test}: {label}", "rule": RULE, "search_days": SEARCH_DAYS,
        "before": _period(from_year, lat, today, layers),
        "after": _period(to_year, lat, today, layers),
        "years": years,
        "layers": _layer_table(sorted({y["layer_id"] for y in years}), layers),
        "acknowledgement": overlays.GIBS_ACK,
        "note": NOTE,
    }

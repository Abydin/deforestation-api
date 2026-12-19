"""What the drawing page needs to show satellite imagery and the loss and alert layers.

One source of truth for tile URLs, versions and credit text, served as GET /v1/overlays so the page
(and anyone else) never hardcodes a dataset version. Nothing here fetches an image: the browser loads
tiles straight from the providers. The only network call is the cached "newest version" lookup for the
alert datasets, which fails soft.

Licence checks for each source are recorded in DATA-LICENCES.md.
"""
from . import config, gfwalerts, hansen
from .nasa import UpstreamError

GIBS_BASE = "https://gibs.earthdata.nasa.gov/wmts/epsg3857/best"
GIBS_ACK = (
    "We acknowledge the use of imagery provided by services from NASA's Global Imagery Browse Services (GIBS), "
    "part of NASA's Earth Science Data and Information System (ESDIS)."
)
GFW_TILES = "https://tiles.globalforestwatch.org"
LOSS_VERSION = "v1.13"  # the GFW copy of Hansen GFC 2000 to 2025, same release as hansen.HANSEN_NAME
LOSS_YEAR_OFFSET = 2000  # blue channel = loss year - 2000

# (id, layer, name, matrix set, native max zoom, extension, note)
_IMAGERY = (
    ("gibs_viirs_noaa21", "VIIRS_NOAA21_CorrectedReflectance_TrueColor", "Satellite: VIIRS NOAA-21 daily, 250 m", "GoogleMapsCompatible_Level9", 9, "jpeg",
     "True colour, one day, about 250 m per pixel, so it shows landscape and big clearings, not single plots. Clouds are not removed."),
    ("gibs_modis_aqua", "MODIS_Aqua_CorrectedReflectance_TrueColor", "Satellite: MODIS Aqua daily, 250 m", "GoogleMapsCompatible_Level9", 9, "jpeg",
     "True colour, one day, about 250 m per pixel. Clouds are not removed. MODIS Terra is not offered: GIBS has no Terra imagery after 2026-12-02."),
    ("gibs_hls_s30", "HLS_S30_Nadir_BRDF_Adjusted_Reflectance", "Satellite: Sentinel-2 30 m (NASA HLS), patchy", "GoogleMapsCompatible_Level12", 12, "png",
     "Sentinel-2 at 30 m, but only where a satellite pass was processed on the chosen date, so most days show gaps. Try other dates."),
    ("gibs_hls_l30", "HLS_L30_Nadir_BRDF_Adjusted_Reflectance", "Satellite: Landsat 8/9 30 m (NASA HLS), patchy", "GoogleMapsCompatible_Level12", 12, "png",
     "Landsat 8 and 9 at 30 m, from 2013, but only where a pass was processed on the chosen date (about every 16 days at one spot), so most days show gaps. Try other dates."),
)


def imagery_layers():
    """The dated GIBS layers by id (the same dicts GET /v1/overlays serves), so other modules never repeat a URL."""
    return {i["id"]: i for i in _imagery()}


def _imagery():
    return [
        {
            "id": i, "name": name, "layer": layer, "max_native_zoom": zoom, "dated": True,
            "url": f"{GIBS_BASE}/{layer}/default/{{date}}/{matrix}/{{z}}/{{y}}/{{x}}.{ext}",
            "attribution": f'Imagery: <a href="https://nasa-gibs.github.io/gibs-api-docs/" target="_blank" rel="noopener">NASA GIBS</a>, part of NASA ESDIS. {GIBS_ACK}',
            "note": note,
        }
        for i, layer, name, matrix, zoom, ext, note in _IMAGERY
    ]


def _loss():
    return {
        "id": "umd_tree_cover_loss",
        "name": "Tree cover loss (Hansen/UMD)",
        "version": LOSS_VERSION,
        "year_offset": LOSS_YEAR_OFFSET,
        "first_year": 2001,
        "last_year": hansen.LATEST_YEAR,
        "max_native_zoom": 12,
        "url": f"{GFW_TILES}/umd_tree_cover_loss/{LOSS_VERSION}/dynamic/{{z}}/{{x}}/{{y}}.png?implementation=tcd_30",
        "attribution": "Tree cover loss: Hansen/UMD/Google/USGS/NASA, via Global Forest Watch (CC BY 4.0)",
        "note": (
            "Tree cover loss, not legal deforestation. Plantation harvest and fire count as loss. Shown for the years in the form above. "
            "The tiles are not filtered by canopy density, so this layer shows loss on every pixel that had tree cover in 2000 and can show more "
            "than the check counts at your min_canopy. Zoomed out, tiles are aggregated, so read pixels only when zoomed in."
        ),
    }


def _alert(dataset, name, hint):
    try:
        version, content_date = gfwalerts.latest(dataset)
        available, folder = True, version
    except UpstreamError:
        version = content_date = None
        available, folder = False, "latest"
    return {
        "id": dataset,
        "name": name,
        "available": available,
        "version": version,
        "content_date": content_date,
        "max_native_zoom": gfwalerts.MAX_ZOOM,
        "url": f"{GFW_TILES}/{dataset}/{folder}/dynamic/{{z}}/{{x}}/{{y}}.png?implementation=default",
        "attribution": "Alerts: GFW integrated deforestation alerts (UMD/GLAD and WUR) and RADD (WUR), via Global Forest Watch (CC BY 4.0)",
        "note": hint,
    }


def build():
    if not config.gfw_allowed():  # public mode: GFW states no usage terms for its tiles, so only the NASA GIBS imagery is offered
        return {"imagery": _imagery(), "loss": None, "alerts": [], "acknowledgement": GIBS_ACK, "gfw_disabled": config.GFW_DISABLED_REASON}
    return {
        "imagery": _imagery(),
        "loss": _loss(),
        "alerts": [
            _alert("gfw_integrated_alerts", "Forest alerts: integrated (GLAD-L, GLAD-S2, RADD), tropics",
                   "Alerts are a hint, not proof. They cover the tropics only, so a blank map is not a clean bill of health."),
            _alert("wur_radd_alerts", "Forest alerts: RADD radar, humid tropics",
                   "Alerts are a hint, not proof. They cover humid tropical forest only, so a blank map is not a clean bill of health."),
        ],
        "acknowledgement": GIBS_ACK,
    }

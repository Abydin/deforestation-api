"""Deployment switches read from the environment.

PUBLIC_MODE=true is for an instance anyone on the internet can reach. What it switches off by default:
  - Natural Forests of the World and Forest Typology (licence unresolved or unverified): always off, no override.
  - The shared-key paths, NASA FIRMS fires and OPERA DIST-ALERT, which spend the operator's own FIRMS and Earthdata credentials
    (DATA-LICENCES.md says not to hand them to third parties): off unless PUBLIC_ALLOW_SHARED_KEYS=true.
  - Everything read from Global Forest Watch tiles, the alert checks and the loss and alert map overlays (GFW states no usage
    terms): off unless PUBLIC_ALLOW_GFW=true.
It ships no street basemap unless the operator configures one, tightens the default limits, and allows no cross-origin callers
unless CORS_ORIGINS names them. What stays ON in public mode: Hansen tree cover loss, ESA WorldCover, the EU JRC GFC2020 map (its
licence is CC BY 4.0 per JRC's copyright.txt, not independently verified by us) and NASA GIBS imagery. Default is off, so a local run
behaves as before. Everything is read on each call
(not at import) so tests and operators see the current environment; the few import-time constants built from it are only
documentation text.
"""
import os

_TRUE = ("1", "true", "yes", "on")

PUBLIC_DISABLED_REASON = "disabled in public mode until licence terms are confirmed, see DATA-LICENCES.md"
SHARED_KEYS_DISABLED_REASON = (
    "disabled in public mode: it would spend this server's own NASA credentials for anonymous callers "
    "(operator opt-in: PUBLIC_ALLOW_SHARED_KEYS=true), see DATA-LICENCES.md"
)
GFW_DISABLED_REASON = (
    "disabled in public mode: Global Forest Watch states no usage terms for its tiles "
    "(operator opt-in: PUBLIC_ALLOW_GFW=true), see DATA-LICENCES.md"
)

# Defaults that apply only in public mode, and only when the matching env var is not set.
PUBLIC_RATE_LIMIT_PER_MIN = 10
PUBLIC_MAX_SIDE_DEG = 0.25
PUBLIC_MAX_BATCH_PLOTS = 10
PUBLIC_MAX_BODY_BYTES = 262144
RECENT_DISABLED_REASON = (
    "recent activity (forest alerts and fires) is off in public mode: it needs Global Forest Watch tiles or this server's own NASA "
    "credentials, see DATA-LICENCES.md"
)


def public_mode():
    return os.environ.get("PUBLIC_MODE", "").strip().lower() in _TRUE


def _flag(name):
    return os.environ.get(name, "").strip().lower() in _TRUE


def shared_keys_allowed():
    """FIRMS fires and DIST-ALERT use the operator's own credentials. Always allowed locally; in public mode only by opt-in."""
    return not public_mode() or _flag("PUBLIC_ALLOW_SHARED_KEYS")


def gfw_allowed():
    """GFW tile based alerts and the loss and alert overlays. Always allowed locally; in public mode only by opt-in."""
    return not public_mode() or _flag("PUBLIC_ALLOW_GFW")


def recent_allowed():
    """Is any source of the recent activity block on? (GFW alerts, or FIRMS and DIST-ALERT.)"""
    return gfw_allowed() or shared_keys_allowed()


def _number(name, cast, public_default, local_default):
    raw = os.environ.get(name, "").strip()
    if raw:
        try:
            return cast(raw)
        except ValueError:
            pass
    return public_default if public_mode() else local_default


def rate_limit_per_min():
    return _number("RATE_LIMIT_PER_MIN", int, PUBLIC_RATE_LIMIT_PER_MIN, 30)


def max_side_deg():
    return _number("MAX_SIDE_DEG", float, PUBLIC_MAX_SIDE_DEG, 1.0)


def max_batch_plots():
    return _number("MAX_BATCH_PLOTS", int, PUBLIC_MAX_BATCH_PLOTS, 50)


def max_body_bytes():
    """Largest accepted request body in bytes; 0 means no cap (the local default)."""
    return _number("MAX_BODY_BYTES", int, PUBLIC_MAX_BODY_BYTES, 0)


def cors_origins():
    """Allowed origins. CORS_ORIGINS wins when set; otherwise any origin locally and none in public mode."""
    raw = os.environ.get("CORS_ORIGINS")
    if raw is None or (not raw.strip() and not public_mode()):
        return [] if public_mode() else ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]


def basemap():
    """(url, attribution) of the street basemap, or None for the plain background.

    BASEMAP_URL wins in any mode. With none set, local mode keeps the OpenStreetMap default and public mode has no basemap,
    because OSM's tile policy is for light use and a public instance should use a provider chosen by its operator.
    """
    url = os.environ.get("BASEMAP_URL", "").strip()
    if url:
        return url, os.environ.get("BASEMAP_ATTRIBUTION", "").strip()
    if public_mode():
        return None
    return (
        "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    )


def web_config():
    """What the drawing page needs to know. Contains no secrets and never echoes a credential."""
    from . import forest_typology, natural_forest

    bm = basemap()
    return {
        "public_mode": public_mode(),
        "basemap": {"url": bm[0], "attribution": bm[1]} if bm else None,
        "layers": {
            "natural_forest": natural_forest.enabled(),
            "forest_typology": forest_typology.enabled(),
            "gfw": gfw_allowed(),  # alert days, loss and alert overlays
            "shared_keys": shared_keys_allowed(),  # FIRMS fires, DIST-ALERT
            "recent_activity": recent_allowed(),
        },
        "max_side_deg": max_side_deg(),
        "docs": not public_mode(),
    }

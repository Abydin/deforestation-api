"""Deployment switches read from the environment.

PUBLIC_MODE=true is for an instance anyone on the internet can reach. What it switches off by default:
  - Natural Forests of the World (licence unresolved) and Forest Typology (licence unverified): off unless the operator opts in with
    PUBLIC_ALLOW_NATURAL_FOREST=true and PUBLIC_ALLOW_FOREST_TYPOLOGY=true. Once allowed, NATURAL_FOREST_ENABLED=false and
    FOREST_TYPOLOGY_ENABLED=false still switch the layer off (the operator's kill switch), as they do outside public mode.
  - The shared-key paths, NASA FIRMS fires and OPERA DIST-ALERT, which spend the operator's own FIRMS and Earthdata credentials
    (DATA-LICENCES.md says not to hand them to third parties): off unless PUBLIC_ALLOW_SHARED_KEYS=true.
  - Everything read from Global Forest Watch tiles, the alert checks and the loss and alert map overlays (GFW states no usage
    terms): off unless PUBLIC_ALLOW_GFW=true.
It uses the OpenFreeMap vector basemap unless the operator configures another, tightens the default limits, and allows no cross-origin callers
unless CORS_ORIGINS names them. What stays ON in public mode: Hansen tree cover loss, ESA WorldCover, the EU JRC GFC2020 map (its
licence is CC BY 4.0 per JRC's copyright.txt, not independently verified by us) and NASA GIBS imagery. Default is off, so a local run
behaves as before. Everything is read on each call
(not at import) so tests and operators see the current environment; the few import-time constants built from it are only
documentation text.
"""
import html
import os
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

_TRUE = ("1", "true", "yes", "on")

PUBLIC_DISABLED_REASON = "disabled in public mode until licence terms are confirmed, see DATA-LICENCES.md"
NATURAL_FOREST_PUBLIC_REASON = PUBLIC_DISABLED_REASON[:-len(", see DATA-LICENCES.md")] + " (operator opt-in: PUBLIC_ALLOW_NATURAL_FOREST=true), see DATA-LICENCES.md"
FOREST_TYPOLOGY_PUBLIC_REASON = PUBLIC_DISABLED_REASON[:-len(", see DATA-LICENCES.md")] + " (operator opt-in: PUBLIC_ALLOW_FOREST_TYPOLOGY=true), see DATA-LICENCES.md"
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
PUBLIC_MAX_BATCH_PLOTS = 3
PUBLIC_ANON_DAILY_PLOTS_PER_IP = 30  # plots one client may check per UTC day on a public server; 0 switches the cap off
PUBLIC_MAX_BODY_BYTES = 262144
# Defaults of a self-hosted run (PUBLIC_MODE off), when the matching env var is not set.
LOCAL_RATE_LIMIT_PER_MIN = 30
PUBLIC_IMAGERY_RATE_LIMIT_PER_MIN = 60  # /v1/imagery only builds tile links, no analysis, so it gets its own, higher bucket
LOCAL_IMAGERY_RATE_LIMIT_PER_MIN = 180
LOCAL_MAX_SIDE_DEG = 1.0
LOCAL_MAX_BATCH_PLOTS = 50
# A batch stops STARTING plots after this many seconds: base + per_plot * plots, so a public batch is bounded by its size
# (3 plots: 60 s) instead of the 600 s local default. A plot already started still ends within REQUEST_TIMEOUT_S.
PUBLIC_BATCH_BASE_S = 30.0
PUBLIC_BATCH_PER_PLOT_S = 10.0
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


def natural_forest_allowed():
    """Natural Forests of the World (licence unresolved). Always allowed locally; in public mode only by opt-in. The layer is on when this
    is true AND NATURAL_FOREST_ENABLED is not switched off (see natural_forest.enabled)."""
    return not public_mode() or _flag("PUBLIC_ALLOW_NATURAL_FOREST")


def forest_typology_allowed():
    """Forest Typology v2 beta (licence unverified). Same rule as natural_forest_allowed, with PUBLIC_ALLOW_FOREST_TYPOLOGY."""
    return not public_mode() or _flag("PUBLIC_ALLOW_FOREST_TYPOLOGY")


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
    return _number("RATE_LIMIT_PER_MIN", int, PUBLIC_RATE_LIMIT_PER_MIN, LOCAL_RATE_LIMIT_PER_MIN)


def imagery_rate_limit_per_min():
    return _number("IMAGERY_RATE_LIMIT_PER_MIN", int, PUBLIC_IMAGERY_RATE_LIMIT_PER_MIN, LOCAL_IMAGERY_RATE_LIMIT_PER_MIN)


def max_side_deg():
    return _number("MAX_SIDE_DEG", float, PUBLIC_MAX_SIDE_DEG, LOCAL_MAX_SIDE_DEG)


def max_batch_plots():
    return _number("MAX_BATCH_PLOTS", int, PUBLIC_MAX_BATCH_PLOTS, LOCAL_MAX_BATCH_PLOTS)


def anon_daily_plots_per_ip():
    """Plots one client (limits.client_ip) may check per UTC day: ANON_DAILY_PLOTS_PER_IP, else 30 in public mode and 0 (off) otherwise.
    A negative or non-numeric value is read as the default for the mode, never as a lock-out."""
    value = _number("ANON_DAILY_PLOTS_PER_IP", int, PUBLIC_ANON_DAILY_PLOTS_PER_IP, 0)
    return value if value >= 0 else (PUBLIC_ANON_DAILY_PLOTS_PER_IP if public_mode() else 0)


def larger_datasets_url():
    """LARGER_DATASETS_URL when it is an http(s) address with a plain host (no spaces, no markup, no credentials, no fragment), else None.
    It is only ever shown as a link and named in a message; the server never calls it."""
    raw = os.environ.get("LARGER_DATASETS_URL", "").strip()
    if not raw or re.search(r"[\s<>\"'`\\\x00-\x1f]", raw):
        return None
    try:
        parts = urlsplit(raw)  # raises ValueError for text such as "https://[bad": an unusable setting is an unset one, never a 500
        ok = parts.scheme in ("http", "https") and "@" not in parts.netloc and valid_host(parts.netloc) and not parts.fragment
    except ValueError:
        return None
    return raw if ok else None


def max_body_bytes():
    """Largest accepted request body in bytes; 0 means no cap (the local default)."""
    return _number("MAX_BODY_BYTES", int, PUBLIC_MAX_BODY_BYTES, 0)


def cors_origins():
    """Allowed origins. CORS_ORIGINS wins when set; otherwise any origin locally and none in public mode."""
    raw = os.environ.get("CORS_ORIGINS")
    if raw is None or (not raw.strip() and not public_mode()):
        return [] if public_mode() else ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]


# OpenFreeMap (https://openfreemap.org): free, no key, no signup, vector tiles only. Terms read 2026-12-13, see DATA-LICENCES.md.
OPENFREEMAP_STYLE = "https://tiles.openfreemap.org/styles/positron"
OPENFREEMAP_ATTRIBUTION = (
    '<a href="https://openfreemap.org" target="_blank" rel="noopener">OpenFreeMap</a> '
    '<a href="https://www.openmaptiles.org/" target="_blank" rel="noopener">© OpenMapTiles</a> '
    'Data from <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>'
)


class _AttributionCleaner(HTMLParser):
    """Cuts operator text down to what the map's credit line may hold: plain text and <a href="http(s)://..."> links.

    Everything else is dropped (tags, every attribute but href, script and style content) and all text is re-escaped, so the
    result is safe to hand to Leaflet and MapLibre, which write the credit into the page as HTML. Each link is emitted as
    <a href="..." rel="noopener noreferrer"> whatever rel the operator wrote.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.open_link, self.skip = [], False, 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "a" and not self.open_link:
            href = dict(attrs).get("href") or ""
            parts = urlsplit(href.strip())
            if parts.scheme in ("http", "https") and parts.netloc and not any(c.isspace() or ord(c) < 32 for c in href.strip()):
                self.out.append(f'<a href="{html.escape(href.strip(), quote=True)}" rel="noopener noreferrer">')
                self.open_link = True

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1
        elif tag == "a" and self.open_link:
            self.out.append("</a>")
            self.open_link = False

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(data, quote=False))


def sanitize_attribution(raw):
    """BASEMAP_ATTRIBUTION is operator supplied but is rendered as HTML by the map, so it is reduced to text and http(s) links
    (see _AttributionCleaner). The built-in OpenFreeMap and OpenStreetMap credits are constants of this file and are not passed through here."""
    cleaner = _AttributionCleaner()
    cleaner.feed(raw or "")
    cleaner.close()
    return "".join(cleaner.out + (["</a>"] if cleaner.open_link else [])).strip()


def basemap_type():
    """"vector" when the page draws the OpenFreeMap style through MapLibre (public mode, no BASEMAP_URL), else "raster" (a Leaflet tile URL)."""
    if os.environ.get("BASEMAP_URL", "").strip():
        return "raster"
    return "vector" if public_mode() else "raster"


def basemap():
    """(url, attribution) of the street basemap. For type "raster" the url is a Leaflet tile template, for "vector" a MapLibre style URL.

    BASEMAP_URL (with BASEMAP_ATTRIBUTION) wins in any mode and is always a raster template. With none set, local mode keeps the
    OpenStreetMap default, and public mode uses the OpenFreeMap vector style, because OSM's tile policy is for light use only.
    """
    url = os.environ.get("BASEMAP_URL", "").strip()
    if url:
        return url, sanitize_attribution(os.environ.get("BASEMAP_ATTRIBUTION", ""))
    if public_mode():
        return OPENFREEMAP_STYLE, OPENFREEMAP_ATTRIBUTION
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
        "basemap": {"url": bm[0], "attribution": bm[1], "type": basemap_type()} if bm else None,
        "layers": {
            "natural_forest": natural_forest.enabled(),
            "forest_typology": forest_typology.enabled(),
            "gfw": gfw_allowed(),  # alert days, loss and alert overlays
            "shared_keys": shared_keys_allowed(),  # FIRMS fires, DIST-ALERT
            "recent_activity": recent_allowed(),
        },
        "max_side_deg": max_side_deg(),
        "max_batch_plots": max_batch_plots(),
        "anon_daily_plots_per_ip": anon_daily_plots_per_ip(),
        "larger_datasets_url": larger_datasets_url(),
        "docs": not public_mode(),
    }


# A host name or IP literal with an optional port. Anything else in a Host header is not echoed into documents.
_HOST_RE = re.compile(
    r"(?:(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*|\[[0-9A-Fa-f:.]{2,45}\])(?::\d{1,5})?"
)


def valid_host(host):
    return bool(host) and len(host) <= 255 and _HOST_RE.fullmatch(host) is not None


def configured_base_url():
    """PUBLIC_BASE_URL (scheme, host, optional port and path, no query) when set and well formed, else None."""
    raw = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not raw:
        return None
    parts = urlsplit(raw)
    if parts.scheme in ("http", "https") and valid_host(parts.netloc) and not (parts.query or parts.fragment) and re.fullmatch(r"(/[A-Za-z0-9._~-]+)*", parts.path):
        return raw
    return None


def base_url(request):
    """The absolute URL prefix put into /llms.txt and the api-catalog.

    PUBLIC_BASE_URL wins. Otherwise the Host header is used only if it looks like a host name; a forged Host (markup, spaces, a path)
    would otherwise be reflected into a document that agents read and may follow, so the answer is then "" and the links are relative.
    """
    configured = configured_base_url()
    if configured is not None:
        return configured
    host = request.headers.get("host", "")
    return f"{request.url.scheme}://{host}" if valid_host(host) else ""


# ---- browser security headers ----

# Sent on every response. With "strict-origin-when-cross-origin" a cross-origin request (the basemap tile server) still carries a
# Referer holding this page's ORIGIN, which is what OpenStreetMap's tile policy asks for; the tile layer in web/app.js sets the same value.
REFERRER_POLICY = "strict-origin-when-cross-origin"
GIBS_ORIGIN = "https://gibs.earthdata.nasa.gov"
GFW_TILE_ORIGIN = "https://tiles.globalforestwatch.org"
OPENFREEMAP_ORIGIN = "https://tiles.openfreemap.org"
_CSP_HOST_RE = re.compile(r"https://(?:\*\.)?[A-Za-z0-9.-]+(?::\d{1,5})?")


def _tile_origin(template):
    """The CSP source for a Leaflet tile URL template, or None. A {s} subdomain placeholder becomes a wildcard label."""
    parts = urlsplit(template.replace("{s}", "wildcard"))
    if parts.scheme != "https" or not parts.netloc:
        return None
    origin = f"https://{parts.netloc}".replace("wildcard.", "*.", 1)
    return origin if _CSP_HOST_RE.fullmatch(origin) else None


def page_csp():
    """Content-Security-Policy of the drawing page (web/index.html), built per request from the current configuration.

    script-src 'self':   all page code is in files of this server (web/app.js, vendor/leaflet*, vendor/maplibre-gl*, overlays.js, batch.js), no inline script.
    style-src 'unsafe-inline': the page has one inline <style> block and Leaflet writes style attributes; this is the only relaxation.
    img-src:             this server, data: and blob: (Leaflet and download previews), NASA GIBS imagery, the configured basemap origin
                         and, when enabled, the Global Forest Watch tile host. Nothing else can load an image.
    connect-src 'self':  the page only calls this server's API; with the OpenFreeMap vector basemap it also names that one host, and
                         worker-src and child-src allow blob: for MapLibre's tile worker. No unsafe-eval.
    frame-ancestors 'none', object-src 'none', base-uri 'self', form-action 'self': no embedding, no plugins, no base-tag or form hijack.
    """
    img = ["'self'", "data:", "blob:", GIBS_ORIGIN]
    connect = ["'self'"]
    directives = []
    if basemap_type() == "vector":
        # MapLibre fetches the style, tiles, glyphs and sprite from this one host (checked against the style JSON), and runs its tile
        # worker from a blob: URL.
        connect.append(OPENFREEMAP_ORIGIN)
        directives += ["worker-src blob:", "child-src blob:"]
    else:
        origin = _tile_origin(basemap()[0])
        if origin and origin not in img:
            img.append(origin)
    if gfw_allowed():
        img.append(GFW_TILE_ORIGIN)
    return "; ".join([
        "default-src 'self'", "script-src 'self'", "style-src 'self' 'unsafe-inline'", "img-src " + " ".join(img),
        "connect-src " + " ".join(connect), *directives,
        "frame-ancestors 'none'", "object-src 'none'", "base-uri 'self'", "form-action 'self'",
    ])


# The /api-docs page runs one same-origin script (copy buttons, the "run it" button) and one same-origin stylesheet. Nothing inline, no third party.
DOCS_CSP = "; ".join([
    "default-src 'none'", "script-src 'self'", "style-src 'self'", "img-src 'self' data:", "connect-src 'self'",
    "frame-ancestors 'none'", "base-uri 'none'", "form-action 'none'",
])

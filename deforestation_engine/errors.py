"""Machine-readable errors. Every error response keeps the old `detail` string and adds

    "error": {"code": "<stable_snake_case>", "message": "<human text>", "hint": "<what to do next>"}

so agents can branch on `code` and quote `hint` without parsing prose.
"""
from fastapi import HTTPException

# code -> (default hint). Codes are part of the public contract: add, do not rename.
ERROR_CODES = {
    "invalid_input": "Check the request body against the schema at /openapi.json.",
    "invalid_geometry": "Send a valid, non-self-intersecting GeoJSON Polygon or MultiPolygon in lon/lat (EPSG:4326), or a bbox [min_lon, min_lat, max_lon, max_lat].",
    "area_too_large": "Split the area into pieces whose bounding box is at most 1 degree wide and tall, and check each piece.",
    "out_of_coverage": "Hansen covers latitudes -60 to 80 and longitudes -180 to 180. Use coordinates inside that range (longitude first, then latitude).",
    "invalid_years": "Use 2000 <= from_year < to_year <= the latest Hansen year (see /llms.txt).",
    "invalid_baseline": "Use to_year after 2020 with baseline worldcover2020, or send baseline 'none'.",
    "too_many_plots": "Send fewer plots (see the limit in the message) or split the file into several requests.",
    "payload_too_large": "Send a smaller request body: fewer plots, or split the file into several requests.",
    "rate_limited": "Wait for the number of seconds in the Retry-After header, then retry.",
    "server_busy": "The server is at its concurrency cap. Retry in a few seconds.",
    "disabled_in_public_mode": "This feature is switched off on this public server. Run your own copy, or ask the operator (PUBLIC_ALLOW_SHARED_KEYS, PUBLIC_ALLOW_GFW, PUBLIC_ALLOW_NATURAL_FOREST, PUBLIC_ALLOW_FOREST_TYPOLOGY).",
    "too_many_concurrent": "You already have the maximum number of checks running. Wait for one to finish (see Retry-After) and retry.",
    "timeout": "Try again in a few seconds: the data is cached after the first read, so a repeat is usually much faster. If it keeps happening, retry later.",
    "upstream_unavailable": "A data provider is down or refused the request. Retry later; the other parts of a check still work.",
    "credentials_missing": "This feature needs a server-side credential that is not configured. It is not something the caller can fix.",
    "invalid_api_key": "Send a valid key in the X-API-Key header (or Authorization: Bearer). Keys start with dfk_. Drop the header to use the free anonymous limits.",
    "credits_exhausted": "This key has no credits left (or too few for this request). Buy more credits, see buy_url, or drop the key header to use the free anonymous limits.",
    "billing_not_configured": "Paid credits are not set up on this server. Use the free anonymous limits or run your own copy.",
    "payment_failed": "The payment could not be started or confirmed. Try again; nothing was charged to your credits.",
    "not_found": "Check the path. Endpoints are listed at /llms.txt and /openapi.json.",
    "internal_error": "This is a fault on the server, not in your request. Try again; if it keeps happening, open an issue with the request body.",
    "http_error": "See the message.",
}

# One wording for every 504 from a check: the cause is slow upstream satellite data or a busy server, not the size of the plot.
TIMEOUT_MESSAGE = "The satellite data for this plot took too long to load, so the check did not finish. This is usually temporary and not caused by the plot."

BUILTIN_ERROR_CODES = dict(ERROR_CODES)  # the public contract as shipped; a meter may add codes, never change these


def register_error_codes(extra):
    """Add a meter's own codes. A code that is built in keeps its hint (a meter naming it with another hint is a bug in the meter, so it
    fails at create_app time); a code another meter already added keeps the first hint."""
    for code, hint in (extra or {}).items():
        if code in BUILTIN_ERROR_CODES and BUILTIN_ERROR_CODES[code] != hint:
            raise ValueError(f"a meter may not override the built-in error code {code!r}")
        ERROR_CODES.setdefault(code, hint)


INTERNAL_MESSAGE = "The server hit an unexpected problem while handling this request."

_STATUS_DEFAULT = {
    404: "not_found",
    401: "invalid_api_key",
    402: "credits_exhausted",
    413: "payload_too_large",
    422: "invalid_input",
    429: "rate_limited",
    502: "upstream_unavailable",
    503: "server_busy",
    504: "timeout",
}


class ApiError(HTTPException):
    """HTTPException with a stable machine code and an actionable hint."""

    def __init__(self, status_code, code, message, hint=None, headers=None, extra=None):
        super().__init__(status_code, message, headers=headers)
        self.code = code
        self.extra = extra or {}  # machine-readable fields merged into the error block and the top level (for example credits_remaining)
        self.hint = hint or ERROR_CODES.get(code, ERROR_CODES["http_error"])


def error_block(exc):
    """The {"code","message","hint"} dict for any HTTPException (ApiError or plain)."""
    message = exc.detail if isinstance(exc.detail, str) else "request rejected"
    code = getattr(exc, "code", None) or _STATUS_DEFAULT.get(exc.status_code, "http_error")
    hint = getattr(exc, "hint", None) or ERROR_CODES.get(code, ERROR_CODES["http_error"])
    return {"code": code, "message": message, "hint": hint, **getattr(exc, "extra", {})}

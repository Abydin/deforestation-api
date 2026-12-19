"""Search and sharing basics: page titles and descriptions, the <head> tags built from them, JSON-LD, robots.txt, sitemap.xml and security.txt.

Absolute URLs (canonical, og:url, og:image, the sitemap) are built only from a base URL that config.base_url already validated
(PUBLIC_BASE_URL, or a Host header that looks like a host name). With no trustworthy base they are left out, never made relative.
Nothing here shells out, reads a request header directly or interpolates untrusted input: every value is escaped for HTML, and JSON-LD
is serialised with json.dumps and its markup characters escaped so it cannot close its own script tag.
"""
import datetime
import json
from html import escape

SITE_NAME = "Global deforestation check"
REPO = "https://github.com/Abydin/deforestation-api"
LICENSE_URL = REPO + "/blob/main/LICENSE"
ISSUES_URL = REPO + "/issues"
SITE_LASTMOD = "2026-12-14"  # fixed date of the last content change to the pages listed in the sitemap; bump it when they change

HOME_TITLE = "Global deforestation check: free tree cover loss API"
HOME_DESC = (
    "Free tool and API to check any plot between 60S and 80N for satellite-detected tree cover loss, "
    "with forest map comparisons. Draw a polygon or call the API."
)
DOCS_TITLE = "Tree cover loss API docs: endpoints, examples, errors"
DOCS_DESC = (
    "How to call the free tree cover loss API: every endpoint, request and response field, limit and error, "
    "with curl, Python and JavaScript examples."
)
OG_IMAGE_PATH = "/og-image.png"
OG_IMAGE_ALT = "Global deforestation check: a grid of green satellite pixels with a few lost to clearing, an illustration and not real data."
SITEMAP_PATHS = ("/", "/api-docs", "/llms.txt", "/openapi.json")


def _e(value):
    return escape(str(value), quote=True)


def json_ld(obj):
    """JSON for a <script type="application/ld+json"> body. < > & become \\u escapes, so the text cannot end the script tag or start a comment."""
    return json.dumps(obj, ensure_ascii=False, indent=1).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _clean(obj):
    """Drop None values, so a field that needs an absolute URL is left out when there is no trustworthy base."""
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_clean(v) for v in obj if v is not None]
    return obj


def site_graph(base):
    """JSON-LD for the home page: the web app and its source code."""
    def url(path):
        return base + path if base else None

    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "WebApplication", "name": SITE_NAME, "description": HOME_DESC, "url": url("/"),
                "applicationCategory": "UtilitiesApplication", "operatingSystem": "Web", "isAccessibleForFree": True,
                "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
                "license": LICENSE_URL, "sameAs": [REPO], "inLanguage": "en",
            },
            {
                "@type": "SoftwareSourceCode", "name": SITE_NAME + " (source code)", "codeRepository": REPO,
                "license": LICENSE_URL, "programmingLanguage": "Python",
            },
        ],
    }


def docs_graph(base, faq):
    """JSON-LD for /api-docs: the API, and the FAQ (a list of (question, answer) whose text is also visible on the page)."""
    def url(path):
        return base + path if base else None

    return {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "WebAPI", "name": SITE_NAME + " API", "description": DOCS_DESC, "url": url("/"), "documentation": url("/api-docs"),
                "isAccessibleForFree": True, "license": LICENSE_URL, "inLanguage": "en",
            },
            {
                "@type": "FAQPage",
                "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in faq],
            },
        ],
    }


def head(base, path, title, description, graph, basic=True):
    """The <head> tags every page shares. `basic` False leaves out <title> and the description (the home file carries those itself)."""
    page_url = base + path if base else None
    out = []
    if basic:
        out += [f"<title>{_e(title)}</title>", f'<meta name="description" content="{_e(description)}">']
    out += [
        '<meta name="robots" content="index,follow">',
        '<meta name="theme-color" content="#0e1612" media="(prefers-color-scheme: dark)">',
        '<meta name="theme-color" content="#1f6b45">',
        '<link rel="icon" href="/favicon.svg" type="image/svg+xml">',
        '<link rel="icon" href="/favicon-32.png" type="image/png" sizes="32x32">',
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png">',
    ]
    if page_url:
        out.append(f'<link rel="canonical" href="{_e(page_url)}">')
    out += [
        f'<meta property="og:title" content="{_e(title)}">', f'<meta property="og:description" content="{_e(description)}">',
        '<meta property="og:type" content="website">', f'<meta property="og:site_name" content="{_e(SITE_NAME)}">',
    ]
    if page_url:
        out.append(f'<meta property="og:url" content="{_e(page_url)}">')
    if base:
        image = base + OG_IMAGE_PATH
        out += [
            f'<meta property="og:image" content="{_e(image)}">', '<meta property="og:image:width" content="1200">',
            '<meta property="og:image:height" content="630">', f'<meta property="og:image:alt" content="{_e(OG_IMAGE_ALT)}">',
        ]
    out += ['<meta name="twitter:card" content="summary_large_image">', f'<meta name="twitter:title" content="{_e(title)}">',
            f'<meta name="twitter:description" content="{_e(description)}">']
    if base:
        out += [f'<meta name="twitter:image" content="{_e(base + OG_IMAGE_PATH)}">', f'<meta name="twitter:image:alt" content="{_e(OG_IMAGE_ALT)}">']
    out.append('<script type="application/ld+json">' + json_ld(_clean(graph)) + "</script>")
    return "\n".join(out)


def robots_txt(base):
    lines = ["User-agent: *", "Allow: /", "Disallow: /v1/", "Disallow: /docs", "Disallow: /redoc"]
    if base:
        lines.append(f"Sitemap: {base}/sitemap.xml")
    return "\n".join(lines) + "\n"


def sitemap_xml(base):
    urls = "".join(
        f"<url><loc>{_e(base + p)}</loc><lastmod>{SITE_LASTMOD}</lastmod></url>" for p in SITEMAP_PATHS
    ) if base else ""
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>\n'


def security_txt(now=None):
    """RFC 9116. Expires is required and must be in the future, so it is a year from the day the file is served."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    expires = (now + datetime.timedelta(days=365)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"Contact: {ISSUES_URL}\nExpires: {expires}\nPreferred-Languages: en\n"

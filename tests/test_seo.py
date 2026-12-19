"""Search and sharing basics: titles, descriptions, canonical, Open Graph, JSON-LD, robots.txt, sitemap.xml, security.txt, noindex on the API, images."""
import datetime
import json
import os
import re
import struct
import xml.etree.ElementTree as ET
from html import unescape

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import hansen, seo
from deforestation_engine.main import app
from test_api import SQUARE, fake_read
from webpage import WEB

client = TestClient(app)
SITE = "https://docs.example.org"
REPO = "https://github.com/Abydin/deforestation-api"
ENV = ("PUBLIC_MODE", "PUBLIC_BASE_URL", "RATE_LIMIT_PER_MIN", "MAX_SIDE_DEG", "MAX_BATCH_PLOTS")
EM_DASH = chr(0x2014)
ROOT = os.path.dirname(WEB)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PUBLIC_BASE_URL", SITE)


def meta(html, attr, name):
    m = re.search(rf'<meta\s+{attr}="{re.escape(name)}"\s+content="([^"]*)"', html)
    return unescape(m.group(1)) if m else None


def title(html):
    return unescape(re.search(r"<title>(.*?)</title>", html, re.S).group(1))


def canonical(html):
    m = re.search(r'<link rel="canonical" href="([^"]*)"', html)
    return m.group(1) if m else None


def json_ld(html):
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    return [json.loads(b) for b in blocks]


def png_size(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


PAGES = {"/": (seo.HOME_TITLE, seo.HOME_DESC), "/api-docs": (seo.DOCS_TITLE, seo.DOCS_DESC)}


# ---- head tags on both pages ----

@pytest.mark.parametrize("path", sorted(PAGES))
def test_title_and_description_are_the_right_length_and_come_from_the_constants(path):
    html = client.get(path).text
    t, d = PAGES[path]
    assert title(html) == t and meta(html, "name", "description") == d
    assert 45 <= len(t) <= 65, len(t)
    assert 120 <= len(d) <= 170, len(d)
    assert EM_DASH not in t + d


def test_the_two_pages_do_not_share_a_title_or_a_description():
    assert seo.HOME_TITLE != seo.DOCS_TITLE and seo.HOME_DESC != seo.DOCS_DESC
    assert title(client.get("/").text) != title(client.get("/api-docs").text)


def test_the_static_home_file_agrees_with_the_constants():
    raw = open(os.path.join(WEB, "index.html"), encoding="utf-8").read()
    assert title(raw) == seo.HOME_TITLE and meta(raw, "name", "description") == seo.HOME_DESC


@pytest.mark.parametrize("path", sorted(PAGES))
def test_basic_head_tags(path):
    html = client.get(path).text
    assert '<html lang="en">' in html and 'name="viewport" content="width=device-width, initial-scale=1"' in html
    assert len(re.findall(r"<h1\b", html)) == 1
    assert meta(html, "name", "robots") == "index,follow"
    assert re.search(r'<meta name="theme-color" content="#[0-9a-fA-F]{6}"', html)
    assert canonical(html) == SITE + (path if path != "/" else "/")
    assert len(re.findall(r'<link rel="canonical"', html)) == 1


@pytest.mark.parametrize("path", sorted(PAGES))
def test_open_graph_and_twitter_tags(path):
    html = client.get(path).text
    t, d = PAGES[path]
    assert meta(html, "property", "og:title") == t and meta(html, "property", "og:description") == d
    assert meta(html, "property", "og:type") == "website" and meta(html, "property", "og:site_name") == "Global deforestation check"
    assert meta(html, "property", "og:url") == SITE + (path if path != "/" else "/")
    assert meta(html, "property", "og:image") == SITE + "/og-image.png"
    assert meta(html, "property", "og:image:width") == "1200" and meta(html, "property", "og:image:height") == "630"
    assert len(meta(html, "property", "og:image:alt")) > 20
    assert meta(html, "name", "twitter:card") == "summary_large_image"
    assert meta(html, "name", "twitter:title") == t and meta(html, "name", "twitter:description") == d
    assert meta(html, "name", "twitter:image") == SITE + "/og-image.png" and meta(html, "name", "twitter:image:alt")


@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_forged_host_header_never_reaches_canonical_or_og_tags(monkeypatch, path):
    monkeypatch.delenv("PUBLIC_BASE_URL")
    html = client.get(path, headers={"Host": 'evil.example"><script>x</script>'}).text
    assert "evil" not in html and canonical(html) is None and meta(html, "property", "og:url") is None and meta(html, "property", "og:image") is None
    assert meta(html, "property", "og:title") and meta(html, "name", "description")  # the rest of the tags are still there
    ok = client.get(path, headers={"Host": "api.example.org:8080"}).text
    assert canonical(ok).startswith("http://api.example.org:8080")


@pytest.mark.parametrize("path", sorted(PAGES))
def test_icons_are_linked_and_served(path):
    html = client.get(path).text
    assert '<link rel="icon" href="/favicon.svg" type="image/svg+xml">' in html
    assert '<link rel="icon" href="/favicon-32.png" type="image/png" sizes="32x32">' in html
    assert '<link rel="apple-touch-icon" href="/apple-touch-icon.png">' in html


def test_icon_and_share_image_files_exist_with_the_right_size_and_content_type():
    for path, size in (("/favicon-32.png", (32, 32)), ("/apple-touch-icon.png", (180, 180)), ("/og-image.png", (1200, 630))):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["content-type"] == "image/png", path
        assert png_size(r.content) == size, path
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"]
    svg = client.get("/favicon.svg")
    assert svg.status_code == 200 and svg.headers["content-type"].startswith("image/svg+xml") and svg.headers["x-content-type-options"] == "nosniff"
    assert not re.search(r"<script|onload|onclick|href=\"http|xlink:href", svg.text, re.I)
    assert os.path.getsize(os.path.join(WEB, "og-image.png")) < 300_000  # a share image should be light


def test_the_share_image_script_exists_and_is_deterministic_when_pillow_is_available(tmp_path):
    pytest.importorskip("PIL")
    import subprocess
    import sys
    script = os.path.join(ROOT, "scripts", "make_brand_assets.py")
    outs = []
    for n in (1, 2):
        out = tmp_path / f"run{n}"
        subprocess.run([sys.executable, script, "--out", str(out)], check=True, capture_output=True, timeout=120)
        outs.append({f: (out / f).read_bytes() for f in ("og-image.png", "favicon-32.png", "apple-touch-icon.png", "favicon.svg")})
    assert outs[0] == outs[1]
    assert png_size(outs[0]["og-image.png"]) == (1200, 630)


# ---- the home page text ----

def test_home_page_has_a_crawlable_intro_for_the_right_audience_and_stays_global():
    html = client.get("/").text
    block = re.search(r'<section class="about"[^>]*>(.*?)</section>', html, re.S).group(1)
    text = unescape(re.sub(r"<[^>]+>", " ", block))
    for word in ("land managers", "compliance", "researchers", "developers", "AI agents", "60", "80", "tree cover loss", "not legal deforestation"):
        assert word in text, word
    for narrow in ("cocoa", "palm oil", "soy", "Brazil", "Nigeria", "only for"):
        assert narrow not in text, narrow
    assert "<h2" in block and len(text.split()) < 140  # one short paragraph, not a wall
    assert re.search(r'<a [^>]*href="/api-docs"[^>]*>API docs</a>', html)


def levels(html):
    return [int(n) for n in re.findall(r"<h([1-6])\b", html)]


@pytest.mark.parametrize("path", sorted(PAGES))
def test_heading_levels_never_skip_a_level_going_down(path):
    seq = levels(client.get(path).text)
    assert seq[0] == 1
    for a, b in zip(seq, seq[1:]):
        assert b <= a + 1, (a, b)


def test_every_image_has_alt_text_and_every_link_has_text():
    for path in PAGES:
        html = client.get(path).text
        assert all('alt="' in tag for tag in re.findall(r"<img\b[^>]*>", html))
        for body in re.findall(r"<a\b[^>]*>(.*?)</a>", html, re.S):
            assert re.sub(r"<[^>]+>", "", body).strip(), path


# ---- structured data ----

def test_home_json_ld_describes_the_web_app_and_the_source():
    docs = json_ld(client.get("/").text)
    assert len(docs) == 1 and docs[0]["@context"] == "https://schema.org"
    nodes = {n["@type"]: n for n in docs[0]["@graph"]}
    app_ = nodes["WebApplication"]
    assert app_["name"] == "Global deforestation check" and app_["url"] == SITE + "/" and app_["operatingSystem"] == "Web"
    assert app_["isAccessibleForFree"] is True and app_["offers"]["price"] == "0" and app_["applicationCategory"]
    assert app_["license"].startswith(REPO) and REPO in app_["sameAs"] and app_["description"] == seo.HOME_DESC
    assert nodes["SoftwareSourceCode"]["codeRepository"] == REPO


def test_docs_json_ld_has_the_api_and_a_faq_that_matches_the_visible_text():
    html = client.get("/api-docs").text
    docs = json_ld(html)
    assert len(docs) == 1
    nodes = {n["@type"]: n for n in docs[0]["@graph"]}
    api = nodes["WebAPI"]
    assert api["documentation"] == SITE + "/api-docs" and api["isAccessibleForFree"] is True and api["url"] == SITE + "/"
    qa = nodes["FAQPage"]["mainEntity"]
    assert 5 <= len(qa) <= 6
    assert re.search(r'<h2 id="faq-h"', html)
    visible = unescape(re.sub(r"<[^>]+>", " ", html))
    visible = re.sub(r"\s+", " ", visible)
    for item in qa:
        assert item["@type"] == "Question" and item["acceptedAnswer"]["@type"] == "Answer"
        q, a = item["name"], item["acceptedAnswer"]["text"]
        assert len(a) > 80 and "<" not in a
        assert q in visible and re.sub(r"\s+", " ", a) in visible, q


def test_faq_covers_the_questions_people_ask_and_uses_the_live_limits(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    monkeypatch.setenv("RATE_LIMIT_PER_MIN", "7")
    qa = json_ld(client.get("/api-docs").text)[0]["@graph"][-1]["mainEntity"]
    blob = " ".join(i["name"] + " " + i["acceptedAnswer"]["text"] for i in qa).lower()
    for topic in ("measure", "not legal", "eudr", "rate limit", "accura", "data source"):
        assert topic in blob, topic
    assert "7 requests per minute" in blob


@pytest.mark.parametrize("path", sorted(PAGES))
def test_json_ld_is_inert_and_cannot_break_out_of_its_script_tag(path):
    html = client.get(path).text
    raw = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    assert raw and all("</" not in r and "<!--" not in r for r in raw)
    for src in re.findall(r"<script\b[^>]*>", html):
        assert 'type="application/ld+json"' in src or " src=" in src  # nothing else is a script


def test_json_ld_escapes_markup_characters():
    out = seo.json_ld({"a": "</script><b>&"})
    assert "<" not in out and ">" not in out and "&" not in out
    assert json.loads(out)["a"] == "</script><b>&"


def test_the_pages_csp_still_forbids_inline_script_with_json_ld_present():
    home = client.get("/")
    assert "script-src 'self'" in home.headers["content-security-policy"] and "unsafe-inline" not in home.headers["content-security-policy"].split("style-src")[0]
    assert "application/ld+json" in home.text
    docs = client.get("/api-docs")
    assert "script-src 'self'" in docs.headers["content-security-policy"] and "application/ld+json" in docs.text


# ---- robots, sitemap, security.txt, noindex ----

def test_robots_txt():
    r = client.get("/robots.txt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    lines = r.text.splitlines()
    assert "User-agent: *" in lines and "Allow: /" in lines
    assert {"Disallow: /v1/", "Disallow: /docs", "Disallow: /redoc"} <= set(lines)
    assert f"Sitemap: {SITE}/sitemap.xml" in lines
    assert r.headers["x-content-type-options"] == "nosniff"


def test_robots_txt_has_no_sitemap_line_when_there_is_no_trustworthy_absolute_base(monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL")
    r = client.get("/robots.txt", headers={"Host": "evil host/x"})
    assert r.status_code == 200 and "Sitemap" not in r.text and "evil" not in r.text and "Disallow: /v1/" in r.text
    assert "Sitemap: http://testserver/sitemap.xml" in client.get("/robots.txt").text


def test_sitemap_xml():
    r = client.get("/sitemap.xml")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml")
    root = ET.fromstring(r.content)
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    assert root.tag == "{%s}urlset" % ns["s"]
    locs = [u.find("s:loc", ns).text for u in root.findall("s:url", ns)]
    assert locs == [SITE + "/", SITE + "/api-docs", SITE + "/llms.txt", SITE + "/openapi.json"]
    for u in root.findall("s:url", ns):
        assert u.find("s:lastmod", ns).text == seo.SITE_LASTMOD
    datetime.date.fromisoformat(seo.SITE_LASTMOD)


def test_sitemap_is_empty_of_urls_rather_than_relative_when_there_is_no_absolute_base(monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL")
    root = ET.fromstring(client.get("/sitemap.xml", headers={"Host": "bad host"}).content)
    assert root.findall("{http://www.sitemaps.org/schemas/sitemap/0.9}url") == []


def test_security_txt():
    r = client.get("/.well-known/security.txt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    fields = dict(line.split(": ", 1) for line in r.text.splitlines() if ": " in line and not line.startswith("#"))
    assert fields["Contact"] == REPO + "/issues"
    assert datetime.datetime.fromisoformat(fields["Expires"].replace("Z", "+00:00")) > datetime.datetime.now(datetime.timezone.utc)
    assert fields["Preferred-Languages"] == "en"
    assert EM_DASH not in r.text


def test_api_responses_are_noindex_and_pages_are_not(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    for r in (client.post("/v1/check", json={"geometry": SQUARE}), client.post("/v1/check", json={"geometry": "bad"}), client.get("/v1/web-config"), client.get("/v1/nope")):
        assert r.headers["x-robots-tag"] == "noindex", r.url
    for path in ("/", "/api-docs", "/llms.txt", "/openapi.json", "/robots.txt", "/sitemap.xml", "/og-image.png"):
        assert "x-robots-tag" not in client.get(path).headers, path


def test_nothing_new_contains_an_em_dash():
    for rel in ("deforestation_engine/seo.py", "scripts/make_brand_assets.py", "web/favicon.svg", "web/index.html"):
        assert EM_DASH not in open(os.path.join(ROOT, rel), encoding="utf-8").read(), rel

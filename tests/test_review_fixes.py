"""Two review fixes: the /buy.html CSP matched by exact path only, and 422 bodies on /v1/billing/* echoing the caller's input."""
import asyncio

import pytest

from deforestation_engine import main, publicmode
from test_keys_billing import billing_on, client, mocked  # noqa: F401  (fixtures)


# ---------- the buy page CSP ----------


async def _html_through(path):
    sent = []

    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/html")]})
        await send({"type": "http.response.body", "body": b""})

    async def capture(message):
        sent.append(message)

    await publicmode.SecurityHeaders(inner)({"type": "http", "path": path}, None, capture)
    return dict(sent[0]["headers"])


BUY_VARIANTS = ["/buy.html", "/buy.html/", "/BUY.html", "/./buy.html", "//buy.html", "/x/../buy.html", "/%2e/buy.html", "/buy.html%2f",
                "/buy%2ehtml", "/buy.HTML", "/buy.html?x=1"]


@pytest.mark.parametrize("path", BUY_VARIANTS)
def test_every_spelling_that_serves_the_buy_page_carries_the_strict_csp(path, monkeypatch):
    """The policy follows the RESOLVED file, not the request string: whichever variant the file server maps to buy.html gets it."""
    monkeypatch.setenv("PUBLIC_MODE", "1")
    buy = client.get("/buy.html").text
    r = client.get(path)  # (httpx reads "//buy.html" as host "buy.html", so that one reaches "/": still must carry a policy)
    if r.status_code == 200 and "text/html" in r.headers.get("content-type", ""):
        assert r.headers.get("content-security-policy"), path
        if r.text == buy:
            assert r.headers["content-security-policy"] == main.config.DOCS_CSP, path
            assert r.headers["x-frame-options"] == "DENY", path
    else:
        assert r.status_code == 404, path


def test_the_plain_buy_path_serves_the_page_with_the_strict_csp():
    r = client.get("/buy.html")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert r.headers["content-security-policy"] == main.config.DOCS_CSP


@pytest.mark.parametrize("path", ["/buy.html;a", "/web/buy.html"])
def test_odd_buy_paths_stay_404(path):
    assert client.get(path).status_code == 404


def test_the_drawing_page_keeps_its_own_policy_through_the_file_server():
    for path in ("/", "/index.html", "/./index.html"):
        csp = client.get(path).headers["content-security-policy"]
        assert csp != main.config.DOCS_CSP and "style-src 'self' 'unsafe-inline'" in csp, path


def test_other_html_paths_do_not_get_the_buy_csp():
    assert b"content-security-policy" not in asyncio.run(_html_through("/buy.html.bak"))
    assert b"content-security-policy" not in asyncio.run(_html_through("/about.html"))


# ---------- review fix: 422 must not echo input on billing routes ----------


def test_billing_422_does_not_echo_the_callers_input(billing_on):  
    r = client.post("/v1/billing/claim", json={"reference": "x" * 150, "claim_token": "TOPSECRETTOKEN-" + "t" * 200})
    assert r.status_code == 422
    assert "TOPSECRETTOKEN" not in r.text and "xxxxxxxx" not in r.text
    assert all("input" not in d and "ctx" not in d for d in r.json()["detail"])
    assert r.json()["error"]["code"] == "invalid_input" and r.json()["detail"][0]["loc"][-1] in ("reference", "claim_token")
    r = client.post("/v1/billing/checkout", json={"email": "e" * 300 + "@x.co", "pack": "small"})
    assert r.status_code == 422 and "e" * 50 not in r.text and all("input" not in d for d in r.json()["detail"])
    r = client.post("/v1/billing/checkout", content=b'{"email": "buyer@x.co", "pack": 5, "extra": "SECRETVALUE"}', headers={"content-type": "application/json"})
    assert r.status_code == 422 and "SECRETVALUE" not in r.text and "buyer@x.co" not in r.text


def test_other_routes_keep_the_documented_422_shape():
    r = client.post("/v1/check", json={"from_year": 2020})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_input"
    d = r.json()["detail"][0]
    assert set(d) >= {"type", "loc", "msg", "input"}

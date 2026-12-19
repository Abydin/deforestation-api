"""The Buy credits page (web/buy.html + buy.js): served with the strict CSP, no inline script or third party, and its browser logic
run against a fake browser (no real Paystack, no network)."""
import json
import os
import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import config
from deforestation_engine.main import app
from webpage import WEB

client = TestClient(app)
NODE = shutil.which("node")
HARNESS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "buy_harness.js")
HTML = open(os.path.join(WEB, "buy.html"), encoding="utf-8").read()
JS = open(os.path.join(WEB, "buy.js"), encoding="utf-8").read()
EM_DASH = chr(8212)
REF = "dfp_abcdefghijklmnop"
TOKEN = "tok_secret_value_123"
KEY = "dfk_" + "A" * 43


# ---- served, and how ----

def test_page_and_its_assets_are_served():
    for path, kind in (("/buy.html", "text/html"), ("/buy.js", "javascript"), ("/buy.css", "text/css"), ("/buylink.js", "javascript")):
        r = client.get(path)
        assert r.status_code == 200 and kind in r.headers["content-type"], path


def test_buy_page_gets_the_strict_csp_and_cannot_be_framed():
    r = client.get("/buy.html")
    assert r.headers["content-security-policy"] == config.DOCS_CSP
    assert "script-src 'self'" in config.DOCS_CSP and "connect-src 'self'" in config.DOCS_CSP and "unsafe-inline" not in config.DOCS_CSP
    assert r.headers["x-frame-options"] == "DENY"
    assert "noindex" in HTML


def test_page_has_no_inline_script_handler_or_third_party():
    scripts = re.findall(r"<script\b([^>]*)>", HTML)
    assert scripts and all('src="/' in s for s in scripts)
    assert not re.search(r"<script[^>]*>\s*[^<\s]", HTML)  # a script element with a body is inline code
    assert not re.search(r"\son[a-z]+\s*=", HTML)
    assert not re.search(r"""(?:src|href)\s*=\s*["'](?:https?:)?//""", HTML)
    assert not re.search(r"""fetch\(\s*["']https?:""", JS)  # every request goes to this server


def test_no_em_dash_in_the_new_files():
    for name in ("buy.html", "buy.js", "buy.css", "buylink.js"):
        assert EM_DASH not in open(os.path.join(WEB, name), encoding="utf-8").read(), name
    assert EM_DASH not in open(HARNESS, encoding="utf-8").read()


def test_map_page_links_to_it_hidden_until_a_script_shows_it():
    index = open(os.path.join(WEB, "index.html"), encoding="utf-8").read()
    assert re.search(r'<a class="docs-btn" id="buylink" href="/buy\.html" hidden>', index)
    assert '<script src="buylink.js"></script>' in index
    link_js = open(os.path.join(WEB, "buylink.js"), encoding="utf-8").read()
    assert "configured === true" in link_js and "/v1/billing/packs" in link_js


def test_api_docs_mention_the_page():
    assert 'href="/buy.html"' in client.get("/api-docs").text


def test_secrets_are_kept_out_of_logs_local_storage_and_urls():
    assert "console." not in JS and "localStorage" not in JS and "sessionStorage" in JS
    assert not re.search(r"location\.(assign|href)[^;]*claim_token", JS)


# ---- the browser flow, against a fake browser ----

def run(**scenario):
    if NODE is None:
        pytest.skip("node not installed")
    out = subprocess.run([NODE, HARNESS, json.dumps(scenario)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


PACKS = {"configured": True, "currency": "NGN", "packs": [{"id": "small", "credits": 7, "amount_ngn": 1234}, {"id": "big", "credits": 70, "amount_ngn": 9999}]}
CLAIM = "/v1/billing/claim"
STORED = {"dfk_checkout:" + REF: json.dumps({"reference": REF, "claim_token": TOKEN})}


def test_billing_off_shows_the_plain_message_and_no_form():
    for packs in ([{"status": 404, "body": {"detail": "Not Found"}}], [{"status": 200, "body": {"configured": False, "packs": []}}], [{"network": True}]):
        s = run(routes={"/v1/billing/packs": packs})
        assert s["status"] == "Credits are not sold on this server." and s["formHidden"] is True and s["packRows"] == []


def test_packs_are_listed_from_the_api_with_its_currency():
    s = run(routes={"/v1/billing/packs": [{"status": 200, "body": PACKS}]})
    assert s["formHidden"] is False and s["packValues"] == ["small", "big"]
    assert "7 credits" in s["packRows"][0] and "1,234" in s["packRows"][0] and "70 credits" in s["packRows"][1] and "9,999" in s["packRows"][1]
    other = run(routes={"/v1/billing/packs": [{"status": 200, "body": {**PACKS, "currency": "USD"}}]})
    assert "$" in other["packRows"][0] or "USD" in other["packRows"][0]


def test_checkout_saves_the_token_in_session_storage_then_redirects():
    routes = {"/v1/billing/packs": [{"status": 200, "body": PACKS}],
              "/v1/billing/checkout": [{"status": 200, "body": {"authorization_url": "https://checkout.paystack.com/x", "reference": REF, "claim_token": TOKEN}}]}
    s = run(routes=routes, actions=[{"email": "a@b.co"}, "pick2", "submit"])
    post = [c for c in s["calls"] if c["url"] == "/v1/billing/checkout"][0]
    assert post["method"] == "POST" and post["body"] == {"email": "a@b.co", "pack": "big"} and "X-API-Key" not in post["headers"]
    assert s["assigned"] == ["https://checkout.paystack.com/x"]
    assert s["storage"] == [["dfk_checkout:" + REF, json.dumps({"reference": REF, "claim_token": TOKEN}, separators=(",", ":"))]]
    assert TOKEN not in s["assigned"][0] and s["consoleCalls"] == []


def test_topup_key_is_sent_as_a_header_and_cleared_from_the_field():
    routes = {"/v1/billing/packs": [{"status": 200, "body": PACKS}],
              "/v1/billing/checkout": [{"status": 200, "body": {"authorization_url": "https://checkout.paystack.com/x", "reference": REF, "claim_token": TOKEN}}]}
    s = run(routes=routes, actions=[{"email": "a@b.co"}, {"topup": KEY}, "submit"])
    post = [c for c in s["calls"] if c["url"] == "/v1/billing/checkout"][0]
    assert post["headers"]["X-API-Key"] == KEY and KEY not in json.dumps(post["body"])


def test_checkout_errors_are_shown_and_nothing_is_stored_or_redirected():
    routes = {"/v1/billing/packs": [{"status": 200, "body": PACKS}],
              "/v1/billing/checkout": [{"status": 401, "body": {"error": {"code": "invalid_api_key", "message": "the API key is missing, unknown or revoked"}}}]}
    s = run(routes=routes, actions=[{"email": "a@b.co"}, "submit"])
    assert "unknown or revoked" in s["formMsg"] and s["assigned"] == [] and s["storage"] == [] and s["btnDisabled"] is False
    assert run(routes=routes, actions=[{"email": "not-an-email"}, "submit"])["calls"][-1]["url"] == "/v1/billing/packs"


def test_checkout_refuses_to_leave_when_the_token_cannot_be_kept():
    routes = {"/v1/billing/packs": [{"status": 200, "body": PACKS}],
              "/v1/billing/checkout": [{"status": 200, "body": {"authorization_url": "https://checkout.paystack.com/x", "reference": REF, "claim_token": TOKEN}}]}
    s = run(routes=routes, noStorage=True, actions=[{"email": "a@b.co"}, "submit"])
    assert s["assigned"] == [] and "claim token" in s["formMsg"]


def test_return_polls_while_pending_then_shows_the_key_once_and_clears_everything():
    routes = {"/v1/billing/packs": [{"status": 200, "body": PACKS}],
              CLAIM: [{"status": 202, "body": {"status": "pending"}}, {"status": 200, "body": {"status": "claimed", "api_key": KEY, "credits": 7}}]}
    s = run(routes=routes, preset=STORED, query=f"?reference={REF}&trxref={REF}", actions=["poll", "copy"])
    claims = [c for c in s["calls"] if c["url"] == CLAIM]
    assert len(claims) == 2 and claims[0]["body"] == {"reference": REF, "claim_token": TOKEN}
    assert s["keyShown"] == KEY and s["keyBoxHidden"] is False and "7 credits" in s["text"]
    assert s["storage"] == [] and s["url"] == "/buy.html" and s["copied"] == KEY and s["consoleCalls"] == []
    assert "add:beforeunload" in s["events"]
    hidden = run(routes=routes, preset=STORED, query=f"?reference={REF}", actions=["poll", "hide"])
    assert hidden["keyShown"] == "" and hidden["keyBoxHidden"] is True and "remove:beforeunload" in hidden["events"]


def test_topup_return_shows_credits_added_and_remaining():
    routes = {"/v1/billing/packs": [{"status": 200, "body": PACKS}], CLAIM: [{"status": 200, "body": {"status": "credited", "credits_added": 70, "credits_remaining": 95}}]}
    s = run(routes=routes, preset=STORED, query=f"?reference={REF}")
    assert "70 credits were added" in s["text"] and "95" in s["text"] and s["keyShown"] == "" and s["storage"] == [] and s["url"] == "/buy.html"


def test_already_claimed_and_unknown_are_honest_and_name_the_reference():
    for status, word in ((410, "already shown once"), (404, "already claimed, or the claim token was lost")):
        routes = {"/v1/billing/packs": [{"status": 200, "body": PACKS}], CLAIM: [{"status": status, "body": {"error": {"code": "not_found", "message": "x"}}}]}
        s = run(routes=routes, preset=STORED, query=f"?reference={REF}")
        assert word in s["text"] and REF in s["text"] and "operator" in s["text"] and s["keyShown"] == "" and s["storage"] == []


def test_return_without_a_saved_token_never_calls_claim():
    s = run(routes={"/v1/billing/packs": [{"status": 200, "body": PACKS}]}, query=f"?reference={REF}")
    assert not [c for c in s["calls"] if c["url"] == CLAIM] and REF in s["text"] and "operator" in s["text"] and s["url"] == "/buy.html"


def test_a_malformed_reference_in_the_url_is_ignored_and_stripped():
    s = run(routes={"/v1/billing/packs": [{"status": 200, "body": PACKS}]}, query="?reference=%3Cb%3E")
    assert s["formHidden"] is False and s["url"] == "/buy.html" and not [c for c in s["calls"] if c["url"] == CLAIM]


def test_pending_past_two_minutes_stops_and_offers_check_again_keeping_the_token():
    routes = {"/v1/billing/packs": [{"status": 200, "body": PACKS}], CLAIM: [{"status": 202, "body": {"status": "pending"}}]}
    s = run(routes=routes, preset=STORED, query=f"?reference={REF}", actions=["poll"])
    n = len([c for c in s["calls"] if c["url"] == CLAIM])
    assert 20 <= n <= 26 and s["againHidden"] is False and s["pendingTimers"] == 0 and s["storage"] and "url" in s and REF in s["url"]

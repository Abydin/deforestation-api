"""API keys with prepaid credits and the Paystack billing routes. Offline: Paystack is faked by replacing billing._http_json."""
import hashlib
import hmac
import json
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from deforestation_engine import billing, hansen, keys, limits, main, recent, report
from deforestation_engine.errors import ApiError
from deforestation_engine.main import app
from test_api import SQUARE, fake_read

client = TestClient(app)
SECRET = "sk_test_notarealsecret_for_tests_only"
PACKS = [{"id": "small", "credits": 7, "amount_ngn": 1234}, {"id": "big", "credits": 70, "amount_ngn": 9999}]
CSV3 = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nb,-10.195,-62.790,150\nc,-10.195,-62.785,150"


@pytest.fixture(autouse=True)
def mocked(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    monkeypatch.setattr(main, "BATCH_RETRY_S", 0)
    monkeypatch.setattr(recent, "build", lambda *a, **k: {"requested": True, "available": False, "reason": "test"})
    report.cache_clear()
    yield
    report.cache_clear()


def make_key(credits=10, label="t", email=""):
    plain = keys.new_plaintext_key()
    rec = keys.store().create_key(keys.hash_key(plain), keys.display_prefix(plain), label, email, credits)
    return plain, rec


def credits_of(rec):
    return keys.store().get(rec.id).credits_remaining


def hdr(plain):
    return {"X-API-Key": plain}


def check(plain=None, **extra):
    return client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none", "recent_activity": False, **extra}, headers=hdr(plain) if plain else {})


# ---------- the store ----------

def test_a_key_is_stored_as_a_hash_only(tmp_path):
    plain, rec = make_key(5, label="acme", email="a@b.co")
    assert plain.startswith("dfk_") and len(plain) == 4 + 43
    assert rec.prefix == plain[:8] and rec.key_hash == hashlib.sha256(plain.encode()).hexdigest()
    for f in Path(keys.db_path()).parent.iterdir():  # the main file and any WAL file: the plaintext is nowhere on disk
        assert plain.encode() not in f.read_bytes()
    assert keys.store().get_by_hash(rec.key_hash).label == "acme"
    assert keys.lookup(plain).id == rec.id and keys.lookup(plain + "x") is None and keys.lookup("dfk_nope") is None


def test_spend_never_goes_negative_under_threads():
    _, rec = make_key(50)
    got, lock = [], threading.Lock()

    def worker():
        r = keys.store().spend(rec.id, 1)
        with lock:
            got.append(r)

    threads = [threading.Thread(target=worker) for _ in range(120)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(1 for r in got if r is not None) == 50 and sum(1 for r in got if r is None) == 70
    assert sorted(r for r in got if r is not None) == list(range(50))  # every balance from 49 down to 0 seen exactly once
    assert credits_of(rec) == 0


def test_spend_is_all_or_nothing_and_ignores_a_revoked_key():
    _, rec = make_key(3)
    assert keys.store().spend(rec.id, 4) is None and credits_of(rec) == 3
    assert keys.store().spend(rec.id, 3) == 0
    _, live = make_key(3)
    keys.store().revoke(live.id)
    assert keys.store().spend(live.id, 1) is None


# ---------- auth and charging on the API ----------

def test_missing_key_header_is_anonymous_and_unchanged():
    r = check()
    assert r.status_code == 200 and "x-credits-remaining" not in r.headers


def test_unknown_and_revoked_keys_are_401():
    r = check("dfk_" + "x" * 43)
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_api_key"
    plain, rec = make_key(5)
    keys.store().revoke(rec.id)
    assert check(plain).status_code == 401
    assert check("not-even-a-key").status_code == 401


def test_zero_credits_is_402_with_a_clear_body():
    plain, _ = make_key(0)
    r = check(plain)
    j = r.json()
    assert r.status_code == 402
    assert j["error"]["code"] == "credits_exhausted" and j["error"]["message"] and j["error"]["credits_remaining"] == 0 and "buy_url" in j["error"]
    assert j["credits_remaining"] == 0 and j["buy_url"] is None  # billing is off in this test: nothing to buy here


def test_buy_url_points_at_the_packs_when_billing_is_on(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "true")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://api.example.org")
    plain, _ = make_key(0)
    assert check(plain).json()["buy_url"] == "https://api.example.org/v1/billing/packs"
    monkeypatch.setenv("BILLING_BUY_URL", "https://shop.example.org/credits")
    assert check(plain).json()["buy_url"] == "https://shop.example.org/credits"


def test_valid_key_costs_one_credit_and_reports_the_balance():
    plain, rec = make_key(3)
    r = check(plain)
    assert r.status_code == 200 and r.headers["x-credits-remaining"] == "2" and credits_of(rec) == 2
    r = client.post("/v1/check", json={"geometry": SQUARE, "baseline": "none", "recent_activity": False}, headers={"Authorization": "Bearer " + plain})
    assert r.status_code == 200 and r.headers["x-credits-remaining"] == "1"


def test_a_failed_check_is_not_charged(monkeypatch):
    async def boom(req):
        raise ApiError(504, "timeout", "slow")

    monkeypatch.setattr(main, "run_check", boom)
    plain, rec = make_key(3)
    assert check(plain).status_code == 504 and credits_of(rec) == 3


def test_an_invalid_request_with_a_key_is_not_charged():
    plain, rec = make_key(3)
    r = client.post("/v1/check", json={"geometry": {"type": "Polygon", "coordinates": []}}, headers=hdr(plain))
    assert r.status_code == 422 and credits_of(rec) == 3


def test_keyed_requests_skip_the_ip_bucket_and_use_their_own(monkeypatch):
    limits.limiter.limit = 1
    assert check().status_code == 200 and check().status_code == 429  # anonymous: unchanged
    plain, _ = make_key(50)
    assert all(check(plain).status_code == 200 for _ in range(5))
    monkeypatch.setenv("KEY_RATE_LIMIT_PER_MIN", "2")
    assert check(plain).status_code == 429  # 5 hits already in this key's window
    assert limits.limiter.hits  # the anonymous bucket was only ever spent by the anonymous caller


def test_an_exhausted_valid_key_never_spends_the_shared_ip_bucket():
    limits.limiter.limit = 2
    empty, _ = make_key(0)
    assert [check(empty).status_code for _ in range(5)] == [402] * 5  # never 429, however often it asks
    assert sum(len(q) for q in limits.limiter.hits.values()) == 0  # the address's anonymous quota is untouched
    assert check().status_code == 200 and check().status_code == 200  # a neighbour on the same address still has all of it


def test_an_exhausted_key_is_rate_bounded_on_its_own_and_a_neighbour_is_served(monkeypatch):
    monkeypatch.setenv("KEY_RATE_LIMIT_PER_MIN", "3")
    limits.limiter.limit = 2
    empty, _ = make_key(0)
    r = [check(empty) for _ in range(5)]
    assert [x.status_code for x in r] == [402] * 3 + [429] * 2  # its own quota, then 429 without ever reaching the store
    assert r[3].headers["Retry-After"] and r[3].json()["error"]["code"] == "rate_limited"
    good, _ = make_key(5)
    assert check(good).status_code == 200  # a neighbour with its own key is still served
    assert sum(len(q) for q in limits.limiter.hits.values()) == 0  # the address bucket was never spent
    assert check().status_code == 200 and check().status_code == 200


def test_imagery_dates_authenticates_a_presented_key_and_charges_nothing(monkeypatch):
    from deforestation_engine import cloudcover

    monkeypatch.setattr(cloudcover, "fetch_granules", lambda *a: ([], 0))
    cloudcover._cache.clear()
    body = {"geometry": SQUARE, "date": "2025-08-01"}

    def post(plain=None):
        return client.post("/v1/imagery-dates", json=body, headers=hdr(plain) if plain else {})

    assert post().status_code == 200  # anonymous still works
    assert post("dfk_" + "x" * 43).status_code == 401  # unknown
    revoked, rec = make_key(5)
    keys.store().revoke(rec.id)
    assert post(revoked).status_code == 401
    assert post("not-even-a-key").status_code == 401
    empty, _ = make_key(0)
    r = post(empty)
    assert r.status_code == 402 and r.json()["error"]["code"] == "credits_exhausted"
    plain, good = make_key(3)
    assert post(plain).status_code == 200 and post(plain).status_code == 200
    assert credits_of(good) == 3  # a lookup, not a check: no credit taken
    assert sum(len(q) for q in limits.limiter.hits.values()) == 0  # the check bucket is never spent


def test_imagery_dates_bad_key_spends_the_imagery_bucket_and_valid_key_its_own(monkeypatch):
    from deforestation_engine import cloudcover

    monkeypatch.setattr(cloudcover, "fetch_granules", lambda *a: ([], 0))
    cloudcover._cache.clear()
    body = {"geometry": SQUARE, "date": "2025-08-01"}
    limits.imagery_limiter.limit = 1
    plain, _ = make_key(5)
    assert all(client.post("/v1/imagery-dates", json=body, headers=hdr(plain)).status_code == 200 for _ in range(3))  # valid key: own bucket, not the per-IP imagery one
    assert client.post("/v1/imagery-dates", json=body, headers=hdr("dfk_" + "y" * 43)).status_code == 401
    assert client.post("/v1/imagery-dates", json=body, headers=hdr("dfk_" + "y" * 43)).status_code == 429  # guessing is throttled by the imagery bucket
    assert sum(len(q) for q in limits.limiter.hits.values()) == 0


def test_bad_key_spends_an_anonymous_hit():
    limits.limiter.limit = 2
    assert check("dfk_" + "y" * 43).status_code == 401
    assert check("dfk_" + "y" * 43).status_code == 401
    assert check("dfk_" + "y" * 43).status_code == 429


def test_batch_costs_one_credit_per_plot_checked_and_refunds_failures(monkeypatch):
    real, n = main.run_check, {"i": 0}

    async def second_fails(req):
        n["i"] += 1
        if n["i"] == 2:
            raise ApiError(504, "timeout", "slow")
        return await real(req)

    monkeypatch.setattr(main, "run_check", second_fails)
    plain, rec = make_key(10)
    r = client.post("/v1/check-batch", json={"csv": CSV3 + "\nbad,999,999,10", "baseline": "none", "recent_activity": False}, headers=hdr(plain))
    assert r.status_code == 200
    oks = [p["ok"] for p in r.json()["plots"]]
    assert oks.count(True) == 2 and oks.count(False) == 2  # one timed out, one unparseable row
    assert credits_of(rec) == 8 and r.headers["x-credits-remaining"] == "8"  # only the two plots that came back ok are paid for


def test_batch_is_refused_whole_when_credits_do_not_cover_it():
    plain, rec = make_key(2)
    r = client.post("/v1/check-batch", json={"csv": CSV3, "baseline": "none", "recent_activity": False}, headers=hdr(plain))
    j = r.json()
    assert r.status_code == 402 and j["error"]["code"] == "credits_exhausted" and j["credits_remaining"] == 2
    assert credits_of(rec) == 2


def test_keyed_batch_cap_is_higher_than_the_anonymous_one(monkeypatch):
    monkeypatch.setenv("MAX_BATCH_PLOTS", "2")
    body = {"csv": CSV3, "baseline": "none", "recent_activity": False}
    anon = client.post("/v1/check-batch", json=body)
    assert anon.status_code == 422 and anon.json()["error"]["code"] == "too_many_plots"
    plain, _ = make_key(10)
    assert client.post("/v1/check-batch", json=body, headers=hdr(plain)).status_code == 200
    monkeypatch.setenv("KEYED_MAX_BATCH_PLOTS", "2")
    r = client.post("/v1/check-batch", json=body, headers=hdr(plain))
    assert r.status_code == 422 and "limit is 2" in r.json()["error"]["message"]


def test_report_costs_per_plot_and_a_cached_report_is_charged_again():
    plain, rec = make_key(10)
    r = client.post("/v1/report", json={"geometry": SQUARE, "baseline": "none", "recent_activity": False}, headers=hdr(plain))
    assert r.status_code == 200 and r.headers["x-credits-remaining"] == "9"
    client.post("/v1/report", json={"geometry": SQUARE, "baseline": "none", "recent_activity": False}, headers=hdr(plain))  # served from the cache
    assert credits_of(rec) == 8
    r = client.post("/v1/report", json={"csv": CSV3, "baseline": "none", "recent_activity": False}, headers=hdr(plain))
    assert r.status_code == 200 and credits_of(rec) == 5


def test_other_endpoints_do_not_charge_but_an_empty_key_is_refused():
    plain, rec = make_key(2)
    assert client.get("/v1/overlays", headers=hdr(plain)).status_code in (200, 500, 502, 503, 504)
    assert credits_of(rec) == 2
    empty, _ = make_key(0)
    assert client.get("/v1/overlays", headers=hdr(empty)).status_code == 402


# ---------- billing: off by default ----------

def test_billing_routes_are_404_when_billing_is_off():
    assert client.get("/v1/billing/packs").status_code == 404
    assert client.post("/v1/billing/checkout", json={"email": "a@b.co", "pack": "small"}).status_code == 404
    assert client.post("/v1/billing/webhook", content=b"{}").status_code == 404
    assert client.get("/v1/billing/claim", params={"reference": "dfp_abcdefgh"}).status_code == 404
    assert client.post("/v1/billing/claim", json={"reference": "dfp_abcdefgh", "claim_token": "x"}).status_code == 404
    assert "/v1/billing" not in json.dumps(client.get("/openapi.json").json())


# ---------- billing: on ----------

@pytest.fixture
def billing_on(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "true")
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", SECRET)
    monkeypatch.setenv("BILLING_PACKS", json.dumps(PACKS))
    monkeypatch.setenv("BILLING_CALLBACK_URL", "https://shop.example.org/thanks")
    calls = []
    paid = {}  # reference -> what the fake Paystack says was paid

    def fake(method, path, payload=None):
        calls.append((method, path, payload))
        if path == "/transaction/initialize":
            return {"status": True, "data": {"authorization_url": "https://checkout.paystack.com/abc", "reference": payload["reference"]}}
        ref = path.rsplit("/", 1)[1]
        p = paid.get(ref)
        return {"status": True, "data": {"status": "success", "reference": ref, **p}} if p else {"status": False, "message": "not found"}

    monkeypatch.setattr(billing, "_http_json", fake)
    return type("B", (), {"calls": calls, "paid": paid})


def sign(body, secret=SECRET):
    return hmac.new(secret.encode(), body, hashlib.sha512).hexdigest()


def webhook(reference, secret=SECRET, event="charge.success", **fields):
    body = json.dumps({"event": event, "data": {"reference": reference, **fields}}).encode()
    return client.post("/v1/billing/webhook", content=body, headers={"x-paystack-signature": sign(body, secret), "content-type": "application/json"})


def start_checkout(pack="small", headers=None):
    r = client.post("/v1/billing/checkout", json={"email": "buyer@example.org", "pack": pack}, headers=headers or {})
    assert r.status_code == 200, r.text
    TOKENS[r.json()["reference"]] = r.json()["claim_token"]
    return r.json()["reference"]


TOKENS = {}


def claim(ref, token="ok"):
    """POST the claim. token="ok" sends the real token from this reference's checkout."""
    return client.post("/v1/billing/claim", json={"reference": ref, "claim_token": TOKENS.get(ref, "none") if token == "ok" else token})


def pay(b, ref, pack=PACKS[0], **over):
    b.paid[ref] = {"amount": pack["amount_ngn"] * 100, "currency": "NGN", **over}


def test_packs_with_no_packs_say_billing_is_not_configured(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "true")
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", SECRET)
    r = client.get("/v1/billing/packs")
    assert r.status_code == 200 and r.json() == {"configured": False, "message": "billing not configured", "packs": []}
    r = client.post("/v1/billing/checkout", json={"email": "a@b.co", "pack": "x"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "billing_not_configured"


def test_packs_are_listed_from_the_environment(billing_on):
    r = client.get("/v1/billing/packs")
    assert r.json()["packs"] == PACKS and r.json()["currency"] == "NGN"


def test_malformed_pack_config_yields_no_packs(monkeypatch):
    for bad in ("not json", '{"id":"x"}', '[{"id":"a","credits":0,"amount_ngn":5}]', '[{"id":"a","credits":1,"amount_ngn":1.5}]', '[{"id":"a","credits":1,"amount_ngn":5},{"id":"a","credits":1,"amount_ngn":5}]'):
        monkeypatch.setenv("BILLING_PACKS", bad)
        assert billing.packs() == []


def test_checkout_sends_kobo_currency_reference_and_pack(billing_on):
    r = client.post("/v1/billing/checkout", json={"email": "buyer@example.org", "pack": "small"})
    j = r.json()
    assert r.status_code == 200 and j["authorization_url"] == "https://checkout.paystack.com/abc" and set(j) == {"authorization_url", "reference", "claim_token", "note"}
    method, path, payload = billing_on.calls[0]
    assert (method, path) == ("POST", "/transaction/initialize")
    assert payload["amount"] == 123400 and payload["currency"] == "NGN" and payload["reference"] == j["reference"]
    assert payload["metadata"] == {"pack": "small"} and payload["callback_url"] == "https://shop.example.org/thanks" and payload["email"] == "buyer@example.org"
    assert SECRET not in json.dumps(j) and len(j["claim_token"]) >= 43 and r.headers["cache-control"] == "no-store"
    assert j["claim_token"] not in json.dumps(billing_on.calls)  # the token never goes to Paystack (payload, metadata or callback)
    refs = {start_checkout() for _ in range(3)}
    assert len(refs) == 3  # a fresh reference every time


def test_checkout_rejects_bad_input_and_takes_the_anonymous_rate_limit(billing_on):
    assert client.post("/v1/billing/checkout", json={"email": "nope", "pack": "small"}).status_code == 422
    assert client.post("/v1/billing/checkout", json={"email": "a@b.co", "pack": "ghost"}).status_code == 422
    limits.limiter.hits.clear()
    limits.limiter.limit = 1
    assert client.post("/v1/billing/checkout", json={"email": "a@b.co", "pack": "small"}).status_code == 200
    assert client.post("/v1/billing/checkout", json={"email": "a@b.co", "pack": "small"}).status_code == 429


def test_checkout_survives_a_paystack_outage_without_leaking_detail(billing_on, monkeypatch):
    def down(*a, **k):
        raise billing.PaystackError("URLError")

    monkeypatch.setattr(billing, "_http_json", down)
    r = client.post("/v1/billing/checkout", json={"email": "a@b.co", "pack": "small"})
    assert r.status_code == 502 and r.json()["error"]["code"] == "payment_failed"


def test_bad_or_missing_signature_is_rejected_before_anything_happens(billing_on):
    ref = start_checkout()
    pay(billing_on, ref)
    n = len(billing_on.calls)
    assert webhook(ref, secret="sk_test_wrong").status_code == 401
    body = json.dumps({"event": "charge.success", "data": {"reference": ref}}).encode()
    assert client.post("/v1/billing/webhook", content=body).status_code == 401
    assert client.post("/v1/billing/webhook", content=b"not json at all", headers={"x-paystack-signature": "00"}).status_code == 401  # signature before parsing
    assert len(billing_on.calls) == n and keys.store().list_keys() == []  # no verify call, no key


def test_valid_webhook_verifies_with_paystack_and_credits_once(billing_on):
    ref = start_checkout()
    pay(billing_on, ref)
    r = webhook(ref, amount=1)  # the amount in the webhook body is not trusted
    assert r.status_code == 200 and r.json() == {"status": "credited"}
    assert ("GET", "/transaction/verify/" + ref, None) in billing_on.calls
    ks = keys.store().list_keys()
    assert len(ks) == 1 and ks[0].credits_remaining == 7 and ks[0].label == "paystack:small" and ks[0].email == "buyer@example.org"


def test_a_replayed_webhook_never_double_credits(billing_on):
    ref = start_checkout()
    pay(billing_on, ref)
    assert webhook(ref).json()["status"] == "credited"
    verifies = sum(1 for c in billing_on.calls if c[1].startswith("/transaction/verify"))
    for _ in range(3):
        r = webhook(ref)
        assert r.status_code == 200 and r.json() == {"status": "duplicate"}
    ks = keys.store().list_keys()
    assert len(ks) == 1 and ks[0].credits_remaining == 7
    assert sum(1 for c in billing_on.calls if c[1].startswith("/transaction/verify")) == verifies
    # and when two deliveries race past the cheap check, the store still applies the reference once
    assert keys.store().credit_payment(ref, "h" * 64, "dfk_xxxx") == "duplicate" and len(keys.store().list_keys()) == 1


def test_concurrent_webhook_deliveries_credit_once(billing_on):
    ref = start_checkout()
    pay(billing_on, ref)
    results = []

    def go():
        results.append(webhook(ref).json()["status"])

    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("credited") == 1 and results.count("duplicate") == 5
    assert [k.credits_remaining for k in keys.store().list_keys()] == [7]


def test_amount_or_currency_mismatch_is_rejected_and_credits_nothing(billing_on):
    ref = start_checkout()
    pay(billing_on, ref, amount=100)  # paid far less than the pack costs
    r = webhook(ref)
    assert r.status_code == 400 and r.json()["error"]["code"] == "payment_failed"
    assert keys.store().list_keys() == []
    pay(billing_on, ref, currency="USD")
    assert webhook(ref).status_code == 400 and keys.store().list_keys() == []
    billing_on.paid.pop(ref)  # Paystack does not know the reference
    assert webhook(ref).status_code == 400 and keys.store().list_keys() == []
    pay(billing_on, ref)  # the real payment later: still creditable, the rejection burned nothing
    assert webhook(ref).json()["status"] == "credited"


def test_other_events_and_unknown_references_are_ignored(billing_on):
    ref = start_checkout()
    assert webhook(ref, event="charge.failed").json() == {"status": "ignored"}
    assert webhook("dfp_neverissuedhere").json() == {"status": "ignored"}
    assert keys.store().list_keys() == []


def test_paystack_unreachable_during_verify_asks_for_a_retry(billing_on, monkeypatch):
    ref = start_checkout()

    def down(*a, **k):
        raise billing.PaystackError("timeout")

    monkeypatch.setattr(billing, "_http_json", down)
    r = webhook(ref)
    assert r.status_code == 502 and r.headers["retry-after"] and keys.store().list_keys() == []


def test_claim_returns_the_new_key_exactly_once(billing_on):
    ref = start_checkout()
    r = claim(ref)
    assert r.status_code == 202 and r.json()["status"] == "pending"  # the webhook has not arrived
    assert claim("dfp_unknownref1").status_code == 404
    pay(billing_on, ref)
    webhook(ref)
    r = claim(ref)
    j = r.json()
    assert r.status_code == 200 and j["status"] == "claimed" and j["credits"] == 7 and r.headers["cache-control"] == "no-store"
    plain = j["api_key"]
    assert plain.startswith("dfk_") and keys.lookup(plain).credits_remaining == 7
    again = claim(ref)
    assert again.status_code == 410 and plain not in again.text
    assert check(plain).headers["x-credits-remaining"] == "6"  # the claimed key really works


def test_claim_needs_the_right_token_and_a_wrong_one_does_not_use_up_the_claim(billing_on):
    ref = start_checkout()
    pay(billing_on, ref)
    webhook(ref)
    unknown = claim("dfp_unknownref1")
    for bad in (claim(ref, "wrong-token"), claim(ref, ""), claim(ref, TOKENS[ref][:-1])):
        assert bad.status_code == 404 and bad.json() == unknown.json()  # same answer as an unknown reference
        assert "api_key" not in bad.text
    assert client.post("/v1/billing/claim", json={"reference": ref}).status_code == 422  # no token at all
    assert client.get("/v1/billing/claim", params={"reference": ref}).status_code == 405  # the old reference-only route is gone
    r = claim(ref)
    assert r.status_code == 200 and r.json()["status"] == "claimed"  # still claimable after all the failures
    assert claim(ref).status_code == 410
    assert claim(ref, "wrong-token").status_code == 404  # after the claim a wrong token still learns nothing


def test_a_pending_payment_with_a_wrong_token_looks_unknown_not_pending(billing_on):
    ref = start_checkout()
    assert claim(ref, "wrong-token").status_code == 404
    assert claim(ref).status_code == 202


def test_another_checkouts_token_does_not_claim_this_payment(billing_on):
    a, b = start_checkout(), start_checkout()
    pay(billing_on, a)
    webhook(a)
    assert claim(a, TOKENS[b]).status_code == 404


def test_only_the_hash_of_the_claim_token_is_stored(billing_on):
    ref = start_checkout()
    row = keys.store().get_payment(ref)
    assert row["claim_hash"] == keys.hash_key(TOKENS[ref]) and TOKENS[ref] not in json.dumps(row)


def test_claim_takes_the_anonymous_rate_limit(billing_on):
    limits.limiter.hits.clear()
    limits.limiter.limit = 1
    assert claim("dfp_unknownref1").status_code == 404
    assert claim("dfp_unknownref1").status_code == 429


def test_a_topup_credits_the_key_in_the_header_and_has_nothing_to_claim(billing_on):
    plain, rec = make_key(2)
    ref = start_checkout("big", headers=hdr(plain))
    pay(billing_on, ref, PACKS[1])
    assert webhook(ref).json()["status"] == "credited"
    assert credits_of(rec) == 72 and len(keys.store().list_keys()) == 1
    j = claim(ref).json()
    assert j == {"status": "credited", "credits_added": 70, "credits_remaining": 72}
    assert webhook(ref).json()["status"] == "duplicate" and credits_of(rec) == 72


def test_an_exhausted_key_can_still_start_a_topup_but_a_bad_key_cannot(billing_on):
    plain, _ = make_key(0)
    assert client.post("/v1/billing/checkout", json={"email": "a@b.co", "pack": "small"}, headers=hdr(plain)).status_code == 200
    assert client.post("/v1/billing/checkout", json={"email": "a@b.co", "pack": "small"}, headers=hdr("dfk_" + "z" * 43)).status_code == 401


def test_the_webhook_is_not_rate_limited_but_is_size_capped(billing_on, monkeypatch):
    limits.limiter.limit = 1
    for _ in range(5):
        assert webhook("dfp_neverissuedhere").status_code == 200  # Paystack retries are never dropped by the per-IP bucket
    monkeypatch.setenv("MAX_BODY_BYTES", "200")
    big = b'{"event":"charge.success","pad":"' + b"x" * 500 + b'"}'
    r = client.post("/v1/billing/webhook", content=big, headers={"x-paystack-signature": sign(big)})
    assert r.status_code == 413
    monkeypatch.setenv("MAX_BODY_BYTES", "0")  # no global cap: the webhook still has its own
    huge = b"x" * (billing.FALLBACK_WEBHOOK_MAX_BYTES + 1)
    assert client.post("/v1/billing/webhook", content=huge, headers={"x-paystack-signature": sign(huge)}).status_code == 413


def test_no_secret_key_or_signature_reaches_the_logs_or_the_database(billing_on, caplog):
    caplog.set_level("DEBUG")
    ref = start_checkout()
    pay(billing_on, ref)
    body = json.dumps({"event": "charge.success", "data": {"reference": ref}}).encode()
    sig = sign(body)
    client.post("/v1/billing/webhook", content=body, headers={"x-paystack-signature": sig})
    plain = claim(ref).json()["api_key"]
    check(plain)
    client.post("/v1/billing/webhook", content=body, headers={"x-paystack-signature": "0" * 128})
    for secret in (SECRET, sig, plain, TOKENS[ref]):
        assert secret not in caplog.text
    for f in Path(keys.db_path()).parent.iterdir():
        data = f.read_bytes()
        assert plain.encode() not in data and SECRET.encode() not in data and sig.encode() not in data and TOKENS[ref].encode() not in data
    assert TOKENS[ref] not in json.dumps(billing_on.calls)


def test_the_derived_key_depends_on_the_secret_and_the_reference(monkeypatch):
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", SECRET)
    a, b = billing.derive_key("dfp_one11111"), billing.derive_key("dfp_two22222")
    assert a != b and a == billing.derive_key("dfp_one11111") and len(a) == 47 and a.startswith("dfk_")
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", SECRET + "2")
    assert billing.derive_key("dfp_one11111") != a


# ---------- admin CLI ----------

def run_cli(capsys, *args):
    import importlib.util

    spec = importlib.util.spec_from_file_location("keys_cli", Path(__file__).resolve().parent.parent / "scripts" / "keys.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main(list(args))
    return capsys.readouterr().out


def test_cli_creates_lists_tops_up_revokes_and_never_lists_a_key(capsys):
    out = run_cli(capsys, "create", "--credits", "5", "--label", "acme", "--email", "a@b.co")
    plain = next(line.split()[1] for line in out.splitlines() if line.startswith("key "))
    assert plain.startswith("dfk_") and keys.lookup(plain).credits_remaining == 5
    listing = run_cli(capsys, "list")
    assert plain not in listing and plain[:8] in listing and "acme" in listing
    assert "credits 15" in run_cli(capsys, "add-credits", plain[:8], "10")
    assert "credits 15" in run_cli(capsys, "show-balance", "1") and plain not in run_cli(capsys, "show-balance", "1")
    assert "revoked" in run_cli(capsys, "revoke", "1")
    assert check(plain).status_code == 401
    with pytest.raises(SystemExit):
        run_cli(capsys, "show-balance", "999")


# ---------- a store fault after the customer was charged ----------

def test_a_failing_balance_read_after_a_charge_still_returns_the_paid_answer(monkeypatch):
    plain, rec = make_key(5)
    store = keys.store()
    real_get = store.get

    def dead(key_id):
        raise ApiError(502, "upstream_unavailable", "the key store could not be reached, try again")

    monkeypatch.setattr(store, "get", dead)
    r = check(plain)
    monkeypatch.setattr(store, "get", real_get)
    assert r.status_code == 200 and "x-credits-remaining" not in r.headers  # answered, header dropped
    assert credits_of(rec) == 4  # and the one credit it cost is accounted for


def test_refund_never_raises_when_the_store_is_down(monkeypatch):
    plain, rec = make_key(5)

    def dead(*a, **k):
        raise ApiError(502, "upstream_unavailable", "down")

    monkeypatch.setattr(keys.store(), "add_credits", dead)
    keys.refund(rec, 2)  # must not raise
    assert credits_of(rec) == 5


def test_a_failed_check_whose_refund_also_fails_still_reports_the_original_error(monkeypatch):
    plain, rec = make_key(5)

    async def broken(req):
        raise ApiError(504, "timeout", "slow")

    def dead(*a, **k):
        raise ApiError(502, "upstream_unavailable", "down")

    monkeypatch.setattr(main, "run_check", broken)
    monkeypatch.setattr(keys.store(), "add_credits", dead)
    r = check(plain)
    assert r.status_code == 504 and r.json()["error"]["code"] == "timeout"


# ---------- where the buyer is sent ----------

@pytest.mark.parametrize("url,ok", [
    ("https://checkout.paystack.com/abc", True),
    ("https://paystack.com/pay/x", True),
    ("https://CHECKOUT.Paystack.com/abc", True),
    ("http://checkout.paystack.com/abc", False),
    ("https://paystack.com.evil.example/abc", False),
    ("https://evilpaystack.com/abc", False),
    ("https://checkout.paystack.com@evil.example/abc", False),
    ("https://user:pw@checkout.paystack.com/abc", False),
    ("https://evil.example/checkout.paystack.com", False),
    ("javascript:alert(1)", False),
    ("https://", False),
    ("https://evil.com\\.paystack.com/", False),
    ("https://evil.com\\@checkout.paystack.com/", False),
    ("https://checkout.paystack.com/a\\b", False),
    ("https://checkout.paystack.com/a b", False),
    ("https://checkout.paystack.com/a\tb", False),
    ("https://checkout.paystack.com/abc\n", False),
    (" https://checkout.paystack.com/abc", False),
    ("https://checkout.paystack.com/abc\x00", False),
    ("https://checkout.paystack.com:443/abc", True),
    ("https://checkout.paystack.com:evil/abc", False),
    ("https://checkout.paystack.com?x=1", True),
    ("https://checkout.pays\u212aack.com/", False),
    (None, False),
    (123, False),
])
def test_only_an_https_paystack_host_is_handed_to_the_buyer(url, ok):
    assert billing._is_paystack_url(url) is ok


def test_checkout_refuses_an_authorization_url_on_another_host(billing_on, monkeypatch):
    def evil(method, path, payload=None):
        return {"status": True, "data": {"authorization_url": "https://paystack.com.evil.example/pay", "reference": payload["reference"]}}

    monkeypatch.setattr(billing, "_http_json", evil)
    r = client.post("/v1/billing/checkout", json={"email": "a@b.co", "pack": "small"})
    assert r.status_code == 502 and r.json()["error"]["code"] == "payment_failed" and "evil" not in r.text

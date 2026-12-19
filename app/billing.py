"""Paystack checkout for prepaid credits. Off unless BILLING_ENABLED=true (routes then answer 404, so a host that never sets it is unchanged).

Flow:
  1. POST /v1/billing/checkout {email, pack}: remember the checkout (reference, pack, who, sha256 of a random claim token) and ask Paystack
     to initialize it. The plaintext claim token is returned in this response only. It is never sent to Paystack, never put in the
     callback URL or metadata, never stored and never logged.
  2. The buyer pays on Paystack. Paystack calls POST /v1/billing/webhook.
  3. The webhook checks the HMAC-SHA512 signature of the RAW body first, and only for charge.success asks Paystack
     (GET /transaction/verify/{reference}) what was really paid. Amount and currency must match OUR record of the pack, the webhook
     body is never trusted for them. The reference is applied once: a replay changes nothing.
  4. POST /v1/billing/claim {reference, claim_token} hands the buyer their new key, once. The reference alone is not enough: it travels in
     the callback URL and sits in Paystack's records and browser history, so the claim also needs the token only the checkout caller holds.
     A wrong token answers exactly like an unknown reference and does not use up the one-time claim.

The plaintext key is NOT stored anywhere. A new key is derived from the payment reference with HMAC-SHA256 under the Paystack secret
(derive_key), so the database holds only its sha256 like every other key, and the claim recomputes it for the single caller that
wins the claimed flag. Losing PAYSTACK_SECRET_KEY before a claim therefore loses that unclaimed key; an operator can mint one with
scripts/keys.py instead.

Env: BILLING_ENABLED, PAYSTACK_SECRET_KEY, BILLING_PACKS (JSON list of {"id","credits","amount_ngn"}; no default packs),
BILLING_CALLBACK_URL (optional, where Paystack sends the buyer after paying), BILLING_BUY_URL (optional, see keys.buy_url).
Nothing here logs a key, a secret, a signature or a request body.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request

from anyio import to_thread
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import config, keys, limits
from .errors import ApiError

PAYSTACK_API = "https://api.paystack.co"
CURRENCY = "NGN"
HTTP_TIMEOUT_S = 15
MAX_RESPONSE_BYTES = 262144
FALLBACK_WEBHOOK_MAX_BYTES = 262144  # used when MAX_BODY_BYTES is 0 (no cap), so the webhook is never unbounded
_EMAIL_RE = re.compile(r"[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,63}")
_REF_RE = re.compile(r"[A-Za-z0-9_.=-]{8,100}")


class PaystackError(Exception):
    """Paystack could not be reached or refused. Carries no response text on purpose."""


def enabled():
    return os.environ.get("BILLING_ENABLED", "").strip().lower() in config._TRUE


def secret_key():
    return os.environ.get("PAYSTACK_SECRET_KEY", "").strip()


def packs():
    """The configured packs: [{"id", "credits", "amount_ngn"}]. Malformed config yields no packs rather than a guess."""
    raw = os.environ.get("BILLING_PACKS", "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    out, seen = [], set()
    for p in data if isinstance(data, list) else []:
        if not isinstance(p, dict):
            return []
        pid, credits, amount = p.get("id"), p.get("credits"), p.get("amount_ngn")
        ok = (
            isinstance(pid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid) and pid not in seen
            and isinstance(credits, int) and not isinstance(credits, bool) and credits > 0
            and isinstance(amount, int) and not isinstance(amount, bool) and amount > 0
        )
        if not ok:
            return []
        seen.add(pid)
        out.append({"id": pid, "credits": credits, "amount_ngn": amount})
    return out


def configured():
    return bool(packs()) and bool(secret_key())


def derive_key(reference):
    """The plaintext key of a new-key payment, from its reference. Same shape as keys.new_plaintext_key (dfk_ + 43 url-safe characters)."""
    mac = hmac.new(secret_key().encode(), b"dfk-claim-v1:" + reference.encode(), hashlib.sha256).digest()
    return keys.KEY_PREFIX + base64.urlsafe_b64encode(mac).decode().rstrip("=")


def signature_ok(raw_body, header):
    """Paystack signs the raw body with HMAC-SHA512 under the secret key and sends the hex digest in x-paystack-signature."""
    secret = secret_key()
    if not secret or not header:
        return False
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, header.strip().lower())


def _http_json(method, path, payload=None):
    """One call to Paystack, always with a timeout. Returns the parsed JSON object. Tests replace this function."""
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        PAYSTACK_API + path, data=data, method=method,
        headers={"Authorization": "Bearer " + secret_key(), "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "deforestation-api"},
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            body = resp.read(MAX_RESPONSE_BYTES + 1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise PaystackError(type(e).__name__) from None  # the class name only: never the URL, headers or body
    if len(body) > MAX_RESPONSE_BYTES:
        raise PaystackError("response too large")
    try:
        out = json.loads(body)
    except ValueError:
        raise PaystackError("not json") from None
    if not isinstance(out, dict):
        raise PaystackError("not an object")
    return out


# ---- routes ----

def _require_enabled():
    if not enabled():
        raise ApiError(404, "not_found", "Not Found")


router = APIRouter(prefix="/v1/billing", tags=["billing"], dependencies=[Depends(_require_enabled)], include_in_schema=False)


# The whole string must match: https, a paystack.com host (or a subdomain), an optional port, then an optional path, query or fragment with no
# backslash, whitespace or control character. Browsers read a backslash as a slash, so "https://evil.com\.paystack.com/" would otherwise pass
# a parser that sees one host and be sent by the browser to another. re.ASCII keeps non-ASCII lookalikes (for example the Kelvin sign) out.
_PAYSTACK_URL = re.compile(r"https://([a-z0-9-]+\.)*paystack\.com(:\d{1,5})?([/?#][^\s\\\x00-\x1f\x7f]*)?", re.ASCII | re.IGNORECASE)


def _is_paystack_url(url):
    """True only for an https URL whose host is paystack.com or a subdomain of it: the buyer is sent there to pay, so nothing else is passed on."""
    return isinstance(url, str) and _PAYSTACK_URL.fullmatch(url) is not None


def _not_configured():
    return ApiError(503, "billing_not_configured", "billing is not configured on this server")


@router.get("/packs")
async def list_packs():
    ps = packs()
    if not configured():
        return {"configured": False, "message": "billing not configured", "packs": []}
    return {"configured": True, "currency": CURRENCY, "packs": ps}


class CheckoutRequest(BaseModel):
    email: str = Field(..., max_length=254)
    pack: str = Field(..., max_length=40)


@router.post("/checkout", dependencies=[Depends(limits.anonymous_rate_limit)])
async def checkout(req: CheckoutRequest, request: Request):
    if not configured():
        raise _not_configured()
    email = req.email.strip()
    if not _EMAIL_RE.fullmatch(email):
        raise ApiError(422, "invalid_input", "email: not a valid email address")
    pack = next((p for p in packs() if p["id"] == req.pack), None)
    if pack is None:
        raise ApiError(422, "invalid_input", "pack: unknown pack id, see GET /v1/billing/packs")
    presented = keys.presented_key(request)  # a live key in the header means "top up this key", even one with no credits left
    rec = await keys.alookup(presented) if presented else None
    if presented and rec is None:
        raise keys.invalid()
    topup = rec.id if rec is not None else None
    reference = "dfp_" + secrets.token_urlsafe(24)
    amount_kobo = pack["amount_ngn"] * 100
    claim_token = secrets.token_urlsafe(32)
    await keys.offload(keys.store().begin_payment, reference, email, pack["id"], pack["credits"], amount_kobo, CURRENCY, topup, keys.hash_key(claim_token))
    payload = {"email": email, "amount": amount_kobo, "currency": CURRENCY, "reference": reference, "metadata": {"pack": pack["id"], **({"key_id": topup} if topup is not None else {})}}
    callback = os.environ.get("BILLING_CALLBACK_URL", "").strip()
    if callback:
        payload["callback_url"] = callback
    try:
        out = await to_thread.run_sync(_http_json, "POST", "/transaction/initialize", payload)
    except PaystackError:
        raise ApiError(502, "payment_failed", "the payment provider could not be reached, try again", headers={"Retry-After": "10"}) from None
    data = out.get("data") if isinstance(out.get("data"), dict) else {}
    url = data.get("authorization_url")
    if not out.get("status") or not _is_paystack_url(url):
        raise ApiError(502, "payment_failed", "the payment provider did not start the payment, try again")
    return JSONResponse(
        {"authorization_url": url, "reference": reference, "claim_token": claim_token,
         "note": "Keep claim_token (for example in sessionStorage) and send it with the reference to POST /v1/billing/claim after paying. It is shown once."},
        headers={"Cache-Control": "no-store"},
    )


def _webhook_cap():
    return config.max_body_bytes() or FALLBACK_WEBHOOK_MAX_BYTES


@router.post("/webhook")
async def webhook(request: Request):
    # No rate-limit dependency on purpose: Paystack retries from its own addresses and a dropped retry is a lost payment. What
    # stands in for it: the body cap, then the HMAC check before anything is parsed or any outbound call is made.
    cap = _webhook_cap()
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > cap:
        raise ApiError(413, "payload_too_large", f"request body is larger than {cap} bytes")
    raw = await request.body()
    if len(raw) > cap:
        raise ApiError(413, "payload_too_large", f"request body is larger than {cap} bytes")
    if not configured():
        raise _not_configured()
    if not signature_ok(raw, request.headers.get("x-paystack-signature", "")):
        raise ApiError(401, "http_error", "bad webhook signature", hint="The x-paystack-signature header must be the HMAC SHA512 of the raw body.")
    try:
        event = json.loads(raw)
    except ValueError:
        raise ApiError(400, "invalid_input", "body is not JSON") from None
    if not isinstance(event, dict) or event.get("event") != "charge.success":
        return {"status": "ignored"}
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    reference = data.get("reference")
    if not isinstance(reference, str) or not _REF_RE.fullmatch(reference):
        return {"status": "ignored"}
    store = keys.store()
    pay = await keys.offload(store.get_payment, reference)
    if pay is None:
        return {"status": "ignored"}  # not a checkout this server started
    if pay["status"] == "credited":
        return {"status": "duplicate"}
    try:
        out = await to_thread.run_sync(_http_json, "GET", "/transaction/verify/" + urllib.parse.quote(reference, safe=""))
    except PaystackError:
        raise ApiError(502, "payment_failed", "could not confirm the payment with the provider yet", headers={"Retry-After": "30"}) from None
    paid = out.get("data") if isinstance(out.get("data"), dict) else {}
    good = (
        out.get("status") is True and paid.get("status") == "success" and paid.get("reference") == reference
        and paid.get("currency") == pay["currency"] and isinstance(paid.get("amount"), int) and not isinstance(paid.get("amount"), bool)
        and paid["amount"] == pay["amount_kobo"]
    )
    if not good:
        raise ApiError(400, "payment_failed", "the confirmed payment does not match the pack, nothing was credited")
    plaintext = derive_key(reference)
    result = await keys.offload(store.credit_payment, reference, keys.hash_key(plaintext), keys.display_prefix(plaintext))
    return {"status": "duplicate" if result == "duplicate" else "credited"}


class ClaimRequest(BaseModel):
    reference: str = Field(..., max_length=100)
    claim_token: str = Field(..., max_length=200)


def _no_such_payment():
    return ApiError(404, "not_found", "no such payment")  # one answer for an unknown reference and a wrong token


@router.get("/claim", include_in_schema=False)
async def claim_moved():
    raise ApiError(405, "http_error", "claiming is POST /v1/billing/claim with a JSON body {reference, claim_token}", hint="The reference alone no longer works: it also needs the claim_token returned by /v1/billing/checkout.", headers={"Allow": "POST"})


@router.post("/claim", dependencies=[Depends(limits.anonymous_rate_limit)])
async def claim(req: ClaimRequest):
    reference = req.reference
    if not _REF_RE.fullmatch(reference):
        raise _no_such_payment()
    if not configured():
        raise _not_configured()  # the key is derived under the secret: never mark a payment claimed without being able to show it
    no_store = {"Cache-Control": "no-store"}
    known = await keys.offload(keys.store().get_payment, reference)
    stored = known["claim_hash"] if known else ""
    # Always hash and compare, so an unknown reference and a wrong token take the same path. An empty stored hash (a row from before
    # claim tokens existed) never matches. A mismatch returns before claim_payment, so a wrong token never consumes the one-time claim.
    if not hmac.compare_digest(stored.encode(), keys.hash_key(req.claim_token).encode()) or not stored:
        raise _no_such_payment()
    state, pay = await keys.offload(keys.store().claim_payment, reference)
    if state == "unknown":
        raise _no_such_payment()
    if state == "pending":
        return JSONResponse({"status": "pending", "message": "the payment has not been confirmed yet, try again in a few seconds"}, status_code=202, headers={**no_store, "Retry-After": "5"})
    if state == "topup":
        left = await keys.offload(keys.store().get, pay["key_id"])
        return JSONResponse({"status": "credited", "credits_added": pay["credits"], "credits_remaining": left.credits_remaining if left else 0}, headers=no_store)
    if state == "claimed":
        raise ApiError(410, "not_found", "this key was already claimed; it is shown only once", hint="If you lost it, contact the operator with your payment reference.")
    left = await keys.offload(keys.store().get, pay["key_id"])
    return JSONResponse(
        {"status": "claimed", "api_key": derive_key(reference), "credits": left.credits_remaining if left else pay["credits"],
         "note": "This key is shown once and cannot be shown again. Store it now."},
        headers=no_store,
    )

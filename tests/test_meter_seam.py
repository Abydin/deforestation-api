"""The Meter seam: what an engine with no meter, a lax meter or a broken meter does, and that apps in one process stay independent."""
import os

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from deforestation_engine import billing, hansen, main, metering
from deforestation_engine.errors import ERROR_CODES, INTERNAL_MESSAGE
from deforestation_engine.main import create_app
from deforestation_engine.metering import NullMeter

SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
KEY = {"X-API-Key": "dfk_" + "a" * 40}


class LaxMeter(NullMeter):
    """Says yes to every key and attaches nothing: the failure the engine must refuse to serve."""

    def presented(self, request):
        return "dfk_lax"

    async def admit(self, request, plaintext, spend_ip):
        return None


class RaisingMeter(NullMeter):
    def presented(self, request):
        raise RuntimeError("meter is down")


class AdmitRaisingMeter(LaxMeter):
    async def admit(self, request, plaintext, spend_ip):
        raise RuntimeError("store is down")


def api(meter=None, **kw):
    return TestClient(create_app(meter, **kw), raise_server_exceptions=False)


def test_importing_main_installs_nothing_and_app_is_built_once():
    assert not hasattr(metering, "_installed")
    assert main.app is main.app
    assert type(main.app.state.meter).__name__ == "KeysMeter"


def test_null_meter_treats_a_key_header_as_anonymous():
    # an invalid body: 422 means the dependency let the request through as anonymous, where the key store would answer 401
    r = api(NullMeter()).post("/v1/check", json={}, headers=KEY)
    assert r.status_code == 422
    assert api().post("/v1/check", json={}, headers=KEY).status_code == 401  # the default KeysMeter does authenticate it


def test_null_meter_sends_no_credits_header_and_does_not_charge():
    r = api(NullMeter()).get("/health", headers=KEY)
    assert r.status_code == 200
    assert "x-credits-remaining" not in r.headers


@pytest.mark.parametrize("path", ["/v1/check", "/v1/imagery-dates"])
def test_a_lax_meter_that_attaches_nothing_is_a_500_never_a_200(path, caplog):
    with caplog.at_level("ERROR", logger="uvicorn.error"):
        r = api(LaxMeter()).post(path, json={"geometry": SQUARE}, headers=KEY)
    assert "LaxMeter admitted a key but attached no record" in caplog.text
    assert "dfk_" not in caplog.text
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error"
    assert r.json()["detail"] == INTERNAL_MESSAGE  # the cause goes to the log, not to the caller
    assert "attached no record" not in r.text


@pytest.mark.parametrize("meter", [RaisingMeter(), AdmitRaisingMeter()])
@pytest.mark.parametrize("path", ["/v1/check", "/v1/imagery-dates"])
def test_a_raising_meter_fails_closed(meter, path):
    r = api(meter).post(path, json={"geometry": SQUARE}, headers=KEY)
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error"


def test_an_app_whose_meter_is_missing_fails_closed():
    app = create_app(NullMeter())
    del app.state.meter
    assert TestClient(app, raise_server_exceptions=False).post("/v1/check", json={}).status_code == 500


def test_web_dir_missing_or_none_mounts_no_page_but_the_api_works(tmp_path):
    for web_dir in (None, str(tmp_path / "missing")):
        c = api(NullMeter(), web_dir=web_dir)
        assert c.get("/health").status_code == 200
        assert c.get("/").status_code == 404
        assert c.get("/index.html").status_code == 404


def test_an_extra_router_is_not_shadowed_by_the_static_mount():
    extra = APIRouter()

    @extra.get("/ping")
    def ping():
        return {"pong": True}

    c = api(NullMeter(), routers=[extra])  # the default web dir is mounted at / and must not swallow /ping
    assert c.get("/ping").json() == {"pong": True}
    assert c.get("/").status_code == 200
    assert c.post("/ping").status_code == 405  # and the wrong method still names the route, not a 404


def test_billing_is_not_mounted_under_null_meter_and_nothing_is_echoed(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "true")
    c = api(NullMeter())
    r = c.post("/v1/billing/checkout", json={"email": {"leak": "SENTINEL"}, "pack": "x"})
    assert r.status_code in (404, 405)
    assert "SENTINEL" not in r.text
    assert "/v1/billing/checkout" not in {getattr(x, "path", None) for x in c.app.routes}


def test_billing_422_is_redacted_whenever_the_billing_router_is_mounted(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "true")
    for c in (api(), api(NullMeter(), routers=[billing.router])):  # the meter brought it, or the caller did
        r = c.post("/v1/billing/checkout", json={"email": {"leak": "SENTINEL"}, "pack": "x"})
        assert r.status_code == 422
        assert "SENTINEL" not in r.text
    r = api().post("/v1/check", json={"geometry": "SENTINEL"})  # other routes keep their 422 detail
    assert r.status_code == 422 and "SENTINEL" in r.text


class SecretMeter(NullMeter):
    """Asks for the 422s under /secret/ to be redacted, as the key store does for billing."""

    def redact_422_prefixes(self):
        return ("/secret/",)


def _secret_router(prefix):
    from pydantic import BaseModel

    class Body(BaseModel):
        email: str

    r = APIRouter(prefix=prefix)

    @r.post("/claim")
    def claim(body: Body):
        return {"ok": True}

    return r


def _leak(c, path):
    r = c.post(path, json={"email": {"leak": "SENTINEL"}})
    assert r.status_code == 422
    return r.text


def test_422_redaction_follows_the_matched_route_for_a_prefixed_router():
    c = api(SecretMeter(), routers=[_secret_router("/secret")])
    assert "SENTINEL" not in _leak(c, "/secret/claim")
    assert "SENTINEL" in _leak(api(SecretMeter(), routers=[_secret_router("/open")]), "/open/claim")  # other prefixes keep their detail


def test_422_redaction_survives_a_sub_app_mount(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "true")
    host = FastAPI()
    host.mount("/engine", create_app(SecretMeter(), routers=[_secret_router("/secret")]))
    host.mount("/keyed", create_app())
    c = TestClient(host, raise_server_exceptions=False)
    assert "SENTINEL" not in _leak(c, "/engine/secret/claim")  # the URL says /engine/secret/..., the route says /secret/...
    r = c.post("/keyed/v1/billing/checkout", json={"email": {"leak": "SENTINEL"}, "pack": "x"})
    assert r.status_code == 422 and "SENTINEL" not in r.text


def test_a_meter_cannot_override_a_built_in_error_code():
    class Overriding(NullMeter):
        def error_codes(self):
            return {"not_found": "a different hint"}

    before = ERROR_CODES["not_found"]
    with pytest.raises(ValueError, match="not_found"):
        create_app(Overriding())
    assert ERROR_CODES["not_found"] == before


def test_a_meter_adds_new_codes_but_the_first_hint_wins():
    class First(NullMeter):
        def error_codes(self):
            return {"seam_test_code": "first"}

    class Second(First):
        def error_codes(self):
            return {"seam_test_code": "second"}

    try:
        create_app(First())
        create_app(Second())
        assert ERROR_CODES["seam_test_code"] == "first"
    finally:
        ERROR_CODES.pop("seam_test_code", None)


def test_web_dir_without_an_index_html_mounts_no_page(tmp_path):
    (tmp_path / "other.html").write_text("<p>x</p>")
    c = api(NullMeter(), web_dir=str(tmp_path))
    assert c.get("/health").status_code == 200
    for path in ("/", "/index.html", "/other.html"):
        assert c.get(path).status_code == 404


def test_null_meter_leaves_the_error_table_alone():
    before = dict(ERROR_CODES)
    create_app(NullMeter())
    assert ERROR_CODES == before
    assert {"invalid_api_key", "credits_exhausted", "billing_not_configured"} <= set(ERROR_CODES)  # public codes stay documented
    assert api(NullMeter()).get("/nope").json()["error"]["hint"] == ERROR_CODES["not_found"]


def test_two_apps_with_different_meters_stay_independent():
    plain, keyed = api(NullMeter()), api()
    assert plain.post("/v1/check", json={}, headers=KEY).status_code == 422
    assert keyed.post("/v1/check", json={}, headers=KEY).status_code == 401
    broken = api(LaxMeter())
    assert broken.post("/v1/check", json={}, headers=KEY).status_code == 500
    assert plain.post("/v1/check", json={}, headers=KEY).status_code == 422  # building and using the others changed nothing
    assert keyed.post("/v1/check", json={}, headers=KEY).status_code == 401
    assert type(main.app.state.meter).__name__ == "KeysMeter"


def _pretend_checkout(monkeypatch, is_checkout):
    real = os.path.isfile
    monkeypatch.setattr(os.path, "isfile", lambda p: is_checkout if os.path.basename(str(p)) == "pyproject.toml" else real(p))


def test_hansen_cache_default_in_a_checkout_vs_installed(monkeypatch, tmp_path):
    root = os.path.dirname(os.path.dirname(os.path.abspath(hansen.__file__)))
    monkeypatch.chdir(tmp_path)
    _pretend_checkout(monkeypatch, True)
    assert hansen._default_cache() == os.path.join(root, "data", "hansen")
    _pretend_checkout(monkeypatch, False)
    assert hansen._default_cache() == os.path.join(os.getcwd(), "data", "hansen")  # never site-packages


def test_web_dir_default_in_a_checkout_vs_installed(monkeypatch):
    root = os.path.dirname(os.path.dirname(os.path.abspath(main.__file__)))
    monkeypatch.delenv("WEB_DIR", raising=False)
    _pretend_checkout(monkeypatch, True)
    assert main.default_web_dir() == os.path.join(root, "web")
    _pretend_checkout(monkeypatch, False)
    assert main.default_web_dir() is None
    c = TestClient(create_app(NullMeter()), raise_server_exceptions=False)
    assert c.get("/").status_code == 404  # installed, nothing passed: no page, never a foreign site-packages/web
    c = TestClient(create_app(NullMeter(), web_dir=os.path.join(root, "web")))
    assert c.get("/").status_code == 200  # installed with an explicit folder


def test_web_dir_env_overrides_the_default(monkeypatch, tmp_path):
    _pretend_checkout(monkeypatch, False)
    monkeypatch.setenv("WEB_DIR", str(tmp_path))
    assert main.default_web_dir() == str(tmp_path)


# ---- a custom Meter is first-class: its record has no .id, and the engine asks it who the caller is (caller_key) ----

import asyncio
import logging
import threading
from dataclasses import dataclass
from types import SimpleNamespace

from deforestation_engine import limits, report
from deforestation_engine.errors import ApiError
from test_api import fake_read

CSV3 = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nb,4.2,9.5,200\nc,-1.5,113.2,100\n"
BATCH = {"csv": CSV3, "recent_activity": False, "baseline": "none"}


@dataclass
class Account:
    """A record shaped like a private paid service's: no .id attribute at all."""

    account: str


class AccountMeter(NullMeter):
    """Takes the caller from X-Acct and spends the base hit of its own bucket itself, as the in-tree key store does."""

    def __init__(self):
        self.charged = []

    def presented(self, request):
        return request.headers.get("x-acct")

    async def admit(self, request, plaintext, spend_ip):
        request.state.account = Account(plaintext)
        limits.key_limiter.check(f"key:{plaintext}")

    def current(self, request):
        return getattr(request.state, "account", None)

    def caller_key(self, rec):
        return rec.account

    async def charge(self, rec, n, request):
        self.charged.append((rec.account, n))

    def max_batch_plots(self, request):
        return None


@pytest.fixture
def custom(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fake_read)
    monkeypatch.setattr(main, "BATCH_RETRY_S", 0)
    limits.key_limiter.hits.clear()
    report.cache_clear()
    yield
    limits.key_limiter.hits.clear()
    report.cache_clear()


def _hits(who):
    return len(limits.key_limiter.hits.get(f"key:{who}", ()))


def test_a_custom_record_without_an_id_works_on_check_batch_and_batched_report(custom):
    m = AccountMeter()
    c = api(m)
    r = c.post("/v1/check-batch", json=BATCH, headers={"X-Acct": "acct-a"})
    assert r.status_code == 200, r.text
    assert m.charged == [("acct-a", 3)] and _hits("acct-a") == 3  # one hit per plot, in the meter's own bucket
    r = c.post("/v1/report", json={"csv": CSV3, "recent_activity": False, "baseline": "none"}, headers={"X-Acct": "acct-b"})
    assert r.status_code == 200, r.text
    assert m.charged[-1] == ("acct-b", 3) and _hits("acct-b") == 3
    assert _hits("acct-a") == 3  # acct-a's bucket was not touched by acct-b


def test_a_custom_meters_batch_is_refused_in_its_own_bucket_only(custom, monkeypatch):
    monkeypatch.setattr(limits.key_limiter, "limit", 4)
    c = api(AccountMeter())
    assert c.post("/v1/check-batch", json=BATCH, headers={"X-Acct": "acct-a"}).status_code == 200  # 3 of 4
    r = c.post("/v1/check-batch", json=BATCH, headers={"X-Acct": "acct-a"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"
    assert c.post("/v1/check-batch", json=BATCH, headers={"X-Acct": "acct-b"}).status_code == 200


def _request_for(meter, account):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(meter=meter)), headers={"x-acct": account}, state=SimpleNamespace())


def test_the_per_caller_inflight_cap_is_enforced_for_a_custom_meter(custom):
    meter = AccountMeter()
    sem = threading.BoundedSemaphore(limits.MAX_CONCURRENT)
    gate = threading.Event()
    cap = limits.inflight_cap()

    async def caller(account, held):
        await limits.rate_limit(_request_for(meter, account))  # sets the caller in this task's context, as the route's dependency does
        return [asyncio.ensure_future(limits.run_guarded(gate.wait, 5, sem=sem)) for _ in range(held)]

    async def one_more(account):
        await limits.rate_limit(_request_for(meter, account))
        return await limits.run_guarded(lambda: "ran", sem=sem)

    async def scenario():
        try:
            running = await asyncio.create_task(caller("acct-a", cap))  # acct-a holds its whole cap
            await asyncio.sleep(0.05)
            with pytest.raises(ApiError) as e:  # the next analysis of the same caller is refused ...
                await asyncio.create_task(one_more("acct-a"))
            assert e.value.status_code == 429
            assert await asyncio.create_task(one_more("acct-b")) == "ran"  # ... while a second caller still gets through
            gate.set()
            await asyncio.gather(*running)
        finally:
            gate.set()

    asyncio.run(scenario())
    assert not limits._inflight  # every slot was given back


@pytest.mark.parametrize("bad", [RuntimeError("SECRET-ACCT-9"), "", None, 7, b"SECRET-ACCT-9"])
@pytest.mark.parametrize("path", ["/v1/check", "/v1/check-batch", "/v1/imagery-dates"])
def test_a_caller_key_that_raises_or_is_not_a_nonempty_str_fails_closed(custom, caplog, bad, path):
    class Bad(AccountMeter):
        def caller_key(self, rec):
            if isinstance(bad, Exception):
                raise bad
            return bad

    body = BATCH if path == "/v1/check-batch" else {"geometry": SQUARE}
    with caplog.at_level("DEBUG"):
        r = api(Bad()).post(path, json=body, headers={"X-Acct": "SECRET-ACCT-9"})
    assert r.status_code == 500
    assert r.json()["error"]["code"] == "internal_error" and r.json()["detail"] == INTERNAL_MESSAGE
    assert "SECRET-ACCT-9" not in r.text and "SECRET-ACCT-9" not in caplog.text
    assert "caller_key" in caplog.text  # the cause is logged by type name only


def test_a_meter_with_no_caller_key_at_all_fails_closed(custom):
    class Old(AccountMeter):
        caller_key = None  # a meter written before the hook existed

    r = api(Old()).post("/v1/check", json={"geometry": SQUARE}, headers={"X-Acct": "acct-a"})
    assert r.status_code == 500 and r.json()["detail"] == INTERNAL_MESSAGE


def test_a_caller_key_that_fails_after_admission_still_fails_the_batch_closed(custom):
    class Flaky(AccountMeter):
        calls = 0

        def caller_key(self, rec):
            Flaky.calls += 1
            if Flaky.calls > 1:  # fine at admission, broken when the batch is costed
                raise RuntimeError("SECRET-ACCT-9")
            return rec.account

    r = api(Flaky()).post("/v1/check-batch", json=BATCH, headers={"X-Acct": "SECRET-ACCT-9"})
    assert r.status_code == 500 and "SECRET-ACCT-9" not in r.text


def test_two_custom_meters_in_one_process_stay_independent(custom):
    a, b = AccountMeter(), AccountMeter()
    ca, cb = api(a), api(b)
    assert ca.post("/v1/check-batch", json=BATCH, headers={"X-Acct": "acct-a"}).status_code == 200
    assert cb.post("/v1/check-batch", json=BATCH, headers={"X-Acct": "acct-b"}).status_code == 200
    assert a.charged == [("acct-a", 3)] and b.charged == [("acct-b", 3)]
    class Broken(AccountMeter):
        def caller_key(self, rec):
            return ""
    assert api(Broken()).post("/v1/check", json={"geometry": SQUARE}, headers={"X-Acct": "x"}).status_code == 500
    assert ca.post("/v1/check-batch", json=BATCH, headers={"X-Acct": "acct-a"}).status_code == 200  # a broken neighbour changed nothing

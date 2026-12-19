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

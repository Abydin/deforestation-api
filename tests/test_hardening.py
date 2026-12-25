"""Hardening found in review: bounded reader pool (M1), headers on a forced 500 (L1), NUL path (L2), page caching (L3),
true text (L4) and a plot too small for any pixel (L5)."""
import gzip
import re
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from shapely.geometry import Polygon

from deforestation_engine import apidocs, config, deadline, discovery, errors, forest_typology, hansen, jrc, limits, natural_forest, worldcover
from deforestation_engine.errors import ApiError
from deforestation_engine.main import app

ROOT = Path(__file__).resolve().parent.parent
client = TestClient(app, raise_server_exceptions=False)
SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
RELEASE = threading.Event()


@pytest.fixture(autouse=True)
def release_threads():
    RELEASE.clear()
    yield
    RELEASE.set()


# ---- M1: the reader pool is bounded, and a full pool says so at once -----------------------------------

def _block(*a):
    RELEASE.wait(20)


def test_full_reader_pool_refuses_new_work_fast_instead_of_queueing(monkeypatch):
    monkeypatch.setattr(deadline, "_layer_slots", threading.BoundedSemaphore(3), raising=False)
    futs = [deadline.submit(_block) for _ in range(3)]
    t0 = time.monotonic()
    with pytest.raises(ApiError) as e:
        deadline.submit(_block)
    assert time.monotonic() - t0 < 0.2
    assert e.value.status_code == 503 and e.value.code == "server_busy"
    assert e.value.headers and e.value.headers.get("Retry-After")
    RELEASE.set()
    for f in futs:
        f.result(5)


def test_slot_is_released_when_the_thread_finishes_not_when_the_caller_gives_up(monkeypatch):
    monkeypatch.setattr(deadline, "_layer_slots", threading.BoundedSemaphore(1), raising=False)
    fut = deadline.submit(_block)
    with pytest.raises(deadline.DeadlineExceeded):
        deadline.wait(fut, 0.05)  # the caller gave up, the thread is still stuck: the slot stays taken
    with pytest.raises(ApiError):
        deadline.submit(_block)
    RELEASE.set()
    fut.result(5)
    time.sleep(0.05)
    deadline.submit(lambda: 1).result(5)  # released after the thread finished


def test_core_hansen_reads_have_their_own_pool_so_layers_cannot_starve_them(monkeypatch):
    monkeypatch.setattr(deadline, "_layer_slots", threading.BoundedSemaphore(1), raising=False)
    deadline.submit(_block)  # layer pool full
    assert deadline.submit(lambda: 7, core=True).result(5) == 7
    RELEASE.set()


def test_pool_sizes_match_the_documented_cap():
    assert deadline.CORE_WORKERS + deadline.LAYER_WORKERS <= 32


def test_a_busy_layer_pool_marks_the_layer_unavailable_but_keeps_hansen(monkeypatch):
    monkeypatch.setattr(deadline, "_layer_slots", threading.BoundedSemaphore(1), raising=False)
    deadline.submit(_block)
    monkeypatch.setattr(hansen, "read_window", lambda tid, bbox: (np.zeros((40, 40), np.uint8), np.full((40, 40), 90, np.uint8), from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)))
    res = hansen.analyse(Polygon([(7.0, 6.0), (7.005, 6.0), (7.005, 6.005), (7.0, 6.005)]), 30, 2020, 2025, baseline="worldcover2020")
    assert res["area_ha"] > 0 and "busy" in res["worldcover_error"]


def test_a_busy_core_pool_is_503_server_busy(monkeypatch):
    monkeypatch.setattr(deadline, "_core_slots", threading.BoundedSemaphore(1), raising=False)
    deadline.submit(_block, core=True)
    monkeypatch.setattr(hansen, "read_window", _block)
    r = client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False})
    assert r.status_code == 503 and r.json()["error"]["code"] == "server_busy" and r.headers.get("retry-after")


@pytest.mark.parametrize("module,fn", [(worldcover, "read_classes"), (jrc, "read_forest_fraction"), (natural_forest, "read_natural_fraction"), (forest_typology, "read_labels")])
def test_optional_layer_reads_never_retry_and_stalls_end(monkeypatch, module, fn):
    seen = {}

    def fake_env(*a, **k):
        seen.update(k)
        raise RuntimeError("stop here")

    monkeypatch.setattr(rasterio, "Env", fake_env)
    fn_obj = _original(module, fn)
    try:
        if module is forest_typology:
            fn_obj(2020, 7.0, 6.0, 4, 4)
        else:
            fn_obj(7.0, 6.0, 4, 4)
    except Exception:  # noqa: BLE001
        pass
    assert seen.get("GDAL_HTTP_MAX_RETRY") == "0", seen
    assert seen.get("GDAL_HTTP_LOW_SPEED_TIME") and seen.get("GDAL_HTTP_LOW_SPEED_LIMIT")
    assert float(seen.get("GDAL_HTTP_TIMEOUT", 999)) <= 30


def _original(module, name):
    """conftest.no_network swaps the readers for stubs; the originals are still in the function's module source."""
    import inspect
    src = inspect.getsource(module)
    ns = dict(vars(module))
    start = src.index(f"def {name}(")
    end = src.find("\ndef ", start + 1)
    exec(compile(src[start:end if end > 0 else None], module.__file__, "exec"), ns)
    return ns[name]


def test_hansen_core_read_has_low_speed_abort(monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    def fake_env(*a, **k):
        seen.update(k)
        raise Stop

    monkeypatch.setattr(rasterio, "Env", fake_env)
    with pytest.raises(Stop):
        hansen.read_window("10N_000E", (7.0, 6.0, 7.01, 6.01))
    assert seen.get("GDAL_HTTP_LOW_SPEED_TIME") and seen.get("GDAL_HTTP_LOW_SPEED_LIMIT") and seen.get("GDAL_HTTP_CONNECTTIMEOUT")


def test_deadline_docstring_does_not_promise_tens_of_seconds():
    assert "a few tens of seconds" not in deadline.__doc__


# ---- L1: a forced 500 still carries every header ---------------------------------------------------------

def test_forced_500_carries_security_cors_and_public_mode_headers(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example")

    def boom(*a, **k):
        raise RuntimeError("secret")

    monkeypatch.setattr(hansen, "analyse", boom)
    r = client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False}, headers={"Origin": "https://a.example"})
    assert r.status_code == 500 and r.json()["error"]["code"] == "internal_error"
    assert r.headers.get("x-public-mode") == "1"
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("referrer-policy")
    assert r.headers.get("access-control-allow-origin") == "https://a.example"
    assert r.headers.get("x-robots-tag") == "noindex"
    assert "secret" not in r.text


# ---- L2: a NUL byte in the path is a 404, not a 500 ---------------------------------------------------------

@pytest.mark.parametrize("path", ["/%00", "/web/%00x", "/app.js%00", "/v1/%00"])
def test_nul_byte_in_path_is_404_json(path, caplog):
    r = client.get(path)
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json") and r.json()["error"]["code"] == "not_found"
    assert "Traceback" not in caplog.text and r.headers.get("x-content-type-options") == "nosniff"


# ---- L3: pages are cached, validated and compressed ----------------------------------------------------------

@pytest.mark.parametrize("path", ["/api-docs", "/"])
def test_page_has_etag_public_cache_and_304(path):
    r = client.get(path, headers={"Accept-Encoding": "identity"})
    assert r.status_code == 200
    etag = r.headers["etag"]
    assert "public" in r.headers["cache-control"] and "max-age=300" in r.headers["cache-control"]
    again = client.get(path, headers={"If-None-Match": etag, "Accept-Encoding": "identity"})
    assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == etag
    assert client.get(path, headers={"If-None-Match": '"other"'}).status_code == 200


@pytest.mark.parametrize("path", ["/api-docs", "/"])
def test_page_is_gzipped_and_keeps_its_security_headers(path):
    raw = client.get(path, headers={"Accept-Encoding": "identity"})
    r = client.get(path, headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip"
    assert r.headers["content-security-policy"] == raw.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff" and "accept-encoding" in r.headers.get("vary", "").lower()
    # httpx already decoded it; fetch the wire bytes to prove the body is a real gzip stream
    with client.stream("GET", path, headers={"Accept-Encoding": "gzip"}) as s:
        wire = b"".join(s.iter_raw())
    assert gzip.decompress(wire) == raw.content and len(wire) < len(raw.content) / 2


def test_page_render_is_memoised(monkeypatch):
    calls = []
    real = apidocs.render
    monkeypatch.setattr(apidocs, "render", lambda *a, **k: calls.append(1) or real(*a, **k))
    from deforestation_engine import main
    main._PAGE_CACHE.clear()
    for _ in range(3):
        assert client.get("/api-docs").status_code == 200
    assert len(calls) == 1


def test_memoised_page_follows_the_config(monkeypatch):
    a = client.get("/api-docs").text
    monkeypatch.setenv("PUBLIC_MODE", "true")
    b = client.get("/api-docs").text
    assert a != b  # public mode changes the live limits text, so the cache key must include it


# ---- L4: true text ---------------------------------------------------------------------------------------------

def test_llms_limit_text_is_computed_from_the_config(monkeypatch):
    monkeypatch.setenv("PUBLIC_MODE", "true")
    text = client.get("/llms.txt").text
    assert "about 110 km" not in text and "about 28 km" in text


def test_readme_matches_the_defaults():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    m = re.search(r"RECENT_TIMEOUT_S`[^0-9]{0,20}(\d+)", readme)
    assert m and int(m.group(1)) == int(limits.RECENT_TIMEOUT_S)
    assert "default 30 per IP" not in readme
    assert "HANSEN_ATTEMPT_S" in readme and "LAYER_DEADLINE_S" in readme
    for code in ("internal_error", "upstream_unavailable"):
        assert f"`{code}`" in readme
    listed = set(re.findall(r"`([a-z_]+)`", readme[readme.index("Codes are stable"):][:1500]))
    assert set(errors.ERROR_CODES) <= listed
    assert "Every response carries `X-Public-Mode: 1`" in readme  # true now that a forced 500 carries it too


def test_internal_error_hint_does_not_blame_the_plot_size():
    hint = errors.ERROR_CODES["internal_error"]
    assert "larger" not in hint and "smaller" not in hint and "try again" in hint.lower() and "issue" in hint.lower()


def test_apidocs_internal_error_example_is_the_real_message():
    status, message, _ = apidocs.ERROR_EXAMPLES["internal_error"]
    assert message == errors.INTERNAL_MESSAGE and status == 500


@pytest.mark.parametrize("path", ["/v1/check", "/v1/check-batch", "/v1/imagery", "/v1/report", "/v1/fires", "/v1/dist-alerts"])
def test_get_on_a_post_endpoint_is_405_with_allow(path):
    r = client.get(path)
    assert r.status_code == 405 and r.headers.get("allow") == "POST"
    assert r.json()["error"]["code"] == "http_error"


def test_allowed_methods_sees_routes_in_nested_included_routers(tmp_path):
    """_allowed_methods must find routes whether FastAPI flattens included routers (old) or wraps them (new), nested or not."""
    from fastapi import APIRouter, FastAPI

    from deforestation_engine.main import _WebFiles, _allowed_methods

    inner, outer = APIRouter(), APIRouter()

    @inner.post("/leaf")
    def leaf():
        return {}

    outer.include_router(inner, prefix="/inner")
    app_ = FastAPI()
    app_.include_router(outer, prefix="/outer")
    assert _allowed_methods(app_.routes, "/outer/inner/leaf") == ["POST"]
    assert _allowed_methods(app_.routes, "/outer/inner/nope") == []

    (tmp_path / "index.html").write_text("<p>x</p>")
    app_.mount("/", _WebFiles(directory=str(tmp_path), html=True), name="web")
    r = TestClient(app_).get("/outer/inner/leaf")
    assert r.status_code == 405 and r.headers.get("allow") == "POST"


def test_allowed_methods_lists_every_method_and_handles_path_params():
    from fastapi import APIRouter, FastAPI

    from deforestation_engine.main import _allowed_methods

    r = APIRouter()

    @r.get("/item/{item_id}")
    def read(item_id: int):
        return {}

    @r.delete("/item/{item_id}")
    def drop(item_id: int):
        return {}

    app_ = FastAPI()
    app_.include_router(r, prefix="/api")
    assert _allowed_methods(app_.routes, "/api/item/7") == ["DELETE", "GET"]
    assert _allowed_methods(app_.routes, "/api/other") == []


def test_apidocs_describes_the_get_on_post_behaviour_and_retry_after():
    page = client.get("/api-docs").text
    assert "405" in page and "Allow" in page
    row = re.search(r"<code>Retry-After</code></td><td>([^<]*)</td>", page).group(1)
    assert "502" in row and "504" in row and "503" in row and "429" in row


def test_sub_pixel_plot_is_documented_and_in_the_openapi_schema():
    assert "sub_pixel_plot" in {f[0] for f in apidocs.CHECK_FIELDS}
    spec = client.get("/openapi.json").json()
    ok = spec["paths"]["/v1/check"]["post"]["responses"]["200"]
    assert "sub_pixel_plot" in str(ok)


def test_retry_after_is_sent_on_502_and_504(monkeypatch):
    def down(tid, bbox):
        raise OSError("reset")

    monkeypatch.setattr(deadline, "HANSEN_ATTEMPT_S", 0.2)
    monkeypatch.setattr(hansen, "read_window", down)
    r = client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False})
    assert r.status_code == 502 and r.headers.get("retry-after")


# ---- L5: a plot smaller than any pixel still answers ----------------------------------------------------------------

@pytest.fixture
def tiles(tmp_path, monkeypatch):
    paths = {}
    for name, arr in (("lossyear", np.full((400, 400), 22, np.uint8)), ("treecover2000", np.full((400, 400), 90, np.uint8))):
        p = tmp_path / f"{name}.tif"
        with rasterio.open(p, "w", driver="GTiff", height=400, width=400, count=1, dtype="uint8", crs="EPSG:4326", transform=from_origin(3.9, 6.9, hansen.PIXEL_DEG, hansen.PIXEL_DEG)) as ds:
            ds.write(arr, 1)
        paths[name] = str(p)
    monkeypatch.setattr(hansen, "layer_path", lambda layer, tid: paths[layer])


@pytest.mark.parametrize("size", [1e-8, 1e-9, 1e-12])
def test_plot_smaller_than_any_pixel_uses_the_centroid_pixel(tiles, size):
    x, y = 3.9 + 50 * hansen.PIXEL_DEG, 6.9 - 50 * hansen.PIXEL_DEG  # exactly on a pixel corner: rasterio's all_touched finds nothing
    geom = Polygon([(x, y), (x + size, y), (x + size, y + size), (x, y + size)])
    res = hansen.analyse(geom, 30, 2020, 2025)
    assert res["sub_pixel_plot"] is True and res["area_ha"] > 0
    assert res["forest_ha_2000"] == pytest.approx(res["area_ha"]) and res["loss_ha_between"] == pytest.approx(res["area_ha"])


def test_tiny_area_is_not_rounded_to_zero_in_the_response(tiles):
    x, y = 3.9 + 50 * hansen.PIXEL_DEG, 6.9 - 50 * hansen.PIXEL_DEG
    size = 1e-8
    body = {"geometry": {"type": "Polygon", "coordinates": [[[x, y], [x + size, y], [x + size, y + size], [x, y + size], [x, y]]]}, "recent_activity": False}
    j = client.post("/v1/check", json=body).json()
    assert j["sub_pixel_plot"] is True and j["area_ha"] > 0 and j["loss_ha_between"] > 0

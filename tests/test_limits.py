import threading
import time

import numpy as np
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from app import hansen, limits
from app.main import app

client = TestClient(app)
SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}


def fast_read(tid, bbox):
    tc = np.full((40, 40), 90, dtype=np.uint8)
    return np.zeros((40, 40), dtype=np.uint8), tc, from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)


def test_rate_limit_returns_429_with_retry_after(monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fast_read)
    limits.limiter.limit = 2
    codes = [client.post("/v1/check", json={"geometry": SQUARE}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    r = client.post("/v1/check", json={"geometry": SQUARE})
    assert int(r.headers["retry-after"]) >= 1


def test_rate_limit_window_expires():
    clock = [0.0]
    rl = limits.RateLimiter(limit=1, window=60, clock=lambda: clock[0])
    assert rl.check("a") == 0
    assert rl.check("a") > 0
    assert rl.check("b") == 0  # per key
    clock[0] = 61
    assert rl.check("a") == 0


def test_concurrency_cap_returns_503(monkeypatch):
    gate = threading.Event()
    started = threading.Event()

    def slow(*a, **k):
        started.set()
        gate.wait(5)
        return {"area_ha": 0.0, "forest_ha_2000": 0.0, "forest_ha_at_from_year": 0.0, "loss_ha_between": 0.0, "loss_ha_by_year": {}}

    monkeypatch.setattr(hansen, "analyse", slow)
    monkeypatch.setattr(limits, "slots", threading.BoundedSemaphore(1))
    results = []
    t = threading.Thread(target=lambda: results.append(client.post("/v1/check", json={"geometry": SQUARE}).status_code))
    t.start()
    assert started.wait(5)
    assert client.post("/v1/check", json={"geometry": SQUARE}).status_code == 503
    gate.set()
    t.join(5)
    assert results == [200]


def test_timeout_returns_504_and_slot_is_freed(monkeypatch):
    done = threading.Event()

    def slow(*a, **k):
        time.sleep(0.4)
        done.set()
        return {"area_ha": 0.0, "forest_ha_2000": 0.0, "forest_ha_at_from_year": 0.0, "loss_ha_between": 0.0, "loss_ha_by_year": {}}

    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(hansen, "analyse", slow)
    monkeypatch.setattr(limits, "slots", sem)
    monkeypatch.setattr(limits, "REQUEST_TIMEOUT_S", 0.1)
    assert client.post("/v1/check", json={"geometry": SQUARE}).status_code == 504
    assert done.wait(2)  # the work was not killed, only the client was released
    time.sleep(0.05)
    assert sem.acquire(blocking=False)


def test_bbox_cap_still_enforced():
    big = {"type": "Polygon", "coordinates": [[[0, 0], [1.5, 0], [1.5, 1.5], [0, 1.5], [0, 0]]]}
    assert client.post("/v1/check", json={"geometry": big}).status_code == 422
    assert client.post("/v1/fires", json={"geometry": big}).status_code == 422

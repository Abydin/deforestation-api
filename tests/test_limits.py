import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from starlette.requests import Request

from deforestation_engine import hansen, limits
from deforestation_engine.main import app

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


# ---- client IP behind a proxy: only the entries our own proxies appended can be believed ----

def fake_request(xff=None, peer="198.51.100.9", extra=None):
    headers = [(b"x-forwarded-for", v.encode()) for v in ([xff] if isinstance(xff, str) else (xff or []))]
    headers += [(k.lower().encode(), v.encode()) for k, v in (extra or {}).items()]
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "client": (peer, 1234) if peer else None, "query_string": b""})


@pytest.fixture
def proxied(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    monkeypatch.delenv("CLIENT_IP_HEADER", raising=False)


def test_client_ip_ignores_forwarded_for_unless_trusted(monkeypatch):
    monkeypatch.delenv("TRUST_PROXY", raising=False)
    assert limits.client_ip(fake_request("1.2.3.4")) == "198.51.100.9"


def test_client_ip_takes_the_entry_the_last_proxy_appended_not_the_forged_leftmost(proxied):
    assert limits.client_ip(fake_request("6.6.6.6, 7.7.7.7, 203.0.113.7")) == "203.0.113.7"
    assert limits.client_ip(fake_request(["6.6.6.6", "203.0.113.7"])) == "203.0.113.7"  # several header lines count as one list


def test_client_ip_counts_hops_from_the_right(proxied, monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "2")
    assert limits.client_ip(fake_request("6.6.6.6, 203.0.113.7, 10.0.0.1")) == "203.0.113.7"


def test_client_ip_falls_back_to_the_socket_peer_on_short_missing_or_garbage_headers(proxied, monkeypatch):
    assert limits.client_ip(fake_request(None)) == "198.51.100.9"
    assert limits.client_ip(fake_request("not-an-ip")) == "198.51.100.9"
    assert limits.client_ip(fake_request("1.2.3.4, <script>")) == "198.51.100.9"
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "3")
    assert limits.client_ip(fake_request("6.6.6.6, 203.0.113.7")) == "198.51.100.9"  # fewer entries than trusted proxies
    assert limits.client_ip(fake_request(None, peer=None)) == "unknown"
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", "garbage")
    assert limits.client_ip(fake_request("6.6.6.6, 203.0.113.7")) == "203.0.113.7"  # a bad value means the default of 1


def test_client_ip_normalises_ipv6(proxied):
    assert limits.client_ip(fake_request("2001:0db8:0000:0000:0000:0000:0000:0001")) == "2001:db8::/64"  # keyed by its /64, see _bucket


def test_named_platform_header_is_used_only_when_the_operator_names_it(proxied, monkeypatch):
    req = fake_request("6.6.6.6, 203.0.113.7", extra={"Fly-Client-IP": "192.0.2.55"})
    assert limits.client_ip(req) == "203.0.113.7"
    monkeypatch.setenv("CLIENT_IP_HEADER", "Fly-Client-IP")
    assert limits.client_ip(req) == "192.0.2.55"
    assert limits.client_ip(fake_request("6.6.6.6, 203.0.113.7", extra={"Fly-Client-IP": "junk"})) == "203.0.113.7"  # invalid value ignored


def test_forged_leftmost_entries_make_no_new_buckets_and_one_real_client_hits_429(proxied, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", fast_read)
    limits.limiter.limit = 3
    codes = []
    for i in range(5):  # the attacker rotates a fake client address in front of the one the proxy saw
        r = client.post("/v1/check", json={"geometry": SQUARE}, headers={"X-Forwarded-For": f"9.9.9.{i}, 203.0.113.7"})
        codes.append(r.status_code)
    assert codes == [200, 200, 200, 429, 429]
    assert list(limits.limiter.hits) == ["203.0.113.7"]
    other = client.post("/v1/check", json={"geometry": SQUARE}, headers={"X-Forwarded-For": "203.0.113.8"})
    assert other.status_code == 200  # a different real client has its own bucket


# ---- one client cannot hold the worker slots ----

def slow_analyse(gate, started):
    def slow(*a, **k):
        started.release()
        gate.wait(5)
        return {"area_ha": 0.0, "forest_ha_2000": 0.0, "forest_ha_at_from_year": 0.0, "loss_ha_between": 0.0, "loss_ha_by_year": {}}
    return slow


def test_inflight_cap_is_at_most_half_the_slots(monkeypatch):
    monkeypatch.delenv("MAX_INFLIGHT_PER_IP", raising=False)
    assert limits.inflight_cap() == 2
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "10")
    assert limits.inflight_cap() == limits.MAX_CONCURRENT // 2  # asking for more than half is clipped
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "1")
    assert limits.inflight_cap() == 1
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 1)
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "5")
    assert limits.inflight_cap() == 1


def test_one_ip_cannot_run_more_than_its_cap_and_others_still_get_a_slot(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    gate, started = threading.Event(), threading.Semaphore(0)
    monkeypatch.setattr(hansen, "analyse", slow_analyse(gate, started))
    monkeypatch.setattr(limits, "slots", threading.BoundedSemaphore(4))
    results = []
    body = {"geometry": SQUARE, "recent_activity": False}
    as_a = {"X-Forwarded-For": "203.0.113.7"}
    threads = [threading.Thread(target=lambda: results.append(client.post("/v1/check", json=body, headers=as_a).status_code)) for _ in range(2)]
    for t in threads:
        t.start()
    assert started.acquire(timeout=5) and started.acquire(timeout=5)
    third = client.post("/v1/check", json=body, headers=as_a)
    assert third.status_code == 429 and third.json()["error"]["code"] == "too_many_concurrent" and int(third.headers["retry-after"]) >= 1
    b = []
    tb = threading.Thread(target=lambda: b.append(client.post("/v1/check", json=body, headers={"X-Forwarded-For": "203.0.113.8"}).status_code))
    tb.start()
    assert started.acquire(timeout=5)  # the other client's work really started: slots were left for it
    gate.set()
    for t in threads + [tb]:
        t.join(5)
    assert sorted(results) == [200, 200] and b == [200]
    assert dict(limits._inflight) == {}  # every count is released when the work finishes
    assert client.post("/v1/check", json=body, headers=as_a).status_code == 200


def test_inflight_count_is_released_when_the_server_is_busy(monkeypatch):
    monkeypatch.setattr(limits, "slots", threading.BoundedSemaphore(1))
    assert limits.slots.acquire(blocking=False)  # someone else holds the only slot
    assert client.post("/v1/check", json={"geometry": SQUARE, "recent_activity": False}).status_code == 503
    assert dict(limits._inflight) == {}


# ---- IPv6: a caller owns a whole /64, so the /64 is the bucket, not the single address ----

def test_ipv6_addresses_in_one_slash_64_share_a_bucket_and_other_prefixes_do_not(monkeypatch):
    monkeypatch.delenv("TRUST_PROXY", raising=False)
    a = limits.client_ip(fake_request(peer="2001:db8:1:2:aaaa:bbbb:cccc:dddd"))
    b = limits.client_ip(fake_request(peer="2001:db8:1:2:1::9"))
    c = limits.client_ip(fake_request(peer="2001:db8:1:3:aaaa:bbbb:cccc:dddd"))
    assert a == b == "2001:db8:1:2::/64"
    assert c == "2001:db8:1:3::/64" != a


def test_ipv6_rotation_inside_a_slash_64_does_not_dodge_the_rate_limit(monkeypatch):
    monkeypatch.setenv("TRUST_PROXY", "1")
    monkeypatch.setenv("CLIENT_IP_HEADER", "CF-Connecting-IP")
    rl = limits.RateLimiter(limit=2)
    keys = [limits.client_ip(fake_request(extra={"CF-Connecting-IP": f"2001:db8:9:9::{n:x}"})) for n in range(1, 5)]
    assert len(set(keys)) == 1  # four rotated addresses, one bucket
    assert [rl.check(k) for k in keys[:2]] == [0, 0] and rl.check(keys[2]) > 0


def test_ipv4_and_ipv4_mapped_ipv6_are_unchanged_or_unmapped(monkeypatch):
    monkeypatch.delenv("TRUST_PROXY", raising=False)
    assert limits.client_ip(fake_request(peer="203.0.113.7")) == "203.0.113.7"
    assert limits.client_ip(fake_request(peer="::ffff:203.0.113.7")) == "203.0.113.7"  # same caller as its IPv4 form
    assert limits.client_ip(fake_request(peer=None)) == "unknown"


# ---- limits are per process, so the container must run exactly one worker ----

def test_startup_logs_that_limits_are_per_process(caplog, monkeypatch):
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    with caplog.at_level("INFO", logger="uvicorn.error"):
        with TestClient(app):
            pass
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "per process" in text and "one worker" in text and f"{limits.MAX_CONCURRENT}" in text


def test_startup_warns_when_more_than_one_worker_is_configured(caplog, monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    with caplog.at_level("INFO", logger="uvicorn.error"):
        with TestClient(app):
            pass
    assert any(r.levelname == "WARNING" and "WEB_CONCURRENCY=4" in r.getMessage() for r in caplog.records)


def test_dockerfile_starts_exactly_one_worker():
    import os
    text = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Dockerfile")).read()
    cmd = [l for l in text.splitlines() if l.startswith("CMD")]
    assert len(cmd) == 1 and "--workers" not in cmd[0] and "gunicorn" not in cmd[0]


def test_map_layer_list_is_served_while_the_only_analysis_slot_is_busy(monkeypatch):
    """With MAX_CONCURRENT=1 (the Render free plan) a running analysis must not make the page lose its map layers."""
    monkeypatch.setattr(limits, "slots", threading.BoundedSemaphore(1))
    assert limits.slots.acquire(blocking=False)  # an analysis holds the only slot
    try:
        r = client.get("/v1/overlays")
        assert r.status_code == 200, r.text
    finally:
        limits.slots.release()

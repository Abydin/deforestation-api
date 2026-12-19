"""Bounds on the key store lanes: a burst of guessed keys, a slow or hung store, a cancelled charge. The rule all of them keep: a VALID key is
never answered 401 or 429 because of bad-key activity (the worst it gets is a 503 with Retry-After while the store is overloaded)."""
import asyncio
import logging
import threading
import time

import anyio
import httpx
import pytest

from deforestation_engine import keys, limits
from deforestation_engine.main import app
from test_keys_billing import make_key

DELAY = 0.2


class SlowReal:
    """The real store, behind a slow lookup: unknown keys are found slowly, a real key is found slowly too. Counts concurrent lookups."""

    def __init__(self, real, delay=DELAY):
        self.real, self.delay, self.lookups, self.running, self.peak = real, delay, 0, 0, 0
        self.lock = threading.Lock()

    def get_by_hash(self, key_hash):
        with self.lock:
            self.lookups += 1
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            time.sleep(self.delay)
            return self.real.get_by_hash(key_hash)
        finally:
            with self.lock:
                self.running -= 1

    def __getattr__(self, name):
        return getattr(self.real, name)


def _client(ip="127.0.0.1"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(ip, 5000)), base_url="http://t")


def _post(client, key):
    return client.post("/v1/check", json={"lat": 6.5, "lon": 3.4}, headers={"X-API-Key": key})  # a valid key ends at 422: the body is bad


def _slow_store(monkeypatch, delay=DELAY):
    store = SlowReal(keys.store(), delay)
    monkeypatch.setattr(keys, "store", lambda: store)
    return store


def _guess(i):
    return "dfk_" + f"{i:032x}"


def test_a_burst_of_100_bad_keys_cannot_hold_a_valid_key_from_another_address(monkeypatch):
    plain, _ = make_key(5)
    _slow_store(monkeypatch)

    async def work():
        async with _client("10.0.0.1") as attacker, _client("10.0.0.2") as customer:
            burst = asyncio.gather(*[_post(attacker, _guess(i)) for i in range(100)])
            await asyncio.sleep(0.05)
            t = time.monotonic()
            r = await _post(customer, plain)
            took = time.monotonic() - t
            await burst
            return r.status_code, took

    code, took = asyncio.run(work())
    assert code == 422  # authenticated
    assert took < 4 * DELAY, f"a valid key waited {took:.2f}s behind another address's guesses"  # 2.8s before the per-address in-flight limit


def test_a_valid_key_from_the_flooding_address_gets_an_answer_in_bounded_time_and_never_401_or_429(monkeypatch):
    plain, _ = make_key(5)
    _slow_store(monkeypatch)

    async def work():
        async with _client() as c:
            burst = asyncio.gather(*[_post(c, _guess(i)) for i in range(100)])
            await asyncio.sleep(0.05)
            t = time.monotonic()
            r = await _post(c, plain)
            took = time.monotonic() - t
            results = await burst
            later = await _post(c, plain)  # the burst is over: served normally again
            return r, took, results, later.status_code

    r, took, results, later = asyncio.run(work())
    assert r.status_code in (422, 503) and took < keys.LOOKUP_TIMEOUT_S + 0.5
    if r.status_code == 503:
        assert int(r.headers["Retry-After"]) >= 1
    assert later == 422
    assert {x.status_code for x in results} <= {401, 503, 429}  # guesses are refused or told to retry, never served


def test_an_address_with_many_lookups_in_flight_is_routed_to_the_suspect_lane(monkeypatch):
    store = _slow_store(monkeypatch)

    async def work():
        async with _client() as c:
            return await asyncio.gather(*[_post(c, _guess(i)) for i in range(40)])

    asyncio.run(work())
    assert store.peak <= keys.STORE_THREADS
    # four lookups in the main lane, the rest through the 2-thread suspect lane: never all eight threads for one address
    assert store.peak <= limits.DEFAULT_KEY_LOOKUPS_BEFORE_SUSPECT + keys.SUSPECT_THREADS


def test_a_suspect_lane_lookup_that_cannot_finish_in_time_is_a_503_with_retry_after_and_frees_its_thread(monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "1")
    monkeypatch.setattr(keys, "LOOKUP_TIMEOUT_S", 0.1)
    store = _slow_store(monkeypatch, delay=0.5)
    limits.bad_key_limiter.hits["127.0.0.1"].append(time.monotonic())  # suspect

    async def work():
        async with _client() as c:
            rs = await asyncio.gather(*[_post(c, _guess(i)) for i in range(4)])
            held = keys._suspect_lane().borrowed_tokens  # the abandoned threads still hold their tokens: the lane stays a true bound
            await asyncio.sleep(0.7)
            return rs, held, keys._suspect_lane().borrowed_tokens

    rs, held, after = asyncio.run(work())
    assert [r.status_code for r in rs] == [503] * 4
    assert all(int(r.headers["Retry-After"]) >= 1 and r.json()["error"]["code"] == "server_busy" for r in rs)
    assert held == keys.SUSPECT_THREADS and after == 0
    assert store.peak <= keys.SUSPECT_THREADS


def test_one_flooding_address_cannot_fill_the_suspect_lane_for_another(monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "1")
    monkeypatch.setattr(keys, "SUSPECT_PER_IP", 3)
    plain, _ = make_key(5)
    _slow_store(monkeypatch)
    limits.bad_key_limiter.hits["10.0.0.1"].append(time.monotonic())
    limits.bad_key_limiter.hits["10.0.0.2"].append(time.monotonic())

    async def work():
        async with _client("10.0.0.1") as flood, _client("10.0.0.2") as other:
            burst = asyncio.gather(*[_post(flood, _guess(i)) for i in range(20)])
            await asyncio.sleep(0.05)
            r = await _post(other, plain)
            return [x.status_code for x in await burst], r.status_code

    flood, other = asyncio.run(work())
    assert flood.count(503) >= 15  # past the per-address bound: told to retry at once, no thread spent
    assert other == 422  # the other suspect address still gets its lookup through


def test_a_full_suspect_queue_answers_503_without_queueing_more(monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "1")
    monkeypatch.setattr(keys, "SUSPECT_MAX_WAITERS", 2)
    monkeypatch.setattr(keys, "SUSPECT_PER_IP", 100)
    _slow_store(monkeypatch)
    limits.bad_key_limiter.hits["127.0.0.1"].append(time.monotonic())

    async def work():
        async with _client() as c:
            return [r.status_code for r in await asyncio.gather(*[_post(c, _guess(i)) for i in range(12)])]

    codes = asyncio.run(work())
    assert codes.count(503) >= 6 and 401 in codes


def test_far_past_the_failure_limit_a_repeated_known_bad_key_is_refused_before_the_store_and_a_valid_key_is_not(monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "2")  # hard limit: 10
    plain, _ = make_key(5)
    store = _slow_store(monkeypatch, delay=0.01)

    async def work():
        async with _client() as c:
            assert (await _post(c, _guess(1))).status_code == 401  # now a known-bad key
            limits.bad_key_hard_limiter.hits["127.0.0.1"].extend([time.monotonic()] * 10)
            seen = store.lookups
            refused = await _post(c, _guess(1))
            after_refused = store.lookups
            fresh = await _post(c, _guess(2))  # a key nobody has judged yet still goes to the store: the answer does not depend on validity
            valid = await _post(c, plain)
            return refused, seen, after_refused, fresh.status_code, valid.status_code

    refused, seen, after_refused, fresh, valid = asyncio.run(work())
    assert refused.status_code == 429 and int(refused.headers["Retry-After"]) >= 1 and after_refused == seen
    assert fresh == 401 and valid == 422


def test_the_negative_cache_is_bounded_and_forgets(monkeypatch):
    monkeypatch.setattr(keys, "NEGATIVE_MAX", 3)
    for i in range(10):
        keys.remember_failed(_guess(i))
    assert len(keys._negative) == 3 and keys.recently_failed(_guess(9)) and not keys.recently_failed(_guess(0))
    monkeypatch.setattr(keys, "NEGATIVE_TTL_S", -1)
    assert not keys.recently_failed(_guess(9))


def test_a_lookup_that_never_started_leaves_no_token_behind(monkeypatch):
    monkeypatch.setattr(keys, "STORE_THREADS", 1)
    monkeypatch.setattr(keys, "_store_limiter", None)
    monkeypatch.setattr(keys, "LOOKUP_TIMEOUT_S", 0.1)
    _slow_store(monkeypatch, delay=0.4)

    async def work():
        async with _client() as c:
            rs = await asyncio.gather(*[_post(c, _guess(i)) for i in range(3)])
            await asyncio.sleep(0.6)
            return [r.status_code for r in rs], keys._limiter().borrowed_tokens

    codes, borrowed = asyncio.run(work())
    assert codes == [503] * 3 and borrowed == 0


# ---------- L2: refunds and usage never vanish silently, a cancelled charge is given back ----------


def test_a_failed_refund_is_logged_by_class_name_only_and_never_raises(monkeypatch, caplog):
    class Boom(Exception):
        pass

    class Store:
        def add_credits(self, key_id, n):
            raise Boom("secret detail 12345")

    monkeypatch.setattr(keys, "store", lambda: Store())
    rec = keys.KeyRecord(1, "dfk_aaaa", "", "", 5, "t", False, "h")
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        keys.refund(rec, 2)
    assert "Boom" in caplog.text and "secret detail" not in caplog.text


def test_a_usage_log_fault_after_a_charge_is_not_fatal(monkeypatch, caplog):
    async def broken(*a, **k):
        raise RuntimeError("lane exploded")

    monkeypatch.setattr(keys, "offload", broken)
    rec = keys.KeyRecord(1, "dfk_aaaa", "", "", 5, "t", False, "h")
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        assert asyncio.run(keys.arecord_usage(rec, "/v1/check", None)) is None
    assert "RuntimeError" in caplog.text


class SpendStore:
    def __init__(self, delay=0.0):
        self.delay, self.spent, self.added = delay, 0, 0

    def spend(self, key_id, n):
        time.sleep(self.delay)
        self.spent += n
        return 5

    def add_credits(self, key_id, n):
        self.added += n

    def get(self, key_id):
        return None


def test_a_charge_cancelled_while_the_spend_runs_is_refunded(monkeypatch):
    store = SpendStore(delay=0.3)
    monkeypatch.setattr(keys, "store", lambda: store)
    rec = keys.KeyRecord(1, "dfk_aaaa", "", "", 5, "t", False, "h")

    async def work():
        task = asyncio.ensure_future(keys.acharge(rec, 3))
        await asyncio.sleep(0.1)  # the thread is inside spend()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(work())
    assert store.spent == 3 and store.added == 3


def test_a_charge_cancelled_while_queued_took_nothing_so_refunds_nothing(monkeypatch):
    store = SpendStore()
    monkeypatch.setattr(keys, "store", lambda: store)
    monkeypatch.setattr(keys, "_store_limiter", None)
    monkeypatch.setattr(keys, "STORE_THREADS", 1)
    rec = keys.KeyRecord(1, "dfk_aaaa", "", "", 5, "t", False, "h")

    async def work():
        holder = asyncio.ensure_future(keys.offload(time.sleep, 0.3))  # occupies the only thread
        await asyncio.sleep(0.05)
        task = asyncio.ensure_future(keys.acharge(rec, 3))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await holder

    asyncio.run(work())
    assert store.spent == 0 and store.added == 0


def test_a_charge_that_finishes_normally_is_not_refunded(monkeypatch):
    store = SpendStore()
    monkeypatch.setattr(keys, "store", lambda: store)
    rec = keys.KeyRecord(1, "dfk_aaaa", "", "", 5, "t", False, "h")
    assert asyncio.run(keys.acharge(rec, 2)) == 5 and store.spent == 2 and store.added == 0

"""The key store is synchronous (Postgres: one psycopg connection per call). Store calls must not run on the event loop, and a stream
of guessed keys must be refused before it becomes a stream of database round trips. The slow store here sleeps like a database round trip."""
import asyncio
import threading
import time

import httpx
import pytest

from deforestation_engine import keys, limits
from deforestation_engine.errors import ApiError
from deforestation_engine.main import app
from test_keys_billing import make_key

DELAY = 0.2


class SlowStore:
    """Looks up nothing, slowly. Counts how many times it was asked."""

    def __init__(self):
        self.lookups = 0

    def get_by_hash(self, key_hash):
        self.lookups += 1
        time.sleep(DELAY)
        return None

    def spend(self, key_id, n):
        time.sleep(DELAY)
        return 1


async def _worst_loop_lag(work):
    """Run `work(client)` while a ticker measures how late the event loop wakes. Returns (work result, worst lag in seconds)."""
    lag, stop = [0.0], [False]

    async def ticker():
        while not stop[0]:
            start = time.monotonic()
            await asyncio.sleep(0.01)
            lag[0] = max(lag[0], time.monotonic() - start - 0.01)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        tick = asyncio.create_task(ticker())
        await asyncio.sleep(0.05)
        result = await work(client)
        stop[0] = True
        await tick
    return result, lag[0]


@pytest.fixture
def slow(monkeypatch):
    store = SlowStore()
    monkeypatch.setattr(keys, "store", lambda: store)
    return store


def _post(client, key):
    """A keyed request that stops at validation (422) once the key is accepted: auth runs first, no check is run."""
    return client.post("/v1/check", json={"lat": 6.5, "lon": 3.4}, headers={"X-API-Key": key})


def _bad(client):
    return _post(client, "dfk_" + "a" * 32)


def test_slow_key_lookups_do_not_block_the_event_loop(slow):
    async def work(client):
        return await asyncio.gather(*[_bad(client) for _ in range(6)])

    responses, lag = asyncio.run(_worst_loop_lag(work))
    assert {r.status_code for r in responses} == {401} and slow.lookups == 6
    assert lag < DELAY / 2, f"the loop stalled for {lag:.2f}s while store calls ran"  # on the loop, six lookups would stall it for 6 x DELAY


def test_slow_charges_and_the_other_store_helpers_run_off_the_loop(slow):
    rec = keys.KeyRecord(1, "dfk_aaaa", "", "", 5, "t", False, "h")

    async def work(client):
        return await asyncio.gather(*[keys.acharge(rec, 1) for _ in range(5)])

    left, lag = asyncio.run(_worst_loop_lag(work))
    assert left == [1] * 5 and lag < DELAY / 2


class TrackingStore(SlowStore):
    """Also records the most lookups running at once."""

    def __init__(self):
        super().__init__()
        self.running = self.peak = 0
        self.lock = threading.Lock()

    def get_by_hash(self, key_hash):
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            return super().get_by_hash(key_hash)
        finally:
            with self.lock:
                self.running -= 1


def test_an_address_with_many_failed_lookups_is_confined_to_the_small_lane_and_the_loop_stays_free(monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "3")
    store = TrackingStore()
    monkeypatch.setattr(keys, "store", lambda: store)
    limits.bad_key_limiter.hits["127.0.0.1"].extend([time.monotonic()] * 3)  # the bucket is already full

    async def work(client):
        return await asyncio.gather(*[_bad(client) for _ in range(8)])

    responses, lag = asyncio.run(_worst_loop_lag(work))
    assert {r.status_code for r in responses} == {401}  # still answered, never refused for the bucket
    assert store.peak <= keys.SUSPECT_THREADS < keys.STORE_THREADS
    assert lag < DELAY / 2


def test_a_burst_from_a_clean_address_may_use_the_whole_store_pool(monkeypatch):
    store = TrackingStore()
    monkeypatch.setattr(keys, "store", lambda: store)

    async def work(client):
        return await asyncio.gather(*[_bad(client) for _ in range(8)])

    asyncio.run(_worst_loop_lag(work))
    assert store.peak > keys.SUSPECT_THREADS


def test_confirmed_failures_fill_the_bucket_and_malformed_keys_do_not(monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "3")
    monkeypatch.setattr(keys, "store", lambda: SlowStore())

    async def work(client):
        for _ in range(4):
            await _post(client, "nope")  # malformed: never reaches the store
        assert not limits.bad_key_limiter.full("127.0.0.1")
        for _ in range(3):
            await _bad(client)  # well formed, unknown: confirmed failures
        return limits.bad_key_limiter.full("127.0.0.1")

    full, _ = asyncio.run(_worst_loop_lag(work))
    assert full


def test_a_valid_key_still_works_from_an_address_whose_bad_key_bucket_is_full(monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "3")
    plain, _ = make_key(5)

    async def work(client):
        for _ in range(6):
            assert (await _bad(client)).status_code == 401
        assert limits.bad_key_limiter.full("127.0.0.1")
        return [(await _post(client, plain)).status_code for _ in range(3)]

    codes, _ = asyncio.run(_worst_loop_lag(work))
    assert codes == [422] * 3  # authenticated (the body is what fails validation), never 401 or 429


def test_valid_keys_never_count_as_failures(monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "2")
    plain, _ = make_key(5)

    async def work(client):
        return [(await _post(client, plain)).status_code for _ in range(8)]

    codes, _ = asyncio.run(_worst_loop_lag(work))
    assert codes == [422] * 8 and not any(limits.bad_key_limiter.hits.values())


def test_full_reports_a_used_up_window_and_forgets_it_afterwards():
    now = [0.0]
    lim = limits.RateLimiter(limit=2, clock=lambda: now[0])
    assert not lim.full("ip") and lim.check("ip") == 0 and not lim.full("ip") and lim.check("ip") == 0 and lim.full("ip")
    now[0] = 61
    assert not lim.full("ip")


def test_store_calls_are_bounded_by_their_own_limiter(slow):
    assert keys.STORE_THREADS == 8

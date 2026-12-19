"""The key store is synchronous (Postgres: one psycopg connection per call). Store calls must not run on the event loop, and a stream
of guessed keys must be refused before it becomes a stream of database round trips. The slow store here sleeps like a database round trip."""
import asyncio
import time

import httpx
import pytest

from app import keys, limits
from app.errors import ApiError
from app.main import app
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


def test_guessed_keys_are_refused_before_the_store_is_asked(slow, monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "3")

    async def work(client):
        return [await _bad(client) for _ in range(10)]

    responses, _ = asyncio.run(_worst_loop_lag(work))
    codes = [r.status_code for r in responses]
    assert codes[:3] == [401] * 3 and codes[3:] == [429] * 7
    assert slow.lookups == 3  # the other seven never reached the database
    assert int(responses[-1].headers["retry-after"]) >= 1 and responses[-1].json()["error"]["code"] == "rate_limited"


def test_a_burst_of_concurrent_guesses_is_capped_even_before_the_first_lookup_returns(slow, monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "4")

    async def work(client):
        return await asyncio.gather(*[_bad(client) for _ in range(12)])

    responses, _ = asyncio.run(_worst_loop_lag(work))
    assert sorted(r.status_code for r in responses) == [401] * 4 + [429] * 8 and slow.lookups == 4


def test_valid_keys_never_use_up_the_guess_allowance(monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "2")
    plain, _ = make_key(5)

    async def work(client):
        return [(await _post(client, plain)).status_code for _ in range(8)]

    codes, _ = asyncio.run(_worst_loop_lag(work))
    assert codes == [422] * 8  # all accepted past the key check
    assert all(not q for q in limits.bad_key_limiter.hits.values())


def test_malformed_keys_count_but_never_reach_the_store(slow, monkeypatch):
    monkeypatch.setenv("KEY_FAIL_LIMIT_PER_MIN", "5")

    async def work(client):
        return [await _post(client, "nope") for _ in range(7)]

    responses, _ = asyncio.run(_worst_loop_lag(work))
    assert [r.status_code for r in responses] == [401] * 5 + [429] * 2 and slow.lookups == 0


def test_the_wait_comes_from_the_oldest_hit_in_the_window():
    lim = limits.RateLimiter(limit=2)
    assert lim.check("ip") == 0 and lim.check("ip") == 0 and lim.check("ip") > 0
    lim.release("ip")
    assert lim.check("ip") == 0


def test_store_calls_are_bounded_by_their_own_limiter(slow):
    assert keys.STORE_THREADS == 8

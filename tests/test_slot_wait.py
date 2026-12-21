"""SLOT_WAIT_S: a request that finds no free slot, or its client at the in-flight cap, waits briefly before it is refused."""
import asyncio
import threading
import time

import pytest

from deforestation_engine import limits
from deforestation_engine.errors import ApiError


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv("SLOT_WAIT_S", raising=False)
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 4)
    tok = limits._caller.set("203.0.113.7")
    yield
    limits._caller.reset(tok)
    assert not limits._inflight and not limits._waiters and not limits._waiter_counts  # nothing leaked, nobody still queued


def _sem(n=1):
    return threading.BoundedSemaphore(n)


def _free(sem, n):
    """True when all n slots of sem can be taken (so none leaked)."""
    got = [sem.acquire(blocking=False) for _ in range(n)]
    for g in got:
        if g:
            sem.release()
    return all(got)


async def _hold(sem, gate, **kw):
    t = asyncio.ensure_future(limits.run_guarded(gate.wait, 5, sem=sem, **kw))
    await asyncio.sleep(0.05)
    return t


def test_default_refuses_at_once_with_server_busy():
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        t0 = time.monotonic()
        with pytest.raises(ApiError) as e:
            await limits.run_guarded(lambda: 1, sem=sem)
        gate.set()
        await first
        return e.value, time.monotonic() - t0

    err, took = asyncio.run(go())
    assert (err.status_code, err.code) == (503, "server_busy") and took < 0.5


def test_default_refuses_at_once_when_the_client_is_at_its_cap():
    sem, gate = _sem(4), threading.Event()
    cap = limits.inflight_cap()

    async def go():
        held = [await _hold(sem, gate) for _ in range(cap)]
        t0 = time.monotonic()
        with pytest.raises(ApiError) as e:
            await limits.run_guarded(lambda: 1, sem=sem)
        gate.set()
        await asyncio.gather(*held)
        return e.value, time.monotonic() - t0

    err, took = asyncio.run(go())
    assert (err.status_code, err.code) == (429, "too_many_concurrent") and took < 0.5


def test_a_waiter_gets_the_slot_when_one_frees_up(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "3")
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        waiter = asyncio.ensure_future(limits.run_guarded(lambda: "ran", sem=sem))
        await asyncio.sleep(0.2)
        assert not waiter.done()  # still waiting, not refused
        gate.set()
        await first
        return await waiter

    assert asyncio.run(go()) == "ran"
    assert _free(sem, 1)


def test_a_waiter_gets_room_under_its_own_cap_when_its_own_job_ends(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "3")
    sem, gate = _sem(4), threading.Event()
    cap = limits.inflight_cap()

    async def go():
        held = [await _hold(sem, gate) for _ in range(cap)]
        waiter = asyncio.ensure_future(limits.run_guarded(lambda: "ran", sem=sem))
        await asyncio.sleep(0.2)
        assert not waiter.done()
        gate.set()
        await asyncio.gather(*held)
        return await waiter

    assert asyncio.run(go()) == "ran"


def test_a_waiter_is_refused_after_slot_wait_s_with_the_same_error(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "0.3")
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        t0 = time.monotonic()
        with pytest.raises(ApiError) as e:
            await limits.run_guarded(lambda: 1, sem=sem)
        took = time.monotonic() - t0
        gate.set()
        await first
        return e.value, took

    err, took = asyncio.run(go())
    assert (err.status_code, err.code) == (503, "server_busy") and 0.25 <= took < 1.5
    assert _free(sem, 1)


def test_the_cap_refusal_after_the_wait_is_too_many_concurrent(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "0.3")
    sem, gate = _sem(4), threading.Event()

    async def go():
        held = [await _hold(sem, gate) for _ in range(limits.inflight_cap())]
        with pytest.raises(ApiError) as e:
            await limits.run_guarded(lambda: 1, sem=sem)
        gate.set()
        await asyncio.gather(*held)
        return e.value

    err = asyncio.run(go())
    assert (err.status_code, err.code) == (429, "too_many_concurrent")


def test_cancelling_a_waiter_releases_nothing_it_never_held_and_leaks_no_slot(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "50")
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 100)  # the per-client share is not what is under test
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        waiters = [asyncio.ensure_future(limits.run_guarded(lambda: "ran", sem=sem)) for _ in range(3)]
        await asyncio.sleep(0.1)
        for w in waiters:
            w.cancel()
        results = await asyncio.gather(*waiters, return_exceptions=True)
        assert all(isinstance(r, asyncio.CancelledError) for r in results)
        assert not limits._waiters  # the queue emptied
        assert limits._inflight[("203.0.113.7", id(sem))] == 1  # only the running job counts
        gate.set()
        await first
        return await limits.run_guarded(lambda: "after", sem=sem)  # the slot is usable again

    assert asyncio.run(go()) == "after"
    assert _free(sem, 1)


def test_cancelling_the_head_of_the_queue_lets_the_next_waiter_in(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        head = asyncio.ensure_future(limits.run_guarded(lambda: "head", sem=sem))
        await asyncio.sleep(0.05)
        second = asyncio.ensure_future(limits.run_guarded(lambda: "second", sem=sem))
        await asyncio.sleep(0.05)
        head.cancel()
        gate.set()
        await first
        await asyncio.gather(head, return_exceptions=True)
        return await second

    assert asyncio.run(go()) == "second"


def test_waiters_are_served_in_arrival_order(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "50")
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 100)  # the per-client share is not what is under test
    sem, gate = _sem(), threading.Event()
    order = []

    async def go():
        first = await _hold(sem, gate)
        tasks = []
        for n in range(4):
            tasks.append(asyncio.ensure_future(limits.run_guarded(lambda n=n: order.append(n), sem=sem)))
            await asyncio.sleep(0.03)
        gate.set()
        await first
        await asyncio.gather(*tasks)

    asyncio.run(go())
    assert order == [0, 1, 2, 3]


def test_a_new_caller_does_not_jump_the_queue(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    sem, gate = _sem(), threading.Event()
    order = []

    async def go():
        first = await _hold(sem, gate)
        old = asyncio.ensure_future(limits.run_guarded(lambda: order.append("old"), sem=sem))
        await asyncio.sleep(0.05)
        gate.set()
        new = asyncio.ensure_future(limits.run_guarded(lambda: order.append("new"), sem=sem))
        await asyncio.gather(first, old, new)

    asyncio.run(go())
    assert order == ["old", "new"]


def test_the_wait_counts_against_the_requests_own_timeout(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "60")
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        t0 = time.monotonic()
        with pytest.raises(ApiError) as e:
            await limits.run_guarded(lambda: 1, sem=sem, timeout=1.0)  # wait is capped at half of 1 s
        took = time.monotonic() - t0
        gate.set()
        await first
        return e.value, took

    err, took = asyncio.run(go())
    assert err.code == "server_busy" and took < 0.9


def test_a_deadline_from_the_batch_bounds_the_wait(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "60")
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        limits.bound_slot_wait(time.monotonic() + 0.2)
        t0 = time.monotonic()
        with pytest.raises(ApiError):
            await limits.run_guarded(lambda: 1, sem=sem, timeout=100)
        took = time.monotonic() - t0
        gate.set()
        await first
        return took

    assert asyncio.run(go()) < 1.0


def test_a_wait_after_the_deadline_is_refused_at_once(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "60")
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        limits.bound_slot_wait(time.monotonic() - 1)
        t0 = time.monotonic()
        with pytest.raises(ApiError):
            await limits.run_guarded(lambda: 1, sem=sem)
        gate.set()
        await first
        return time.monotonic() - t0

    assert asyncio.run(go()) < 0.3


@pytest.mark.parametrize("raw,expected", [
    ("", 0.0), ("0", 0.0), ("-3", 0.0), ("abc", 0.0), ("nan", 0.0), ("-inf", 0.0), ("inf", 60.0), ("1e999", 60.0), ("2.5", 2.5), (" 7 ", 7.0), ("60", 60.0), ("61", 60.0), ("1e9", 60.0),
])
def test_slot_wait_s_is_clamped_and_defaults_to_zero(monkeypatch, raw, expected):
    monkeypatch.setenv("SLOT_WAIT_S", raw)
    assert limits.slot_wait_s() == expected


def test_unset_slot_wait_is_zero():
    assert limits.slot_wait_s() == 0.0


def test_an_unkeyed_caller_is_counted_by_ip_and_a_keyed_one_by_its_key_id():
    """The in-flight identity is the IP for an anonymous request and the meter's caller_key for a keyed one."""
    from types import SimpleNamespace

    class Meter:
        def presented(self, request):
            return request.headers.get("x-k")

        async def anonymous(self, request, kind):
            await limits.admit_anonymous(request, kind)

        async def admit(self, request, plaintext, spend_ip):
            request.state.rec = SimpleNamespace(id=int(plaintext))

        def current(self, request):
            return getattr(request.state, "rec", None)

        def caller_key(self, rec):
            return str(rec.id)

    def req(key):
        return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(meter=Meter())), headers=({"x-k": key} if key else {}),
                               state=SimpleNamespace(), client=SimpleNamespace(host="198.51.100.4"))

    async def seen(key):
        await limits.rate_limit(req(key))
        return limits._caller.get()

    async def go():
        return [await asyncio.create_task(seen(k)) for k in (None, "7", "8")]

    assert asyncio.run(go()) == ["198.51.100.4", "key:7", "key:8"]


# ---- docs ----

def _docs_text(monkeypatch, **env):
    from html import unescape
    import re
    from fastapi.testclient import TestClient
    from deforestation_engine.main import app
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    html = TestClient(app).get("/api-docs").text
    return unescape(re.sub(r"<[^>]+>", "", html))


def test_the_docs_say_nothing_about_waiting_by_default(monkeypatch):
    assert limits.slot_wait_note() == ""
    assert "waits up to" not in _docs_text(monkeypatch)


def test_the_docs_state_the_configured_wait_and_the_refusal_after_it(monkeypatch):
    text = _docs_text(monkeypatch, SLOT_WAIT_S="8")
    assert "waits up to 8 seconds for room before it is refused" in text
    assert "server_busy" in text and "too_many_concurrent" in text and "counts against the check's own time limit" in text
    monkeypatch.setenv("SLOT_WAIT_S", "1")
    assert "waits up to 1 second for room" in limits.slot_wait_note()


def test_the_readme_documents_slot_wait_s():
    import pathlib
    readme = (pathlib.Path(__file__).parent.parent / "README.md").read_text()
    row = next(line for line in readme.splitlines() if line.startswith("| `SLOT_WAIT_S`"))
    assert "| 0 |" in row and "clamped to 60" in row and "too_many_concurrent" in row and "arrival order, except a client held back by its own cap does not block others" in row
    cap_row = next(line for line in readme.splitlines() if line.startswith("| `MAX_SLOT_WAITERS`"))
    assert "4 times `MAX_CONCURRENT`" in cap_row and "refused at once" in cap_row
    for r in (row, cap_row):
        assert "at most its in-flight cap worth" in r


@pytest.mark.parametrize("raw,expected", [("", 16), ("abc", 16), ("-1", 16), ("0", 0), ("3", 3), (" 7 ", 7), ("2.5", 16)])
def test_max_slot_waiters_default_is_four_times_the_slots(monkeypatch, raw, expected):
    monkeypatch.setenv("MAX_SLOT_WAITERS", raw)
    assert limits.max_slot_waiters() == expected


def test_max_slot_waiters_unset_and_follows_max_concurrent(monkeypatch):
    monkeypatch.delenv("MAX_SLOT_WAITERS", raising=False)
    assert limits.max_slot_waiters() == 16
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 1)
    assert limits.max_slot_waiters() == 4


def test_a_full_queue_refuses_the_extra_caller_at_once_and_the_queued_ones_still_run(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "2")
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "50")
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 100)  # the per-client cap is not what is under test
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        queued = [asyncio.ensure_future(limits.run_guarded(lambda: "ran", sem=sem)) for _ in range(2)]
        await asyncio.sleep(0.1)
        began = time.monotonic()
        with pytest.raises(ApiError) as e:
            await limits.run_guarded(lambda: "no", sem=sem)
        assert e.value.code == "server_busy" and time.monotonic() - began < 0.1  # refused at once, not after SLOT_WAIT_S
        assert len(limits._waiters[id(sem)]) == 2
        gate.set()
        await first
        return await asyncio.gather(*queued)

    assert asyncio.run(go()) == ["ran", "ran"]
    assert _free(sem, 1)


def test_zero_max_slot_waiters_means_nobody_waits(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "0")
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        began = time.monotonic()
        with pytest.raises(ApiError) as e:
            await limits.run_guarded(lambda: "no", sem=sem)
        assert e.value.code == "server_busy" and time.monotonic() - began < 0.1
        assert not limits._waiters
        gate.set()
        await first

    asyncio.run(go())
    assert _free(sem, 1)


def test_cancelling_a_queued_caller_at_the_cap_frees_its_place(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "1")
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        w = asyncio.ensure_future(limits.run_guarded(lambda: "x", sem=sem))
        await asyncio.sleep(0.05)
        w.cancel()
        await asyncio.gather(w, return_exceptions=True)
        assert not limits._waiters
        again = asyncio.ensure_future(limits.run_guarded(lambda: "again", sem=sem))  # the freed place can be used
        await asyncio.sleep(0.05)
        assert len(limits._waiters[id(sem)]) == 1
        gate.set()
        await first
        return await again

    assert asyncio.run(go()) == "again"
    assert _free(sem, 1)


def test_a_release_pokes_the_head_waiter_not_the_whole_queue(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "200")
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "200")
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 400)
    sem, gate = _sem(), threading.Event()
    pokes = []
    real = limits._Waiter.poke
    monkeypatch.setattr(limits._Waiter, "poke", lambda self: (pokes.append(self), real(self))[1])

    async def go():
        first = await _hold(sem, gate)
        queued = [asyncio.ensure_future(limits.run_guarded(lambda: "ran", sem=sem)) for _ in range(100)]
        await asyncio.sleep(0.2)
        pokes.clear()
        loop = asyncio.get_running_loop()
        limits._wake(sem, ("203.0.113.7", id(sem)))
        await asyncio.sleep(0.05)
        assert len(pokes) == 1 and pokes[0] is limits._waiters[id(sem)][0]  # one waiter, the head
        gate.set()
        await first
        return await asyncio.gather(*queued)

    assert asyncio.run(go()) == ["ran"] * 100
    assert _free(sem, 1)


def test_a_cap_waiter_behind_a_slot_waiter_is_still_served_when_the_line_clears(monkeypatch):
    # B's client is at its cap while A (another client) waits for the slot ahead of it. Nothing may be lost when A leaves.
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "1")
    sem, gate = _sem(2), threading.Event()
    done = []

    async def as_client(ip, fn):
        limits._caller.set(ip)
        r = await limits.run_guarded(fn, sem=sem)
        done.append(ip)
        return r

    async def go():
        t1 = asyncio.ensure_future(as_client("b", gate.wait))  # client b holds a slot: its next call waits on its cap
        t2 = asyncio.ensure_future(as_client("c", gate.wait))  # client c holds the other slot
        await asyncio.sleep(0.1)
        a = asyncio.ensure_future(as_client("a", lambda: "a"))  # slot waiter, first in line
        await asyncio.sleep(0.05)
        b2 = asyncio.ensure_future(as_client("b", lambda: "b2"))  # cap waiter, behind a
        await asyncio.sleep(0.05)
        gate.set()
        return await asyncio.wait_for(asyncio.gather(t1, t2, a, b2), 3)

    assert asyncio.run(go())[2:] == ["a", "b2"]
    assert _free(sem, 2)


def test_a_thousand_waiters_are_all_served_without_stalling_the_loop(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "10")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "1000")
    sem, gate = _sem(), threading.Event()

    async def one(i):
        limits._caller.set(f"10.{i // 250}.{i % 250}.1")
        return await limits.run_guarded(lambda: "ok", sem=sem, timeout=120)

    async def go():
        first = await _hold(sem, gate)
        tasks = [asyncio.ensure_future(one(i)) for i in range(1000)]
        await asyncio.sleep(0.5)
        lag = 0.0
        stop = False

        async def monitor():
            nonlocal lag
            while not stop:
                t = time.monotonic()
                await asyncio.sleep(0.01)
                lag = max(lag, time.monotonic() - t - 0.01)

        m = asyncio.ensure_future(monitor())
        gate.set()
        res = await asyncio.gather(*tasks, return_exceptions=True)
        stop = True
        await m
        await first
        return res, lag

    res, lag = asyncio.run(go())
    assert res == ["ok"] * 1000
    assert lag < 0.2
    assert _free(sem, 1)


def _as(ip, coro_fn):
    limits._caller.set(ip)
    return asyncio.ensure_future(coro_fn())


def test_one_client_at_its_waiter_share_is_refused_at_once_while_another_can_queue(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "10")
    sem, gate = _sem(), threading.Event()
    share = limits.inflight_cap()

    async def go():
        limits._caller.set("198.51.100.1")
        first = await _hold(sem, gate)
        greedy = [_as("198.51.100.2", lambda: limits.run_guarded(lambda: "g", sem=sem)) for _ in range(share)]
        await asyncio.sleep(0.1)
        began = time.monotonic()
        limits._caller.set("198.51.100.2")
        with pytest.raises(ApiError) as e:
            await limits.run_guarded(lambda: "no", sem=sem)
        assert (e.value.status_code, e.value.code) == (503, "server_busy") and time.monotonic() - began < 0.1
        other = _as("198.51.100.3", lambda: limits.run_guarded(lambda: "o", sem=sem))
        await asyncio.sleep(0.1)
        assert len(limits._waiters[id(sem)]) == share + 1
        gate.set()
        await first
        return await asyncio.gather(*greedy, other)

    assert asyncio.run(go()) == ["g"] * share + ["o"]
    assert _free(sem, 1)


def test_cancelling_a_queued_caller_frees_that_clients_place(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "10")
    sem, gate = _sem(), threading.Event()
    share = limits.inflight_cap()

    async def go():
        limits._caller.set("198.51.100.1")
        first = await _hold(sem, gate)
        mk = lambda: _as("198.51.100.2", lambda: limits.run_guarded(lambda: "g", sem=sem))
        ws = [mk() for _ in range(share)]
        await asyncio.sleep(0.1)
        ws[0].cancel()
        await asyncio.gather(ws[0], return_exceptions=True)
        again = mk()  # the cancelled place is free again
        await asyncio.sleep(0.1)
        assert len(limits._waiters[id(sem)]) == share
        gate.set()
        await first
        return await asyncio.gather(*ws[1:], again)

    assert asyncio.run(go()) == ["g"] * share
    assert _free(sem, 1)


def test_a_clients_share_never_exceeds_the_queue_bound(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "1")
    sem, gate = _sem(), threading.Event()

    async def go():
        limits._caller.set("198.51.100.1")
        first = await _hold(sem, gate)
        a = _as("198.51.100.2", lambda: limits.run_guarded(lambda: "a", sem=sem))
        await asyncio.sleep(0.05)
        limits._caller.set("198.51.100.3")
        with pytest.raises(ApiError):
            await limits.run_guarded(lambda: "no", sem=sem)
        gate.set()
        await first
        return await a

    assert asyncio.run(go()) == "a"
    assert _free(sem, 1)


def test_default_slot_wait_still_refuses_at_once_and_keeps_no_waiter_state():
    sem, gate = _sem(), threading.Event()

    async def go():
        first = await _hold(sem, gate)
        with pytest.raises(ApiError):
            await limits.run_guarded(lambda: 1, sem=sem)
        assert not limits._waiters and not limits._waiter_counts
        gate.set()
        await first

    asyncio.run(go())


def test_the_waiter_quota_follows_the_calls_own_smaller_in_flight_cap(monkeypatch):
    # /v1/imagery-dates passes max_inflight=1: with the usual cap of 2 one client must still hold only one queued place there.
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "2")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "10")
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 100)
    sem, gate = _sem(), threading.Event()

    async def as_client(ip, **kw):
        limits._caller.set(ip)
        return await limits.run_guarded(lambda: ip, sem=sem, **kw)

    async def go():
        first = await _hold(sem, gate)  # client z holds the only slot
        a1 = asyncio.ensure_future(as_client("a", max_inflight=1))
        await asyncio.sleep(0.05)
        began = time.monotonic()
        with pytest.raises(ApiError) as e:
            await as_client("a", max_inflight=1)  # a second place for the same client on this endpoint
        assert e.value.code in ("server_busy", "too_many_concurrent") and time.monotonic() - began < 0.1
        b1 = asyncio.ensure_future(as_client("b", max_inflight=1))  # another client can still queue
        await asyncio.sleep(0.05)
        assert len(limits._waiters[id(sem)]) == 2
        gate.set()
        await first
        return await asyncio.gather(a1, b1)

    assert asyncio.run(go()) == ["a", "b"]
    assert _free(sem, 1)


def test_the_waiter_quota_with_the_normal_cap_is_unchanged(monkeypatch):
    monkeypatch.setenv("SLOT_WAIT_S", "5")
    monkeypatch.setenv("MAX_INFLIGHT_PER_IP", "2")
    monkeypatch.setenv("MAX_SLOT_WAITERS", "10")
    monkeypatch.setattr(limits, "MAX_CONCURRENT", 100)
    sem, gate = _sem(), threading.Event()

    async def as_client(ip):
        limits._caller.set(ip)
        return await limits.run_guarded(lambda: ip, sem=sem)

    async def go():
        first = await _hold(sem, gate)
        a = [asyncio.ensure_future(as_client("a")) for _ in range(2)]  # two places, the cap
        await asyncio.sleep(0.05)
        with pytest.raises(ApiError):
            await as_client("a")  # a third is refused
        assert len(limits._waiters[id(sem)]) == 2
        gate.set()
        await first
        return await asyncio.gather(*a)

    assert asyncio.run(go()) == ["a", "a"]
    assert _free(sem, 1)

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
    assert not limits._inflight and not limits._waiters  # nothing leaked, nobody still queued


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
    ("", 0.0), ("0", 0.0), ("-3", 0.0), ("abc", 0.0), ("nan", 0.0), ("inf", 0.0), ("2.5", 2.5), (" 7 ", 7.0), ("60", 60.0), ("61", 60.0), ("1e9", 60.0),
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
    assert "| 0 |" in row and "clamped to 60" in row and "too_many_concurrent" in row and "arrival order" in row

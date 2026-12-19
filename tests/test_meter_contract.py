"""The Meter contract, with a RecordingMeter: the ORDER in which the engine charges, computes, refunds and records usage.

A service that sells access plugs its own Meter into create_app(). It depends on these rules, so they live in this repo's CI and a
change to them fails here before any release reaches that service:

  charge before compute · refund when a plot was not checked (fault, refused plot, disconnect) · one refund per failed plot of a batch,
  never for a row that did not parse · a cached report is charged per ok plot · usage is recorded only on success.
"""
import asyncio
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import Response
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from deforestation_engine import hansen, limits, main, report
from deforestation_engine.errors import ApiError
from deforestation_engine.main import create_app
from deforestation_engine.metering import NullMeter

SQUARE = {"type": "Polygon", "coordinates": [[[7.0, 6.0], [7.01, 6.0], [7.01, 6.01], [7.0, 6.01], [7.0, 6.0]]]}
BIG = {"type": "Polygon", "coordinates": [[[0, 0], [5, 0], [5, 5], [0, 5], [0, 0]]]}
OPTS = {"recent_activity": False, "baseline": "none"}
CSV3 = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nb,4.2,9.5,200\nc,-1.5,113.2,100\n"
CSV_WITH_BAD_ROW = "id,lat,lon,radius_m\na,-10.195,-62.795,150\nb,4.2,9.5,200\nbad,not-a-number,9.5,200\nc,-1.5,113.2,100\n"
WHO = {"X-Acct": "acct-1"}


class Record:
    def __init__(self, name):
        self.name = name


class RecordingMeter(NullMeter):
    """A keyed meter that writes every call into one shared log, together with the engine's compute, so the order can be asserted."""

    def __init__(self, log):
        self.log = log

    def presented(self, request):
        return request.headers.get("x-acct")

    async def admit(self, request, plaintext, spend_ip):
        request.state.record = Record(plaintext)

    def current(self, request):
        return getattr(request.state, "record", None)

    def caller_key(self, rec):
        return rec.name

    async def charge(self, rec, n, request):
        self.log.append(("charge", n))

    async def refund(self, rec, n, request):
        self.log.append(("refund", n))

    async def record_usage(self, rec, endpoint, request):
        self.log.append(("usage", endpoint))


@pytest.fixture
def log(monkeypatch):
    """The shared event log. Compute is the Hansen read, so 'compute' shows up exactly where the engine starts real work."""
    events = []

    def read(tid, bbox):
        events.append(("compute",))
        tc = np.full((40, 40), 90, dtype=np.uint8)
        loss = np.zeros((40, 40), dtype=np.uint8)
        loss[:, :20] = 22
        return loss, tc, from_origin(bbox[0], bbox[3], hansen.PIXEL_DEG, hansen.PIXEL_DEG)

    monkeypatch.setattr(hansen, "read_window", read)
    monkeypatch.setattr(main, "BATCH_RETRY_S", 0)
    limits.key_limiter.hits.clear()
    report.cache_clear()
    yield events
    limits.key_limiter.hits.clear()
    report.cache_clear()


def client(log):
    return TestClient(create_app(RecordingMeter(log)), raise_server_exceptions=False)


def charges(log):
    return [e[1] for e in log if e[0] == "charge"]


def refunds(log):
    return [e[1] for e in log if e[0] == "refund"]


def kinds(log):
    return [e[0] for e in log]


# ---- charge before compute ----

def test_a_single_check_charges_before_it_computes_and_records_usage_last(log):
    r = client(log).post("/v1/check", json={"geometry": SQUARE, **OPTS}, headers=WHO)
    assert r.status_code == 200, r.text
    assert log[0] == ("charge", 1)
    assert "compute" in kinds(log) and kinds(log).index("charge") < kinds(log).index("compute")
    assert log[-1] == ("usage", "/v1/check") and refunds(log) == []


def test_a_batch_charges_all_its_plots_before_the_first_compute(log):
    r = client(log).post("/v1/check-batch", json={"csv": CSV3, **OPTS}, headers=WHO)
    assert r.status_code == 200, r.text
    assert log[0] == ("charge", 3) and charges(log) == [3]
    assert kinds(log).index("charge") < kinds(log).index("compute")
    assert log[-1] == ("usage", "/v1/check-batch") and sum(refunds(log)) == 0  # a meter must accept refund(rec, 0): the engine may send it


def test_a_report_of_one_plot_charges_before_it_computes(log):
    r = client(log).post("/v1/report", json={"geometry": SQUARE, **OPTS}, headers=WHO)
    assert r.status_code == 200, r.text
    assert log[0] == ("charge", 1) and kinds(log).index("charge") < kinds(log).index("compute")
    assert log[-1] == ("usage", "/v1/report")


# ---- refund when nothing was checked ----

def test_a_plot_the_engine_refuses_is_charged_then_refunded_and_never_recorded(log):
    r = client(log).post("/v1/check", json={"geometry": BIG, **OPTS}, headers=WHO)  # bounding box over the cap: refused inside the check
    assert r.status_code == 422 and r.json()["error"]["code"] == "area_too_large"
    assert charges(log) == [1] and refunds(log) == [1]
    assert "usage" not in kinds(log)


def test_a_server_fault_is_refunded_and_never_recorded(log, monkeypatch):
    def broken(tid, bbox):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(hansen, "read_window", broken)
    r = client(log).post("/v1/check", json={"geometry": SQUARE, **OPTS}, headers=WHO)
    assert r.status_code >= 500
    assert charges(log) == [1] and refunds(log) == [1] and "usage" not in kinds(log)


def test_a_report_of_one_plot_that_fails_is_refunded(log, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", lambda tid, bbox: (_ for _ in ()).throw(RuntimeError("boom")))
    r = client(log).post("/v1/report", json={"geometry": SQUARE, **OPTS}, headers=WHO)
    assert r.status_code >= 500
    assert charges(log) == [1] and refunds(log) == [1] and "usage" not in kinds(log)


def test_a_batch_refunds_exactly_one_credit_per_failed_plot_and_nothing_for_a_row_that_did_not_parse(log, monkeypatch):
    good = hansen.read_window
    calls = {"n": 0}

    def flaky(tid, bbox):
        # the plot centred at lat 4.2 (row b) cannot be read; the others can
        if bbox[1] < 4.2 < bbox[3]:
            raise RuntimeError("tile unreadable")
        calls["n"] += 1
        return good(tid, bbox)

    monkeypatch.setattr(hansen, "read_window", flaky)
    r = client(log).post("/v1/check-batch", json={"csv": CSV_WITH_BAD_ROW, **OPTS}, headers=WHO)
    assert r.status_code == 200, r.text
    rows = {p["id"]: p for p in r.json()["plots"]}
    assert rows["a"]["ok"] and rows["c"]["ok"] and not rows["b"]["ok"] and not rows["bad"]["ok"]
    assert charges(log) == [3]  # four rows, one did not parse: three are charged
    assert sum(refunds(log)) == 1  # only plot b, which was charged and failed; the unparseable row was never charged, so it is not refunded
    assert log[-1] == ("usage", "/v1/check-batch")


def test_a_batch_where_every_plot_fails_gets_everything_back_and_is_still_a_200(log, monkeypatch):
    monkeypatch.setattr(hansen, "read_window", lambda tid, bbox: (_ for _ in ()).throw(RuntimeError("boom")))
    r = client(log).post("/v1/check-batch", json={"csv": CSV3, **OPTS}, headers=WHO)
    assert r.status_code == 200 and not any(p["ok"] for p in r.json()["plots"])
    assert charges(log) == [3] and sum(refunds(log)) == 3


# ---- a cached report is charged per ok plot ----

def test_a_cached_report_is_charged_for_each_ok_plot_without_computing_again(log):
    c = client(log)
    body = {"csv": CSV3, **OPTS}
    assert c.post("/v1/report", json=body, headers=WHO).status_code == 200
    computes = kinds(log).count("compute")
    assert charges(log) == [3]
    log.clear()
    assert c.post("/v1/report", json=body, headers=WHO).status_code == 200  # served from the short report cache
    assert kinds(log).count("compute") == 0 and computes > 0
    assert charges(log) == [3] and refunds(log) == [] and log[-1] == ("usage", "/v1/report")


# ---- refund on disconnect ----

def _request(meter):
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(meter=meter)), headers={}, state=SimpleNamespace(record=Record("acct-1")),
        client=SimpleNamespace(host="198.51.100.7"),
    )
    return request


@pytest.mark.parametrize("which", ["check", "batch", "report_one", "report_batch"])
def test_a_client_that_disconnects_mid_check_gets_its_charge_back(log, monkeypatch, which):
    """A disconnect cancels the request task: CancelledError is not an Exception, so the refund must not hang on `except Exception`."""

    async def cancelled(*a, **k):
        raise asyncio.CancelledError()

    meter = RecordingMeter(log)
    request = _request(meter)
    if which == "check":
        monkeypatch.setattr(main, "run_check", cancelled)
        coro = main.check(main.CheckRequest(geometry=SQUARE, **OPTS), request, Response())
        expected = [1]
    elif which == "batch":
        monkeypatch.setattr(main, "run_batch", cancelled)
        coro = main.check_batch(main.BatchRequest(csv=CSV3, **OPTS), request, Response())
        expected = [3]
    elif which == "report_one":
        monkeypatch.setattr(main, "run_check", cancelled)
        coro = main._report_document(main.ReportRequest(geometry=SQUARE, **OPTS), request)
        expected = [1]
    else:
        monkeypatch.setattr(main, "run_batch", cancelled)
        coro = main._report_document(main.ReportRequest(csv=CSV3, **OPTS), request)
        expected = [3]
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(coro)
    assert charges(log) == expected and refunds(log) == expected and "usage" not in kinds(log)


# ---- usage only on success ----

def test_usage_is_recorded_once_per_successful_call_and_never_for_a_refused_one(log):
    c = client(log)
    assert c.post("/v1/check", json={"geometry": SQUARE, **OPTS}, headers=WHO).status_code == 200
    assert c.post("/v1/check", json={"geometry": BIG, **OPTS}, headers=WHO).status_code == 422
    assert c.post("/v1/check", json={}, headers=WHO).status_code == 422  # a body with no geometry is refused before the route: never charged
    assert [e for e in log if e[0] == "usage"] == [("usage", "/v1/check")]
    assert charges(log) == [1, 1] and refunds(log) == [1]  # the two plots that reached the check, one of them refused and given back


def test_an_apierror_from_the_meter_charge_stops_the_check_before_any_compute(log):
    class Broke(RecordingMeter):
        async def charge(self, rec, n, request):
            self.log.append(("charge", n))
            raise ApiError(402, "meter_says_no", "no credits")

    r = TestClient(create_app(Broke(log)), raise_server_exceptions=False).post("/v1/check", json={"geometry": SQUARE, **OPTS}, headers=WHO)
    assert r.status_code == 402
    assert "compute" not in kinds(log) and "refund" not in kinds(log) and "usage" not in kinds(log)

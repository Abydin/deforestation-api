"""The daily counter's memory bound holds on the refusal path too, and it only scans when it has to."""
from deforestation_engine import limits
from test_daily_cap import Clock, at


def test_refused_clients_are_never_stored_so_the_bound_holds():
    cap = limits.DailyPlotCap(limit=2, clock=Clock(at(2026, 12, 19, 10)), max_clients=5)
    for n in range(500):
        assert cap.check(f"198.51.100.{n}", 3) > 0  # a request of 3 plots can never fit a limit of 2
        assert len(cap.counts) <= 5
    assert len(cap.counts) == 0


def test_the_bound_holds_with_a_mix_of_fitting_and_refused_requests():
    cap = limits.DailyPlotCap(limit=2, clock=Clock(at(2026, 12, 19, 10)), max_clients=5)
    for n in range(300):
        cap.check(f"c{n}", 3 if n % 2 else 1)
        assert len(cap.counts) <= 5


def test_a_known_client_that_is_refused_keeps_its_count():
    cap = limits.DailyPlotCap(limit=2, clock=Clock(at(2026, 12, 19, 10)), max_clients=5)
    assert cap.check("a", 2) == 0 and cap.check("a") > 0
    assert cap.counts["a"][1] == 2


def test_stale_entries_are_scanned_once_per_day_not_on_every_insert():
    clock = Clock(at(2026, 12, 19, 10))
    cap = limits.DailyPlotCap(limit=5, clock=clock, max_clients=3)
    for who in ("a", "b", "c"):
        cap.check(who)
    scans = []

    real_items = cap.counts.items
    cap.counts.items = lambda: (scans.append(1), real_items())[1]  # count the full scans
    for n in range(50):
        cap.check(f"new{n}")
    assert len(scans) <= 1 and len(cap.counts) <= 3
    clock.now = at(2026, 12, 20, 1)
    scans.clear()
    for n in range(50):
        cap.check(f"next{n}")
    assert len(scans) <= 1 and len(cap.counts) <= 3

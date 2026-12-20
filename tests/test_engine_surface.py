"""The engine's public surface: the names and signatures a service built on the engine imports.

A release that renames or reshapes one of these breaks that service at its next pin bump, so the change fails here first. Adding to the
surface is fine; changing or removing a line below is a decision (a new minor version, and a note in the release). Anything not listed
is private and may change without notice."""
import importlib
import inspect

import pytest

import deforestation_engine
from deforestation_engine import config, errors, limits, main, metering


def params(fn):
    """[(name, kind, has_default)] of a callable, without self."""
    out = []
    for p in inspect.signature(fn).parameters.values():
        if p.name != "self":
            out.append((p.name, p.kind.name, p.default is not inspect.Parameter.empty))
    return out


POS = "POSITIONAL_OR_KEYWORD"


def test_all_lists_the_public_modules_and_the_version():
    assert set(deforestation_engine.__all__) == {"__version__", "config", "errors", "limits", "main", "metering"}
    for name in deforestation_engine.__all__:
        assert hasattr(deforestation_engine, name) or importlib.import_module(f"deforestation_engine.{name}")


def test_version_is_a_plain_x_y_z_string():
    parts = deforestation_engine.__version__.split(".")
    assert len(parts) == 3 and all(p.isdigit() for p in parts)


def test_create_app_signature_and_default_meter():
    assert params(main.create_app) == [("meter", POS, True), ("routers", POS, True), ("web_dir", POS, True)]
    app = main.create_app()
    assert isinstance(app.state.meter, metering.NullMeter)


def test_the_module_level_app_is_built_on_first_use():
    assert main.app is main.app and main.app.state.meter is not None


def test_meter_protocol_methods_and_their_parameters():
    expected = {
        "presented": ["request"],
        "anonymous": ["request", "kind"],
        "admit": ["request", "plaintext", "spend_ip"],
        "current": ["request"],
        "caller_key": ["rec"],
        "charge": ["rec", "n", "request"],
        "refund": ["rec", "n", "request"],
        "record_usage": ["rec", "endpoint", "request"],
        "balance_header": ["rec"],
        "max_batch_plots": ["request"],
        "error_codes": [],
        "redact_422_prefixes": [],
        "routers": [],
    }
    for name, names in expected.items():
        assert [p[0] for p in params(getattr(metering.Meter, name))] == names, name
        assert [p[0] for p in params(getattr(metering.NullMeter, name))] == names, name
    for name in ("anonymous", "admit", "charge", "refund", "record_usage", "balance_header"):
        assert inspect.iscoroutinefunction(getattr(metering.NullMeter, name)), name
    assert metering.meter_for and params(metering.meter_for) == [("request", POS, False)]


def test_ratelimiter_signature_and_methods():
    assert params(limits.RateLimiter) == [("limit", POS, True), ("window", POS, True), ("clock", POS, True), ("default", POS, True)]
    assert params(limits.RateLimiter.check) == [("key", POS, False), ("cost", POS, True)]
    for name in ("full", "retry_after", "effective_limit"):
        assert callable(getattr(limits.RateLimiter, name)), name
    rl = limits.RateLimiter(limit=2)
    assert rl.check("k") == 0 and rl.check("k") == 0 and rl.check("k") > 0
    assert hasattr(rl, "hits") and hasattr(rl, "limit")


def test_the_limiters_a_service_shares_with_the_engine_exist():
    for name in ("limiter", "imagery_limiter", "key_limiter"):
        assert isinstance(getattr(limits, name), limits.RateLimiter), name
    # a service shares key_limiter with the engine: the engine charges a batch's extra hits to it, so it must be the one object
    assert limits.key_limiter.effective_limit() == 120


def test_limit_functions_a_service_calls():
    assert params(limits.client_ip) == [("request", POS, False)]
    assert params(limits.charge_batch) == [("request", POS, False), ("plot_count", POS, False), ("paid", POS, True)]
    assert params(limits.batch_cost) == [("plots", POS, False), ("lim", POS, True)]
    assert params(limits.anonymous_rate_limit) == [("request", POS, False)]
    assert params(limits.spend_daily_plots) == [("request", POS, False), ("plots", POS, False)]
    assert inspect.iscoroutinefunction(limits.anonymous_rate_limit) and inspect.iscoroutinefunction(limits.rate_limit)


def test_errors_surface():
    assert params(errors.ApiError) == [
        ("status_code", POS, False), ("code", POS, False), ("message", POS, False), ("hint", POS, True), ("headers", POS, True), ("extra", POS, True),
    ]
    assert isinstance(errors.INTERNAL_MESSAGE, str) and errors.INTERNAL_MESSAGE
    e = errors.ApiError(400, "wrong_host", "m", extra={"k": 1})
    assert (e.status_code, e.code, e.extra) == (400, "wrong_host", {"k": 1}) and e.hint
    assert params(errors.register_error_codes) == [("extra", POS, False)]
    assert isinstance(errors.ERROR_CODES, dict) and {"wrong_host", "daily_limit", "invalid_api_key", "rate_limited"} <= set(errors.ERROR_CODES)


def test_config_names_a_service_reads():
    for name in ("public_mode", "max_body_bytes", "configured_base_url", "max_batch_plots", "anon_daily_plots_per_ip", "larger_datasets_url"):
        assert params(getattr(config, name)) == [], name
    assert isinstance(config.DOCS_CSP, str) and "default-src 'none'" in config.DOCS_CSP


@pytest.mark.parametrize("gone", ["keys", "keys_postgres", "billing", "keys_meter"])
def test_the_key_and_billing_modules_are_not_part_of_the_free_engine(gone):
    with pytest.raises(ImportError):
        importlib.import_module(f"deforestation_engine.{gone}")

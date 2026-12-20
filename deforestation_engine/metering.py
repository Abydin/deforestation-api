"""The one seam between the engine and whatever meters its callers (API keys, prepaid credits, or nothing).

The engine asks the installed Meter at every point where a caller could be identified, charged, refunded or recorded, and holds no
key or billing logic of its own. NullMeter is the plain engine and the default: everyone is anonymous, nothing is charged, and a request
that carries an API key is refused with 400 wrong_host (this server does not take keys). A service that sells access passes its own
Meter to create_app(meter=...). The calls keep the order the engine always made them in: admit before the check runs,
charge before the work, refund when nothing was checked, record usage only on success.

Each app carries its own meter (create_app stores it on app.state.meter and the engine reads it per request with meter_for). The rate
limiters are still per process.
"""
from typing import Optional, Protocol, Sequence, Tuple

from .errors import ApiError

KEY_PREFIX = "dfk_"


class Meter(Protocol):
    def presented(self, request) -> Optional[str]:
        """The API key the request carries, or None when it is anonymous."""

    async def anonymous(self, request, kind) -> None:
        """Admit an anonymous request (spend its per-client bucket, or raise 429). `kind` is "check" or "imagery"."""

    async def admit(self, request, plaintext, spend_ip) -> None:
        """Admit a request that presented `plaintext`: authenticate it and spend its own bucket, or raise. `spend_ip(ip)` spends one hit
        of the anonymous per-IP bucket (or raises 429) and is what a key that turns out invalid must pay.

        Invariant: when admit() returns normally, current(request) must return the record it admitted. The engine checks this after
        every admit and answers 500 if it does not, so a meter that lets a key through without a record can never serve a free,
        unmetered request. A meter that raises, or has no record to attach, fails closed the same way."""

    def current(self, request):
        """The key record admit() attached to this request, or None."""

    def caller_key(self, rec) -> str:
        """A stable, non-secret, non-empty str naming the caller behind `rec` (a key id, an account id; never the key itself).

        The engine calls it once after every admit() and uses it as the caller's identity: the per-caller in-flight cap on running
        analyses counts under it, and a batch's rate-limit hits are spent in its bucket. The engine never reads an attribute of `rec`
        itself, so a record can be any shape. Two records of the same caller must give the same value, and two callers never the same.
        It is never logged and never sent to the client. If it raises, or returns anything but a non-empty str, the request fails
        closed with the generic 500."""

    async def charge(self, rec, n, request) -> None:
        """Take `n` credits from `rec`, or raise (402 when it has too few)."""

    async def refund(self, rec, n, request) -> None:
        """Give back `n` credits for plots that were not checked."""

    async def record_usage(self, rec, endpoint, request) -> None:
        """Record one successful call of `endpoint` for `rec`."""

    async def balance_header(self, rec) -> Optional[str]:
        """The X-Credits-Remaining value for `rec`, or None to send no header."""

    def max_batch_plots(self, request) -> Optional[int]:
        """The plots per batch this caller may send, or None for the engine's own cap."""

    def error_codes(self) -> dict:
        """Extra error codes (code -> hint) this meter can raise, merged into the engine's table."""

    def redact_422_prefixes(self) -> Tuple[str, ...]:
        """Path prefixes whose rejected request bodies must never be echoed in a 422 (they hold emails, keys or tokens)."""

    def routers(self) -> Sequence:
        """The extra API routers this meter owns (its billing or key-management routes), which create_app mounts. A meter that sells
        nothing returns none, so a plain engine exposes no billing routes at all."""


def _carries_a_key(request):
    """True when the request sends `X-API-Key: dfk_...` or `Authorization: Bearer dfk_...`. Only the prefix is looked at: the key itself
    is never kept, logged or echoed."""
    if request.headers.get("x-api-key", "").strip().startswith(KEY_PREFIX):
        return True
    scheme, _, token = request.headers.get("authorization", "").strip().partition(" ")
    return scheme.lower() == "bearer" and token.strip().startswith(KEY_PREFIX)


class NullMeter:
    """No keys, no credits: every caller is anonymous and nothing is charged. A request that carries a key is answered 400 wrong_host,
    so a script written for a keyed service and pointed here fails loudly instead of silently getting the anonymous limits."""

    def presented(self, request):
        return KEY_PREFIX if _carries_a_key(request) else None  # a marker, never the key: nothing downstream can store or echo it

    async def anonymous(self, request, kind):
        from . import limits  # limits asks the meter, so it cannot be imported at the top of this module

        await limits.admit_anonymous(request, kind)

    async def admit(self, request, plaintext, spend_ip):
        from . import config

        link = config.larger_datasets_url()
        raise ApiError(
            400, "wrong_host",
            "This server does not take API keys: it checks plots anonymously, with small limits. Remove the key header to use it that way"
            + (f", or send your key to the hosted service for larger datasets: {link}" if link else "") + ".",
        )

    def current(self, request):
        return None

    def caller_key(self, rec):
        raise RuntimeError("NullMeter has no records, so there is no caller to name")

    async def charge(self, rec, n, request):
        return None

    async def refund(self, rec, n, request):
        return None

    async def record_usage(self, rec, endpoint, request):
        return None

    async def balance_header(self, rec):
        return None

    def max_batch_plots(self, request):
        return None

    def error_codes(self):
        return {}

    def redact_422_prefixes(self):
        return ()

    def routers(self):
        return ()


def default_meter():
    """The meter an app gets when none is passed: the plain, anonymous engine."""
    return NullMeter()


def meter_for(request):
    """The meter of the app serving `request` (create_app puts it on app.state). There is no process-wide meter, so two apps built in
    one process, or an app that is only imported, never change each other's callers. An app with none fails the request closed."""
    found = getattr(request.app.state, "meter", None)
    if found is None:
        raise RuntimeError("this app has no meter: build it with create_app()")
    return found

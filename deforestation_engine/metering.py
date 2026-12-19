"""The one seam between the engine and whatever meters its callers (API keys, prepaid credits, or nothing).

The engine asks the installed Meter at every point where a caller could be identified, charged, refunded or recorded, and holds no
key or billing logic of its own. NullMeter is the plain engine: everyone is anonymous, nothing is charged. A service that sells access
passes its own Meter to create_app(meter=...). The calls keep the order the engine always made them in: admit before the check runs,
charge before the work, refund when nothing was checked, record usage only on success.

One meter is installed per process (install, called by create_app), the same way the rate limiters are per process.
"""
from typing import Optional, Protocol, Sequence, Tuple


class Meter(Protocol):
    def presented(self, request) -> Optional[str]:
        """The API key the request carries, or None when it is anonymous."""

    async def anonymous(self, request, kind) -> None:
        """Admit an anonymous request (spend its per-client bucket, or raise 429). `kind` is "check" or "imagery"."""

    async def admit(self, request, plaintext, spend_ip) -> None:
        """Admit a request that presented `plaintext`: authenticate it and spend its own bucket, or raise. `spend_ip(ip)` spends one hit
        of the anonymous per-IP bucket (or raises 429) and is what a key that turns out invalid must pay."""

    def current(self, request):
        """The key record admit() attached to this request, or None."""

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


class NullMeter:
    """No keys, no credits: every caller is anonymous and nothing is charged."""

    def presented(self, request):
        return None

    async def anonymous(self, request, kind):
        from . import limits  # limits asks the meter, so it cannot be imported at the top of this module

        await limits.admit_anonymous(request, kind)

    async def admit(self, request, plaintext, spend_ip):
        raise RuntimeError("NullMeter.presented() never returns a key, so there is nothing to admit")

    def current(self, request):
        return None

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


_installed = None


def install(meter):
    """Make `meter` the one the engine asks. create_app calls this."""
    global _installed
    _installed = meter


def default_meter():
    """The meter an app gets when none is passed. Still the in-tree key store while billing lives in this repo."""
    from .keys_meter import KeysMeter

    return KeysMeter()


def meter():
    """The installed meter (the default one if no app has been created yet, as when a test imports limits alone)."""
    if _installed is None:
        install(default_meter())
    return _installed

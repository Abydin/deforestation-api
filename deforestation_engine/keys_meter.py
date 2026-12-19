"""The Meter backed by the in-tree API key store (keys.py) and the key admission in limits.py: prepaid credits, per-key buckets.

Every method forwards to the existing key code with the arguments and the order it always had, looking the function up at call time.
"""
from . import billing, errors, keys, limits


class KeysMeter:
    def presented(self, request):
        return keys.presented_key(request)

    async def anonymous(self, request, kind):
        await limits.admit_anonymous(request, kind)

    async def admit(self, request, plaintext, spend_ip):
        await limits._admit_key(request, plaintext, spend_ip)

    def current(self, request):
        return keys.current(request)

    def caller_key(self, rec):
        return str(rec.id)

    async def charge(self, rec, n, request):
        await keys.acharge(rec, n, request)

    async def refund(self, rec, n, request):
        await keys.arefund(rec, n, request)

    async def record_usage(self, rec, endpoint, request):
        await keys.arecord_usage(rec, endpoint, request)

    async def balance_header(self, rec):
        return await keys.abalance_header(rec)

    def max_batch_plots(self, request):
        return keys.keyed_max_batch_plots() if keys.current(request) is not None else None

    def error_codes(self):
        return {code: errors.ERROR_CODES[code] for code in ("credits_exhausted", "billing_not_configured")}

    def redact_422_prefixes(self):
        return ("/v1/billing/",)

    def routers(self):
        return (billing.router,)  # every route answers 404 until BILLING_ENABLED=true

"""ASGI middleware for the deployment switches in config.py. All of it reads the environment per request."""
import json
import logging

from starlette.middleware.cors import CORSMiddleware

from . import config
from .errors import ERROR_CODES, INTERNAL_MESSAGE


class PublicModeHeader:
    """Adds `X-Public-Mode: 1` to every HTTP response (errors, preflights and static files included) in public mode."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not config.public_mode():
            return await self.app(scope, receive, send)

        async def send_with_header(message):
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"x-public-mode"]
                headers.append((b"x-public-mode", b"1"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_header)


class BodyLimit:
    """Refuses a request body over config.max_body_bytes() with 413, by Content-Length first and by counting streamed bytes.

    FastAPI turns an exception raised while it reads the body into its own 400, so a streamed overrun is answered right here,
    the app is told the client went away, and whatever it then tries to send is dropped.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        cap = config.max_body_bytes() if scope["type"] == "http" else 0
        if cap <= 0:
            return await self.app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > cap:
            return await self._refuse(send, cap)
        seen, refused = 0, False

        async def counting_receive():
            nonlocal seen, refused
            if refused:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > cap:
                    refused = True
                    await self._refuse(send, cap)
                    return {"type": "http.disconnect"}
            return message

        async def dropping_send(message):
            if not refused:
                await send(message)

        await self.app(scope, counting_receive, dropping_send)

    @staticmethod
    async def _refuse(send, cap):
        message = f"request body is larger than {cap} bytes; send fewer or smaller plots"
        body = json.dumps({
            "detail": message,
            "error": {"code": "payload_too_large", "message": message, "hint": ERROR_CODES["payload_too_large"]},
        }).encode()
        await send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


class DynamicCORS:
    """Starlette's CORSMiddleware with the allow-list taken from config.cors_origins() on every request.

    One CORSMiddleware is built per distinct list and reused. An empty list means no CORS headers are ever sent.
    """

    def __init__(self, app):
        self.app = app
        self._built = {}

    async def __call__(self, scope, receive, send):
        origins = tuple(config.cors_origins())
        if scope["type"] != "http" or not origins:
            return await self.app(scope, receive, send)
        mw = self._built.get(origins)
        if mw is None:
            mw = self._built[origins] = CORSMiddleware(
                self.app, allow_origins=list(origins), allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Content-Type"]
            )
        await mw(scope, receive, send)


class SecurityHeaders:
    """Browser hardening headers on every HTTP response.

    nosniff and the referrer policy go on everything (and X-Robots-Tag noindex on /v1/); HTML responses also get X-Frame-Options DENY; the drawing page gets its
    Content-Security-Policy (config.page_csp). A response that already carries its own CSP (the report page, which is stricter) keeps it.
    """

    PAGE_PATHS = ("/", "/index.html")
    BUY_PATH = "/buy.html"  # static page that holds a claim token and a new API key in memory: the strict docs policy (no inline script, same-origin only)

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))

                def put(name, value):
                    headers[:] = [(k, v) for k, v in headers if k.lower() != name]
                    headers.append((name, value))

                have = {k.lower(): v for k, v in headers}
                is_html = have.get(b"content-type", b"").lower().startswith(b"text/html")
                put(b"x-content-type-options", b"nosniff")
                if path.startswith("/v1/"):
                    put(b"x-robots-tag", b"noindex")  # API answers are data, not pages: keep them out of search results
                put(b"referrer-policy", config.REFERRER_POLICY.encode())
                if is_html:
                    put(b"x-frame-options", b"DENY")
                    if path in self.PAGE_PATHS and b"content-security-policy" not in have:
                        put(b"content-security-policy", config.page_csp().encode())
                    elif path.rstrip("/").lower() == self.BUY_PATH and b"content-security-policy" not in have:
                        put(b"content-security-policy", config.DOCS_CSP.encode())
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _json_error(status, code, message):
    body = json.dumps({"detail": message, "error": {"code": code, "message": message, "hint": ERROR_CODES[code]}}).encode()
    return body, [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]


class ErrorGuard:
    """The innermost middleware: it turns an unhandled exception into the usual JSON error body AS A NORMAL RESPONSE, so every
    outer middleware (CORS, X-Public-Mode, security headers, compression) still wraps it. Starlette's own catch-all handler sits
    outside all of them, so a 500 from there lacks those headers.

    Also answers a path with a NUL byte (it can never name a file or route, and the static file mount raises ValueError for it) with 404.
    The traceback is logged; the caller gets only a fixed message.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if "\x00" in scope.get("path", ""):
            body, headers = _json_error(404, "not_found", "Not Found")
            await send({"type": "http.response.start", "status": 404, "headers": headers})
            return await send({"type": "http.response.body", "body": body})
        started = False

        async def tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except Exception as exc:  # noqa: BLE001 - the safety net is the point
            if started:
                raise  # the response is already half sent: nothing honest can be added
            logging.getLogger("uvicorn.error").error(
                "unhandled %s on %s %s", type(exc).__name__, scope.get("method"), scope.get("path"), exc_info=exc)
            body, headers = _json_error(500, "internal_error", INTERNAL_MESSAGE)
            await send({"type": "http.response.start", "status": 500, "headers": headers})
            await send({"type": "http.response.body", "body": body})

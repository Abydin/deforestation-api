"""ASGI middleware for the deployment switches in config.py. All of it reads the environment per request."""
import json

from starlette.middleware.cors import CORSMiddleware

from . import config
from .errors import ERROR_CODES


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

    nosniff and the referrer policy go on everything; HTML responses also get X-Frame-Options DENY; the drawing page gets its
    Content-Security-Policy (config.page_csp). A response that already carries its own CSP (the report page, which is stricter) keeps it.
    """

    PAGE_PATHS = ("/", "/index.html")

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
                put(b"referrer-policy", config.REFERRER_POLICY.encode())
                if is_html:
                    put(b"x-frame-options", b"DENY")
                    if path in self.PAGE_PATHS and b"content-security-policy" not in have:
                        put(b"content-security-policy", config.page_csp().encode())
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)

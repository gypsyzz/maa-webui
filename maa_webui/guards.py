"""Request guards (DESIGN section 8): Host allowlist (421), Origin and Sec-Fetch-Site checks (403), custom header (403),
JSON content type (415), and the security headers added to every response."""

from __future__ import annotations

import json
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .settings import Settings

LOOPBACK_NAMES = ("localhost", "127.0.0.1", "[::1]")
SAFE_METHODS = ("GET", "HEAD")
PAGE_PATHS = ("/", "/farm", "/niuza", "/settings")
SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}
PAGE_CSP = "default-src 'self'; img-src 'self' blob: data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
_RAW_SECURITY_HEADERS = [(name.lower().encode(), value.encode()) for name, value in SECURITY_HEADERS.items()]


def _host_name(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def accepted_hosts(settings: Settings) -> frozenset[str]:
    port = settings.port
    hosts = {f"{_host_name(settings.host)}:{port}".lower()}
    hosts.update(f"{name}:{port}" for name in LOOPBACK_NAMES)
    if port == 80:
        hosts.add(_host_name(settings.host).lower())
        hosts.update(LOOPBACK_NAMES)
    hosts.update(host.lower() for host in settings.allowed_hosts)
    return frozenset(hosts)


class GuardMiddleware:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.hosts = accepted_hosts(settings)
        self.origins = frozenset(f"{scheme}://{host}" for scheme in ("http", "https") for host in self.hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers: dict[str, str] = {}
        for raw_name, raw_value in scope.get("headers", []):
            name = raw_name.decode("latin-1").lower()
            # A repeated Host/Origin header is suspicious; keep the first and let the checks below judge it.
            headers.setdefault(name, raw_value.decode("latin-1"))

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                present = {name.lower() for name, _ in message.get("headers", [])}
                extra = [(name, value) for name, value in _RAW_SECURITY_HEADERS if name not in present]
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        problem = self.check(scope["method"], scope.get("path", ""), headers)
        if problem is None:
            await self.app(scope, receive, send_with_headers)
            return
        status, text = problem
        await _send_json(send_with_headers, status, {"error": text})

    def check(self, method: str, path: str, headers: dict[str, str]) -> tuple[int, str] | None:
        method = method.upper()
        host = headers.get("host", "").strip().lower()
        if host not in self.hosts:
            return 421, "Host not accepted; add it to MAA_WEBUI_ALLOWED_HOSTS"
        origin = headers.get("origin")
        if origin is not None and origin.strip().lower().rstrip("/") not in self.origins:
            return 403, "cross-origin request refused"
        if headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
            navigation = headers.get("sec-fetch-mode", "").strip().lower() == "navigate" and method == "GET" and path in PAGE_PATHS
            if not navigation:
                return 403, "cross-site request refused"
        if method not in SAFE_METHODS:
            if headers.get("x-maa-webui") != "1":
                return 403, "missing X-MAA-WebUI: 1 header"
            has_body = headers.get("content-length", "0").strip() not in ("", "0") or "transfer-encoding" in headers
            media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if has_body and media_type != "application/json":
                return 415, "request body must be application/json"
        return None


async def _send_json(send: Send, status: int, body: dict[str, Any]) -> None:
    payload = json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode())]})
    await send({"type": "http.response.body", "body": payload})

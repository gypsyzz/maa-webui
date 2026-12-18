"""Request guards (DESIGN section 8): Host allowlist (421), Origin and Sec-Fetch-Site checks (403), custom header (403),
JSON content type (415), and the security headers added to every response. The instances and the gateway (DESIGN 12.5)
use the same checks, each with its own accepted hosts and page paths."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from typing import Any

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .settings import Settings

LOOPBACK_NAMES = ("localhost", "127.0.0.1", "[::1]")
SAFE_METHODS = ("GET", "HEAD")
PAGE_PATHS = ("/", "/farm", "/battle", "/niuza", "/settings")
# Request bodies, on the instances and on the gateway.
MAX_BODY = 2 * 1024 * 1024
# An instance behind the gateway (DESIGN 12.5) is served under /<slug>: the gateway names that path in this header.
# The instance takes only a value of exactly this form; anything else counts as no prefix.
PREFIX_HEADER = "x-forwarded-prefix"
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}
PAGE_CSP = "default-src 'self'; img-src 'self' blob: data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
_RAW_SECURITY_HEADERS = [(name.lower().encode(), value.encode()) for name, value in SECURITY_HEADERS.items()]


def _host_name(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def accepted_hosts(host: str, port: int, allowed: Iterable[str]) -> frozenset[str]:
    """`<host>:<port>` as bound, the loopback names with the port (also without it on port 80) and the listed values."""
    hosts = {f"{_host_name(host)}:{port}".lower()}
    hosts.update(f"{name}:{port}" for name in LOOPBACK_NAMES)
    if port == 80:
        hosts.add(_host_name(host).lower())
        hosts.update(LOOPBACK_NAMES)
    hosts.update(item.lower() for item in allowed)
    return frozenset(hosts)


def path_prefix(value: str | None) -> str:
    """The X-Forwarded-Prefix value when it is exactly `/<slug>`, else empty."""
    if value and value.startswith("/") and SLUG_RE.fullmatch(value[1:]):
        return value
    return ""


def request_headers(scope: Scope) -> dict[str, str]:
    headers: dict[str, str] = {}
    for raw_name, raw_value in scope.get("headers", []):
        # A repeated Host/Origin header is suspicious; keep the first and let the checks judge it.
        headers.setdefault(raw_name.decode("latin-1").lower(), raw_value.decode("latin-1"))
    return headers


def with_security_headers(send: Send) -> Send:
    async def send_with_headers(message: Message) -> None:
        if message["type"] == "http.response.start":
            present = {name.lower() for name, _ in message.get("headers", [])}
            extra = [(name, value) for name, value in _RAW_SECURITY_HEADERS if name not in present]
            message = {**message, "headers": [*message.get("headers", []), *extra]}
        await send(message)

    return send_with_headers


class Guard:
    """The checks of DESIGN section 8 for one listening address. `is_page`: the paths a cross-site top-level navigation may open."""

    def __init__(self, hosts: frozenset[str], is_page: Callable[[str], bool], hosts_setting: str) -> None:
        self.hosts = hosts
        self.origins = frozenset(f"{scheme}://{host}" for scheme in ("http", "https") for host in hosts)
        self.is_page = is_page
        self.hosts_setting = hosts_setting

    def check(self, method: str, path: str, headers: dict[str, str]) -> tuple[int, str] | None:
        method = method.upper()
        host = headers.get("host", "").strip().lower()
        if host not in self.hosts:
            return 421, f"Host not accepted; add it to {self.hosts_setting}"
        origin = headers.get("origin")
        if origin is not None and origin.strip().lower().rstrip("/") not in self.origins:
            return 403, "cross-origin request refused"
        if headers.get("sec-fetch-site", "").strip().lower() == "cross-site":
            navigation = headers.get("sec-fetch-mode", "").strip().lower() == "navigate" and method == "GET" and self.is_page(path)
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


class GuardMiddleware:
    """The guards of one instance, on every request."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.guard = Guard(accepted_hosts(settings.host, settings.port, settings.allowed_hosts), PAGE_PATHS.__contains__, "MAA_WEBUI_ALLOWED_HOSTS")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        send = with_security_headers(send)
        problem = self.guard.check(scope["method"], scope.get("path", ""), request_headers(scope))
        if problem is None:
            await self.app(scope, receive, send)
            return
        status, text = problem
        await send_json(send, status, {"error": text})


async def send_json(send: Send, status: int, body: dict[str, Any], headers: list[tuple[bytes, bytes]] | None = None) -> None:
    payload = json.dumps(body).encode()
    start = [(b"content-type", b"application/json"), (b"content-length", str(len(payload)).encode()), *(headers or [])]
    await send({"type": "http.response.start", "status": status, "headers": start})
    await send({"type": "http.response.body", "body": payload})


class PageFiles(StaticFiles):
    """/static: the browser keeps the files but asks each time whether they changed (ETag, 304). Without this header it
    may go on using old scripts for hours after an update, also on a reload."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response

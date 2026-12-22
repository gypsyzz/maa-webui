"""The gateway (DESIGN 12.5): one address and port for every instance of this checkout. `/` is the instance selector
(DESIGN 12.3), `/<slug>/...` is passed on to that instance with `X-Forwarded-Prefix: /<slug>`. It is a process of its own
(`python -m maa_webui.gateway`, `scripts/run-gateway.sh`), so an instance that is down affects neither the others nor
the selector.

Every request passes `GatewayMiddleware` before anything else: the path is normalised, the guards run with the
gateway's own hosts, then `authorize`, the place left for a login."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.templating import Jinja2Templates
from starlette.types import ASGIApp, Receive, Scope, Send

from . import __version__
from .adduser import PINYIN_COMMAND, AddUser, check_room, name_from
from .constants import UI_LANGS
from .guards import MAX_BODY, PAGE_CSP, PREFIX_HEADER, SECURITY_HEADERS, Guard, PageFiles, accepted_hosts, request_headers, send_json, with_security_headers
from .instances import Instance, InstanceList, StatusBoard, instance_url
from .settings import PACKAGE_DIR, REPO_DIR
from .setup import port_free
from .util import ApiError, ValidationError, read_json_body, switch_body

log = logging.getLogger("maa_webui.gateway")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 3000
# `/?list`: the selector even when there is only one instance (DESIGN 12.3).
SELECTOR_LIST = "list"
SAFE = ("GET", "HEAD")
# Paths a cross-site top-level navigation may open: the selector, an instance, its four views.
_PAGE_RE = re.compile(r"/(?:[A-Za-z0-9][A-Za-z0-9_-]{0,31}(?:/(?:farm|battle|niuza|settings)?)?)?")
HOP_BY_HOP = frozenset({"connection", "keep-alive", "proxy-connection", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade"})
# Never passed on to an instance: the gateway names the Host and the prefix itself and sends no Origin (it has checked
# the browser's); cookies (a login's, one day) stay with the gateway.
REQUEST_DROP = HOP_BY_HOP | {"host", "origin", "cookie", "expect", "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-port", "x-forwarded-proto", PREFIX_HEADER}
# Never passed back: an instance does not set cookies on the shared origin; the gateway's server writes its own Date.
RESPONSE_DROP = HOP_BY_HOP | {"set-cookie", "date", "server"}


@dataclass(frozen=True)
class GatewaySettings:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    allowed_hosts: tuple[str, ...] = ()
    # The checkout whose instances it serves; tests replace it.
    root: Path = REPO_DIR
    # Tunables that are not part of the environment contract; tests shorten them.
    connect_timeout: float = 5.0
    # Until an instance's response headers (its slowest answer, the connection test, can take about a minute); the body
    # then has no time limit (the event stream).
    answer_timeout: float = 90.0
    list_ttl: float = 1.0
    status_timeout: float = 1.5
    status_ttl: float = 2.0
    switch_timeout: float = 3.0
    # Adding a user (DESIGN 12.5), replaced by the tests: the scripts' environment (None: the gateway's own), whether
    # nothing listens on a port, the child that turns Chinese characters into pinyin, the wait for the new instance.
    script_env: Mapping[str, str] | None = None
    port_free: Callable[[int], bool] = port_free
    pinyin_command: tuple[str, ...] = PINYIN_COMMAND
    add_wait: float = 20.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GatewaySettings:
        env = os.environ if env is None else env
        port_text = (env.get("MAA_WEBUI_GATEWAY_PORT") or str(DEFAULT_PORT)).strip()
        if not (port_text.isascii() and port_text.isdigit() and 1 <= int(port_text) <= 65535):
            raise SystemExit(f"MAA_WEBUI_GATEWAY_PORT is not a port number: {port_text!r}")
        allowed = tuple(item.strip().lower() for item in (env.get("MAA_WEBUI_GATEWAY_ALLOWED_HOSTS") or "").split(",") if item.strip())
        return cls(host=(env.get("MAA_WEBUI_GATEWAY_HOST") or DEFAULT_HOST).strip(), port=int(port_text), allowed_hosts=allowed)


def normalize_path(path: str, raw: bytes) -> str | None:
    """The request path with empty, `.` and `..` segments resolved (also when they came percent-encoded), or None for a
    path that is not routed at all: an encoded slash or backslash, a backslash, a control character."""
    lowered = raw.lower()
    if b"%2f" in lowered or b"%5c" in lowered or b"\\" in raw or not path.startswith("/"):
        return None
    if any(char == "\\" or ord(char) < 0x20 or ord(char) == 0x7F for char in path):
        return None
    segments: list[str] = []
    for segment in path.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if segments:
                segments.pop()
            continue
        segments.append(segment)
    trailing = bool(segments) and path.endswith(("/", "/.", "/.."))
    return "/" + "/".join(segments) + ("/" if trailing else "")


def is_page(path: str) -> bool:
    return _PAGE_RE.fullmatch(path) is not None


def pick_lang(query: str | None, accept_language: str) -> str:
    """`?lang=` when it names a UI language, else the browser's first of Chinese and English, else Chinese."""
    if query in UI_LANGS:
        return query
    for part in accept_language.split(","):
        tag = part.split(";", 1)[0].strip().lower()
        for lang in UI_LANGS:
            if tag == lang or tag.startswith(f"{lang}-"):
                return lang
    return "zh"


def rewrite_location(value: str, base: str, prefix: str) -> str:
    """An instance's redirect, as the browser must follow it through the gateway: its own paths get the prefix."""
    if value.startswith("/") and not value.startswith("//"):
        return prefix + value
    parts = urlsplit(value)
    if parts.scheme and f"{parts.scheme}://{parts.netloc}".lower() == base.lower():
        return prefix + (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return value


def _connection_tokens(headers: list[tuple[bytes, bytes]]) -> set[str]:
    """Header names an HTTP/1.1 peer lists in `Connection`: hop-by-hop as well."""
    tokens: set[str] = set()
    for name, value in headers:
        if name.lower() == b"connection":
            tokens.update(token.strip().lower() for token in value.decode("latin-1").split(",") if token.strip())
    return tokens


class _BodyTooLarge(Exception):
    pass


class _ClientGone(Exception):
    pass


async def _request_body(receive: Receive) -> AsyncIterator[bytes]:
    """The browser's request body as it arrives, at most MAX_BODY bytes."""
    total = 0
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            raise _ClientGone
        chunk = message.get("body", b"")
        total += len(chunk)
        if total > MAX_BODY:
            raise _BodyTooLarge
        if chunk:
            yield chunk
        if not message.get("more_body", False):
            return


async def _until_disconnect(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


class GatewayMiddleware:
    """Every request passes here first, whatever it asks for: the selector, static files, the API and every proxied
    path. The path is normalised (and routed only in that form), then the guards of DESIGN section 8 run with the
    gateway's own hosts, then `authorize`."""

    def __init__(self, app: ASGIApp, settings: GatewaySettings) -> None:
        self.app = app
        self.guard = Guard(accepted_hosts(settings.host, settings.port, settings.allowed_hosts), is_page, "MAA_WEBUI_GATEWAY_ALLOWED_HOSTS")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})  # nothing here speaks WebSocket
            return
        send = with_security_headers(send)
        path = normalize_path(scope.get("path", ""), scope.get("raw_path") or scope.get("path", "").encode())
        if path is None:
            await send_json(send, 400, {"error": "path not accepted: an encoded slash, a backslash or a control character"})
            return
        headers = request_headers(scope)
        problem = self.guard.check(scope["method"], path, headers)
        if problem is not None:
            await send_json(send, problem[0], {"error": problem[1]})
            return
        scope = {**scope, "path": path, "raw_path": quote(path).encode("ascii")}
        refusal = await self.authorize(scope, headers)
        if refusal is not None:
            await refusal(scope, receive, send)
            return
        await self.app(scope, receive, send)

    async def authorize(self, scope: Scope, headers: dict[str, str]) -> Response | None:
        """The place for a login, which this version does not have. Called for every request that passed the guards,
        with its normalised path, before anything is routed. A response ends the request there; None lets it go on."""
        return None


class Gateway:
    """The routes behind the middleware: the selector, its API, the gateway's static files and the instances."""

    def __init__(self, settings: GatewaySettings) -> None:
        self.settings = settings
        self.list = InstanceList(settings.root, REPO_DIR / "scripts" / "common.sh")
        self.board = StatusBoard(timeout=settings.status_timeout, ttl=settings.status_ttl, switch_timeout=settings.switch_timeout)
        self.adder = AddUser(settings.root, settings.port, settings.script_env, settings.port_free, settings.pinyin_command)
        self.templates = Jinja2Templates(directory=str(PACKAGE_DIR / "templates"))
        self.strings = {lang: json.loads((PACKAGE_DIR / "catalog" / "i18n" / f"{lang}.json").read_text(encoding="utf-8")) for lang in UI_LANGS}
        self.client: httpx.AsyncClient | None = None
        self._listed: tuple[float, list[Instance]] | None = None
        self._list_lock = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(self, app: Starlette) -> AsyncIterator[None]:
        # One client for everything: proxied requests, state questions, the timer switch. No read limit of its own
        # (an event stream may stay quiet for long); connecting and the wait for an answer are limited per request.
        # Idle connections are dropped well before an instance's own keep-alive (uvicorn: 5 s) would close them.
        timeout = httpx.Timeout(None, connect=self.settings.connect_timeout, pool=self.settings.connect_timeout)
        limits = httpx.Limits(max_connections=200, max_keepalive_connections=20, keepalive_expiry=2.0)
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=timeout, limits=limits) as client:
            self.client = client
            try:
                yield
            finally:
                self.client = None

    def http(self) -> httpx.AsyncClient:
        if self.client is None:
            raise ApiError(503, "the gateway is starting or stopping")
        return self.client

    async def instances(self, fresh: bool = False) -> list[Instance]:
        """The instance list, read again (in a thread: it may run bash) at most once per `list_ttl`, or now when `fresh`."""
        async with self._list_lock:
            if fresh or self._listed is None or time.monotonic() - self._listed[0] >= self.settings.list_ttl:
                self._listed = (time.monotonic(), await asyncio.to_thread(self.list.all))
            return self._listed[1]

    async def by_slug(self) -> dict[str, Instance]:
        return {instance.slug: instance for instance in await self.instances()}

    def lang(self, request: Request) -> str:
        return pick_lang(request.query_params.get("lang"), request.headers.get("accept-language", ""))

    # Selector and its API ----------------------------------------------------------------------------------------

    async def selector(self, request: Request) -> Response:
        """The instance selector; with exactly one instance, that instance's 一键长草 (302) unless `?list` asks for the
        list (the badge of an instance and the gateway's own pages link there, so neither leads back to itself)."""
        instances = await self.instances()
        if len(instances) == 1 and SELECTOR_LIST not in request.query_params:
            query = request.url.query
            return RedirectResponse(f"/{instances[0].slug}/farm" + (f"?{query}" if query else ""), status_code=302)
        lang = self.lang(request)
        # The selector's own texts, the timer switch's, and the one its requests show when the gateway cannot be reached.
        texts = {key: text for key, text in self.strings[lang].items() if key.startswith(("selector.", "timers.")) or key == "msg.network_error"}
        entries = [{"slug": item.slug, "name": item.name, "main": item.main} for item in instances]
        context = {"lang": lang, "instances": entries, "strings": texts, "title": texts.get("selector.title", ""), "can_add": self.adder.available()}
        return self.templates.TemplateResponse(request, "selector.html", context, headers={"Content-Security-Policy": PAGE_CSP})

    async def api(self, request: Request) -> Response:
        """`GET` and `POST /api/instances`, `POST /api/instances/enabled`, `GET /api/version`; any other `/api/` path is
        not the gateway's."""
        routes = {
            "instances": {"GET": self.api_instances, "HEAD": self.api_instances, "POST": self.api_add},
            "instances/enabled": {"POST": self.api_enabled},
            "version": {"GET": self.api_version, "HEAD": self.api_version},
        }
        route = routes.get(request.path_params["rest"])
        if route is None:
            raise ApiError(404, "not found: an instance's API is under /<slug>/api/")
        handler = route.get(request.method)
        if handler is None:
            raise HTTPException(405, headers={"Allow": ", ".join(route)})
        return await handler(request)

    async def api_instances(self, request: Request) -> Response:
        instances = await self.instances()
        states = await self.board.statuses(self.http(), instances)
        return JSONResponse([{"slug": item.slug, "name": item.name, "main": item.main, **state} for item, state in zip(instances, states, strict=True)])

    async def api_add(self, request: Request) -> Response:
        """Add a user by name (DESIGN 12.5). One request at a time: a second one waits, then finds the first one's
        instance in the list. Answered once the new instance answers, or after `add_wait` seconds without it."""
        name = name_from(await read_json_body(request))
        client = self.http()
        async with self.adder.lock:
            instances = await self.instances(fresh=True)
            check_room(name, instances)
            if not self.adder.available():
                raise ApiError(503, "users cannot be added here: systemctl or the add-instance script is missing", code="add_unavailable")
            try:
                slug = await asyncio.to_thread(self.adder.create, name, instances)
            finally:
                self._listed = None
                self.board.invalidate()
            added = (await self.by_slug()).get(slug)
            if added is not None and not await self.board.wait_until_answers(client, added, self.settings.add_wait):
                log.info("instance /%s has not answered within %g s of being added", slug, self.settings.add_wait)
            self.board.invalidate()
        return JSONResponse({"slug": slug, "name": name}, status_code=201)

    async def api_version(self, request: Request) -> Response:
        """The gateway's version: the web UI's update waits until a restarted gateway answers with the new one (DESIGN 13)."""
        return JSONResponse({"version": __version__})

    async def api_enabled(self, request: Request) -> Response:
        """The timer switch of any instance in the list (DESIGN 12.4)."""
        body = switch_body(await read_json_body(request), ("slug", "enabled"))
        if not isinstance(body["slug"], str):
            raise ValidationError("slug must be a string", "slug")
        target = (await self.by_slug()).get(body["slug"])
        if target is None:
            raise ApiError(404, f"no instance /{body['slug'][:40]} behind this gateway", "slug")
        return JSONResponse({"slug": target.slug, "enabled": await self.board.set_enabled(self.http(), target, body["enabled"])})

    # Instances ---------------------------------------------------------------------------------------------------

    def message_page(self, request: Request, status: int, title_key: str, text_key: str, **values: str) -> Response:
        """A small page with a link back to the selector: no such instance, or one that does not answer."""
        lang = self.lang(request)
        strings = self.strings[lang]
        text = strings.get(text_key, text_key)
        for name, value in values.items():
            text = text.replace("{" + name + "}", value)
        context = {"lang": lang, "title": strings.get(title_key, title_key), "text": text, "back": strings.get("selector.back", ""), "back_url": f"/?{SELECTOR_LIST}"}
        return self.templates.TemplateResponse(request, "gateway.html", context, status_code=status, headers={"Content-Security-Policy": PAGE_CSP})

    def missing(self, request: Request, slug: str, rest: str) -> Response:
        if slug == "api" or rest.startswith("/api/"):
            return JSONResponse({"error": f"no instance /{slug[:40]} behind this gateway"}, status_code=404)
        return self.message_page(request, 404, "gateway.missing.title", "gateway.missing.text", slug=slug[:40])

    def canonical(self, request: Request, slug: str, table: dict[str, Instance]) -> str | None:
        """For a page asked with the slug in other letter case: the slug it means."""
        lowered = slug.lower()
        return lowered if request.method in SAFE and lowered != slug and lowered in table else None

    async def instance_root(self, request: Request) -> Response:
        """`/<slug>` (and `/<slug>/`): the instance's 一键长草."""
        slug = request.path_params["slug"]
        table = await self.by_slug()
        slug = self.canonical(request, slug, table) or slug
        if slug not in table:
            return self.missing(request, slug, "/")
        query = request.url.query
        return RedirectResponse(f"/{slug}/farm" + (f"?{query}" if query else ""), status_code=302)

    async def forward(self, scope: Scope, receive: Receive, send: Send) -> None:
        """`/<slug>/<rest>`: passed on to that instance as `/<rest>`, streamed both ways."""
        request = Request(scope, receive)
        slug, rest = scope["path_params"]["slug"], "/" + scope["path_params"]["rest"]
        table = await self.by_slug()
        lowered = self.canonical(request, slug, table)
        if lowered is not None:
            query = request.url.query
            await RedirectResponse(f"/{lowered}{rest}" + (f"?{query}" if query else ""), status_code=302)(scope, receive, send)
            return
        instance = table.get(slug)
        if instance is None:
            await self.missing(request, slug, rest)(scope, receive, send)
            return
        if rest == "/":
            page = await self.instance_root(request) if request.method in SAFE else JSONResponse({"error": "Method Not Allowed"}, status_code=405, headers={"Allow": "GET, HEAD"})
            await page(scope, receive, send)
            return
        response = await self.ask(instance, rest, request, receive)
        if isinstance(response, Response):
            await response(scope, receive, send)
            return
        await self.relay(instance, response, receive, send)

    async def ask(self, instance: Instance, rest: str, request: Request, receive: Receive) -> httpx.Response | Response:
        """Send the request on and wait for the instance's answer (its headers); a Response when there is none to pass on."""
        scope = request.scope
        raw = list(scope.get("headers", []))
        drop = REQUEST_DROP | _connection_tokens(raw)
        base, host = instance_url(instance.host, instance.port)
        headers = [(name, value) for name, value in raw if name.decode("latin-1").lower() not in drop]
        headers += [(b"host", host.encode("ascii")), (PREFIX_HEADER.encode(), f"/{instance.slug}".encode("ascii"))]
        length = request.headers.get("content-length")
        if length is not None:
            if not (length.strip().isascii() and length.strip().isdigit()):
                return JSONResponse({"error": "Content-Length is not a number"}, status_code=400)
            if int(length) > MAX_BODY:
                return JSONResponse({"error": "request body too large"}, status_code=413)
        has_body = (length is not None and int(length) > 0) or "transfer-encoding" in request.headers
        query = scope.get("query_string", b"").decode("latin-1")
        url = base + quote(rest) + (f"?{query}" if query else "")
        outgoing = httpx.Request(scope["method"], url, headers=headers, content=_request_body(receive) if has_body else None)
        who = instance.name or instance.slug
        try:
            return await asyncio.wait_for(self.http().send(outgoing, stream=True), self.settings.answer_timeout)
        except _BodyTooLarge:
            return JSONResponse({"error": "request body too large"}, status_code=413)
        except _ClientGone:
            return Response(status_code=400)  # nobody is left to read it
        except TimeoutError:
            reason = f"instance {who} (/{instance.slug}) did not answer within {self.settings.answer_timeout:g} s"
        except httpx.HTTPError as exc:
            reason = f"instance {who} (/{instance.slug}) is not answering ({type(exc).__name__})"
        log.info("%s %s: %s", scope["method"], scope["path"], reason)
        if rest.startswith("/api/"):
            return JSONResponse({"error": reason}, status_code=502)
        return self.message_page(request, 502, "gateway.offline.title", "gateway.offline.text", name=who)

    async def relay(self, instance: Instance, response: httpx.Response, receive: Receive, send: Send) -> None:
        """The instance's answer as it arrives, chunk by chunk, until it ends or the browser leaves; then the
        connection to the instance is closed (an event stream ends there too)."""
        base, _ = instance_url(instance.host, instance.port)
        raw = list(response.headers.raw)
        drop = RESPONSE_DROP | _connection_tokens(raw)
        headers: list[tuple[bytes, bytes]] = []
        for name, value in raw:
            lower = name.lower()
            if lower.decode("latin-1") in drop:
                continue
            if lower == b"location":
                value = rewrite_location(value.decode("latin-1"), base, f"/{instance.slug}").encode("latin-1")
            headers.append((lower, value))
        sized = "content-length" in response.headers
        tasks: list[asyncio.Task[None]] = []
        try:
            await send({"type": "http.response.start", "status": response.status_code, "headers": headers})
            tasks = [asyncio.ensure_future(self._pump(instance, response, send, sized)), asyncio.ensure_future(_until_disconnect(receive))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            await response.aclose()
        for result in results:
            if isinstance(result, Exception):
                raise result

    @staticmethod
    async def _pump(instance: Instance, response: httpx.Response, send: Send, sized: bool) -> None:
        try:
            async for chunk in response.aiter_raw():
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
        except httpx.HTTPError as exc:
            log.info("instance /%s stopped answering in the middle of a response (%s)", instance.slug, type(exc).__name__)
            if sized:
                return  # left unfinished: the browser sees a cut connection, not a short body that looks whole
        await send({"type": "http.response.body", "body": b"", "more_body": False})


class _Forward:
    """`Gateway.forward` as a plain ASGI app (a Starlette route would wrap a method as a request handler)."""

    def __init__(self, gateway: Gateway) -> None:
        self.gateway = gateway

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.gateway.forward(scope, receive, send)


def create_gateway(settings: GatewaySettings | None = None) -> Starlette:
    settings = settings or GatewaySettings.from_env()
    gateway = Gateway(settings)

    async def on_api_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, ApiError)
        return JSONResponse(exc.body(), status_code=exc.status)

    async def on_http_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, HTTPException)
        if exc.status_code in (204, 304):
            return Response(status_code=exc.status_code, headers=exc.headers)
        return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code, headers=exc.headers)

    async def on_server_error(request: Request, exc: Exception) -> Response:
        log.exception("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
        return JSONResponse({"error": f"internal error: {type(exc).__name__}"}, status_code=500, headers=SECURITY_HEADERS)

    routes = [
        Route("/", gateway.selector, methods=["GET"]),
        Mount("/static", app=PageFiles(directory=str(PACKAGE_DIR / "static")), name="static"),
        Route("/api/{rest:path}", gateway.api, methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]),
        Route("/{slug}", gateway.instance_root, methods=["GET"]),
        Route("/{slug}/{rest:path}", _Forward(gateway)),
    ]
    app = Starlette(
        routes=routes,
        middleware=[Middleware(GatewayMiddleware, settings=settings)],
        exception_handlers={ApiError: on_api_error, HTTPException: on_http_error, Exception: on_server_error},
        lifespan=gateway.lifespan,
    )
    app.state.gateway = gateway
    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per passed-on request is uvicorn's access log already
    settings = GatewaySettings.from_env()
    # Open event streams would otherwise hold up shutdown.
    uvicorn.run(create_gateway(settings), host=settings.host, port=settings.port, log_level="info", proxy_headers=False, server_header=False, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()

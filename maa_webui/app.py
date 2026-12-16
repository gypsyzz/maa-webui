"""Starlette application: routes of DESIGN section 8, the page shell, static files and the guards."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from .constants import UI_LANGS
from .controller import Controller
from .guards import PAGE_CSP, SECURITY_HEADERS, GuardMiddleware
from .instances import Instance, InstanceList, StatusBoard, run_status, url_on_port
from .options import get_options
from .runner import event_stream
from .settings import PACKAGE_DIR, REPO_DIR, Settings
from .store import parse_task_file
from .util import ApiError, ValidationError, is_int

log = logging.getLogger("maa_webui")

MAX_BODY = 2 * 1024 * 1024
PAGES = {"/": "farm", "/farm": "farm", "/niuza": "niuza", "/settings": "settings"}


async def read_json_body(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "request body is not valid JSON") from None
    if not isinstance(body, dict):
        raise ApiError(400, "request body must be a JSON object")
    return body


def _int_param(value: str | None, name: str) -> int:
    if value in (None, ""):
        return 0
    try:
        number = int(value)
    except ValueError:
        raise ValidationError(f"{name} must be an integer", name) from None
    return max(number, 0)


def _switch_body(body: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """A timer switch request (DESIGN 12.4): exactly `fields`, `enabled` true or false, `port` a port number."""
    for name in body:
        if name not in fields:
            raise ValidationError(f"unknown field {name}", name)
    for name in fields:
        if name not in body:
            raise ValidationError(f"{name} is required", name)
    if not isinstance(body["enabled"], bool):
        raise ValidationError("enabled must be true or false", "enabled")
    if "port" in fields and not (is_int(body["port"]) and 1 <= body["port"] <= 65535):
        raise ValidationError("port must be a port number", "port")
    return body


def create_app(settings: Settings | None = None) -> Starlette:
    settings = settings or Settings.from_env()
    controller = Controller(settings)
    templates = Jinja2Templates(directory=str(PACKAGE_DIR / "templates"))
    # The instance selector (DESIGN 12.3) lives on the main instance; an extra one only links back to it.
    is_main = settings.main_port is None
    instance_list = InstanceList(settings.instances_root, REPO_DIR / "scripts" / "common.sh")
    status_board = StatusBoard()

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        await controller.startup()
        try:
            yield
        finally:
            await controller.shutdown()

    # Pages -------------------------------------------------------------------

    async def extra_instances() -> list[Instance]:
        return await asyncio.to_thread(instance_list.extras) if is_main else []

    async def ui_strings(lang: str) -> dict[str, str]:
        return (await controller.catalog.get()).i18n.get(lang, {})

    async def page(request: Request) -> Response:
        lang = request.query_params.get("lang")
        if lang not in UI_LANGS:
            lang = controller.store.config["ui"]["lang"]
        extras = await extra_instances()
        strings = await ui_strings(lang)
        if request.url.path == "/" and extras:
            return selector_page(request, lang, strings, extras)
        # The name badge links to the selector: this instance's own, or the main instance's on the same host name.
        if extras:
            selector_url: str | None = "/"
        elif settings.main_port is not None:
            selector_url = url_on_port(request.headers.get("host", ""), request.url.scheme, settings.main_port, "/")
        else:
            selector_url = None
        badge = settings.name or (strings.get("selector.main", "") if selector_url and is_main else "")
        context = {"lang": lang, "initial_view": PAGES[request.url.path], "name": settings.name, "badge": badge, "selector_url": selector_url, "selector_tip": strings.get("selector.back", "")}
        return templates.TemplateResponse(request, "index.html", context, headers={"Content-Security-Policy": PAGE_CSP})

    def selector_page(request: Request, lang: str, strings: dict[str, str], extras: list[Instance]) -> Response:
        # Names and ports only; the run states come from /api/instances.
        instances = [{"name": settings.name, "port": settings.port, "main": True}, *({"name": item.name, "port": item.port, "main": False} for item in extras)]
        texts = {key: text for key, text in strings.items() if key.startswith(("selector.", "timers."))}
        context = {"lang": lang, "instances": instances, "strings": texts, "title": texts.get("selector.title", "")}
        return templates.TemplateResponse(request, "selector.html", context, headers={"Content-Security-Policy": PAGE_CSP})

    async def api_instances(request: Request) -> Response:
        if not is_main:
            raise ApiError(404, "the instance list is on the main instance")
        extras = await extra_instances()
        others = await status_board.statuses(extras)
        entries = [{"name": settings.name, "port": settings.port, "main": True, **run_status(controller.state())}]
        entries += [{"name": item.name, "port": item.port, "main": False, **status} for item, status in zip(extras, others, strict=True)]
        return JSONResponse(entries)

    async def api_instances_enabled(request: Request) -> Response:
        """The timer switch of any instance in the list, this one included: the page cannot call the other ports."""
        if not is_main:
            raise ApiError(404, "the instance list is on the main instance")
        body = _switch_body(await read_json_body(request), ("port", "enabled"))
        port, enabled = body["port"], body["enabled"]
        if port == settings.port:
            return JSONResponse({"port": port, "enabled": (await controller.set_enabled(enabled))["enabled"]})
        target = next((item for item in await extra_instances() if item.port == port), None)
        if target is None:
            raise ApiError(404, f"no instance on port {port} in this checkout", "port")
        return JSONResponse({"port": port, "enabled": await status_board.set_enabled(target, enabled)})

    # State and log -----------------------------------------------------------

    async def api_state(request: Request) -> Response:
        return JSONResponse(controller.state())

    async def api_enabled(request: Request) -> Response:
        body = _switch_body(await read_json_body(request), ("enabled",))
        return JSONResponse(await controller.set_enabled(body["enabled"]))

    async def api_log(request: Request) -> Response:
        # Optional `boot`: a client that names another process gets the log from the beginning.
        after = _int_param(request.query_params.get("after"), "after")
        lines = controller.runner.lines_after(after, request.query_params.get("boot"))
        return JSONResponse({"boot": controller.runner.boot, "lines": [line.to_dict() for line in lines], "last_seq": controller.runner.last_seq})

    async def api_log_stream(request: Request) -> Response:
        after = _int_param(request.headers.get("last-event-id") or request.query_params.get("after"), "after")
        stream = event_stream(controller.runner, after, request.is_disconnected, boot=request.query_params.get("boot"))
        return StreamingResponse(stream, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # Catalog and options -----------------------------------------------------

    async def api_catalog(request: Request) -> Response:
        return JSONResponse(await controller.catalog_api())

    async def api_options(request: Request) -> Response:
        return JSONResponse(await get_options(request.path_params["source"], controller.stages))

    # Queue -------------------------------------------------------------------

    async def api_queue_get(request: Request) -> Response:
        return JSONResponse(controller.store.queue_doc())

    async def api_queue_put(request: Request) -> Response:
        body = await read_json_body(request)
        if "tasks" not in body:
            raise ValidationError("tasks is required", "tasks")
        return JSONResponse(await controller.store.set_tasks(body["tasks"], body.get("rev")))

    async def api_queue_import(request: Request) -> Response:
        body = await read_json_body(request)
        mode = body.get("mode", "append")
        if mode not in ("append", "replace"):
            raise ValidationError("mode must be 'append' or 'replace'", "mode")
        tasks, warnings = parse_task_file(body.get("text"))
        doc = await controller.store.import_tasks(tasks, mode)
        return JSONResponse({**doc, "warnings": warnings})

    # Runs --------------------------------------------------------------------

    async def api_run(request: Request) -> Response:
        body = await read_json_body(request)
        kind = body.get("kind")
        if kind == "queue":
            run = await controller.start_queue()
        elif kind == "task":
            run = await controller.start_task(body.get("id"), body.get("startup_first", False))
        elif kind == "niuza":
            run = await controller.start_niuza(body.get("value"), body.get("options"), body.get("startup_first"))
        else:
            raise ValidationError("kind must be 'queue', 'task' or 'niuza'", "kind")
        return JSONResponse(run)

    async def api_stop(request: Request) -> Response:
        return JSONResponse(await controller.runner.stop())

    async def api_update(request: Request) -> Response:
        body = await read_json_body(request)
        return JSONResponse(await controller.start_update(body.get("target")))

    # 牛杂 --------------------------------------------------------------------

    async def api_niuza(request: Request) -> Response:
        return JSONResponse(await controller.niuza_api())

    async def api_niuza_refresh(request: Request) -> Response:
        return JSONResponse(await controller.niuza_api(force=True))

    # Config ------------------------------------------------------------------

    async def api_config_get(request: Request) -> Response:
        return JSONResponse(controller.store.config_doc())

    async def api_config_put(request: Request) -> Response:
        body = await read_json_body(request)
        if "config" not in body:
            raise ValidationError("config is required", "config")
        return JSONResponse(await controller.store.update_config(body["config"], body.get("rev")))

    # Device ------------------------------------------------------------------

    async def api_connection_test(request: Request) -> Response:
        return JSONResponse(await controller.test_connection())

    async def api_screenshot(request: Request) -> Response:
        png = await controller.screenshot()
        return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})

    async def api_touch(request: Request) -> Response:
        return JSONResponse(await controller.touch(await read_json_body(request)))

    async def api_versions(request: Request) -> Response:
        return JSONResponse(await controller.maa.versions())

    # Errors ------------------------------------------------------------------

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
        # 500s are produced outside the guard middleware, so they get the security headers here.
        return JSONResponse({"error": f"internal error: {type(exc).__name__}"}, status_code=500, headers=SECURITY_HEADERS)

    routes = [
        Route("/", page, methods=["GET"]),
        Route("/farm", page, methods=["GET"]),
        Route("/niuza", page, methods=["GET"]),
        Route("/settings", page, methods=["GET"]),
        Route("/api/state", api_state, methods=["GET"]),
        Route("/api/instances", api_instances, methods=["GET"]),
        Route("/api/instances/enabled", api_instances_enabled, methods=["POST"]),
        Route("/api/enabled", api_enabled, methods=["POST"]),
        Route("/api/log", api_log, methods=["GET"]),
        Route("/api/log/stream", api_log_stream, methods=["GET"]),
        Route("/api/catalog", api_catalog, methods=["GET"]),
        Route("/api/options/{source}", api_options, methods=["GET"]),
        Route("/api/queue", api_queue_get, methods=["GET"]),
        Route("/api/queue", api_queue_put, methods=["PUT"]),
        Route("/api/queue/import", api_queue_import, methods=["POST"]),
        Route("/api/run", api_run, methods=["POST"]),
        Route("/api/stop", api_stop, methods=["POST"]),
        Route("/api/niuza", api_niuza, methods=["GET"]),
        Route("/api/niuza/refresh", api_niuza_refresh, methods=["POST"]),
        Route("/api/config", api_config_get, methods=["GET"]),
        Route("/api/config", api_config_put, methods=["PUT"]),
        Route("/api/connection/test", api_connection_test, methods=["POST"]),
        Route("/api/screenshot.png", api_screenshot, methods=["GET"]),
        Route("/api/touch", api_touch, methods=["POST"]),
        Route("/api/versions", api_versions, methods=["GET"]),
        Route("/api/update", api_update, methods=["POST"]),
        Mount("/static", app=StaticFiles(directory=str(PACKAGE_DIR / "static")), name="static"),
    ]
    app = Starlette(
        routes=routes,
        middleware=[Middleware(GuardMiddleware, settings=settings)],
        exception_handlers={ApiError: on_api_error, HTTPException: on_http_error, Exception: on_server_error},
        lifespan=lifespan,
        max_body_size=MAX_BODY,
    )
    app.state.controller = controller
    app.state.settings = settings
    return app

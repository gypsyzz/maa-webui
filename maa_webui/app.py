"""Starlette application: routes of DESIGN section 8, the page shell, static files and the guards."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.templating import Jinja2Templates

from . import __version__
from .constants import UI_LANGS
from .controller import Controller
from .guards import MAX_BODY, PAGE_CSP, PREFIX_HEADER, SECURITY_HEADERS, GuardMiddleware, PageFiles, path_prefix
from .links import about
from .options import get_options
from .runner import event_stream
from .settings import PACKAGE_DIR, Settings
from .store import parse_task_file
from .util import ApiError, ValidationError, read_json_body, switch_body

log = logging.getLogger("maa_webui")

PAGES = {"/": "farm", "/farm": "farm", "/battle": "battle", "/niuza": "niuza", "/settings": "settings"}


def _int_param(value: str | None, name: str) -> int:
    if value in (None, ""):
        return 0
    try:
        number = int(value)
    except ValueError:
        raise ValidationError(f"{name} must be an integer", name) from None
    return max(number, 0)


def create_app(settings: Settings | None = None) -> Starlette:
    settings = settings or Settings.from_env()
    controller = Controller(settings)
    templates = Jinja2Templates(directory=str(PACKAGE_DIR / "templates"))

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        await controller.startup()
        try:
            yield
        finally:
            await controller.shutdown()

    # Pages -------------------------------------------------------------------

    async def page(request: Request) -> Response:
        lang = request.query_params.get("lang")
        if lang not in UI_LANGS:
            lang = controller.store.config["ui"]["lang"]
        strings = (await controller.catalog.get()).i18n.get(lang, {})
        # Behind the gateway (DESIGN 12.5) every URL of the page starts with its prefix, and the name badge links back
        # to the gateway's instance selector; opened on its own port there is neither.
        prefix = path_prefix(request.headers.get(PREFIX_HEADER))
        badge = (settings.name or strings.get("selector.main", "")) if prefix else settings.name
        # `/?list`: the selector even when this is the gateway's only instance, whose `/` would lead straight back here.
        context = {"lang": lang, "theme": controller.store.config["ui"]["theme"], "initial_view": PAGES[request.url.path], "name": settings.name, "badge": badge, "prefix": prefix, "selector_url": "/?list" if prefix else None, "selector_tip": strings.get("selector.back", ""), "version": __version__}
        return templates.TemplateResponse(request, "index.html", context, headers={"Content-Security-Policy": PAGE_CSP})

    # State and log -----------------------------------------------------------

    async def api_state(request: Request) -> Response:
        return JSONResponse(controller.state())

    async def api_enabled(request: Request) -> Response:
        body = switch_body(await read_json_body(request), ("enabled",))
        return JSONResponse(await controller.set_enabled(body["enabled"]))

    async def api_setup_hint(request: Request) -> Response:
        """Dismiss the first-visit hint of 一键长草 (DESIGN 11): exactly `{"show": false}`."""
        body = await read_json_body(request)
        for name in body:
            if name != "show":
                raise ValidationError(f"unknown field {name}", name)
        if body.get("show") is not False:
            raise ValidationError("show must be false: the hint can only be dismissed", "show")
        saved = controller.end_setup_hint()
        if saved is not None:
            await saved  # in state.json before the answer, as the timer switch
        return JSONResponse(controller.state())

    async def api_log(request: Request) -> Response:
        # Optional `boot`: a client that names another process gets the log from the beginning.
        after = _int_param(request.query_params.get("after"), "after")
        lines = controller.runner.lines_after(after, request.query_params.get("boot"))
        return JSONResponse({"boot": controller.runner.boot, "lines": [line.to_dict() for line in lines], "last_seq": controller.runner.last_seq})

    async def api_log_stream(request: Request) -> Response:
        after = _int_param(request.headers.get("last-event-id") or request.query_params.get("after"), "after")
        stream = event_stream(controller.runner, after, request.is_disconnected, boot=request.query_params.get("boot"))
        return StreamingResponse(stream, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # Catalog, options and information ----------------------------------------

    async def api_catalog(request: Request) -> Response:
        return JSONResponse(await controller.catalog_api())

    async def api_options(request: Request) -> Response:
        return JSONResponse(await get_options(request.path_params["source"], controller.stages, controller.resource))

    async def api_info(request: Request) -> Response:
        return JSONResponse(controller.info(request.path_params["name"]))

    # Queue -------------------------------------------------------------------

    async def api_queue_get(request: Request) -> Response:
        return JSONResponse(controller.store.queue_doc())

    async def api_queue_put(request: Request) -> Response:
        body = await read_json_body(request)
        if "tasks" not in body:
            raise ValidationError("tasks is required", "tasks")
        doc = await controller.store.set_tasks(body["tasks"], body.get("rev"))
        # Other open pages take the new list (and with it the settings 自动战斗 shares with it, DESIGN 7.4).
        controller.runner.notify("queue", {})
        return JSONResponse(doc)

    async def api_queue_import(request: Request) -> Response:
        body = await read_json_body(request)
        mode = body.get("mode", "append")
        if mode not in ("append", "replace"):
            raise ValidationError("mode must be 'append' or 'replace'", "mode")
        tasks, warnings = parse_task_file(body.get("text"))
        doc = await controller.store.import_tasks(tasks, mode)
        controller.runner.notify("queue", {})
        return JSONResponse({**doc, "warnings": warnings})

    # Runs --------------------------------------------------------------------

    async def api_run(request: Request) -> Response:
        body = await read_json_body(request)
        kind = body.get("kind")
        if kind == "queue":
            run = await controller.start_queue()
        elif kind == "task":
            run = await controller.start_task(body.get("id"))
        elif kind == "niuza":
            run = await controller.start_niuza(body.get("value"), body.get("options"))
        else:
            raise ValidationError("kind must be 'queue', 'task' or 'niuza'", "kind")
        return JSONResponse(run)

    async def api_stop(request: Request) -> Response:
        return JSONResponse(await controller.runner.stop())

    async def api_pause(request: Request) -> Response:
        """暂停 / 继续 the running task (DESIGN 9.8): exactly `{"paused": true}` or `{"paused": false}`."""
        body = await read_json_body(request)
        for name in body:
            if name != "paused":
                raise ValidationError(f"unknown field {name}", name)
        if not isinstance(body.get("paused"), bool):
            raise ValidationError("paused must be true or false", "paused")
        return JSONResponse(controller.runner.pause() if body["paused"] else controller.runner.resume())

    async def api_update(request: Request) -> Response:
        body = await read_json_body(request)
        return JSONResponse(await controller.start_update(body.get("target")))

    # The web UI's own updates (DESIGN 13) ----------------------------------

    async def api_webui(request: Request) -> Response:
        return JSONResponse(await controller.webui_info())

    async def api_webui_check(request: Request) -> Response:
        return JSONResponse(await controller.webui_check())

    async def api_webui_update(request: Request) -> Response:
        body = await read_json_body(request)
        for name in body:
            if name != "version":
                raise ValidationError(f"unknown field {name}", name)
        return JSONResponse(await controller.webui_update(body.get("version")), status_code=202)

    async def api_about(request: Request) -> Response:
        """The links of 设置 → 关于 and of 软件更新 (DESIGN 11): this project's from the release check's repository."""
        return JSONResponse(about(settings.release_repo))

    async def api_webui_log(request: Request) -> Response:
        return JSONResponse({"text": await asyncio.to_thread(controller.selfupdate.log_text)})

    # 牛杂 --------------------------------------------------------------------

    async def api_niuza(request: Request) -> Response:
        return JSONResponse(await controller.niuza_api())

    async def api_niuza_refresh(request: Request) -> Response:
        return JSONResponse(await controller.niuza_api(force=True))

    # 抄作业 Copilot (DESIGN 7.3) ----------------------------------------------

    async def api_copilot_load(request: Request) -> Response:
        return JSONResponse(await controller.copilot_load(await read_json_body(request)))

    async def api_copilot_summary(request: Request) -> Response:
        return JSONResponse(await controller.copilot_summary(request.query_params.get("ids")))

    # Config ------------------------------------------------------------------

    async def api_config_get(request: Request) -> Response:
        return JSONResponse(controller.store.config_doc())

    async def api_config_put(request: Request) -> Response:
        body = await read_json_body(request)
        if "config" not in body:
            raise ValidationError("config is required", "config")
        return JSONResponse(await controller.update_config(body["config"], body.get("rev")))

    async def api_containers(request: Request) -> Response:
        return JSONResponse(await controller.containers())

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
        Route("/battle", page, methods=["GET"]),
        Route("/niuza", page, methods=["GET"]),
        Route("/settings", page, methods=["GET"]),
        Route("/api/state", api_state, methods=["GET"]),
        Route("/api/enabled", api_enabled, methods=["POST"]),
        Route("/api/setup-hint", api_setup_hint, methods=["POST"]),
        Route("/api/log", api_log, methods=["GET"]),
        Route("/api/log/stream", api_log_stream, methods=["GET"]),
        Route("/api/catalog", api_catalog, methods=["GET"]),
        Route("/api/options/{source}", api_options, methods=["GET"]),
        Route("/api/info/{name}", api_info, methods=["GET"]),
        Route("/api/queue", api_queue_get, methods=["GET"]),
        Route("/api/queue", api_queue_put, methods=["PUT"]),
        Route("/api/queue/import", api_queue_import, methods=["POST"]),
        Route("/api/run", api_run, methods=["POST"]),
        Route("/api/stop", api_stop, methods=["POST"]),
        Route("/api/pause", api_pause, methods=["POST"]),
        Route("/api/niuza", api_niuza, methods=["GET"]),
        Route("/api/niuza/refresh", api_niuza_refresh, methods=["POST"]),
        Route("/api/copilot/load", api_copilot_load, methods=["POST"]),
        Route("/api/copilot/summary", api_copilot_summary, methods=["GET"]),
        Route("/api/config", api_config_get, methods=["GET"]),
        Route("/api/config", api_config_put, methods=["PUT"]),
        Route("/api/containers", api_containers, methods=["GET"]),
        Route("/api/connection/test", api_connection_test, methods=["POST"]),
        Route("/api/screenshot.png", api_screenshot, methods=["GET"]),
        Route("/api/touch", api_touch, methods=["POST"]),
        Route("/api/versions", api_versions, methods=["GET"]),
        Route("/api/update", api_update, methods=["POST"]),
        Route("/api/webui", api_webui, methods=["GET"]),
        Route("/api/webui/check", api_webui_check, methods=["POST"]),
        Route("/api/webui/update", api_webui_update, methods=["POST"]),
        Route("/api/webui/log", api_webui_log, methods=["GET"]),
        Route("/api/about", api_about, methods=["GET"]),
        Mount("/static", app=PageFiles(directory=str(PACKAGE_DIR / "static")), name="static"),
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

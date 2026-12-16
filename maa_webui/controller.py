"""Wires the pieces together: starting queue / task / 牛杂 / update runs, used by the HTTP routes and the scheduler."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import render, stock
from .catalog import CatalogLoader
from .connection import Adb
from .constants import DEVICE_RUN_KINDS, WEBUI_TASK_TYPES
from .container import Cancelled, Container, ContainerError, adb_for
from .depot import Depot
from .installlock import InstallLock
from .niuza import ActivitySource, Niuza, build_task
from .resource import ResourceIndex
from .runner import Busy, Runner
from .scheduler import Scheduler
from .screenshot import Screenshots
from .settings import Settings
from .stagedrops import StageDrops
from .stages import StageSource
from .store import Store
from .synthesis import READINGS_ENV, HookUnavailable, SynthesisHook, synthesis_count, task_file
from .touch import input_words
from .updates import MaaInfo, update_argvs
from .util import ApiError, ValidationError, iso
from .weekdays import NO_TASK_ENABLED, NothingScheduled, QueuePlan, plan_queue, task_label

log = logging.getLogger("maa_webui.controller")


@dataclass
class StockPrepared:
    """What a run with 库存合成 tasks needs besides its task file (DESIGN 7.2)."""

    task_file: bytes
    runs: list[stock.StockRun] = field(default_factory=list)


class Controller:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.paths = settings.paths
        self.catalog = CatalogLoader(settings.catalog_dir)
        self.resource = ResourceIndex(settings.resource_dirs)
        self.runner = Runner(self.paths.logs_dir, ring_size=settings.ring_size, stop_timeout=settings.stop_timeout)
        # Shared with every other instance that uses the same maa-cli, MaaCore and resource (DESIGN 9.1).
        self.install_lock = InstallLock(settings.resource_dir)
        self.store = Store(self.paths, lambda task_type: self.catalog.get_sync().task_defaults(task_type))
        self.maa = MaaInfo(settings, self.resource)
        # One activity file and cache for the 牛杂 list and the Fight stage suggestions.
        self.activity = ActivitySource(settings.activity_url, self.paths.activity_json, settings.activity_ttl, settings.activity_retry)
        self.niuza = Niuza(self.activity, self.resource)
        self.synthesis = SynthesisHook(settings)
        # The depot stock (DESIGN 9.4), from maa's output; a change is announced on the event stream for the open pages.
        self.depot = Depot(self.paths.depot_json, self.resource, lambda: self.store.config["client_type"], lambda: self.runner.notify("depot", {}), lambda text: self.runner.log(text, "warn"))
        self.runner.on_child_line.append(self.depot.line)
        # The stage table's drops (DESIGN 6.4), in a folder shared with every other instance of this user; a new extract
        # fetched here is announced on the event stream, like a changed stock.
        self.stage_drops = StageDrops(settings.stage_table_urls, settings.shared_cache, on_new=lambda: self.runner.notify("stages", {}))
        self.stages = StageSource(self.catalog, self.activity, self.resource, self.maa, lambda: self.store.config["client_type"], stock=lambda: self.depot.items, stage_drops=self.stage_drops)
        self.adb = Adb(settings)
        self.screenshots = Screenshots(self.adb)
        # The device's Docker container (DESIGN 9.2); not configured without MAA_WEBUI_CONTAINER.
        self.container = Container(settings)
        self._prepare_task: asyncio.Task[None] | None = None
        # The plan requests of the 库存合成 tasks of the active run (DESIGN 7.2).
        self._handshake: stock.Handshake | None = None
        # The clock that decides the game day of a queue run (the tasks' `weekdays`); tests replace it.
        self.clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        self.scheduler = Scheduler(
            self.store,
            self.runner,
            self.start_queue,
            self.paths.state_json,
            interval=settings.scheduler_interval,
            start_update=self.start_auto_update,
            plan_queue=self.queue_plan,
            updating_elsewhere=self.install_lock.updating_elsewhere,
            stop_container=self._stop_container if self.container.configured else None,
        )
        self.store.on_config_change.append(self.scheduler.config_changed)
        self.runner.on_finished.append(self._run_finished)

    async def startup(self) -> None:
        warnings, notes = await asyncio.to_thread(self._load)
        for warning in warnings:
            self.runner.log(warning, "warn")
        for note in notes:
            self.runner.log(note)
        problems = (await self.catalog.get()).problems
        if problems:
            self.runner.log(f"catalog: {len(problems)} problem(s); see /api/catalog", "warn")
        if self.settings.start_scheduler:
            self.scheduler.start()

    def _load(self) -> tuple[list[str], list[str]]:
        for directory in (self.paths.data, self.paths.maa_config_dir, self.paths.maa_state_dir, self.paths.cache_dir, self.paths.logs_dir):
            directory.mkdir(parents=True, exist_ok=True)
        warnings = self.store.load()
        depot = self.depot.load()
        notes = self.scheduler.load_state()
        if self.scheduler.setup_hint is None:
            # Decided once: an installation that has started a run before (its maa-cli profile is rendered before every
            # run) does not get the first-visit hint (DESIGN 11).
            self.scheduler.setup_hint = not self.paths.profile_json.exists()
            self.scheduler._write_state()
        return warnings + ([depot] if depot else []), notes

    async def shutdown(self) -> None:
        await self.stage_drops.close()
        await self.scheduler.stop()
        await self.runner.shutdown()
        await self.depot.flush()
        # Last: ending a run plans the container's stop, which must reach state.json.
        await self.scheduler.flush()

    def _run_finished(self, kind: str | None, exit_code: int | None) -> None:
        self.depot.run_ended()
        if self._handshake is not None:
            with contextlib.suppress(ValueError):
                self.runner.on_child_line.remove(self._handshake.line)
            self._handshake = None
        if kind == "update":
            self.maa.invalidate()
        if kind in DEVICE_RUN_KINDS and exit_code == 0:
            self.end_setup_hint()  # a run that ended well has reached the device
        if self.container.configured and kind in DEVICE_RUN_KINDS and self.store.config["container"]["stop"]:
            self.scheduler.plan_container_stop()

    # Runs --------------------------------------------------------------------

    def _maa(self) -> str:
        found = self.settings.resolve_maa()
        if found is None:
            raise ApiError(503, f"maa-cli not found ({self.settings.maa_bin}); set MAA_WEBUI_MAA_BIN or run scripts/install.sh")
        return str(found)

    async def set_enabled(self, enabled: Any) -> dict[str, Any]:
        """POST /api/enabled, the instance's timer switch (DESIGN 12.4). Off: no timer starts a run. Runs started by hand
        and updates are not affected, and a run that is active goes on. On: nothing starts by itself."""
        if not isinstance(enabled, bool):
            raise ValidationError("enabled must be true or false", "enabled")
        if enabled != self.scheduler.enabled:
            await self.scheduler.set_enabled(enabled)
            self.runner.notify("enabled", {"enabled": enabled})
        return self.state()

    def end_setup_hint(self) -> asyncio.Future[None] | None:
        """The first-visit hint of 一键长草 goes away for good: a device has answered, or it was dismissed (DESIGN 11).
        Open pages hear it on the event stream. Returns the write of state.json (None when the hint was gone already)."""
        saved = self.scheduler.end_setup_hint()
        if saved is not None:
            self.runner.notify("setup_hint", {"show": False})
        return saved

    def _claim(self, kind: str, label: str, exclusive: bool) -> None:
        """Reserve the runner together with the installation lock: shared for a run, exclusive for an update. Raises
        Busy (this instance runs something) or InstallBusy (another instance does) without waiting."""
        if not self.runner.idle:
            raise Busy()
        held = self.install_lock.acquire(exclusive)
        try:
            self.runner.reserve(kind, label, lock=held)
        except BaseException:
            held.release()
            raise

    async def _start_maa_run(self, kind: str, label: str, config: dict[str, Any], run_doc: dict[str, Any], note: str | None = None, env: dict[str, str] | None = None, warnings: list[str] | None = None, prepared: StockPrepared | None = None) -> dict[str, Any]:
        maa = self._maa()
        self._claim(kind, label, exclusive=False)
        # The 合成数量 page readings (DESIGN 7.1) and the tasks of 库存合成 (7.2): maa-cli's user resource and its
        # profile key, for that run only.
        readings = env is not None and env.get(READINGS_ENV) == "1"
        try:
            synthesis_tasks = (prepared.task_file if prepared is not None else await asyncio.to_thread(task_file)) if readings else None
            await asyncio.to_thread(render.write_run_files, self.paths, render.render_profile(config, user_resource=readings), run_doc, synthesis_tasks)
            if prepared is not None:
                self.paths.stock_plans_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.runner.release(f"cannot write the maa-cli files: {exc}")
            raise ApiError(500, f"cannot write the maa-cli files: {exc}") from exc
        for warning in warnings or ():
            self.runner.log(warning, "warn")
        if note:
            self.runner.log(note)
        if prepared is not None:
            self._handshake = stock.Handshake(self.paths.stock_plans_dir, {run.number: run for run in prepared.runs}, lambda: self.resource.item_table_sync(config["client_type"]), lambda: self.depot.scans, lambda: self.depot.items, self.runner.log)
            self.runner.on_child_line.append(self._handshake.line)
        names = ", ".join(task_label(task) for task in run_doc["tasks"])
        self.runner.log(f"run ({kind}): {names}")
        argv, env = render.run_argv(maa), env or self.settings.child_env()
        if self.container.configured:
            self.scheduler.cancel_container_stop()
            if self.store.config["container"]["start"]:
                # Started and waited for in the background: the request (or the timer's tick) returns at once, the run
                # shows as starting, and a stop or a forced timer cancels the wait.
                self._prepare_task = asyncio.create_task(self._prepare_and_launch(config, argv, env))
                return self.runner.run_obj()
        await self.runner.launch(argv, env=env, cwd=self.paths.data)
        return self.runner.run_obj()

    async def _prepare_and_launch(self, config: dict[str, Any], argv: list[str], env: dict[str, str]) -> None:
        """Start the device's container and wait for Android (DESIGN 9.2), then maa. The installation lock is already
        held, so another instance's update has been refused or deferred before the container was touched."""
        address = config["connection"]["address"].strip()
        try:
            await self.container.prepare(adb_for(config, self.settings.adb_bin), address, self.runner.log, cancel=self.runner.stop_event)
        except Cancelled:
            self.runner.release("run stopped while waiting for the device's container; maa was not started", "warn")
            return
        except ContainerError as exc:
            self.runner.release(f"container: {exc}; maa was not started")
            return
        except Exception as exc:
            log.exception("container start failed")
            self.runner.release(f"container: unexpected error: {exc}; maa was not started")
            return
        await self.runner.launch(argv, env=env, cwd=self.paths.data)

    async def _stop_container(self) -> bool:
        """The scheduler's planned stop: not while a run that uses the device is active (it may have started meanwhile)."""
        config = self.store.config
        return await self.container.stop(adb_for(config, self.settings.adb_bin), config["connection"]["address"].strip(), wanted=lambda: self.runner.idle or self.runner.kind not in DEVICE_RUN_KINDS)

    async def _weekly_types(self) -> frozenset[str]:
        """Task types with a weekly schedule. Without a catalog no task is skipped."""
        try:
            return (await self.catalog.get()).weekly_types()
        except Exception:
            log.exception("cannot load the catalog; no task is skipped by its weekdays")
            return frozenset()

    async def queue_plan(self) -> QueuePlan:
        """Which enabled tasks a queue run starting now would run (game day of the client type, DESIGN section 5)."""
        return plan_queue(self.store.tasks, self.store.config["client_type"], self.clock(), await self._weekly_types())

    async def start_queue(self, trigger: str = "api", restart_game: bool = False) -> dict[str, Any]:
        """A queue run. `restart_game`: the scheduler's forced start (`timers.force`), which closes the game first."""
        config = self.store.config
        # The game day is taken once, here: a run that goes on past 04:00 keeps the tasks it started with.
        plan = plan_queue(self.store.tasks, config["client_type"], self.clock(), await self._weekly_types())
        if not plan.run and not plan.skipped:
            raise ApiError(400, NO_TASK_ENABLED)
        if not plan.run:
            raise NothingScheduled(plan)
        tasks, env, prepared, warnings = await self._prepare_stock(plan.run, config, single=False)
        if not tasks:
            raise ApiError(400, f"nothing left to run: {'; '.join(warnings)}")
        runs: list[stock.StockRun] = []
        run_doc = render.render_queue(config, tasks, (await self.catalog.get()).fields_by_type(), restart_game=restart_game, runs=runs)
        if prepared is not None:
            env.update(await self._stock_env(env, runs, single=False))
            prepared.runs = runs
        label = ", ".join(task_label(task) for task in tasks)
        return await self._start_maa_run("queue", label, config, run_doc, plan.skipped_line(), env if prepared is not None else None, warnings, prepared)

    async def start_task(self, task_id: Any) -> dict[str, Any]:
        if not isinstance(task_id, str) or not task_id:
            raise ValidationError("id is required", "id")
        task = self.store.find_task(task_id)
        if task is None:
            raise ApiError(404, f"no task with id {task_id!r}", "id")
        config = self.store.config
        tasks, env, prepared, warnings = await self._prepare_stock([task], config, single=True)
        runs: list[stock.StockRun] = []
        run_doc = render.render_single(config, task, (await self.catalog.get()).fields_by_type(), runs=runs)
        if prepared is not None:
            env.update(await self._stock_env(env, runs, single=True))
            prepared.runs = runs
        return await self._start_maa_run("task", task_label(task), config, run_doc, None, env if prepared is not None else None, warnings, prepared)

    async def _prepare_stock(self, tasks: list[dict[str, Any]], config: dict[str, Any], single: bool) -> tuple[list[dict[str, Any]], dict[str, str], StockPrepared | None, list[str]]:
        """The tasks that run, the child environment, what 库存合成 needs (None without such a task) and warning lines.
        A queue run leaves out a 库存合成 task without a usable box, and all of them when the hook cannot be used, each
        with a line; a single run of one is refused instead (400, with the field or the reason)."""
        env = self.settings.child_env()
        ours = [task for task in tasks if task["type"] == stock.TASK_TYPE]
        if not ours:
            return tasks, env, None, []
        warnings: list[str] = []
        usable = []
        for task in ours:
            problem = stock.selection_error(task.get("params"))
            if problem is None:
                usable.append(task)
            elif single:
                raise ApiError(400, f"库存合成 ({stock.task_name(task)}): {problem[0]}", problem[1])
            else:
                warnings.append(f"库存合成 ({stock.task_name(task)}): {problem[0]}; left out of this run")
        reason = None
        if usable:
            try:
                await self.synthesis.check_stock()
            except HookUnavailable as exc:
                reason = exc.reason
        if reason is not None:
            if single:
                raise ApiError(400, f"库存合成 (stock crafting) is not available: {reason}", "type")
            warnings.append(f"库存合成 is not available ({reason}); left out of this run: {', '.join(stock.task_name(task) for task in usable)}")
            usable = []
        left_out = {id(task) for task in ours} - {id(task) for task in usable}
        kept = [task for task in tasks if id(task) not in left_out]
        if not usable:
            return kept, env, None, warnings
        table = await asyncio.to_thread(self.resource.item_table_sync, config["client_type"])
        planned: list[tuple[str, int]] = []
        for task in usable:
            groups, _ = stock.selection(task.get("params"))
            planned.extend(item for item in stock.wants(groups, table) if item not in planned)
        base = await asyncio.to_thread(task_file)
        return kept, env, StockPrepared(stock.task_file(base, planned, table)), warnings

    async def _stock_env(self, env: dict[str, str], runs: list[stock.StockRun], single: bool) -> dict[str, str]:
        try:
            return await self.synthesis.stock_env(env, self.paths.stock_plans_dir, [run.number for run in runs])
        except HookUnavailable as exc:
            raise ApiError(400, f"库存合成 (stock crafting) is not available: {exc.reason}", "type" if single else None) from exc

    async def start_niuza(self, value: Any, options: Any) -> dict[str, Any]:
        if not isinstance(value, str) or not value:
            raise ValidationError("value is required", "value")
        config = self.store.config
        if options is None:
            options = config["niuza"]["options"].get(value, {})
        if not isinstance(options, dict):
            raise ValidationError("options must be an object", "options")
        if not self.runner.idle:
            raise ApiError(409, "a run is already active")
        catalog = await self.catalog.get()
        cli_types, _ = await self.maa.cli_types()
        listing = await self.niuza.entries(catalog, config["client_type"], cli_types)
        entry = next((item for item in listing["entries"] if item["value"] == value), None)
        if entry is None:
            raise ApiError(404, f"unknown 牛杂 entry {value!r}", "value")
        if not entry["usable"]:
            raise ApiError(400, f"{value} cannot run: {entry['reason']}", "value")
        task = build_task(entry, options, config["client_type"], catalog)
        # 合成数量 above 0: the same task, plus the preloaded hook for this run only; refused when it cannot be used.
        env = self.settings.child_env()
        note = None
        count = synthesis_count(options) if entry["build"] == "material_synthesis" else 0
        if count > 0:
            env.update(await self.synthesis.run_env(count, env))
            how = "in batches read back from the page" if env.get(READINGS_ENV) == "1" else "one unit at a time (this maa-cli cannot load the page readings)"
            note = f"number to craft: {count}, {how} ({self.synthesis.hook_path.name} preloaded)"
        config = (await self.store.update_config({"niuza": {"selected": value, "options": {value: options}}}, check_rev=False))["config"]
        # Only `build: task` entries carry user params of a task type; the other builds are fixed Custom tasks.
        fields = catalog.fields_by_type() if entry["build"] == "task" else None
        run_doc = render.render_single(config, task, fields)
        return await self._start_maa_run("niuza", value, config, run_doc, note, env)

    async def start_update(self, target: Any, automatic: bool = False) -> dict[str, Any]:
        """A run of kind `update`: the target's commands in order (DESIGN section 9)."""
        argvs = update_argvs(self._maa(), target)
        self._claim("update", "auto" if automatic else str(target), exclusive=True)
        if automatic:
            self.runner.log(f"automatic update: {' then '.join(' '.join(['maa', *argv[1:]]) for argv in argvs)}")
        self.paths.maa_config_dir.mkdir(parents=True, exist_ok=True)
        await self.runner.launch(argvs[0], env=self.settings.child_env(), cwd=self.paths.data, then=argvs[1:])
        return self.runner.run_obj()

    async def start_auto_update(self) -> dict[str, Any]:
        """The scheduler's automatic update (DESIGN section 10): maa-cli, then MaaCore and the resource."""
        return await self.start_update("all", automatic=True)

    # State -------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        # Whether a container is configured, never its name (it comes from local.env only).
        container = {"configured": self.container.configured, "stop_at": iso(self.scheduler.container_stop_at) if self.container.configured else None}
        return {"boot": self.runner.boot, "run": self.runner.run_obj(), "next_timer": self.scheduler.next_timer(), "next_update": self.scheduler.next_update(), "container": container, "touch": self.settings.touch, "enabled": self.scheduler.enabled, "setup_hint": self.scheduler.setup_hint is True}

    async def test_connection(self) -> dict[str, Any]:
        result = await self.adb.test(self.store.config)
        if result["ok"] and (saved := self.end_setup_hint()) is not None:
            await saved
        if not result["ok"] and (note := await self.container.not_running_note()):
            result["steps"].append({"name": "container", "ok": False, "detail": note})
        return result

    async def touch(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/touch (DESIGN 9.3): a tap, a swipe or the back key, never while a task or the container's start or stop runs."""
        if not self.settings.touch:
            raise ApiError(403, "touch input is off; set MAA_WEBUI_TOUCH=1 in local.env to allow it")
        if not self.runner.idle and self.runner.kind != "update":
            raise ApiError(409, "a task is running; touch input is possible again when it has ended")
        if self.container.lock.locked():
            raise ApiError(409, "the device's container is being started or stopped")
        words = input_words(body, self.screenshots.size)
        try:
            await self.screenshots.input(self.store.config, words)
        except ApiError as exc:
            note = await self.container.not_running_note() if exc.status == 503 else None
            if note:
                raise ApiError(503, note) from exc
            raise
        return {"ok": True}

    async def screenshot(self) -> bytes:
        try:
            return await self.screenshots.capture(self.store.config)
        except ApiError as exc:
            note = await self.container.not_running_note() if exc.status == 503 else None
            if note:
                # The page shows a black screen with a short text for it instead of the message.
                raise ApiError(503, note, code="container_off") from exc
            raise

    async def catalog_api(self) -> dict[str, Any]:
        catalog = await self.catalog.get()
        cli_types, _ = await self.maa.cli_types()
        # The web UI's own types count as known when maa-cli knows the types they are rendered into (DESIGN 7.2).
        own = [task_type for task_type, needs in WEBUI_TASK_TYPES.items() if all(need in cli_types for need in needs)]
        return {**catalog.to_api(), "cli_types": cli_types + own}

    async def niuza_api(self, force: bool = False) -> dict[str, Any]:
        catalog = await self.catalog.get()
        cli_types, _ = await self.maa.cli_types()
        return await self.niuza.entries(catalog, self.store.config["client_type"], cli_types, force=force)

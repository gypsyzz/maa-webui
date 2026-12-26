"""Wires the pieces together: starting queue / task / 牛杂 / update runs, used by the HTTP routes and the scheduler."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from . import __version__, devices, permits, render, stock
from .baseplan import BasePlans
from .catalog import CatalogLoader
from .connection import Adb, check_command_words
from .constants import COPILOT_TYPES, DEVICE_RUN_KINDS, INFO_SOURCES, SELECTED_KEYS, WEBUI_TASK_TYPES
from .container import Cancelled, Container, ContainerError, adb_for
from .copilot import CopilotError, Copilots, job_id, jobs_of, referenced_ids, task_params
from .depot import Depot
from .installlock import InstallBusy, InstallLock
from .niuza import ActivitySource, Niuza, build_task
from .release import ReleaseCheck
from .resource import ResourceIndex
from .runner import Busy, Runner
from .scheduler import Scheduler
from .screenshot import Screenshots
from .selfupdate import SelfUpdate
from .settings import Settings, resolve_executable
from .stagedrops import StageDrops
from .stages import StageSource
from .store import Store, merge_config, shared_task
from .synthesis import READINGS_ENV, HookUnavailable, SynthesisHook, synthesis_count, task_file
from .touch import input_words
from .updates import MaaInfo, update_argvs
from .util import ApiError, ValidationError, atomic_write_json, iso
from .waydroid import Waydroid, WaydroidError, off_text
from .weekdays import NO_TASK_ENABLED, NothingScheduled, QueuePlan, plan_queue, task_label

log = logging.getLogger("maa_webui.controller")

STARTING = "Waydroid is being started or stopped"
# GET /api/containers: one answer of docker is shared for this many seconds.
CONTAINERS_TTL = 3.0
# Why docker could not list the containers (devices.docker_problem), for an error message.
DOCKER_PROBLEMS = {"missing": "docker not found (MAA_WEBUI_DOCKER_BIN)", "denied": "no permission to use docker", "daemon": "docker is not running", "failed": "the container list could not be read"}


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
        self.runner = Runner(self.paths.logs_dir, ring_size=settings.ring_size, stop_timeout=settings.stop_timeout, pause_limit=settings.pause_limit)
        # Shared with every other instance that uses the same maa-cli, MaaCore and resource (DESIGN 9.1).
        self.install_lock = InstallLock(settings.resource_dir)
        self.store = Store(self.paths, lambda task_type: self.catalog.get_sync().task_defaults(task_type), lambda: self.catalog.get_sync().shared_entries())
        self.maa = MaaInfo(settings, self.resource)
        # One activity file and cache for the 牛杂 list and the Fight stage suggestions.
        self.activity = ActivitySource(settings.activity_url, self.paths.activity_json, settings.activity_ttl, settings.activity_retry)
        self.niuza = Niuza(self.activity, self.resource)
        # 抄作业 Copilot (DESIGN 7.3): the 作业 files and prts.plus.
        self.copilots = Copilots(self.paths.copilot_dir, settings.copilot_url, settings.resource_dirs, self.resource.paradox_names_sync)
        self.synthesis = SynthesisHook(settings)
        # The depot stock (DESIGN 9.4), from maa's output; a change is announced on the event stream for the open pages.
        self.depot = Depot(self.paths.depot_json, self.resource, lambda: self.store.config["client_type"], lambda: self.runner.notify("depot", {}), lambda text: self.runner.log(text, "warn"))
        self.runner.on_child_line.append(self.depot.line)
        # The next base plan after a completed base shift (DESIGN 9.6); open pages hear of the changed queue.
        self.base_plans = BasePlans(self.store, self.paths.maa_config_dir, self.runner.log, lambda: self.runner.notify("queue", {}))
        self.runner.on_child_line.append(self.base_plans.line)
        # The recruitment permits a Recruit task reads (DESIGN 9.7), from MaaCore's own log; open pages hear the number.
        self.permits = permits.Permits(self.paths.permits_json, self.paths.maacore_log, lambda doc: self.runner.notify("permits", doc), lambda text: self.runner.log(text, "warn"))
        self.runner.on_child_line.append(self.permits.line)
        # The stage table's drops (DESIGN 6.4), in a folder shared with every other instance of this user; a new extract
        # fetched here is announced on the event stream, like a changed stock.
        self.stage_drops = StageDrops(settings.stage_table_urls, settings.shared_cache, on_new=lambda: self.runner.notify("stages", {}))
        self.stages = StageSource(self.catalog, self.activity, self.resource, self.maa, lambda: self.store.config["client_type"], stock=lambda: self.depot.items, stage_drops=self.stage_drops)
        self.adb = Adb(settings)
        self.screenshots = Screenshots(self.adb)
        # The device's Docker container (DESIGN 9.2): the one chosen under 设置 → 容器, else MAA_WEBUI_CONTAINER, else none.
        self.container = Container(settings)
        # The last answer of GET /api/containers: (when, (containers, problem)).
        self._containers: tuple[float, tuple[list[devices.ContainerInfo], str | None]] | None = None
        self._containers_lock = asyncio.Lock()
        # Waydroid, with the connection preset Waydroid (DESIGN 9.5).
        self.waydroid = Waydroid(settings)
        # The web UI's own releases and its update (DESIGN 13): one answer shared by every instance of the user.
        self.release = ReleaseCheck(settings.release_url, settings.release_repo, settings.shared_cache)
        self.selfupdate = SelfUpdate(settings, self.release, self.install_lock, self.runner.log)
        self._prepare_task: asyncio.Task[None] | None = None
        # The device the active or last run used, and whether 任务完成后: 退出容器 stops it when that run ends by itself.
        self._run_device: str | None = None
        self._run_exit = False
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
            stop_container=self._stop_container,
            check_release=self.check_release,
            on_tick=self._on_tick,
        )
        self.store.on_config_change.append(self.scheduler.config_changed)
        self.store.on_config_change.append(self._config_changed)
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
        # What the pages are told of later is what has changed since now.
        await asyncio.to_thread(self.release.poll)
        await asyncio.to_thread(self.maa.installation_changed)
        if self.settings.start_scheduler:
            self.scheduler.start()

    def _load(self) -> tuple[list[str], list[str]]:
        for directory in (self.paths.data, self.paths.maa_config_dir, self.paths.maa_state_dir, self.paths.cache_dir, self.paths.logs_dir):
            directory.mkdir(parents=True, exist_ok=True)
        warnings = self.store.load()
        self.container.follow(self.store.config)
        depot = self.depot.load()
        permit = self.permits.load()
        notes = self.scheduler.load_state()
        if self.scheduler.setup_hint is None:
            # Decided once: an installation that has started a run before (its maa-cli profile is rendered before every
            # run) does not get the first-visit hint (DESIGN 11).
            self.scheduler.setup_hint = not self.paths.profile_json.exists()
            self.scheduler._write_state()
        return warnings + [warning for warning in (depot, permit) if warning], notes

    async def shutdown(self) -> None:
        await self.stage_drops.close()
        await self.scheduler.stop()
        await self.runner.shutdown()
        await self.depot.flush()
        await self.base_plans.flush()
        await self.permits.flush()
        # Last: ending a run plans the container's stop, which must reach state.json.
        await self.scheduler.flush()

    def _run_finished(self, kind: str | None, exit_code: int | None) -> None:
        self.depot.run_ended()
        self.base_plans.run_ended()
        self.permits.run_ended()
        if self._handshake is not None:
            with contextlib.suppress(ValueError):
                self.runner.on_child_line.remove(self._handshake.line)
            self._handshake = None
        if kind == "update":
            # New versions: open pages load them again (another instance's update is seen by the scheduler's tick).
            self.maa.installation_changed()
            self.maa.invalidate()
            self.runner.notify("versions", {})
        if kind in DEVICE_RUN_KINDS and exit_code == 0:
            self.end_setup_hint()  # a run that ended well has reached the device
        if kind not in DEVICE_RUN_KINDS:
            return
        device, run_exit, self._run_exit = self._run_device, self._run_exit, False
        if run_exit and device is not None and exit_code is not None and not self.runner.stopped:
            # 任务完成后: 退出容器 (DESIGN 9.5): maa ended by itself, whatever its exit code; never after 停止, a forced
            # timer or a run whose maa never started. Instead of the delayed stop of `container.stop`, not besides it.
            self.scheduler.plan_container_stop(device)
        elif device == "container" and self.store.config["container"]["stop"]:
            self.scheduler.plan_container_stop()

    def device(self, config: dict[str, Any]) -> str | None:
        """The device the web UI starts and stops (DESIGN 9.5): Waydroid with the preset Waydroid, else the container when
        there is one (9.2; with the preset Waydroid a container is left alone), else none."""
        if config["connection"]["preset"] == "Waydroid":
            return "waydroid"
        return "container" if self.container.configured else None

    async def address(self, config: dict[str, Any]) -> str:
        """The address the app talks to the device on: the one in the settings as it is; with the preset Waydroid
        an empty one means `<IP>:5555` from `waydroid status`."""
        stored = config["connection"]["address"].strip()
        return await self.waydroid.address(stored) if self.device(config) == "waydroid" else stored

    async def off_note(self, config: dict[str, Any]) -> str | None:
        """Why the device cannot answer when the container or Waydroid is off; None when that is not the reason."""
        device = self.device(config)
        if device == "waydroid":
            return await self.waydroid.not_running_note()
        return await self.container.not_running_note() if device == "container" else None

    # The container setting (DESIGN 9.2) ------------------------------------------

    def _list_containers(self) -> tuple[list[devices.ContainerInfo], str | None]:
        """The Android containers docker finds (blocking: run it in a thread), with this instance's docker."""
        found = devices.list_containers(devices.Tools(), docker=self.settings.docker_bin)
        self._containers = (time.monotonic(), found)
        return found

    async def containers(self) -> dict[str, Any]:
        """GET /api/containers: the containers 设置 → 容器 offers, the one in effect and why docker could not be asked."""
        async with self._containers_lock:
            if self._containers is None or time.monotonic() - self._containers[0] >= CONTAINERS_TTL:
                await asyncio.to_thread(self._list_containers)
            assert self._containers is not None
            found, problem = self._containers[1]
        return {"current": self.container.name, "containers": [{"name": item.name, "running": item.running, "address": item.address} for item in found], "problem": problem}

    def _container_change_allowed(self) -> None:
        if not self.runner.idle:
            raise ApiError(409, "the container cannot be changed while a run is active", "container.name")
        if self.container.lock.locked():
            raise ApiError(409, "the container cannot be changed while it is being started or stopped", "container.name")

    async def update_config(self, partial: Any, rev: Any) -> dict[str, Any]:
        """PUT /api/config. A change of `container.name` is refused during a run or a start or stop of the container, and a
        new name must be one of the Android containers docker finds now; a config that leaves the name as it is never
        asks docker. A stale or missing `rev` is the store's answer, as before."""
        current = self.store.config
        if isinstance(rev, str) and rev == self.store.config_rev:
            name = merge_config(current, partial)["container"]["name"]
            if name != current["container"]["name"]:
                self._container_change_allowed()
                if name:
                    found, problem = await asyncio.to_thread(self._list_containers)
                    if problem is not None:
                        raise ValidationError(f"the container cannot be checked: {DOCKER_PROBLEMS.get(problem, problem)}", "container.name")
                    if name not in {item.name for item in found}:
                        raise ValidationError("not one of the Android containers on this machine (an image named redroid, or port 5555/tcp published)", "container.name")
                    self._container_change_allowed()  # again: asking docker took a moment
        return await self.store.update_config(partial, rev)

    async def _config_changed(self, old: dict[str, Any], new: dict[str, Any]) -> None:
        """Store hook: a changed container setting applies at once, without a restart. A planned stop of the container
        is dropped (it was planned for the one before); the log says what changed, never the name."""
        if old["container"]["name"] == new["container"]["name"]:
            return
        self.container.follow(new)
        if self.scheduler.container_stop_exit in (None, "container"):
            self.scheduler.cancel_container_stop("the container setting was changed")
        chosen = new["container"]["name"]
        now = "the default of local.env (MAA_WEBUI_CONTAINER)" if chosen is None else "no container" if not chosen else "a container from the list"
        self.runner.log(f"container: the container setting was changed; now {now}")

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
        try:
            held = self.install_lock.acquire(exclusive)
        except InstallBusy:
            if self.selfupdate.running():
                raise ApiError(409, "the web UI is being updated; start again when it has finished") from None
            raise
        try:
            self.runner.reserve(kind, label, lock=held)
        except BaseException:
            held.release()
            raise

    async def _start_maa_run(
        self, kind: str, label: str, config: dict[str, Any], run_doc: dict[str, Any], note: str | None = None, env: dict[str, str] | None = None, warnings: list[str] | None = None, prepared: StockPrepared | None = None, infrast: list[tuple[str, dict[str, Any]]] | None = None
    ) -> dict[str, Any]:
        maa = self._maa()
        # What is stored may be older than the check at saving, or written by hand.
        check_command_words(config["connection"])
        # maa-cli's user resource and its profile key, for that run only: the longer waits for the game's server (DESIGN
        # 5) in every run, the reading of the recruitment permits (9.7) in a queue run or 单次运行 with a Recruit task, and
        # the hook's tasks, the 合成数量 page readings (7.1) and 库存合成's (7.2), in a run with the hook.
        readings = env is not None and env.get(READINGS_ENV) == "1"
        loads = readings or await self.synthesis.loads_user_resource()
        recruit = kind in permits.RUN_KINDS and any(task.get("type") == permits.TASK_TYPE for task in run_doc["tasks"])
        self._claim(kind, label, exclusive=False)
        device = self._run_device = self.device(config)
        self._run_exit = kind == "queue" and config["post_action"] == "exit_container" and device is not None
        # Read while the installation lock is held, so no update changes the resource meanwhile.
        waits = await self._generated(self.resource.waits_sync, config["client_type"], "the longer waits for the game's server") if loads else None
        permit_tasks = await self._generated(self.resource.permits_sync, config["client_type"], "the reading of the recruitment permits") if loads and recruit else None
        user_resource = readings or waits is not None or permit_tasks is not None
        try:
            synthesis_tasks = (prepared.task_file if prepared is not None else await asyncio.to_thread(task_file)) if readings else None
            await asyncio.to_thread(render.write_run_files, self.paths, render.render_profile(config, user_resource=user_resource), run_doc, synthesis_tasks, waits, permit_tasks)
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
        self.base_plans.run_started(infrast or [])
        self.permits.run_started(permit_tasks is not None)
        names = ", ".join(task_label(task) for task in run_doc["tasks"])
        self.runner.log(f"run ({kind}): {names}")
        argv, env = render.run_argv(maa), env or self.settings.child_env()
        if device is not None:
            self.scheduler.cancel_container_stop()
        if device == "waydroid" or (device == "container" and config["container"]["start"]):
            # Started and waited for in the background: the request (or the timer's tick) returns at once, the run
            # shows as starting, and a stop or a forced timer cancels the wait.
            self._prepare_task = asyncio.create_task(self._prepare_and_launch(device, config, argv, env, user_resource))
            return self.runner.run_obj()
        await self.runner.launch(argv, env=env, cwd=self.paths.data)
        return self.runner.run_obj()

    async def _generated(self, build: Callable[[str], bytes | None], client_type: str, what: str) -> bytes | None:
        """A task file generated from the installed resource (the longer waits, DESIGN 5; the reading of the recruitment
        permits, 9.7); None on any problem, and the run starts without it."""
        try:
            return await asyncio.to_thread(build, client_type)
        except Exception:
            log.exception("cannot generate %s; the run starts without it", what)
            return None

    async def _prepare_and_launch(self, device: str, config: dict[str, Any], argv: list[str], env: dict[str, str], user_resource: bool) -> None:
        """Start the device's container (DESIGN 9.2) or Waydroid (9.5) and wait for Android, then maa. The installation
        lock is already held, so another instance's update has been refused or deferred before the device was touched.
        Waydroid's address is known only now: the profile is written again with it."""
        adb = adb_for(config, self.settings.adb_bin)
        what = "Waydroid" if device == "waydroid" else "the device's container"
        try:
            if device == "waydroid":
                address = await self.waydroid.prepare(adb, config["connection"]["address"].strip(), self.runner.log, cancel=self.runner.stop_event)
                await asyncio.to_thread(atomic_write_json, self.paths.profile_json, render.render_profile(config, user_resource=user_resource, address=address))
            else:
                await self.container.prepare(adb, config["connection"]["address"].strip(), self.runner.log, cancel=self.runner.stop_event)
        except Cancelled:
            self.runner.release(f"run stopped while waiting for {what}; maa was not started", "warn")
            return
        except (ContainerError, WaydroidError) as exc:
            self.runner.release(f"{device}: {exc}; maa was not started")
            return
        except Exception as exc:
            log.exception("%s start failed", device)
            self.runner.release(f"{device}: unexpected error: {exc}; maa was not started")
            return
        await self.runner.launch(argv, env=env, cwd=self.paths.data)

    async def _stop_container(self, exit_device: str | None = None) -> str | None:
        """The scheduler's planned stop: the container after the delay of `container.stop`, or the device of 任务完成后:
        退出容器 at once (DESIGN 9.5). Not while a run that uses the device is active (it may have started meanwhile):
        None then. Returns what was done."""
        config = self.store.config
        adb = adb_for(config, self.settings.adb_bin)

        def wanted() -> bool:
            return self.runner.idle or self.runner.kind not in DEVICE_RUN_KINDS

        if exit_device == "waydroid":
            return await self.waydroid.stop(adb, config["connection"]["address"].strip(), wanted=wanted)
        if not self.container.configured:
            raise ContainerError("no container is chosen")
        return "stopped (adb disconnect, docker stop)" if await self.container.stop(adb, config["connection"]["address"].strip(), wanted=wanted) else None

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
        await self.base_plans.flush()  # the plan a run that has just ended moved to
        config = self.store.config
        # The game day is taken once, here: a run that goes on past 04:00 keeps the tasks it started with.
        plan = plan_queue(self.store.tasks, config["client_type"], self.clock(), await self._weekly_types())
        if not plan.run and not plan.skipped:
            raise ApiError(400, NO_TASK_ENABLED)
        if not plan.run:
            raise NothingScheduled(plan)
        tasks, env, prepared, warnings = await self._prepare_stock(plan.run, config, single=False)
        # A 自定任务 without a task name runs nothing: the renderer leaves it out, and its note is one warning line (section 5).
        empty = [note for task in tasks if (note := render.left_out_note(task))]
        if len(empty) == len(tasks):
            raise ApiError(400, f"nothing left to run: {'; '.join(warnings + empty)}")
        # 任务完成后: 退出容器 stops the device instead of closing the game; without one it closes the game (DESIGN 5).
        device_stops = self.device(config) is not None
        if config["post_action"] == "exit_container" and not device_stops:
            warnings = [*warnings, "任务完成后: 退出容器: there is no container to stop (none is chosen under Settings → Container, and the preset is not Waydroid); the game is closed instead"]
        runs: list[stock.StockRun] = []
        infrast: list[tuple[str, dict[str, Any]]] = []
        run_doc = render.render_queue(config, tasks, (await self.catalog.get()).fields_by_type(), restart_game=restart_game, runs=runs, device_stops=device_stops, infrast=infrast)
        if prepared is not None:
            env.update(await self._stock_env(env, runs, single=False))
            prepared.runs = runs
        label = ", ".join(task_label(task) for task in tasks if render.nothing_to_do(task) is None)
        return await self._start_maa_run("queue", label, config, run_doc, plan.skipped_line(), env if prepared is not None else None, [*warnings, *empty], prepared, infrast)

    async def start_task(self, task_id: Any) -> dict[str, Any]:
        if not isinstance(task_id, str) or not task_id:
            raise ValidationError("id is required", "id")
        await self.base_plans.flush()
        task = self.store.find_task(task_id)
        if task is None:
            raise ApiError(404, f"no task with id {task_id!r}", "id")
        config = self.store.config
        if (why := render.nothing_to_do(task)) is not None:
            raise ApiError(400, f"{render.task_name(task)}: {why}, nothing to run", "params.task_names")
        tasks, env, prepared, warnings = await self._prepare_stock([task], config, single=True)
        runs: list[stock.StockRun] = []
        infrast: list[tuple[str, dict[str, Any]]] = []
        run_doc = render.render_single(config, task, (await self.catalog.get()).fields_by_type(), runs=runs, infrast=infrast)
        if prepared is not None:
            env.update(await self._stock_env(env, runs, single=True))
            prepared.runs = runs
        return await self._start_maa_run("task", task_label(task), config, run_doc, None, env if prepared is not None else None, warnings, prepared, infrast)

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
        if entry["build"] == "copilot":
            return await self._start_copilot(entry, options)
        # An entry that shares the list's task (自动肉鸽, DESIGN 7.4) runs that task as 单次运行 does, from its stored
        # params: the one place they are kept while the list has such a task.
        shared = shared_task(self.store.tasks, entry["task_type"]) if entry.get("shared_with_list") else None
        if shared is not None:
            return await self.start_task(shared["id"])
        task = build_task(entry, options, config["client_type"], catalog)
        # 合成数量 above 0: the same task, plus the preloaded hook for this run only; refused when it cannot be used.
        env = self.settings.child_env()
        note = None
        count = synthesis_count(options) if entry["build"] == "material_synthesis" else 0
        if count > 0:
            env.update(await self.synthesis.run_env(count, env))
            how = "in batches read back from the page" if env.get(READINGS_ENV) == "1" else "one unit at a time (this maa-cli cannot load the page readings)"
            note = f"number to craft: {count}, {how} ({self.synthesis.hook_path.name} preloaded)"
        config = (await self.store.update_config({"niuza": {SELECTED_KEYS[entry["page"]]: value, "options": {value: options}}}, check_rev=False))["config"]
        # Only `build: task` entries carry user params of a task type; the other builds are fixed Custom tasks.
        fields = catalog.fields_by_type() if entry["build"] == "task" else None
        run_doc = render.render_single(config, task, fields)
        return await self._start_maa_run("niuza", value, config, run_doc, note, env)

    async def _start_copilot(self, entry: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
        """A 抄作业 entry (DESIGN 7.3): its 作业 files (a missing one downloaded again), then the task of its type. The
        options are saved first, as for every entry, so a refused run keeps what the page had."""
        task_type = entry["task_type"]
        value = entry["value"]
        config = (await self.store.update_config({"niuza": {SELECTED_KEYS[entry["page"]]: value, "options": {value: options}}}, check_rev=False))["config"]
        jobs = jobs_of(options, task_type)
        try:
            files = await self.copilots.files(task_type, [row["id"] for row in jobs])
        except CopilotError as exc:
            raise exc.at("options.jobs") from None
        task = {"type": task_type, "params": task_params(task_type, options, entry.get("fields", []), files)}
        return await self._start_maa_run("niuza", value, config, render.render_single(config, task, None))

    async def _copilot_entry(self, value: Any) -> dict[str, Any]:
        entry = (await self.catalog.get()).entry(value) if isinstance(value, str) else None
        if entry is None or entry["build"] != "copilot":
            raise ValidationError(f"entry must be one of the 抄作业 entries ({', '.join(COPILOT_TYPES)})", "entry")
        return entry

    async def copilot_load(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/copilot/load (DESIGN 7.3): `{"entry", "code"}`, exactly. The 作业 of the code are downloaded and
        kept; the answer has the entry's new rows and what the page shows of each. The folder is pruned afterwards."""
        for name in body:
            if name not in ("entry", "code"):
                raise ValidationError(f"unknown field {name}", name)
        entry = await self._copilot_entry(body.get("entry"))
        result = await self.copilots.load(entry["task_type"], body.get("code"))
        keep = referenced_ids(self.store.config["niuza"]["options"], self.store.tasks) | {int(item) for item in result["items"]}
        await asyncio.to_thread(self.copilots.prune, keep)
        return result

    async def copilot_summary(self, text: str | None) -> dict[str, Any]:
        """GET /api/copilot/summary?ids=1,2: what the page shows of stored 作业; null for one that is not stored."""
        parts = (text or "").split(",") if text else []
        numbers = []
        for part in parts:
            number = int(part) if part.isascii() and part.isdigit() and len(part) <= 10 else None
            if number is None or job_id(number) is None:
                raise ValidationError("ids must be 作业 numbers separated by commas", "ids")
            numbers.append(number)
        if not numbers or len(numbers) > 50:
            raise ValidationError("ids must name 1 to 50 作业", "ids")
        return await asyncio.to_thread(self.copilots.summaries, list(dict.fromkeys(numbers)))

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

    # The web UI's own updates (DESIGN 13) ------------------------------------------

    async def check_release(self, max_age: float | None = None) -> None:
        """Ask GitHub for the latest release (the scheduler: unless an instance has asked less than `max_age` seconds ago;
        检查更新: at once). Open pages hear of a changed label."""
        await self.release.check(max_age)
        if await asyncio.to_thread(self.release.poll):
            self.runner.notify("webui", {})

    async def _on_tick(self) -> None:
        """Every tick of the scheduler: a release check or an update of the MAA installation by another instance."""
        if await asyncio.to_thread(self.release.poll):
            self.runner.notify("webui", {})
        if await asyncio.to_thread(self.maa.installation_changed):
            self.runner.notify("versions", {})

    async def webui_info(self) -> dict[str, Any]:
        return await self.selfupdate.info()

    async def webui_check(self) -> dict[str, Any]:
        await self.check_release(None)
        return await self.selfupdate.info()

    async def webui_update(self, version: Any) -> dict[str, Any]:
        await self.selfupdate.start(version, self.scheduler.next_timer(), self.runner.idle)
        self.runner.notify("webui", {})  # other open pages of this instance follow the update too
        return await self.selfupdate.info()

    # State -------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        # Whether there is a container (its name is in /api/config and /api/containers) and whether docker is there to
        # choose one (a lookup on the PATH, never a docker call: the state is polled).
        configured = self.container.configured
        container = {"configured": configured, "available": resolve_executable(self.settings.docker_bin) is not None, "stop_at": iso(self.scheduler.container_stop_at) if configured else None}
        # The last automatic update, and where its lines begin when they are still in this process's log (DESIGN 10).
        last = self.scheduler.last_auto_update
        last_auto = {"at": last["at"], "ok": last["ok"], "log_seq": last["seq"] if last["boot"] == self.runner.boot else None} if last else None
        return {
            "boot": self.runner.boot,
            "version": __version__,
            "run": self.runner.run_obj(),
            "next_timer": self.scheduler.next_timer(),
            "next_update": self.scheduler.next_update(),
            "last_auto_update": last_auto,
            "maa_update_failed": self.scheduler.maa_update_failed,
            "webui_latest": self.release.newer(),
            "container": container,
            "touch": self.settings.touch,
            "enabled": self.scheduler.enabled,
            "setup_hint": self.scheduler.setup_hint is True,
        }

    async def test_connection(self) -> dict[str, Any]:
        config = self.store.config
        waydroid = self.device(config) == "waydroid"
        first = None
        address = None
        if waydroid:
            # Waydroid's own address (DESIGN 9.5); while it is off the test says so and never starts it.
            status = await self.waydroid.status(fresh=True)
            if not status.running:
                return {"ok": False, "steps": [{"name": "waydroid", "ok": False, "detail": STARTING if self.waydroid.lock.locked() else off_text(status)}]}
            address = await self.address(config)
            if not address:
                return {"ok": False, "steps": [{"name": "waydroid", "ok": False, "detail": "running, but its address is not known yet; try again in a moment"}]}
            # Its own address, also when the settings have another one: that one is tested as it is, and this says why it fails.
            first = {"name": "waydroid", "ok": True, "detail": f"running, its own address is {status.address or 'not known yet'}"}
        result = await self.adb.test(config, address)
        if first is not None:
            result["steps"].insert(0, first)
        if result["ok"] and (saved := self.end_setup_hint()) is not None:
            await saved
        if not result["ok"]:
            if waydroid:
                self.waydroid.forget()
            elif self.device(config) == "container" and (note := await self.container.not_running_note()):
                result["steps"].append({"name": "container", "ok": False, "detail": note})
        return result

    async def touch(self, body: dict[str, Any]) -> dict[str, Any]:
        """POST /api/touch (DESIGN 9.3): a tap, a swipe or the back key, never while a task (unless it is paused, 9.8) or the
        start or stop of the container or Waydroid runs."""
        if not self.settings.touch:
            raise ApiError(403, "touch input is off; set MAA_WEBUI_TOUCH=1 in local.env to allow it")
        if not self.runner.idle and self.runner.kind != "update" and not self.runner.paused:
            raise ApiError(409, "a task is running; touch input is possible again when it has ended or is paused")
        if self.container.lock.locked():
            raise ApiError(409, "the device's container is being started or stopped")
        if self.waydroid.lock.locked():
            raise ApiError(409, "Waydroid is being started or stopped")
        words = input_words(body, self.screenshots.size)
        config = self.store.config
        if (off := await self._waydroid_off(config)) is not None:
            raise ApiError(503, off.message)
        try:
            await self.screenshots.input(await self.address(config), words)
        except ApiError as exc:
            note = await self._failed(config) if exc.status == 503 else None
            if note:
                raise ApiError(503, note) from exc
            raise
        return {"ok": True}

    async def screenshot(self) -> bytes:
        config = self.store.config
        if (off := await self._waydroid_off(config)) is not None:
            raise off  # never started for a screenshot (DESIGN 9.5)
        try:
            return await self.screenshots.capture(await self.address(config))
        except ApiError as exc:
            note = await self._failed(config) if exc.status == 503 else None
            if note:
                # The page shows a black screen with a short text for it instead of the message.
                raise ApiError(503, note, code="container_off") from exc
            raise

    async def _waydroid_off(self, config: dict[str, Any]) -> ApiError | None:
        """With the preset Waydroid, the answer of the screenshot and touch input when Waydroid does not run or there is no
        address yet, without asking adb: while it is being started or stopped that message, while it is off the panel's
        black screen (`container_off`)."""
        if self.device(config) != "waydroid":
            return None
        status = await self.waydroid.status()
        if status.running and (config["connection"]["address"].strip() or status.address):
            return None
        if status.running or self.waydroid.lock.locked():
            return ApiError(503, STARTING)
        return ApiError(503, off_text(status), code="container_off")

    async def _failed(self, config: dict[str, Any]) -> str | None:
        """adb did not reach the device: Waydroid's remembered address is dropped, and the reason when it is off."""
        if self.device(config) == "waydroid":
            self.waydroid.forget()
        return await self.off_note(config)

    def info(self, name: str) -> dict[str, Any]:
        """GET /api/info/<name>: a piece of information a task's form shows (a schema's `info`, DESIGN 6.1)."""
        if name not in INFO_SOURCES:
            raise ApiError(404, f"unknown information {name!r}")
        return self.permits.doc()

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

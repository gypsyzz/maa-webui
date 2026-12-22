"""Timers and automatic updates (DESIGN section 10): wake every 20 s and when a run ends, fire each enabled HH:MM slot
once per day, start the automatic update when its interval has passed (and with it the check for a new web UI release,
DESIGN 13), and keep fired slots, the update anchor and the last automatic update in state.json."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .installlock import InstallBusy
from .runner import Busy, Runner
from .store import Store
from .util import ApiError, atomic_write_json, iso, now_local, read_json
from .weekdays import NO_TASK_ENABLED, NothingScheduled, QueuePlan

log = logging.getLogger("maa_webui.scheduler")

STATE_VERSION = 1
_KEEP_SLOTS = 64
DEFER_LIMIT = 30 * 60.0  # seconds a timer waits for a running update
TIMER_MARGIN = timedelta(minutes=10)  # a planned container stop is skipped when a timer is due this soon after it


def _slot(day: datetime, hhmm: str) -> str:
    return f"{day:%Y-%m-%d}T{hhmm}"


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.astimezone()


def _last_auto(value: Any) -> dict[str, Any] | None:
    """`last_auto_update` of state.json as written; anything else counts as none."""
    if not isinstance(value, dict) or not isinstance(value.get("ok"), bool) or _parse_iso(value.get("at")) is None:
        return None
    seq = value.get("seq")
    boot = value.get("boot")
    return {"at": value["at"], "ok": value["ok"], "boot": boot if isinstance(boot, str) else "", "seq": seq if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0 else 0}


class Scheduler:
    def __init__(
        self,
        store: Store,
        runner: Runner,
        start_queue: Callable[..., Awaitable[Any]],
        state_path: Path,
        interval: float = 20.0,
        clock: Callable[[], datetime] = now_local,
        start_update: Callable[[], Awaitable[Any]] | None = None,
        defer_limit: float = DEFER_LIMIT,
        plan_queue: Callable[[], Awaitable[QueuePlan]] | None = None,
        updating_elsewhere: Callable[[], bool] | None = None,
        stop_container: Callable[[str | None], Awaitable[str | None]] | None = None,
        check_release: Callable[[float], Awaitable[Any]] | None = None,
        on_tick: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.store = store
        self.runner = runner
        self.start_queue = start_queue
        self.start_update = start_update
        self.state_path = state_path
        self.interval = interval
        self.clock = clock
        self.defer_limit = defer_limit
        # What a queue run starting now would run: a timer on a game day with nothing scheduled does nothing at all.
        self.plan_queue = plan_queue
        # Whether another instance is updating the shared MAA installation (DESIGN 9.1): timers wait for it as for an update here.
        self.updating_elsewhere = updating_elsewhere or (lambda: False)
        self._update_waiting = False  # the automatic update waits for other instances' runs (logged once)
        # The device's container (DESIGN 9.2): when to stop it after a run, kept in state.json; None: no stop planned.
        # `stop_container(exit)` stops it and says what was done (None: skipped, a run has started).
        self.stop_container = stop_container
        self.container_stop_at: datetime | None = None
        # None: the stop of `container.stop`, after its delay (the container). "container" or "waydroid": the stop of
        # 任务完成后: 退出容器 (post_action exit_container, DESIGN 9.5), due at once, of that device, whatever container.stop says.
        self.container_stop_exit: str | None = None
        self._container_task: asyncio.Task[None] | None = None
        self._save_lock = asyncio.Lock()  # writes of state.json in order, the last one with the latest state
        self._saves: set[asyncio.Task[None]] = set()  # those not finished yet: kept alive here, waited for at shutdown
        self.fired: list[str] = []
        # The instance's timer switch (DESIGN 12.4), kept in state.json: off, a timer that comes due does nothing.
        self.enabled = True
        # The first-visit hint of 一键长草 (DESIGN 11): shown until a device has answered or it was dismissed. None: the
        # state.json has no word on it yet (the controller decides, once).
        self.setup_hint: bool | None = None
        # Automatic updates are due `interval_hours` after the anchor (set on switch-on and after each automatic update).
        self.update_anchor: datetime | None = None
        self._auto_running = False
        # The last automatic update (when it started, whether it ended with exit code 0, and where its lines begin in this
        # process's log) and the last update of any kind that succeeded: the settings show the first, the top row says
        # MAA 更新失败 while the first failed and nothing has succeeded since (DESIGN 10, 11). Kept in state.json.
        self.last_auto_update: dict[str, Any] | None = None
        self.last_update_ok_at: datetime | None = None
        self._auto_seq = 0
        self._auto_started: datetime | None = None
        # The web UI's release check (DESIGN 13) runs once per due automatic update, beside it: `max_age` seconds lets
        # the instances share one answer per interval. `on_tick`: looks at what other instances may have changed.
        self.check_release = check_release
        self.on_tick = on_tick
        self._checked_for: datetime | None = None
        self._check_task: asyncio.Task[Any] | None = None
        # A timer that fired during an update: (HH:MM, deadline). The queue starts when the update ends.
        self.deferred: tuple[str, datetime] | None = None
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        runner.on_finished.append(self._run_finished)

    def _now(self) -> datetime:
        """The clock to the second: anchors are stored, shown and compared at that precision."""
        return self.clock().replace(microsecond=0)

    # state.json ------------------------------------------------------------------------------------------------------

    def load_state(self) -> list[str]:
        """Read state.json. Returns lines for the log (it runs in a worker thread at startup, so it does not log itself)."""
        notes: list[str] = []
        try:
            doc = read_json(self.state_path)
        except (OSError, ValueError):
            doc = None
        doc = doc if isinstance(doc, dict) else {}
        fired = doc.get("fired")
        self.fired = [slot for slot in fired if isinstance(slot, str)] if isinstance(fired, list) else []
        # An older state.json has no switch: timers on.
        self.enabled = doc.get("timers_enabled") is not False
        hint = doc.get("setup_hint")
        self.setup_hint = hint if isinstance(hint, bool) else None
        self.update_anchor = _parse_iso(doc.get("update_anchor"))
        self.last_auto_update = _last_auto(doc.get("last_auto_update"))
        self.last_update_ok_at = _parse_iso(doc.get("last_update_ok_at"))
        auto = self.store.config["updates"]["auto"]
        if auto and self.update_anchor is None:
            # Switched on before the anchor existed (an older state.json, or config.json edited by hand): start counting now.
            self.update_anchor = self._now()
        elif not auto:
            self.update_anchor = None
        stop_at = _parse_iso(doc.get("container_stop_at")) if self.stop_container else None
        exit_device = doc.get("container_stop_exit") if stop_at is not None and doc.get("container_stop_exit") in ("container", "waydroid") else None
        if stop_at is not None and stop_at <= self._now():
            # Due while the service was not running: not at once, but one delay from now.
            stop_at = self._now() + self._stop_delay()
            notes.append(f"{exit_device or 'container'}: the planned stop was due while the service was not running; stopping it at {stop_at:%H:%M}")
        self.container_stop_at = stop_at
        self.container_stop_exit = exit_device
        if doc.get("update_anchor") != iso(self.update_anchor) or doc.get("container_stop_at") != iso(self.container_stop_at) or doc.get("container_stop_exit") != self.container_stop_exit:
            self._write_state()
        return notes

    def _state_doc(self) -> dict[str, Any]:
        self.fired = self.fired[-_KEEP_SLOTS:]
        return {
            "version": STATE_VERSION,
            "fired": list(self.fired),
            "update_anchor": iso(self.update_anchor),
            "container_stop_at": iso(self.container_stop_at),
            "container_stop_exit": self.container_stop_exit,
            "timers_enabled": self.enabled,
            "setup_hint": self.setup_hint is True,
            "last_auto_update": self.last_auto_update,
            "last_update_ok_at": iso(self.last_update_ok_at),
        }

    def _write_state(self) -> None:
        try:
            atomic_write_json(self.state_path, self._state_doc())
        except OSError as exc:
            log.warning("cannot write %s: %s", self.state_path, exc)

    async def _save(self) -> None:
        async with self._save_lock:
            await asyncio.to_thread(self._write_state)

    def _save_state(self) -> asyncio.Future[None]:
        """Write state.json. The write runs on its own: awaiting the result is optional, and a cancelled caller does not end it."""
        task = asyncio.ensure_future(self._save())
        self._saves.add(task)
        task.add_done_callback(self._saves.discard)
        return asyncio.shield(task)

    async def flush(self) -> None:
        """Wait for the writes under way, so a stop planned just before the service ends is in state.json."""
        while self._saves:
            saves = list(self._saves)
            await asyncio.gather(*saves, return_exceptions=True)
            # Not left to the tasks' own callbacks: awaiting finished tasks need not give those a turn.
            self._saves.difference_update(saves)

    # Hooks -----------------------------------------------------------------------------------------------------------

    async def config_changed(self, old: dict[str, Any], new: dict[str, Any]) -> None:
        """Store hook: switching automatic updates on sets a new anchor, switching them off drops it. The interval only moves the due time."""
        was, now = old["updates"]["auto"], new["updates"]["auto"]
        if now and not was:
            self.update_anchor = self._now()
        elif was and not now:
            self.update_anchor = None
        else:
            return
        await self._save_state()

    def set_enabled(self, enabled: bool) -> asyncio.Future[None]:
        """The timer switch, saved in state.json. Timer settings stay as they are; off drops a timer waiting for an
        update. A run that is active, timed or not, goes on."""
        self.enabled = enabled
        self.runner.log("timers switched on" if enabled else "timers switched off: timed runs do not start; starting by hand works as before")
        if not enabled and self.deferred is not None:
            self.runner.log(f"timer {self.deferred[0]}: dropped, timers are switched off", "warn")
            self.deferred = None
        return self._save_state()

    def end_setup_hint(self) -> asyncio.Future[None] | None:
        """The first-visit hint goes away for good (saved in state.json). None when it was not shown."""
        if self.setup_hint is False:
            return None
        self.setup_hint = False
        return self._save_state()

    def _run_finished(self, kind: str | None, exit_code: int | None) -> Awaitable[None] | None:
        """Runner hook: tick again at once (a deferred timer may start); after an automatic update set the anchor to now
        and keep how it ended; after any update that succeeded, keep when."""
        self._wake.set()
        if kind != "update":
            return None
        failed_before = self.maa_update_failed
        if exit_code == 0:
            self.last_update_ok_at = self._now()
        if self._auto_running:
            self._auto_running = False
            self.update_anchor = self._now()
            self._record_auto(self._auto_started or self._now(), exit_code == 0)
        if failed_before != self.maa_update_failed:
            self.runner.notify("webui", {})
        return self._save_state()

    def _record_auto(self, started: datetime, ok: bool) -> None:
        self.last_auto_update = {"at": iso(started), "ok": ok, "boot": self.runner.boot, "seq": self._auto_seq}

    @property
    def maa_update_failed(self) -> bool:
        """The last automatic update failed, and no update has succeeded since: the label in the top row (DESIGN 11)."""
        last = self.last_auto_update
        if last is None or last["ok"]:
            return False
        at = _parse_iso(last["at"])
        return self.last_update_ok_at is None or at is None or self.last_update_ok_at < at

    # Ticks -----------------------------------------------------------------------------------------------------------

    def _enabled_times(self) -> list[str]:
        timers = self.store.config["timers"]
        return sorted({item["time"] for item in timers["items"] if item["enabled"]})

    async def tick(self, now: datetime | None = None) -> bool:
        """One scheduler step: a deferred timer, the current timer slot, then the automatic update. Returns True when a slot fired (started, forced, deferred or skipped as busy)."""
        now = now or self.clock()
        await self._tick_deferred(now)
        fired = await self._tick_timer(now)
        await self._tick_update(now)
        await self._tick_container(now)
        if self.on_tick is not None:
            await self.on_tick()
        return fired

    async def _tick_timer(self, now: datetime) -> bool:
        hhmm = now.strftime("%H:%M")
        if hhmm not in self._enabled_times():
            return False
        slot = _slot(now, hhmm)
        if slot in self.fired:
            return False
        self.fired.append(slot)
        await self._save_state()
        await self._fire(hhmm, now)
        return True

    async def _nothing_to_start(self, hhmm: str) -> bool:
        """No task is enabled, or none is scheduled for this game day: one line, and the timer neither stops, defers, closes the game nor starts a run."""
        plan = await self.plan_queue() if self.plan_queue else None
        if plan is None or plan.run:
            return False
        if plan.nothing_today:
            self.runner.log(f"timer {hhmm}: {plan.nothing_today_text()}", "warn")
        else:
            self.runner.log(f"timer {hhmm}: {NO_TASK_ENABLED}", "error")
        return True

    async def _fire(self, hhmm: str, now: datetime, resumed: datetime | None = None) -> None:
        """Every timed start goes through here: a slot that came due, or a deferred timer whose update has ended
        (`resumed`: its deadline) or that found another run started meanwhile."""
        if not self.enabled:
            # The timer switch (DESIGN 12.4): nothing at all, no stop (timers.force), no start, no container. The slot
            # already counts as fired, so switching on a moment later does not start it.
            self.runner.log(f"timer {hhmm}: skipped, timers are switched off")
            return
        if await self._nothing_to_start(hhmm):
            return
        force = self.store.config["timers"]["force"]
        # A timer that waited already keeps its first deadline.
        deadline = resumed or now + timedelta(seconds=self.defer_limit)
        if self.runner.idle and self.updating_elsewhere():
            self._defer(hhmm, deadline, elsewhere=True)
            return
        if not self.runner.idle:
            if self.runner.kind == "update":
                # Never interrupt an update, not even with timers.force: start the queue once it has ended.
                self._defer(hhmm, deadline, elsewhere=False)
                return
            if not force:
                self.runner.log(f"timer {hhmm}: skipped, a run is active", "warn")
                return
            self.runner.log(f"timer {hhmm}: stopping the current run to start the task queue", "warn")
            await self.runner.stop()
            await self.runner.wait_idle()
        await self._start_queue(hhmm, force, "the update has ended; " if resumed else "", resumed)

    def _defer(self, hhmm: str, deadline: datetime, elsewhere: bool) -> None:
        """One deferred timer at a time (a later one replaces it); it starts the queue when the update has ended."""
        self.deferred = (hhmm, deadline)
        what = "another instance is updating the MAA installation" if elsewhere else "an update is running"
        self.runner.log(f"timer {hhmm}: {what}; the task queue starts when it ends (waiting at most {self.defer_limit / 60:g} min)", "warn")

    async def _start_queue(self, hhmm: str, force: bool, lead: str = "", deadline: datetime | None = None) -> None:
        """Start the queue for a timer. With `timers.force` the run closes the game first, as the GUI's forced start does; the queue's StartUp starts it again."""
        action = "closing the game, then starting the task queue" if force else "starting the task queue"
        self.runner.log(f"timer {hhmm}: {lead}{action}")
        try:
            await self.start_queue("timer", restart_game=force)
        except InstallBusy as exc:
            if not exc.updating:
                raise  # cannot happen for a run: other instances' runs share the lock
            # Another instance began an update just now: wait for it like for any update.
            self._defer(hhmm, deadline or self.clock() + timedelta(seconds=self.defer_limit), elsewhere=True)
        except NothingScheduled as exc:
            self.runner.log(f"timer {hhmm}: {exc.message}", "warn")
        except ApiError as exc:
            self.runner.log(f"timer {hhmm}: {exc.message}", "error")

    async def _tick_deferred(self, now: datetime) -> None:
        if self.deferred is None:
            return
        hhmm, deadline = self.deferred
        if self.runner.idle and not self.updating_elsewhere():
            self.deferred = None
            await self._fire(hhmm, now, resumed=deadline)
        elif not self.runner.idle and self.runner.kind != "update":
            # Another run started before this tick: the timer's ordinary busy rules apply.
            self.deferred = None
            await self._fire(hhmm, now)
        elif now >= deadline:
            self.deferred = None
            self.runner.log(f"timer {hhmm}: dropped, the update is still running after {self.defer_limit / 60:g} min", "warn")

    async def _tick_update(self, now: datetime) -> None:
        updates = self.store.config["updates"]
        if not updates["auto"] or self.start_update is None or self._auto_running:
            return
        if self.update_anchor is None:
            self.update_anchor = now.replace(microsecond=0)
            await self._save_state()
            return
        if now < self.update_anchor + timedelta(hours=updates["interval_hours"]):
            return
        if self.check_release is not None and self._checked_for != self.update_anchor:
            # The web UI's release check, once per due update and beside it: it never delays the update or a timer.
            self._checked_for = self.update_anchor
            if self._check_task is None or self._check_task.done():
                self._check_task = asyncio.create_task(self._check_release(updates["interval_hours"] * 3600.0))
        if not self.runner.idle or self.deferred is not None:
            return
        self._auto_running = True
        self._auto_seq = self.runner.last_seq
        self._auto_started = now.replace(microsecond=0)
        try:
            await self.start_update()
            self._update_waiting = False
        except Busy:
            self._auto_running = False  # a run started in between; try again on a later tick
        except InstallBusy as exc:
            # Another instance runs maa (or updates): try again on later ticks, with one line for the whole wait.
            self._auto_running = False
            if not self._update_waiting:
                self._update_waiting = True
                self.runner.log(f"automatic update: waiting, {exc.message.split(';')[0]}", "warn")
        except ApiError as exc:
            # It could not start (no maa-cli): count it as done and failed, so it is not retried on every tick.
            self._auto_running = False
            self.runner.log(f"automatic update: {exc.message}", "error")
            failed_before = self.maa_update_failed
            self.update_anchor = now.replace(microsecond=0)
            self._record_auto(self.update_anchor, False)
            if failed_before != self.maa_update_failed:
                self.runner.notify("webui", {})
            await self._save_state()
        except BaseException:
            self._auto_running = False
            raise

    async def _check_release(self, max_age: float) -> None:
        assert self.check_release is not None
        try:
            await self.check_release(max_age)
        except Exception:
            log.exception("web UI release check failed")

    # The device's container ---------------------------------------------------------------------------------------

    def _stop_delay(self) -> timedelta:
        return timedelta(minutes=self.store.config["container"]["stop_delay_minutes"])

    def plan_container_stop(self, exit_device: str | None = None) -> None:
        """A run that uses the device has ended, whatever its result: stop the container one delay from now. Set at
        once (not in a task), so a run that starts right after this one cancels this stop and not an older one.
        `exit_device` ("container" or "waydroid"): the stop of 任务完成后: 退出容器 instead, due now; the same planned
        stop, so a run that starts first, an update, a timer due soon and the service's end are dealt with alike."""
        if self.stop_container is None:
            return
        self.container_stop_exit = exit_device
        if exit_device is not None:
            self.container_stop_at = self._now()
            self.runner.log(f"{exit_device}: stopping it now (任务完成后: 退出容器)")
        else:
            self.container_stop_at = self._now() + self._stop_delay()
            self.runner.log(f"container: stopping it at {self.container_stop_at:%H:%M} ({self.store.config['container']['stop_delay_minutes']} min after this run) unless a run starts before")
        self._save_state()

    def cancel_container_stop(self, reason: str = "a run has started") -> None:
        """A run that uses the device begins: it plans its own stop when it ends. Or the container setting was changed
        (DESIGN 9.2): the stop was planned for the one before."""
        if self.container_stop_at is None:
            return
        self.container_stop_at = None
        self.runner.log(f"{self.container_stop_exit or 'container'}: planned stop cancelled, {reason}")
        self.container_stop_exit = None
        self._save_state()

    async def _tick_container(self, now: datetime) -> None:
        if self.container_stop_at is None or now < self.container_stop_at or self.stop_container is None:
            return
        if not self.runner.idle or self.deferred is not None or (self._container_task is not None and not self._container_task.done()):
            return  # an update, a timer waiting for one, or the stop itself: try again on a later tick
        exit_device = self.container_stop_exit
        device = exit_device or "container"
        if exit_device is None and not self.store.config["container"]["stop"]:
            self.container_stop_at = None
            await self._save_state()
            self.runner.log("container: stop skipped, stopping after a run has been switched off")
            return
        upcoming = self.next_timer(now)
        if upcoming is not None and datetime.fromisoformat(upcoming) <= now + TIMER_MARGIN:
            # Leave the device on for that run, which plans its own stop; should it start nothing, stop after it.
            timer = datetime.fromisoformat(upcoming)
            self.container_stop_at = timer + TIMER_MARGIN
            await self._save_state()
            self.runner.log(f"{device}: stop postponed to {self.container_stop_at:%H:%M}, the timer at {timer:%H:%M} is due; its run plans its own stop")
            return
        self.container_stop_at = None
        self.container_stop_exit = None
        await self._save_state()
        self._container_task = asyncio.create_task(self._stop_container(exit_device))

    async def _stop_container(self, exit_device: str | None) -> None:
        assert self.stop_container is not None
        device = exit_device or "container"
        try:
            done = await self.stop_container(exit_device)
        except Exception as exc:
            self.runner.log(f"{device}: stop failed: {exc}", "error")
            return
        self.runner.log(f"{device}: {done}" if done else f"{device}: stop skipped, a run has started")
        if done and device == "container" and not self.store.config["container"]["start"]:
            self.runner.log("container: 运行前启动容器 is off, so a run does not start it again; start it by hand or switch that on under Settings → Container", "warn")

    def next_update(self, now: datetime | None = None) -> str | None:
        updates = self.store.config["updates"]
        if not updates["auto"]:
            return None
        anchor = self.update_anchor or (now or self.clock()).replace(microsecond=0)
        return iso((anchor + timedelta(hours=updates["interval_hours"])).astimezone())

    def next_timer(self, now: datetime | None = None) -> str | None:
        """The next enabled slot that has not fired; None while timers are switched off."""
        if not self.enabled:
            return None
        now = now or self.clock()
        minute = now.replace(second=0, microsecond=0, tzinfo=None)
        best: datetime | None = None
        for hhmm in self._enabled_times():
            hour, mins = (int(part) for part in hhmm.split(":"))
            candidate = minute.replace(hour=hour, minute=mins)
            if candidate < minute or _slot(candidate, hhmm) in self.fired:
                candidate += timedelta(days=1)
            if best is None or candidate < best:
                best = candidate
        return iso(best.astimezone()) if best else None

    async def _loop(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("scheduler tick failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), self.interval)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._check_task is not None and not self._check_task.done():
            self._check_task.cancel()
            await asyncio.gather(self._check_task, return_exceptions=True)
        if self._container_task is not None and not self._container_task.done():
            # A container stop already under way finishes (docker carries on anyway); nothing new is started.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(asyncio.shield(self._container_task), 30)

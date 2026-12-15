"""Timers (DESIGN section 10): wake every 20 s, fire each enabled HH:MM slot once per day, remember fired slots in state.json."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .runner import Runner
from .store import Store
from .util import ApiError, atomic_write_json, iso, now_local, read_json

log = logging.getLogger("maa_webui.scheduler")

STATE_VERSION = 1
_KEEP_SLOTS = 64


def _slot(day: datetime, hhmm: str) -> str:
    return f"{day:%Y-%m-%d}T{hhmm}"


class Scheduler:
    def __init__(self, store: Store, runner: Runner, start_queue: Callable[[str], Awaitable[Any]], state_path: Path, interval: float = 20.0, clock: Callable[[], datetime] = now_local) -> None:
        self.store = store
        self.runner = runner
        self.start_queue = start_queue
        self.state_path = state_path
        self.interval = interval
        self.clock = clock
        self.fired: list[str] = []
        self._task: asyncio.Task[None] | None = None

    def load_state(self) -> None:
        try:
            doc = read_json(self.state_path)
            fired = doc.get("fired") if isinstance(doc, dict) else None
            self.fired = [slot for slot in fired if isinstance(slot, str)] if isinstance(fired, list) else []
        except (OSError, ValueError):
            self.fired = []

    async def _save_state(self) -> None:
        self.fired = self.fired[-_KEEP_SLOTS:]
        try:
            await asyncio.to_thread(atomic_write_json, self.state_path, {"version": STATE_VERSION, "fired": self.fired})
        except OSError as exc:
            log.warning("cannot write %s: %s", self.state_path, exc)

    def _enabled_times(self) -> list[str]:
        timers = self.store.config["timers"]
        return sorted({item["time"] for item in timers["items"] if item["enabled"]})

    async def tick(self, now: datetime | None = None) -> bool:
        """Fire the current slot if due. Returns True when a slot fired (started, forced, or skipped as busy)."""
        now = now or self.clock()
        hhmm = now.strftime("%H:%M")
        if hhmm not in self._enabled_times():
            return False
        slot = _slot(now, hhmm)
        if slot in self.fired:
            return False
        self.fired.append(slot)
        await self._save_state()
        await self._fire(hhmm)
        return True

    async def _fire(self, hhmm: str) -> None:
        force = self.store.config["timers"]["force"]
        if not self.runner.idle:
            if self.runner.kind == "update":
                self.runner.log(f"timer {hhmm}: skipped, an update is running", "warn")
                return
            if not force:
                self.runner.log(f"timer {hhmm}: skipped, a run is active", "warn")
                return
            self.runner.log(f"timer {hhmm}: stopping the current run to start the task queue", "warn")
            await self.runner.stop()
            await self.runner.wait_idle()
        self.runner.log(f"timer {hhmm}: starting the task queue")
        try:
            await self.start_queue("timer")
        except ApiError as exc:
            self.runner.log(f"timer {hhmm}: {exc.message}", "error")

    def next_timer(self, now: datetime | None = None) -> str | None:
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
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("scheduler tick failed")
            await asyncio.sleep(self.interval)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

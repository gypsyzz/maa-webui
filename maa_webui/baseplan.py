"""The next base plan (DESIGN 9.6), as in the Windows GUI (InfrastTaskUserControlModel.IncreaseCustomInfrastPlanIndex,
called when the task chain `Infrast` completes): an Infrast task with 自定义基建配置 moves its `plan_index` to the next
plan of its file after each completed base shift, after the last one back to the first, so the shifts take turns."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .store import Store
from .util import is_int

log = logging.getLogger("maa_webui.baseplan")

TASK_TYPE = "Infrast"
CUSTOM_MODE = 10000  # 自定义基建配置
# maa-cli 0.7.8 prints MaaCore's task chain messages as `<taskchain> Start`, `Completed`, `Stopped` or `Error`
# (run/callback/mod.rs, process_taskchain); the chain of an Infrast task is `Infrast`.
START = f"{TASK_TYPE} Start"
COMPLETED = f"{TASK_TYPE} Completed"
ENDED = (f"{TASK_TYPE} Stopped", f"{TASK_TYPE} Error")
# MaaCore reads the file with comments allowed (json::open with comments); strings are kept as they are.
_COMMENT_RE = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/', re.DOTALL)


@dataclass(frozen=True)
class BaseShift:
    """An Infrast task of a run that uses a plan file: the stored task's id and what the run sent."""

    task_id: str
    filename: str
    plan_index: int


def base_shift(task_id: str, params: Any) -> BaseShift | None:
    """The base shift of an Infrast task with these params; None unless it uses a plan file: `mode` 10000, a `filename`
    and an integer `plan_index` (absent ones are 0, as MaaCore's InfrastTask::set_params reads them)."""
    if not isinstance(params, dict):
        return None
    mode, filename, index = params.get("mode", 0), params.get("filename"), params.get("plan_index", 0)
    if not (is_int(mode) and mode == CUSTOM_MODE and isinstance(filename, str) and filename and is_int(index)):
        return None
    return BaseShift(task_id, filename, index)


def plan_file(config_dir: Path, filename: str) -> Path:
    """The file as maa-cli 0.7.8 hands it to MaaCore (config/task/mod.rs normalize_task_params, maa-dirs abs_config): an
    absolute path as it is, a relative one under the `infrast` folder of maa-cli's config directory (MAA_CONFIG_DIR)."""
    path = Path(filename)
    return path if path.is_absolute() else config_dir / "infrast" / path


def read_plans(path: Path) -> list[Any]:
    """The `plans` of a plan file, read as MaaCore reads it: a byte order mark and comments are allowed."""
    text = path.read_bytes().decode("utf-8-sig")
    doc = json.loads(_COMMENT_RE.sub(lambda match: match.group(0) if match.group(0).startswith('"') else " ", text))
    plans = doc.get("plans") if isinstance(doc, dict) else None
    if not isinstance(plans, list):
        raise ValueError("no list of plans in it")
    return plans


def plan_name(plans: list[Any], index: int) -> str:
    plan = plans[index]
    name = plan.get("name") if isinstance(plan, dict) else None
    return " ".join(name.split()) if isinstance(name, str) and name.strip() else ""


def _moved(task: dict[str, Any], shift: BaseShift, following: int) -> dict[str, Any] | None:
    """The stored task with the next plan, or None when it no longer is what the run sent."""
    if task["type"] != TASK_TYPE or base_shift(task["id"], task["params"]) != shift:
        return None
    task["params"]["plan_index"] = following
    return task


class BasePlans:
    """Follows the Infrast task chains of a run in maa's output (`line`, from the runner) and moves the stored task to
    its next plan when its chain completes: at once, so a run that is stopped or fails later keeps the move. A chain
    that ends with an error or a stop moves nothing. The n-th Infrast chain of a run is its n-th Infrast task."""

    def __init__(self, store: Store, config_dir: Path, log_line: Callable[[str, str], Any], on_change: Callable[[], None]) -> None:
        self.store = store
        self.config_dir = config_dir
        self.log_line = log_line
        self.on_change = on_change
        self._shifts: list[BaseShift | None] = []
        self._started = 0
        self._current: BaseShift | None = None
        self._moves: set[asyncio.Task[None]] = set()
        # One move at a time, in the order of the chains, so their lines in the log are too.
        self._lock = asyncio.Lock()

    def run_started(self, infrast: list[tuple[str, dict[str, Any]]]) -> None:
        """A run begins: the stored id and the params sent of each of its Infrast tasks, in the order of its task file."""
        self._shifts = [base_shift(task_id, params) for task_id, params in infrast]
        self._started, self._current = 0, None

    def run_ended(self) -> None:
        self._shifts, self._started, self._current = [], 0, None

    def line(self, text: str, message: str) -> None:
        """One line of maa's output: `text` as printed, `message` without maa-cli's `[time LEVEL]` prefix."""
        if text == message:
            return  # not one of maa-cli's log lines
        if message == START:
            self._current = self._shifts[self._started] if self._started < len(self._shifts) else None
            self._started += 1
        elif message == COMPLETED:
            shift, self._current = self._current, None
            if shift is not None:
                move = asyncio.ensure_future(self._advance(shift))
                self._moves.add(move)
                move.add_done_callback(self._moves.discard)
        elif message in ENDED:
            self._current = None

    async def _advance(self, shift: BaseShift) -> None:
        async with self._lock:
            await self._move(shift)

    async def _move(self, shift: BaseShift) -> None:
        try:
            path = plan_file(self.config_dir, shift.filename)
            try:
                plans = await asyncio.to_thread(read_plans, path)
            except (OSError, ValueError) as exc:
                reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
                self.log_line(f"base plan: cannot read {path} ({reason}); plan_index stays at {shift.plan_index}", "warn")
                return
            if len(plans) < 2 or not 0 <= shift.plan_index < len(plans):
                return
            following = (shift.plan_index + 1) % len(plans)
            if not await self.store.update_task(shift.task_id, lambda task: _moved(task, shift, following)):
                return  # deleted, or changed while the run went on: the user's value stays
            used = plan_name(plans, shift.plan_index) or f"plan {shift.plan_index}"
            upcoming = plan_name(plans, following)
            upcoming = f"{upcoming} (plan {following})" if upcoming else f"plan {following}"
            self.log_line(f"base plan: {used} is in place; the next base shift uses {upcoming}", "info")
            self.on_change()
        except Exception:
            log.exception("cannot move to the next base plan")

    async def flush(self) -> None:
        """Wait for the moves under way, so a run that starts now renders the plan it is to use."""
        while self._moves:
            await asyncio.gather(*list(self._moves), return_exceptions=True)

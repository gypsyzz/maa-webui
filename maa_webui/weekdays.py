"""The weekday schedule (DESIGN sections 4 and 5): which enabled tasks a queue run starts on the current game day. Only
task types with `weekly_schedule` in the catalog have one; one-off runs of a single task and 牛杂 runs do not look at it."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from .constants import WEEKDAYS
from .stages import game_day
from .util import ApiError

NO_TASK_ENABLED = "no task is enabled"
WEEKDAY_NAMES: tuple[str, ...] = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def task_label(task: dict[str, Any]) -> str:
    return task.get("name") or task["type"]


@dataclass(frozen=True)
class QueuePlan:
    """The queue as a run starting now would see it: enabled tasks scheduled for `day` (`run`) and the other enabled ones (`skipped`), in queue order."""

    day: date
    run: list[dict[str, Any]]
    skipped: list[dict[str, Any]]

    @property
    def weekday(self) -> int:
        return self.day.isoweekday()

    @property
    def day_text(self) -> str:
        return f"{WEEKDAY_NAMES[self.weekday - 1]} (game day {self.day.isoformat()})"

    @property
    def nothing_today(self) -> bool:
        """Tasks are enabled, but none is scheduled for this game day."""
        return bool(self.skipped) and not self.run

    def skipped_line(self) -> str | None:
        """The log line naming the enabled tasks that this run leaves out."""
        if not self.skipped:
            return None
        return f"not scheduled for {self.day_text}, skipped: {', '.join(task_label(task) for task in self.skipped)}"

    def nothing_today_text(self) -> str:
        return f"no enabled task is scheduled for {self.day_text}; nothing was started"


def plan_queue(tasks: list[dict[str, Any]], client_type: str, now: datetime, weekly_types: Collection[str]) -> QueuePlan:
    """Split the enabled tasks by whether the game day of `now` (server time of the client type, day change at 04:00) is among their `weekdays`.
    Only types in `weekly_types` are filtered: any other task runs whatever its stored `weekdays` say, since the page does not show them."""
    day = game_day(now, client_type)

    def off_today(task: dict[str, Any]) -> bool:
        return task["type"] in weekly_types and day.isoweekday() not in task.get("weekdays", WEEKDAYS)

    enabled = [task for task in tasks if task.get("enabled")]
    return QueuePlan(day, [task for task in enabled if not off_today(task)], [task for task in enabled if off_today(task)])


class NothingScheduled(ApiError):
    """A queue run was asked for while enabled tasks exist but none is scheduled for the game day. The body names the day for the page."""

    def __init__(self, plan: QueuePlan) -> None:
        super().__init__(400, plan.nothing_today_text(), "weekdays")
        self.plan = plan

    def body(self) -> dict[str, Any]:
        return {**super().body(), "weekday": self.plan.weekday, "game_day": self.plan.day.isoformat()}

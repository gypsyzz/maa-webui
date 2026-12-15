"""The weekday filter of queue runs (maa_webui/weekdays.py): game day of the client type, day change at 04:00 server time."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta, timezone

from maa_webui.weekdays import NothingScheduled, plan_queue

CHINA = timezone(timedelta(hours=8))
US_WEST = timezone(timedelta(hours=-7))

# 2026-12-15 is a Tuesday, 2026-12-16 a Wednesday. In these tests StartUp and Roguelike have no weekly schedule.
WEEKLY = frozenset({"Fight", "Recruit", "Mall", "Infrast"})
TASKS = [
    {"id": "a", "type": "StartUp", "name": "", "enabled": True, "weekdays": [1, 2, 3, 4, 5, 6, 7], "params": {}},
    {"id": "b", "type": "Fight", "name": "", "enabled": True, "weekdays": [3], "params": {}},
    {"id": "c", "type": "Recruit", "name": "Hire", "enabled": True, "weekdays": [6, 7], "params": {}},
    {"id": "d", "type": "Mall", "name": "", "enabled": False, "weekdays": [3], "params": {}},
    {"id": "e", "type": "Infrast", "name": "", "enabled": True, "params": {}},  # no key: every day
    {"id": "f", "type": "Mall", "name": "Shop", "enabled": True, "weekdays": [], "params": {}},
    {"id": "g", "type": "Roguelike", "name": "", "enabled": True, "weekdays": [], "params": {}},  # no weekly schedule: runs
]


def ids(tasks: list[dict]) -> list[str]:
    return [task["id"] for task in tasks]


class PlanQueueTest(unittest.TestCase):
    def test_day_changes_at_four_server_time(self) -> None:
        before = plan_queue(TASKS, "Official", datetime(2026, 12, 16, 3, 59, tzinfo=CHINA), WEEKLY)
        self.assertEqual((before.day.isoformat(), before.weekday), ("2026-12-15", 2))
        self.assertEqual((ids(before.run), ids(before.skipped)), (["a", "e", "g"], ["b", "c", "f"]))
        after = plan_queue(TASKS, "Official", datetime(2026, 12, 16, 4, 0, tzinfo=CHINA), WEEKLY)
        self.assertEqual((after.day.isoformat(), after.weekday), ("2026-12-16", 3))
        self.assertEqual((ids(after.run), ids(after.skipped)), (["a", "b", "e", "g"], ["c", "f"]))
        # The disabled Mall is in neither list, whatever its days.
        self.assertNotIn("d", ids(after.run) + ids(after.skipped))

    def test_the_client_type_sets_the_time_zone(self) -> None:
        for client_type, tz in (("YoStarEN", US_WEST), ("Official", CHINA)):
            with self.subTest(client_type=client_type):
                self.assertEqual(plan_queue(TASKS, client_type, datetime(2026, 12, 16, 3, 59, tzinfo=tz), WEEKLY).weekday, 2)
                self.assertEqual(plan_queue(TASKS, client_type, datetime(2026, 12, 16, 4, 0, tzinfo=tz), WEEKLY).weekday, 3)
        # One moment, three servers: 04:00 on Wednesday in China, 05:00 in Japan, 13:00 on Tuesday on the US west coast.
        moment = datetime(2026, 12, 15, 20, 0, tzinfo=UTC)
        self.assertEqual({client: plan_queue(TASKS, client, moment, WEEKLY).weekday for client in ("Official", "YoStarJP", "YoStarEN")}, {"Official": 3, "YoStarJP": 3, "YoStarEN": 2})

    def test_log_line_and_nothing_today(self) -> None:
        plan = plan_queue(TASKS, "Official", datetime(2026, 12, 16, 12, 0, tzinfo=CHINA), WEEKLY)
        self.assertEqual(plan.skipped_line(), "not scheduled for Wednesday (game day 2026-12-16), skipped: Hire, Shop")
        self.assertFalse(plan.nothing_today)
        weekend = [dict(task, weekdays=[6, 7]) for task in TASKS if task["type"] in WEEKLY]
        plan = plan_queue(weekend, "Official", datetime(2026, 12, 16, 12, 0, tzinfo=CHINA), WEEKLY)
        self.assertTrue(plan.nothing_today)
        self.assertEqual(plan.nothing_today_text(), "no enabled task is scheduled for Wednesday (game day 2026-12-16); nothing was started")
        error = NothingScheduled(plan)
        self.assertEqual((error.status, error.field), (400, "weekdays"))
        self.assertEqual(error.body(), {"error": plan.nothing_today_text(), "field": "weekdays", "weekday": 3, "game_day": "2026-12-16"})
        saturday = plan_queue(weekend, "Official", datetime(2026, 12, 19, 12, 0, tzinfo=CHINA), WEEKLY)
        self.assertEqual((saturday.nothing_today, saturday.skipped_line(), ids(saturday.run)), (False, None, ["b", "c", "e", "f"]))
        # No enabled task at all is a different case ("no task is enabled"), not "nothing today".
        self.assertFalse(plan_queue([dict(task, enabled=False) for task in TASKS], "Official", datetime(2026, 12, 16, 12, 0, tzinfo=CHINA), WEEKLY).nothing_today)

    def test_only_types_with_a_weekly_schedule_are_filtered(self) -> None:
        # Fight (with a schedule) and Roguelike (without) both exclude Wednesday: only Fight is skipped. Stored days the page
        # no longer shows never skip a task, and without a catalog (no weekly types) nothing is skipped.
        tasks = [dict(TASKS[1], weekdays=[6, 7]), dict(TASKS[6], weekdays=[6, 7])]
        wednesday = datetime(2026, 12, 16, 12, 0, tzinfo=CHINA)
        plan = plan_queue(tasks, "Official", wednesday, WEEKLY)
        self.assertEqual((ids(plan.run), ids(plan.skipped)), (["g"], ["b"]))
        plan = plan_queue(tasks, "Official", wednesday, frozenset())
        self.assertEqual((ids(plan.run), ids(plan.skipped)), (["b", "g"], []))


if __name__ == "__main__":
    unittest.main()

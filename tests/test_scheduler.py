from __future__ import annotations

import asyncio
import json
import unittest
from datetime import datetime
from typing import Any

from support import TempDirMixin, make_catalog

from maa_webui.catalog import load_catalog
from maa_webui.controller import Controller
from maa_webui.runner import Runner
from maa_webui.scheduler import Scheduler
from maa_webui.settings import Paths
from maa_webui.store import Store


def local(hour: int, minute: int, day: int = 15, second: int = 5) -> datetime:
    return datetime(2026, 12, day, hour, minute, second).astimezone()


class SchedulerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.paths = Paths(self.tmp / "data")
        catalog = load_catalog(make_catalog(self.tmp / "catalog"))
        self.store = Store(self.paths, catalog.task_defaults)
        self.store.load()
        self.runner = Runner(self.paths.logs_dir)
        self.addCleanup(self.runner.close_log)
        self.started: list[str] = []
        self.scheduler = Scheduler(self.store, self.runner, self.fake_start, self.paths.state_json)
        await self.set_timers([("07:00", True), ("19:30", True), ("12:00", False)])

    async def fake_start(self, trigger: str) -> dict[str, Any]:
        self.started.append(trigger)
        return {}

    async def set_timers(self, items: list[tuple[str, bool]], force: bool = False) -> None:
        timers = [{"enabled": enabled, "time": time} for time, enabled in items]
        timers += [{"enabled": False, "time": "00:00"}] * (8 - len(timers))
        await self.store.update_config({"timers": {"force": force, "items": timers}}, check_rev=False)

    async def test_fires_once_per_slot_and_remembers(self) -> None:
        self.assertFalse(await self.scheduler.tick(local(6, 59)))
        self.assertTrue(await self.scheduler.tick(local(7, 0)))
        self.assertFalse(await self.scheduler.tick(local(7, 0, second=25)))
        self.assertEqual(self.started, ["timer"])
        self.assertEqual(json.loads(self.paths.state_json.read_text())["fired"], ["2026-12-15T07:00"])
        again = Scheduler(self.store, self.runner, self.fake_start, self.paths.state_json)
        again.load_state()
        self.assertFalse(await again.tick(local(7, 0, second=45)))
        self.assertTrue(await again.tick(local(7, 0, day=16)))
        self.assertEqual(self.started, ["timer", "timer"])
        self.assertFalse(await self.scheduler.tick(local(12, 0)))  # disabled

    async def test_busy_skips_with_one_line(self) -> None:
        self.runner.reserve("task", "x")
        self.assertTrue(await self.scheduler.tick(local(19, 30)))
        self.assertEqual(self.started, [])
        self.assertIn("timer 19:30: skipped, a run is active", [line.text for line in self.runner.lines_after(0)])
        self.runner.release("done", "info")

    async def test_force_never_interrupts_an_update(self) -> None:
        await self.set_timers([("07:00", True)], force=True)
        self.runner.reserve("update", "core")
        self.assertTrue(await self.scheduler.tick(local(7, 0)))
        self.assertEqual(self.started, [])
        self.assertEqual(self.runner.state, "starting")
        self.assertIn("timer 07:00: skipped, an update is running", [line.text for line in self.runner.lines_after(0)])
        self.runner.release("done", "info")

    def test_next_timer(self) -> None:
        self.assertEqual(self.scheduler.next_timer(local(12, 0)), local(19, 30, second=0).isoformat())
        self.assertEqual(self.scheduler.next_timer(local(20, 0)), local(7, 0, day=16, second=0).isoformat())
        self.assertEqual(self.scheduler.next_timer(local(7, 0)), local(7, 0, second=0).isoformat())
        self.scheduler.fired.append("2026-12-15T07:00")
        self.assertEqual(self.scheduler.next_timer(local(7, 0)), local(19, 30, second=0).isoformat())

    async def test_no_enabled_timer(self) -> None:
        await self.set_timers([("07:00", False)])
        self.assertIsNone(self.scheduler.next_timer(local(1, 0)))


class ForcedTimerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def test_force_stops_current_run_and_starts_queue(self) -> None:
        self.make_tmp()
        settings = self.make_settings(extra_env={"FAKE_MAA_SLEEP": "0.01", "FAKE_MAA_HOLD": "30", "FAKE_MAA_RECORD": str(self.tmp / "record.jsonl")})
        controller = Controller(settings)
        await controller.startup()
        try:
            items = [{"enabled": True, "time": "07:00"}] + [{"enabled": False, "time": "00:00"}] * 7
            await controller.store.update_config({"timers": {"force": True, "items": items}}, check_rev=False)
            tasks = controller.store.tasks
            await controller.start_task(tasks[1]["id"], False)
            self.assertEqual(controller.runner.kind, "task")
            for _ in range(250):  # let the fake install its SIGTERM handler
                if any(line.text == "Connected" for line in controller.runner.lines_after(0)):
                    break
                await asyncio.sleep(0.02)
            fired = await asyncio.wait_for(controller.scheduler.tick(local(7, 0)), 15)
            self.assertTrue(fired)
            self.assertEqual((controller.runner.state, controller.runner.kind), ("running", "queue"))
            texts = [line.text for line in controller.runner.lines_after(0)]
            self.assertIn("timer 07:00: stopping the current run to start the task queue", texts)
            self.assertIn("Interrupted by user!", texts)
            for _ in range(250):  # the second fake records its input once Python has started
                runs = [record["run"] for record in self.records() if "run" in record]
                if len(runs) == 2:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(len(runs), 2)
            self.assertEqual([task["type"] for task in runs[0]["tasks"]], ["Fight"])
            self.assertEqual([task["type"] for task in runs[1]["tasks"]], ["StartUp", "Fight", "Recruit", "Infrast", "Mall", "Award"])
        finally:
            await asyncio.wait_for(controller.shutdown(), 15)
        self.assertTrue(controller.runner.idle)


if __name__ == "__main__":
    unittest.main()

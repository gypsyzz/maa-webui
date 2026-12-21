from __future__ import annotations

import asyncio
import json
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest import mock

from support import TempDirMixin, make_catalog

from maa_webui.catalog import load_catalog
from maa_webui.controller import Controller
from maa_webui.runner import Runner
from maa_webui.scheduler import Scheduler
from maa_webui.settings import Paths
from maa_webui.store import Store
from maa_webui.util import ApiError
from maa_webui.weekdays import NothingScheduled, QueuePlan, plan_queue


def local(hour: int, minute: int, day: int = 15, second: int = 5) -> datetime:
    return datetime(2026, 12, day, hour, minute, second).astimezone()


# A queue whose only enabled task runs at weekends, seen on Wednesday 2026-12-16 (game time, client type Official).
WEEKEND_ONLY = plan_queue([{"id": "a", "type": "Fight", "name": "", "enabled": True, "weekdays": [6, 7], "params": {}}], "Official", datetime(2026, 12, 16, 12, 0, tzinfo=UTC), {"Fight"})
NOTHING_TODAY = "timer 07:00: no enabled task is scheduled for Wednesday (game day 2026-12-16); nothing was started"


class SchedulerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.paths = Paths(self.tmp / "data")
        catalog = load_catalog(make_catalog(self.tmp / "catalog"))
        self.store = Store(self.paths, catalog.task_defaults)
        self.store.load()
        self.runner = Runner(self.paths.logs_dir)
        self.addCleanup(self.runner.close_log)
        self.started: list[tuple[str, bool]] = []  # (trigger, restart_game)
        self.scheduler = Scheduler(self.store, self.runner, self.fake_start, self.paths.state_json)
        await self.set_timers([("07:00", True), ("19:30", True), ("12:00", False)])

    async def fake_start(self, trigger: str, restart_game: bool = False) -> dict[str, Any]:
        self.started.append((trigger, restart_game))
        return {}

    async def set_timers(self, items: list[tuple[str, bool]], force: bool = False) -> None:
        timers = [{"enabled": enabled, "time": time} for time, enabled in items]
        timers += [{"enabled": False, "time": "00:00"}] * (8 - len(timers))
        await self.store.update_config({"timers": {"force": force, "items": timers}}, check_rev=False)

    async def test_fires_once_per_slot_and_remembers(self) -> None:
        self.assertFalse(await self.scheduler.tick(local(6, 59)))
        self.assertTrue(await self.scheduler.tick(local(7, 0)))
        self.assertFalse(await self.scheduler.tick(local(7, 0, second=25)))
        self.assertEqual(self.started, [("timer", False)])
        self.assertEqual(json.loads(self.paths.state_json.read_text())["fired"], ["2026-12-15T07:00"])
        again = Scheduler(self.store, self.runner, self.fake_start, self.paths.state_json)
        again.load_state()
        self.assertFalse(await again.tick(local(7, 0, second=45)))
        self.assertTrue(await again.tick(local(7, 0, day=16)))
        self.assertEqual(self.started, [("timer", False), ("timer", False)])
        self.assertFalse(await self.scheduler.tick(local(12, 0)))  # disabled

    async def test_busy_skips_with_one_line(self) -> None:
        self.runner.reserve("task", "x")
        self.assertTrue(await self.scheduler.tick(local(19, 30)))
        self.assertEqual(self.started, [])
        self.assertIn("timer 19:30: skipped, a run is active", [line.text for line in self.runner.lines_after(0)])
        self.runner.release("done", "info")

    def texts(self) -> list[str]:
        return [line.text for line in self.runner.lines_after(0)]

    async def test_timer_during_an_update_starts_the_queue_when_it_ends(self) -> None:
        for force in (False, True):  # timers.force never interrupts an update either
            with self.subTest(force=force):
                await self.set_timers([("07:00", True)], force=force)
                self.started.clear()
                self.scheduler.fired.clear()
                self.runner.reserve("update", "core")
                self.assertTrue(await self.scheduler.tick(local(7, 0)))
                self.assertEqual((self.started, self.runner.state), ([], "starting"))
                self.assertIn("timer 07:00: an update is running; the task queue starts when it ends (waiting at most 30 min)", self.texts())
                await self.scheduler.tick(local(7, 20))  # still updating: keeps waiting, the tick returns at once
                self.assertEqual(self.started, [])
                self.runner.release("done", "info")
                await self.scheduler.tick(local(7, 21))
                self.assertEqual(self.started, [("timer", force)])  # with force, the game is restarted after the update too
                action = "closing the game, then starting the task queue" if force else "starting the task queue"
                self.assertEqual(self.texts()[-1], f"timer 07:00: the update has ended; {action}")
                self.assertIsNone(self.scheduler.deferred)

    async def test_deferred_timer_dropped_after_the_limit(self) -> None:
        self.runner.reserve("update", "core")
        await self.scheduler.tick(local(7, 0))
        await self.scheduler.tick(local(7, 30, second=4))
        self.assertIsNotNone(self.scheduler.deferred)
        await self.scheduler.tick(local(7, 30, second=6))
        self.assertIsNone(self.scheduler.deferred)
        self.assertIn("timer 07:00: dropped, the update is still running after 30 min", self.texts())
        self.runner.release("done", "info")
        await self.scheduler.tick(local(7, 31))
        self.assertEqual(self.started, [])

    async def test_deferred_timer_meets_another_run(self) -> None:
        # The update ended and a task started before the next tick: the ordinary busy rule applies (no force: skipped).
        self.runner.reserve("update", "core")
        await self.scheduler.tick(local(7, 0))
        self.runner.release("done", "info")
        self.runner.reserve("task", "x")
        await self.scheduler.tick(local(7, 1))
        self.assertEqual(self.started, [])
        self.assertIn("timer 07:00: skipped, a run is active", self.texts())
        self.runner.release("done", "info")

    async def test_nothing_to_start_is_one_line_and_stops_nothing(self) -> None:
        # timers.force would stop the current run and close the game, and an update would defer the timer, but there is
        # nothing to start: nothing scheduled for the game day, or no task enabled at all.
        no_task = plan_queue([], "Official", datetime(2026, 12, 16, 12, 0, tzinfo=UTC), {"Fight"})
        await self.set_timers([("07:00", True)], force=True)
        for plan, line in ((WEEKEND_ONLY, ("warn", NOTHING_TODAY)), (no_task, ("error", "timer 07:00: no task is enabled"))):

            async def planned(plan: QueuePlan = plan) -> QueuePlan:
                return plan

            self.scheduler.plan_queue = planned
            for kind in (None, "task", "update"):
                with self.subTest(line=line[1], kind=kind):
                    self.scheduler.fired.clear()
                    first = self.runner.last_seq
                    if kind:
                        self.runner.reserve(kind, "x")
                    self.assertTrue(await asyncio.wait_for(self.scheduler.tick(local(7, 0)), 5))
                    self.assertEqual([(entry.level, entry.text) for entry in self.runner.lines_after(first)], [line])
                    self.assertEqual((self.started, self.scheduler.deferred), ([], None))
                    if kind:
                        self.assertEqual((self.runner.state, self.runner.kind), ("starting", kind))  # the run goes on
                        self.runner.release("done", "info")

    async def test_nothing_scheduled_when_starting_is_a_warning(self) -> None:
        # The day changed (or the queue was edited) between the check and the start: still a warning, not an error.
        async def start(trigger: str, restart_game: bool = False) -> dict[str, Any]:
            raise NothingScheduled(WEEKEND_ONLY)

        self.scheduler.start_queue = start
        await self.scheduler.tick(local(7, 0))
        last = self.runner.lines_after(0)[-1]
        self.assertEqual((last.level, last.text), ("warn", NOTHING_TODAY))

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
            await controller.start_task(tasks[1]["id"])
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
            self.assertIn("timer 07:00: closing the game, then starting the task queue", texts)
            self.assertIn("Interrupted by user!", texts)
            for _ in range(250):  # the second fake records its input once Python has started
                runs = [record["run"] for record in self.records() if "run" in record]
                if len(runs) == 2:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(len(runs), 2)
            self.assertEqual([task["type"] for task in runs[0]["tasks"]], ["Fight"])
            self.assertEqual([task["type"] for task in runs[1]["tasks"]], ["CloseDown", "StartUp", "Fight", "Recruit", "Infrast", "Mall", "Award"])
            self.assertEqual(controller.runner.label, "StartUp, Fight, Recruit, Infrast, Mall, Award")
        finally:
            await asyncio.wait_for(controller.shutdown(), 15)
        self.assertTrue(controller.runner.idle)


class PausedRunTimerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    """A timer that comes due while a run is paused (DESIGN 9.8): no rule of its own, as for any active run."""

    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.controller = Controller(self.make_settings(extra_env={"FAKE_MAA_SLEEP": "0.01", "FAKE_MAA_HOLD": "30", "FAKE_MAA_RECORD": str(self.tmp / "record.jsonl")}))
        await self.controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, self.controller.shutdown(), 15)

    async def paused_task(self, force: bool) -> None:
        items = [{"enabled": True, "time": "07:00"}] + [{"enabled": False, "time": "00:00"}] * 7
        await self.controller.store.update_config({"timers": {"force": force, "items": items}}, check_rev=False)
        await self.controller.start_task(self.controller.store.tasks[1]["id"])
        for _ in range(250):  # let the fake install its SIGTERM handler
            if any(line.text == "Connected" for line in self.controller.runner.lines_after(0)):
                break
            await asyncio.sleep(0.02)
        self.assertTrue(self.controller.runner.pause()["paused"])

    def texts(self) -> list[str]:
        return [line.text for line in self.controller.runner.lines_after(0)]

    async def test_forced_timer_stops_the_paused_run_and_starts_the_queue(self) -> None:
        await self.paused_task(force=True)
        self.assertTrue(await asyncio.wait_for(self.controller.scheduler.tick(local(7, 0)), 15))
        run = self.controller.runner.run_obj()
        self.assertEqual((run["state"], run["kind"], run["paused"]), ("running", "queue", False))
        texts = self.texts()
        self.assertIn("timer 07:00: stopping the current run to start the task queue", texts)
        self.assertIn("stopping: SIGTERM to the maa process group, then SIGCONT (it was paused)", texts)
        self.assertIn("Interrupted by user!", texts)  # woke up into the SIGTERM, well before the SIGKILL after stop_timeout
        self.assertNotIn("sending SIGKILL", " ".join(texts))
        self.assertIn("timer 07:00: closing the game, then starting the task queue", texts)

    async def test_timer_without_force_leaves_the_paused_run_alone(self) -> None:
        await self.paused_task(force=False)
        self.assertTrue(await asyncio.wait_for(self.controller.scheduler.tick(local(7, 0)), 15))
        run = self.controller.runner.run_obj()
        self.assertEqual((run["state"], run["kind"], run["paused"]), ("running", "task", True))
        self.assertEqual(self.texts()[-1], "timer 07:00: skipped, a run is active")
        self.assertEqual(len([record for record in self.records() if "run" in record]), 1)  # no queue run


class ForcedStartTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    """Timed starts and `timers.force` through the fake maa: the order of the tasks in run.json (DESIGN sections 5 and 10)."""

    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.controller = Controller(self.make_settings())
        await self.controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, self.controller.shutdown(), 15)
        self.day = 15

    async def configure(self, force: bool, post_action: str = "none") -> None:
        items = [{"enabled": True, "time": "07:00"}] + [{"enabled": False, "time": "00:00"}] * 7
        await self.controller.store.update_config({"post_action": post_action, "timers": {"force": force, "items": items}}, check_rev=False)

    async def run_tasks(self) -> list[dict[str, Any]]:
        await asyncio.wait_for(self.controller.runner.wait_idle(), 15)
        return self.records()[-1]["run"]["tasks"]

    async def fire(self) -> None:
        self.day += 1  # a new slot every time
        self.assertTrue(await self.controller.scheduler.tick(local(7, 0, day=self.day)))

    def timer_lines(self) -> list[str]:
        return [line.text for line in self.controller.runner.lines_after(0) if line.text.startswith("timer")]

    async def test_forced_timer_restarts_the_game_first(self) -> None:
        await self.configure(force=True)
        await self.fire()
        self.assertEqual(self.controller.runner.label, "StartUp, Fight, Recruit, Infrast, Mall, Award")  # the user's tasks only
        tasks = await self.run_tasks()
        self.assertEqual(tasks[:2], [{"type": "CloseDown", "params": {}}, {"type": "StartUp", "params": {"start_game_enabled": True}}])
        self.assertEqual([task["type"] for task in tasks], ["CloseDown", "StartUp", "Fight", "Recruit", "Infrast", "Mall", "Award"])
        self.assertEqual(self.timer_lines(), ["timer 07:00: closing the game, then starting the task queue"])
        texts = [line.text for line in self.controller.runner.lines_after(0)]
        self.assertIn("run (queue): CloseDown, StartUp, Fight, Recruit, Infrast, Mall, Award", texts)
        # Link Start! with the option on: no restart.
        await self.controller.start_queue()
        self.assertEqual([task["type"] for task in await self.run_tasks()], ["StartUp", "Fight", "Recruit", "Infrast", "Mall", "Award"])

    async def test_without_force_the_game_is_never_closed(self) -> None:
        await self.configure(force=False, post_action="exit_game")
        await self.fire()
        self.assertEqual([task["type"] for task in await self.run_tasks()], ["StartUp", "Fight", "Recruit", "Infrast", "Mall", "Award", "CloseDown"])
        self.assertEqual(self.timer_lines(), ["timer 07:00: starting the task queue"])

    async def test_first_task_and_post_action(self) -> None:
        await self.configure(force=True, post_action="exit_game")
        tasks = self.controller.store.tasks
        cases = (({"start_game_enabled": False}, True), ({}, True), ({"start_game_enabled": True}, True), (None, False))
        for params, startup_enabled in cases:
            with self.subTest(params=params, startup_enabled=startup_enabled):
                first = dict(tasks[0], params=params if params is not None else tasks[0]["params"], enabled=startup_enabled)
                await self.controller.store.set_tasks([first, *tasks[1:]], self.controller.store.queue_rev)
                await self.fire()
                types = [task["type"] for task in await self.run_tasks()]
                # The list's own StartUp, or none at all: the run never adds one.
                self.assertEqual(types, ["CloseDown", *(["StartUp"] if startup_enabled else []), "Fight", "Recruit", "Infrast", "Mall", "Award", "CloseDown"])

    async def test_deferred_behind_an_update(self) -> None:
        await self.configure(force=True)
        self.controller.runner.reserve("update", "core")
        await self.fire()
        self.controller.runner.release("done", "info")
        await self.controller.scheduler.tick(local(7, 5, day=self.day))
        self.assertEqual([task["type"] for task in await self.run_tasks()][:3], ["CloseDown", "StartUp", "Fight"])
        self.assertEqual(self.timer_lines()[-1], "timer 07:00: the update has ended; closing the game, then starting the task queue")


class WeekdayTimerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def start(self, without_catalog: bool = False) -> Controller:
        self.make_tmp()
        controller = Controller(self.make_settings(catalog_dir=self.tmp / "no-catalog") if without_catalog else self.make_settings())
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 15)
        items = [{"enabled": True, "time": "07:00"}] + [{"enabled": False, "time": "00:00"}] * 7
        await controller.store.update_config({"post_action": "exit_game", "timers": {"force": False, "items": items}}, check_rev=False)
        return controller

    async def only(self, controller: Controller, types: tuple[str, ...], weekdays: list[int]) -> None:
        tasks = [dict(task, enabled=task["type"] in types, weekdays=weekdays) for task in controller.store.tasks]
        await controller.store.set_tasks(tasks, controller.store.queue_rev)

    async def run_types(self, controller: Controller) -> list[str]:
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        return [task["type"] for task in self.records()[-1]["run"]["tasks"]]

    async def test_timer_follows_the_game_day(self) -> None:
        controller = await self.start()
        # Fight and Infrast (weekly schedule in the test catalog) at weekends only: nothing on Wednesday.
        await self.only(controller, ("Fight", "Infrast"), [6, 7])
        controller.clock = lambda: datetime(2026, 12, 15, 23, 0, tzinfo=UTC)  # 07:00 on Wednesday 2026-12-16 in China
        self.assertTrue(await controller.scheduler.tick(local(7, 0, day=16)))
        self.assertTrue(controller.runner.idle)
        timer_lines = [(line.level, line.text) for line in controller.runner.lines_after(0) if line.text.startswith("timer")]
        self.assertEqual(timer_lines, [("warn", NOTHING_TODAY)])
        self.assertEqual([record for record in self.records() if "run" in record], [])
        # Only Recruit (no weekly schedule) enabled, with no day in its stored list: the timer runs it.
        await self.only(controller, ("Recruit",), [])
        controller.clock = lambda: datetime(2026, 12, 16, 23, 0, tzinfo=UTC)  # 07:00 on Thursday 2026-12-17
        self.assertTrue(await controller.scheduler.tick(local(7, 0, day=17)))
        self.assertEqual(await self.run_types(controller), ["Recruit", "CloseDown"])
        await self.only(controller, ("Fight", "Infrast"), [6, 7])
        controller.clock = lambda: datetime(2026, 12, 18, 23, 0, tzinfo=UTC)  # 07:00 on Saturday 2026-12-19
        self.assertTrue(await controller.scheduler.tick(local(7, 0, day=19)))
        self.assertEqual(await self.run_types(controller), ["Fight", "Infrast", "CloseDown"])

    async def test_without_a_catalog_nothing_is_skipped(self) -> None:
        controller = await self.start(without_catalog=True)
        controller.clock = lambda: datetime(2026, 12, 15, 23, 0, tzinfo=UTC)  # Wednesday
        await self.only(controller, ("Fight", "Infrast"), [6, 7])
        self.assertEqual([task["type"] for task in (await controller.queue_plan()).run], ["Fight", "Infrast"])
        await controller.start_queue()
        self.assertEqual(await self.run_types(controller), ["Fight", "Infrast", "CloseDown"])
        # The catalog cannot be read at all: the plan skips nothing either.
        with mock.patch.object(controller.catalog, "get", side_effect=OSError("unreadable")), self.assertLogs("maa_webui.controller", "ERROR"):
            plan = await controller.queue_plan()
        self.assertEqual(([task["type"] for task in plan.run], plan.skipped), (["Fight", "Infrast"], []))


class AutoUpdateTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.paths = Paths(self.tmp / "data")
        catalog = load_catalog(make_catalog(self.tmp / "catalog"))
        self.store = Store(self.paths, catalog.task_defaults)
        self.store.load()
        self.runner = Runner(self.paths.logs_dir)
        self.addCleanup(self.runner.close_log)
        self.now = local(10, 0)
        self.updates: list[datetime] = []
        self.fail_with: ApiError | None = None
        self.scheduler = self.make_scheduler()
        await self.set_updates(interval_hours=4)  # the default is 24; these tests count in 4 h steps

    def make_scheduler(self) -> Scheduler:
        scheduler = Scheduler(self.store, self.runner, self.fake_queue, self.paths.state_json, clock=lambda: self.now, start_update=self.fake_update)
        self.store.on_config_change[:] = [scheduler.config_changed]
        return scheduler

    async def fake_queue(self, trigger: str) -> dict[str, Any]:
        return {}

    async def fake_update(self) -> dict[str, Any]:
        if self.fail_with:
            raise self.fail_with
        self.runner.reserve("update", "auto")
        self.updates.append(self.now)
        return {}

    async def set_updates(self, **values: Any) -> None:
        await self.store.update_config({"updates": values}, check_rev=False)

    async def at(self, hour: int, minute: int = 0) -> None:
        self.now = local(hour, minute)
        await self.scheduler.tick(self.now)

    def stored_anchor(self) -> str | None:
        return json.loads(self.paths.state_json.read_text())["update_anchor"]

    async def test_off_means_never(self) -> None:
        self.assertIsNone(self.scheduler.next_update())
        await self.at(23)
        self.assertEqual(self.updates, [])

    async def test_due_after_the_interval_from_switch_on(self) -> None:
        await self.set_updates(auto=True)  # at 10:00, interval 4 h
        self.assertEqual(self.stored_anchor(), local(10, 0).isoformat())
        self.assertEqual(self.scheduler.next_update(), local(14, 0).isoformat())
        await self.at(13, 59)
        self.assertEqual(self.updates, [])
        await self.at(14, 0)
        self.assertEqual(self.updates, [local(14, 0)])
        await self.at(14, 1)  # still running: not started twice
        self.assertEqual(len(self.updates), 1)
        self.now = local(14, 7)
        self.runner.release("done", "info")  # finished, whatever the result: the anchor moves to now
        self.assertEqual(self.scheduler.next_update(), local(18, 7).isoformat())
        await asyncio.sleep(0.05)  # the runner hook saves state.json in the background
        self.assertEqual(self.stored_anchor(), local(14, 7).isoformat())
        await self.at(18, 6)
        self.assertEqual(len(self.updates), 1)
        await self.at(18, 7)
        self.assertEqual(len(self.updates), 2)
        self.runner.release("done", "info")

    async def test_interval_change_keeps_the_anchor_and_off_on_sets_a_new_one(self) -> None:
        await self.set_updates(auto=True)
        self.now = local(11, 0)
        await self.set_updates(interval_hours=2)
        self.assertEqual(self.scheduler.next_update(), local(12, 0).isoformat())
        await self.at(12, 0)
        self.assertEqual(self.updates, [local(12, 0)])
        self.runner.release("done", "info")
        self.now = local(12, 30)
        await self.set_updates(auto=False)
        self.assertIsNone(self.scheduler.next_update())
        self.assertIsNone(self.stored_anchor())
        self.now = local(13, 0)
        await self.set_updates(auto=True)
        self.assertEqual(self.scheduler.next_update(), local(15, 0).isoformat())

    async def test_restart_keeps_the_schedule(self) -> None:
        await self.set_updates(auto=True)  # anchor 10:00
        self.now = local(13, 0)
        restarted = self.make_scheduler()
        restarted.load_state()
        self.scheduler = restarted
        await self.at(13, 0)
        self.assertEqual(self.updates, [])  # a restart does not trigger an update
        self.assertEqual(restarted.next_update(), local(14, 0).isoformat())
        await self.at(14, 0)
        self.assertEqual(self.updates, [local(14, 0)])
        self.runner.release("done", "info")

    async def test_old_state_json_without_anchor(self) -> None:
        self.store.on_config_change.clear()  # switched on without the scheduler seeing it (e.g. config.json edited by hand)
        await self.set_updates(auto=True)
        self.paths.state_json.write_text(json.dumps({"version": 1, "fired": ["2026-12-15T07:00"]}))
        self.now = local(9, 30)
        restarted = self.make_scheduler()
        restarted.load_state()
        self.assertEqual(restarted.fired, ["2026-12-15T07:00"])
        self.assertEqual(restarted.next_update(), local(13, 30).isoformat())
        self.assertEqual(self.stored_anchor(), local(9, 30).isoformat())

    async def test_waits_for_a_running_task(self) -> None:
        await self.set_updates(auto=True)
        self.runner.reserve("task", "x")
        await self.at(14, 0)
        await self.at(15, 0)
        self.assertEqual(self.updates, [])
        self.runner.release("done", "info")
        await self.at(15, 1)
        self.assertEqual(self.updates, [local(15, 1)])
        self.runner.release("done", "info")

    async def test_a_failed_start_counts_as_done(self) -> None:
        await self.set_updates(auto=True)
        self.fail_with = ApiError(503, "maa-cli not found")
        await self.at(14, 0)
        await self.at(14, 1)
        self.assertEqual([line.text for line in self.runner.lines_after(0)], ["automatic update: maa-cli not found"])
        self.assertEqual(self.scheduler.next_update(), local(18, 0).isoformat())


class AutoUpdateControllerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def test_automatic_update_runs_both_commands_even_when_the_first_fails(self) -> None:
        self.make_tmp()
        settings = self.make_settings(extra_env={"FAKE_MAA_SLEEP": "0.01", "FAKE_MAA_NO_SELF_UPDATE": "1", "FAKE_MAA_RECORD": str(self.tmp / "record.jsonl")})
        controller = Controller(settings)
        await controller.startup()
        try:
            await controller.store.update_config({"updates": {"auto": True, "interval_hours": 1}}, check_rev=False)
            self.assertIsNotNone(controller.state()["next_update"])
            due = datetime.fromisoformat(controller.state()["next_update"])
            await controller.scheduler.tick(due - timedelta(minutes=1))
            self.assertTrue(controller.runner.idle)
            controller.scheduler.clock = lambda: due + timedelta(minutes=2)  # when the update finishes
            await controller.scheduler.tick(due)
            self.assertEqual((controller.runner.kind, controller.runner.label), ("update", "auto"))
            await asyncio.wait_for(controller.runner.wait_idle(), 15)
            self.assertEqual(controller.runner.exit_code, 0)  # the run reports its last command, `maa update`
            texts = [line.text for line in controller.runner.lines_after(0)]
            start = texts.index("automatic update: maa self update then maa update")
            steps = [text for text in texts[start:] if text.startswith("$ ") or text.startswith("maa exited")]
            self.assertEqual([step.split(" ", 1)[0] for step in steps], ["$", "maa", "$", "maa"])
            self.assertTrue(steps[0].endswith("self update") and steps[2].endswith(" update") and not steps[2].endswith("self update"))
            self.assertEqual((steps[1], steps[3]), ("maa exited with code 1", "maa exited with code 0"))
            self.assertIn("Error: this maa-cli was built without the self-updater", texts)
            self.assertEqual([record["argv"] for record in self.records()], [["self", "update"], ["update"]])
            await asyncio.sleep(0.05)
            self.assertEqual(datetime.fromisoformat(controller.state()["next_update"]), due + timedelta(hours=1, minutes=2))  # anchor reset when it finished
        finally:
            await asyncio.wait_for(controller.shutdown(), 15)


if __name__ == "__main__":
    unittest.main()

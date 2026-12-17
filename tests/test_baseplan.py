"""The next base plan (DESIGN 9.6): an Infrast task with 自定义基建配置 moves to the next plan of its file each time its
task chain completes, as the Windows GUI does. The fake maa prints the chains as maa-cli 0.7.8 does."""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from support import TempDirMixin, write_json

from maa_webui.baseplan import BaseShift, base_shift, plan_file, read_plans
from maa_webui.controller import Controller
from maa_webui.runner import event_stream

TWO = {"plans": [{"name": "A班", "description": "", "rooms": {}}, {"name": "B班", "rooms": {}}]}
THREE = {"plans": [{"name": "A班"}, {"name": "B班"}, {"name": "C班"}]}


def infrast(filename: str = "two.json", plan_index: int | None = 0, mode: int = 10000, **extra: Any) -> dict[str, Any]:
    params: dict[str, Any] = {"mode": mode, "filename": filename, "facility": ["Mfg"]}
    if plan_index is not None:
        params["plan_index"] = plan_index
    return {"type": "Infrast", "params": params, **extra}


class PlanFileTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()

    def test_path_as_maa_cli_resolves_it(self) -> None:
        config = Path("/data/maa")
        self.assertEqual(plan_file(config, "two.json"), Path("/data/maa/infrast/two.json"))
        self.assertEqual(plan_file(config, "sub/../two.json"), Path("/data/maa/infrast/sub/../two.json"))
        self.assertEqual(plan_file(config, "/plans/two.json"), Path("/plans/two.json"))
        self.assertEqual(plan_file(config, "~/two.json"), Path("/data/maa/infrast/~/two.json"), "maa-cli does not expand ~ here")

    def test_read_plans(self) -> None:
        path = self.tmp / "plans.json"
        path.write_text('\ufeff{\n  // the shifts\n  "plans": [{"name": "A班 // x"}, /* two */ {"name": "B\\"班"}]\n}\n', encoding="utf-8")
        self.assertEqual(read_plans(path), [{"name": "A班 // x"}, {"name": 'B"班'}])
        for text in ("{", "[]", '{"plans": {}}', '{"plan": []}', "\xff"):
            with self.subTest(text=text):
                path.write_text(text, encoding="latin-1")
                with self.assertRaises(ValueError):
                    read_plans(path)
        with self.assertRaises(OSError):
            read_plans(self.tmp / "missing.json")

    def test_base_shift(self) -> None:
        self.assertEqual(base_shift("a", {"mode": 10000, "filename": "x.json"}), BaseShift("a", "x.json", 0))
        self.assertEqual(base_shift("a", {"mode": 10000, "filename": "x.json", "plan_index": 2}), BaseShift("a", "x.json", 2))
        for params in (
            {},
            {"mode": 0, "filename": "x.json"},
            {"mode": 20000, "filename": "x.json"},
            {"mode": 10000},
            {"mode": 10000, "filename": ""},
            {"mode": 10000, "filename": 3},
            {"mode": 10000, "filename": "x.json", "plan_index": True},
            {"mode": 10000, "filename": "x.json", "plan_index": 1.0},
            {"mode": "10000", "filename": "x.json"},
            None,
        ):
            self.assertIsNone(base_shift("a", params), params)


class BasePlanRunTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.data = self.tmp / "data"
        self.plans = self.data / "maa" / "infrast"
        write_json(self.plans / "two.json", TWO)
        write_json(self.plans / "three.json", THREE)
        self.controller = Controller(self.make_settings())
        await self.controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, self.controller.shutdown(), 30)

    async def set_tasks(self, tasks: list[dict[str, Any]]) -> list[str]:
        doc = await self.controller.store.set_tasks(tasks, self.controller.store.queue_rev)
        return [task["id"] for task in doc["tasks"]]

    def params(self, task_id: str) -> dict[str, Any]:
        task = self.controller.store.find_task(task_id)
        assert task is not None
        return task["params"]

    def texts(self, first: int) -> list[str]:
        return [line.text for line in self.controller.runner.lines_after(first)]

    async def wait_text(self, first: int, text: str) -> None:
        for _ in range(400):
            if text in self.texts(first):
                return
            await asyncio.sleep(0.025)
        self.fail(f"no line {text!r}")

    async def run_maa(self, start: Any = None, **env: str) -> list[str]:
        """A queue run (or `start()`) with the fake maa's FAKE_MAA_* settings; the texts of its log lines."""
        first = self.controller.runner.last_seq
        with mock.patch.dict(os.environ, {"FAKE_MAA_SLEEP": "0", **{f"FAKE_MAA_{key.upper()}": value for key, value in env.items()}}):
            await (start() if start else self.controller.start_queue())
            await asyncio.wait_for(self.controller.runner.wait_idle(), 20)
        await self.controller.base_plans.flush()
        return self.texts(first)

    @staticmethod
    def plan_lines(texts: list[str]) -> list[str]:
        return [text for text in texts if text.startswith("base plan:")]

    async def test_completed_shift_moves_on_and_wraps(self) -> None:
        (task,) = await self.set_tasks([infrast()])
        texts = await self.run_maa()
        self.assertEqual(self.params(task)["plan_index"], 1)
        self.assertEqual(self.plan_lines(texts), ["base plan: A班 is in place; the next base shift uses B班 (plan 1)"])
        self.assertLess(texts.index("Infrast Completed"), texts.index(self.plan_lines(texts)[0]))
        stored = json.loads((self.data / "queue.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["tasks"][0]["params"]["plan_index"], 1)
        texts = await self.run_maa()
        self.assertEqual(self.params(task)["plan_index"], 0)
        self.assertEqual(self.plan_lines(texts), ["base plan: B班 is in place; the next base shift uses A班 (plan 0)"])
        record = [entry for entry in self.records() if "run" in entry][-1]
        self.assertEqual(record["run"]["tasks"][0]["params"]["plan_index"], 1, "the second run used the plan the first moved to")

    async def test_rev_changes_and_the_event_is_sent(self) -> None:
        await self.set_tasks([infrast(), {"type": "Fight", "params": {}}])

        async def connected() -> bool:
            return False

        events: list[str] = []

        async def read() -> None:
            async for chunk in event_stream(self.controller.runner, self.controller.runner.last_seq, connected, keepalive=0.2):
                if chunk.startswith("event: queue"):
                    events.append(chunk)

        reader = asyncio.create_task(read())
        await asyncio.sleep(0.05)
        rev = self.controller.store.queue_rev
        await self.run_maa()
        await asyncio.sleep(0.1)
        self.controller.runner.close_streams()
        await asyncio.wait_for(reader, 5)
        self.assertEqual(events, ["event: queue\ndata: {}\n\n"])
        self.assertNotEqual(self.controller.store.queue_rev, rev)

    async def test_error_stop_and_runs_without_infrast_move_nothing(self) -> None:
        (task,) = await self.set_tasks([infrast(plan_index=1)])
        rev = self.controller.store.queue_rev
        texts = await self.run_maa(errors="[0]")
        self.assertIn("Infrast Error", texts)
        self.assertEqual((self.params(task)["plan_index"], self.plan_lines(texts), self.controller.store.queue_rev), (1, [], rev))

        first = self.controller.runner.last_seq
        with mock.patch.dict(os.environ, {"FAKE_MAA_SLEEP": "0", "FAKE_MAA_GATE": str(self.tmp / "never"), "FAKE_MAA_GATE_TYPE": "Infrast"}):
            await self.controller.start_queue()
            await self.wait_text(first, "Infrast Start")
            await self.controller.runner.stop()
            await asyncio.wait_for(self.controller.runner.wait_idle(), 20)
        await self.controller.base_plans.flush()
        self.assertEqual((self.params(task)["plan_index"], self.plan_lines(self.texts(first)), self.controller.store.queue_rev), (1, [], rev))

        await self.set_tasks([{"type": "Fight", "params": {}}, {"type": "Mall", "params": {}}])
        rev = self.controller.store.queue_rev
        texts = await self.run_maa()
        self.assertEqual((self.plan_lines(texts), self.controller.store.queue_rev), ([], rev))

    async def test_only_a_plan_file_with_several_plans_and_a_valid_index(self) -> None:
        write_json(self.plans / "one.json", {"plans": [{"name": "A班"}]})
        (self.plans / "broken.json").write_text('{"plans": [', encoding="utf-8")
        cases = [
            (infrast(mode=0), None),
            (infrast(mode=20000), None),
            (infrast("one.json"), None),
            (infrast(plan_index=5), None),
            (infrast("missing.json"), f"base plan: cannot read {self.plans / 'missing.json'} (No such file or directory); plan_index stays at 0"),
            (infrast("broken.json", plan_index=1), "cannot read"),
        ]
        for task, warning in cases:
            with self.subTest(params=task["params"]):
                (task_id,) = await self.set_tasks([task])
                before = self.params(task_id)
                first = self.controller.runner.last_seq
                texts = await self.run_maa()
                self.assertEqual(self.params(task_id), before)
                lines = [line for line in self.controller.runner.lines_after(first) if line.text.startswith("base plan:")]
                if warning is None:
                    self.assertEqual(lines, [])
                else:
                    self.assertEqual(len(lines), 1)
                    self.assertEqual(lines[0].level, "warn")
                    self.assertIn(warning, lines[0].text)
                self.assertIn("maa exited with code 0", texts, "the run itself is not disturbed")

    async def test_two_infrast_tasks_in_one_run(self) -> None:
        first, second = (await self.set_tasks([infrast(), {"type": "Fight", "params": {}}, infrast("three.json", plan_index=2)]))[0::2]
        texts = await self.run_maa()
        self.assertEqual((self.params(first)["plan_index"], self.params(second)["plan_index"]), (1, 0))
        self.assertEqual(self.plan_lines(texts), ["base plan: A班 is in place; the next base shift uses B班 (plan 1)", "base plan: C班 is in place; the next base shift uses A班 (plan 0)"])
        # The first chain fails: only the second, the run's second Infrast task, moves.
        texts = await self.run_maa(errors="[0]")
        self.assertEqual((self.params(first)["plan_index"], self.params(second)["plan_index"]), (1, 1))
        self.assertEqual(self.plan_lines(texts), ["base plan: A班 is in place; the next base shift uses B班 (plan 1)"])

    async def test_left_out_and_disabled_tasks_do_not_shift_the_count(self) -> None:
        tasks = [infrast(enabled=False), infrast("three.json", weekdays=[]), infrast("three.json", plan_index=1)]
        off, unscheduled, used = await self.set_tasks(tasks)
        await self.run_maa()
        self.assertEqual([self.params(task_id)["plan_index"] for task_id in (off, unscheduled, used)], [0, 0, 2])

    async def test_single_task_run(self) -> None:
        other, task = await self.set_tasks([infrast(), infrast("three.json", plan_index=1, enabled=False)])
        texts = await self.run_maa(lambda: self.controller.start_task(task))
        self.assertEqual((self.params(other)["plan_index"], self.params(task)["plan_index"]), (0, 2))
        self.assertEqual(self.plan_lines(texts), ["base plan: B班 is in place; the next base shift uses C班 (plan 2)"])

    async def test_stored_task_changed_during_the_run_keeps_the_users_value(self) -> None:
        changes = {
            "plan_index edited": lambda task: task["params"].update(plan_index=2),
            "mode changed": lambda task: task["params"].update(mode=0),
            "file changed": lambda task: task["params"].update(filename="two.json"),
            "deleted": None,
        }
        for number, (name, change) in enumerate(changes.items()):
            with self.subTest(name):
                gate = self.tmp / f"gate-{number}"
                (task_id,) = await self.set_tasks([infrast("three.json")])
                first = self.controller.runner.last_seq
                with mock.patch.dict(os.environ, {"FAKE_MAA_SLEEP": "0", "FAKE_MAA_GATE": str(gate), "FAKE_MAA_GATE_TYPE": "Infrast"}):
                    await self.controller.start_queue()
                    await self.wait_text(first, "Infrast Start")
                    tasks = self.controller.store.tasks
                    if change is None:
                        tasks = []
                    else:
                        change(tasks[0])
                    await self.controller.store.set_tasks(tasks, self.controller.store.queue_rev)
                    expected = self.controller.store.tasks
                    gate.touch()
                    await asyncio.wait_for(self.controller.runner.wait_idle(), 20)
                await self.controller.base_plans.flush()
                self.assertIn("Infrast Completed", self.texts(first))
                self.assertEqual(self.controller.store.tasks, expected)
                self.assertEqual(self.plan_lines(self.texts(first)), [])

    async def test_a_later_failure_or_stop_keeps_the_move(self) -> None:
        task, _ = await self.set_tasks([infrast(), {"type": "Mall", "params": {}}])
        texts = await self.run_maa(mode="fail")
        self.assertIn("maa exited with code 1", texts)
        self.assertEqual(self.params(task)["plan_index"], 1)

        first = self.controller.runner.last_seq
        with mock.patch.dict(os.environ, {"FAKE_MAA_SLEEP": "0", "FAKE_MAA_GATE": str(self.tmp / "never"), "FAKE_MAA_GATE_TYPE": "Mall"}):
            await self.controller.start_queue()
            await self.wait_text(first, "Mall Start")
            await self.controller.base_plans.flush()
            self.assertEqual(self.params(task)["plan_index"], 0, "moved at once, while the run goes on")
            await self.controller.runner.stop()
            await asyncio.wait_for(self.controller.runner.wait_idle(), 20)
        self.assertEqual(self.params(task)["plan_index"], 0)

    async def test_relative_and_absolute_file(self) -> None:
        unnamed = {"plans": [{"rooms": {}}, {"name": "  "}, {"name": "B\n班"}]}
        write_json(self.plans / "sub" / "rel.json", unnamed)
        absolute = write_json(self.tmp / "elsewhere" / "abs.json", unnamed)
        relative, outside = await self.set_tasks([infrast("sub/rel.json"), infrast(str(absolute), plan_index=1)])
        texts = await self.run_maa()
        self.assertEqual((self.params(relative)["plan_index"], self.params(outside)["plan_index"]), (1, 2))
        self.assertEqual(self.plan_lines(texts), ["base plan: plan 0 is in place; the next base shift uses plan 1", "base plan: plan 1 is in place; the next base shift uses B 班 (plan 2)"])


if __name__ == "__main__":
    unittest.main()

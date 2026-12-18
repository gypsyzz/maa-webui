"""The longer waits for the game's server (DESIGN 5): the task file generated from the resource's layers, the rule each
step must meet, MaaCore's prefixes, the cache, and the runs that load it."""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from typing import Any
from unittest import mock

from support import TempDirMixin, make_fake_maa, write_json
from test_permits import recruit_tasks

from maa_webui import permits, stock, waits
from maa_webui.controller import Controller
from maa_webui.render import render_profile
from maa_webui.resource import ResourceIndex
from maa_webui.synthesis import TASK_FILE

WORKSHOP = "MiniGame@MaterialSynthesis@Start"
LOOPS = waits.WAIT_LOOKS - 1


def step_tasks(step: str) -> dict[str, dict[str, Any]]:
    """A step as MaaCore has it, a tap with two next screens that are real recognitions, and those screens."""
    return {step: {"action": "ClickSelf", "next": [f"{step}Done", f"{step}Other"]}, f"{step}Done": {}, f"{step}Other": {"algorithm": "OcrDetect", "text": ["x"]}}


def all_steps() -> dict[str, dict[str, Any]]:
    tasks: dict[str, dict[str, Any]] = {"LoadingText": {"algorithm": "OcrDetect", "next": ["LoadingText"]}, "Stop": {"algorithm": "JustReturn", "action": "Stop"}}
    for step in waits.STEPS:
        tasks.update(step_tasks(step))
    return tasks


def names(step: str) -> tuple[str, str]:
    first = waits.NAME_PREFIX + step.replace("@", "-")
    return first, f"{first}-Loop"


def as_loaded(tasks: dict[str, dict[str, Any]], generated: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The tasks once maa-cli has loaded the generated file as user resource after them."""
    merged = {name: dict(task) for name, task in tasks.items()}
    waits.merge(merged, generated)
    return merged


class GenerateTest(unittest.TestCase):
    def test_override_and_wait_tasks(self) -> None:
        first, loop = names(WORKSHOP)
        nexts = [f"{WORKSHOP}Done", f"{WORKSHOP}Other"]
        self.assertEqual(
            waits.generate(step_tasks(WORKSHOP), steps=(WORKSHOP,)),
            {
                WORKSHOP: {"next": [*nexts, first]},
                first: {"algorithm": "JustReturn", "reduceOtherTimes": [f"{loop}*{LOOPS}"], "next": [*nexts, loop]},
                loop: {"algorithm": "JustReturn", "maxTimes": LOOPS, "next": [*nexts, loop], "exceededNext": nexts},
            },
            "the step's own screens first, so one that is there is taken as before; after the last look MaaCore's own retries decide",
        )

    def test_every_listed_step_with_real_recognitions_waits(self) -> None:
        generated = waits.generate(all_steps())
        self.assertEqual({name for name in generated if not name.startswith(waits.NAME_PREFIX)}, set(waits.STEPS))
        self.assertEqual(len(generated), 3 * len(waits.STEPS))

    def test_the_rule_is_enforced_for_each_step(self) -> None:
        extra = {
            "JustReturnTask": {"algorithm": "JustReturn", "postDelay": 2000},
            "StopTask": {"action": "Stop"},
            "ButtonWait": {"baseTask": "LoadingText", "next": ["ButtonWait", "Stop"]},
            "InheritsJustReturn": {"baseTask": "JustReturnTask"},
        }
        bad_nexts = {
            "a JustReturn task": "JustReturnTask",
            "a task that inherits JustReturn": "InheritsJustReturn",
            "a task that stops": "StopTask",
            "MaaCore's Stop": "Stop",
            "#self": "#self",
            "an expression": "Other#next",
            "a repeat": "Other*2",
            "a task that does not exist": "NoSuchTask",
            "the band, under the step's prefix": "Fight@LoadingText",
            "a wait derived from the band": "ButtonWait",
        }
        for step in waits.STEPS:
            for what, bad in bad_nexts.items():
                with self.subTest(step=step, next=what):
                    tasks = {**all_steps(), **extra}
                    tasks[step] = {"action": "ClickSelf", "next": [f"{step}Done", bad]}
                    generated = waits.generate(tasks)
                    self.assertNotIn(step, generated)
                    self.assertFalse(set(names(step)) & set(generated))
                    self.assertEqual(len(generated), 3 * (len(waits.STEPS) - 1), "the other steps still wait")

    def test_steps_left_out(self) -> None:
        step = "VisitNext"
        cases: dict[str, Any] = {
            "no longer in the resource": lambda tasks: tasks.pop(step),
            "no next": lambda tasks: tasks[step].pop("next"),
            "an empty next": lambda tasks: tasks[step].update(next=[]),
            "no tap": lambda tasks: tasks[step].update(action="DoNothing"),
            "a broken next": lambda tasks: tasks[step].update(next="VisitNextDone"),
            "an expression in onErrorNext": lambda tasks: tasks[step].update(onErrorNext=["#back"]),
            "a base task that goes round": lambda tasks: tasks.update({step: {"baseTask": step, "action": "ClickSelf"}}),
            "the wait's name taken": lambda tasks: tasks.update({names(step)[1]: {}}),
        }
        for what, change in cases.items():
            with self.subTest(what), self.assertLogs("maa_webui.waits", "DEBUG") as logged:
                tasks = all_steps()
                change(tasks)
                generated = waits.generate(tasks)
                self.assertNotIn(step, generated)
                self.assertIn(step, "\n".join(logged.output))
                self.assertEqual(len(generated), 3 * (len(waits.STEPS) - 1))

    def test_inherited_next_is_written_as_maacore_gives_it(self) -> None:
        tasks = {
            "Base": {"action": "ClickSelf", "next": ["Done", "Fight@Done", "Base@Done"]},
            "Done": {},
            "ByBaseTask": {"baseTask": "Base", "roi": [0, 0, 1, 1]},
            "Fight@Base": {"roi": [0, 0, 1, 1]},
        }
        generated = waits.generate(tasks, steps=("ByBaseTask", "Fight@Base"))
        self.assertEqual(generated["ByBaseTask"]["next"], ["Done", "Fight@Done", "Base@Done", names("ByBaseTask")[0]], "baseTask: the base's next as it is")
        self.assertEqual(generated["Fight@Base"]["next"], ["Fight@Done", "Fight@Done", "Fight@Base@Done", names("Fight@Base")[0]], "A@B: B's next with the prefix, except where it is there already")

    def test_the_override_reaches_the_step_under_every_prefix_and_changes_nothing_else(self) -> None:
        tasks = {
            **step_tasks("VisitNext"),
            "VisitNext": {"action": "ClickSelf", "next": ["VisitNextDone", "VisitNext"], "onErrorNext": ["Stop"]},
            "Stop": {"algorithm": "JustReturn", "action": "Stop"},
            "Again": {"baseTask": "VisitNext", "next": ["VisitNextDone"]},
            "Retry": {"baseTask": "VisitNext"},
            "Other": {"next": ["VisitNext", "Fight@VisitNext"]},
        }
        generated = waits.generate(tasks, steps=("VisitNext",))
        loaded = as_loaded(tasks, generated)
        first, loop = names("VisitNext")
        for prefix in ("", "Fight", "Award@Mail"):
            with self.subTest(prefix=prefix):
                run = f"{prefix}@" if prefix else ""
                self.assertEqual(waits.task_list(loaded, f"{run}VisitNext", "next"), [f"{run}VisitNextDone", f"{run}VisitNext", f"{run}{first}"])
                self.assertEqual(waits.task_list(loaded, f"{run}{first}", "next"), [f"{run}VisitNextDone", f"{run}VisitNext", f"{run}{loop}"])
                self.assertEqual(waits.task_list(loaded, f"{run}{first}", "reduceOtherTimes"), [f"{run}{loop}*{LOOPS}"], "it sets back the count of the loop as it is run, under the same prefix")
                self.assertEqual(waits.task_list(loaded, f"{run}{loop}", "next"), [f"{run}VisitNextDone", f"{run}VisitNext", f"{run}{loop}"])
                self.assertEqual(waits.task_list(loaded, f"{run}{loop}", "exceededNext"), [f"{run}VisitNextDone", f"{run}VisitNext"])
                self.assertEqual(waits.task_list(loaded, f"{run}{loop}", "onErrorNext"), ["Stop" if not run else f"{run}Stop"], "a failure ends where the step's own would")
                self.assertEqual((waits.field(loaded, f"{run}{loop}", "algorithm", None), waits.field(loaded, f"{run}{loop}", "maxTimes", None)), ("JustReturn", LOOPS))
                self.assertEqual(waits.field(loaded, f"{run}VisitNext", "action", None), "ClickSelf")
        self.assertEqual(waits.task_list(loaded, "Retry", "next"), [*waits.task_list(loaded, "VisitNext", "next")], "a task that inherits the step's next is the same tap and waits as well")
        for name in ("Again", "Other", "VisitNextDone", "Stop"):
            with self.subTest(unchanged=name):
                self.assertEqual(loaded[name], tasks[name])
        self.assertEqual(set(loaded) - set(tasks), {first, loop})
        self.assertEqual(loaded["VisitNext"], {**tasks["VisitNext"], "next": ["VisitNextDone", "VisitNext", first]}, "only the step's next changes")

    def test_names_of_their_own(self) -> None:
        generated = waits.generate(all_steps())
        own = set(generated) - set(waits.STEPS)
        self.assertFalse(any("@" in name for name in own), "no template inheritance from a task of MaaCore's")
        self.assertTrue(all(waits.PLAIN_NAME.match(name) for name in own))
        # MaaCore does not load a folder of task files that share a task (TaskData::load), and that folder is maa-cli's
        # user resource: the three files a run may get never do, whatever each generates.
        reading = permits.generate({**all_steps(), **recruit_tasks()})
        self.assertTrue(reading)
        # The hook's file as a run with 库存合成 has it: its own tasks and one per item.
        hook = json.loads(stock.task_file(TASK_FILE.read_bytes(), [("30115", 30)], {"30115": {"name": "聚合剂", "rarity": 3, "sort": 1, "formula": {}}}))
        self.assertIn("MaaWebuiStockFind30115", hook)
        for first, second in ((generated, hook), (reading, hook), (generated, reading)):
            self.assertFalse(set(first) & set(second), "maa-cli refuses a user resource whose files share a task")
        self.assertNotIn(permits.BEGIN, waits.STEPS)


class LayersTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.installed = self.tmp / "resource"
        self.hot = self.tmp / "MaaResource" / "resource"
        self.dirs = [self.installed, self.hot]
        write_json(self.installed / "tasks" / "tasks.json", {**step_tasks("VisitNext"), "Later": {}})
        write_json(self.installed / "tasks" / "MiniGame" / "MaterialSynthesis.json", step_tasks(WORKSHOP))

    def generated(self, client_type: str = "Official") -> dict[str, Any]:
        data = waits.task_file(self.dirs, client_type)
        return json.loads(data) if data is not None else {}

    def test_layers_in_maacores_order(self) -> None:
        self.assertEqual(self.generated()["VisitNext"]["next"], ["VisitNextDone", "VisitNextOther", names("VisitNext")[0]])
        # The hot update replaces only the fields it names; a task with baseTask replaces the whole task.
        write_json(self.hot / "tasks" / "hotfix" / "fix.json", {"VisitNext": {"next": ["VisitNextDone", "Later"]}, WORKSHOP: {"baseTask": "Later"}})
        generated = self.generated()
        self.assertEqual(generated["VisitNext"]["next"], ["VisitNextDone", "Later", names("VisitNext")[0]])
        self.assertNotIn(WORKSHOP, generated, "no tap any more")
        # A client's own folder: its fields count, and one that sets the step's next comes after the web UI's file.
        write_json(self.installed / "global" / "YoStarEN" / "resource" / "tasks" / "tasks.json", {"VisitNext": {"roi": [0, 0, 9, 9]}, "LaterDone": {}})
        write_json(self.hot / "global" / "YoStarEN" / "resource" / "tasks" / "tasks.json", {"Later": {"algorithm": "JustReturn"}})
        self.assertNotIn("VisitNext", self.generated("YoStarEN"), "its next screen is no recognition for this client")
        self.assertIn("VisitNext", self.generated("Official"))
        self.assertIn("VisitNext", self.generated("Bilibili"), "Bilibili has no folder of its own")
        write_json(self.hot / "global" / "YoStarJP" / "resource" / "tasks" / "tasks.json", {"VisitNext": {"next": ["VisitNextDone"]}})
        self.assertNotIn("VisitNext", self.generated("YoStarJP"))

    def test_tasks_json_of_a_layer_without_a_folder(self) -> None:
        write_json(self.hot / "tasks.json", {"VisitNext": {"next": ["Later"]}})
        self.assertEqual(self.generated()["VisitNext"]["next"], ["Later", names("VisitNext")[0]])

    def test_broken_resource_file(self) -> None:
        for content in ("{not json", "[1, 2]", '{"VisitNext": 3}'):
            with self.subTest(content=content), self.assertLogs("maa_webui.waits", "WARNING"):
                (self.hot / "tasks").mkdir(parents=True, exist_ok=True)
                (self.hot / "tasks" / "broken.json").write_text(content, encoding="utf-8")
                self.assertIsNone(waits.task_file(self.dirs, "Official"))

    def test_nothing_to_wait_for(self) -> None:
        write_json(self.installed / "tasks" / "tasks.json", {"Later": {}})
        (self.installed / "tasks" / "MiniGame" / "MaterialSynthesis.json").unlink()
        self.assertIsNone(waits.task_file(self.dirs, "Official"))
        self.assertIsNone(waits.task_file([self.tmp / "missing"], "Official"))


class CacheTest(TempDirMixin, unittest.TestCase):
    def test_generated_again_only_when_a_task_file_changes(self) -> None:
        self.make_tmp()
        installed = self.tmp / "resource"
        write_json(installed / "tasks" / "tasks.json", step_tasks("VisitNext"))
        index = ResourceIndex(lambda: [installed])
        with mock.patch.object(waits, "task_file", wraps=waits.task_file) as generate:
            first = index.waits_sync("Official")
            self.assertEqual(index.waits_sync("Official"), first)
            self.assertEqual(generate.call_count, 1)
            index.waits_sync("YoStarEN")
            self.assertEqual(generate.call_count, 2, "one per client type")
            write_json(installed / "tasks" / "tasks.json", {**step_tasks("VisitNext"), "VisitNext": {"action": "ClickSelf", "next": ["VisitNextDone"]}})
            changed = index.waits_sync("Official")
            self.assertEqual(generate.call_count, 3)
            self.assertNotEqual(changed, first)
            write_json(installed / "global" / "YoStarEN" / "resource" / "tasks" / "tasks.json", {"VisitNext": {"next": ["VisitNextDone"]}})
            self.assertIsNone(index.waits_sync("YoStarEN"))
            self.assertEqual(index.waits_sync("Official"), changed)
            self.assertEqual(generate.call_count, 4, "the client's folder is part of its own signature only")


class RunTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    """Every kind of maa run loads the file through maa-cli's user resource; updates and an older maa-cli do not."""

    async def asyncSetUp(self) -> None:
        self.make_tmp()

    async def controller(self, **overrides: Any) -> Controller:
        settings = self.make_settings(**overrides)
        write_json(settings.resource_dir / "tasks" / "Waits.json", {**step_tasks("VisitNext"), **step_tasks(WORKSHOP)})
        controller = Controller(settings)
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 30)
        await controller.store.set_tasks([{"type": "Award", "params": {}}, {"type": "Mall", "params": {}}], controller.store.queue_rev)
        return controller

    async def run_maa(self, controller: Controller, start: Any) -> dict[str, Any]:
        with mock.patch.dict(os.environ, {"FAKE_MAA_SLEEP": "0"}):
            await start
            await asyncio.wait_for(controller.runner.wait_idle(), 20)
        return [entry for entry in self.records() if entry["argv"][:1] == ["run"]][-1]

    def starts(self, controller: Controller) -> dict[str, Any]:
        task_id = controller.store.tasks[1]["id"]
        return {
            "queue": lambda: controller.start_queue(),
            "timer": lambda: controller.start_queue("timer", restart_game=True),
            "single task": lambda: controller.start_task(task_id),
            "牛杂": lambda: controller.start_niuza("GreenTicket@Store@Begin", {}),
            "workshop with 合成数量 0": lambda: controller.start_niuza("MiniGame@MaterialSynthesis@Begin", {"count": 0}),
        }

    async def test_every_run_kind(self) -> None:
        controller = await self.controller()
        expected = waits.task_file(controller.settings.resource_dirs(), "Official")
        assert expected is not None
        self.assertIn(WORKSHOP, json.loads(expected))
        for kind, start in self.starts(controller).items():
            with self.subTest(kind):
                record = await self.run_maa(controller, start())
                self.assertEqual(record["profile"]["resource"], {"user_resource": True})
                self.assertEqual(record["user_resource"], ["tasks/maa_webui_waits.json"], "the hook's file only with the hook (tests/test_synthesis.py)")
                self.assertEqual(controller.paths.waits_task_file.read_bytes(), expected)
                self.assertEqual(record["hook_env"], [])

    async def test_an_older_maa_cli(self) -> None:
        bin_dir = self.tmp / "old-cli"
        bin_dir.mkdir()
        controller = await self.controller(maa_bin=str(make_fake_maa(bin_dir, user_resource=False)))
        for kind, start in self.starts(controller).items():
            with self.subTest(kind):
                record = await self.run_maa(controller, start())
                self.assertEqual(record["profile"], render_profile(controller.store.config), "the profile of every run before: no resource key")
                self.assertIsNone(record["user_resource"])

    async def test_a_problem_starts_the_run_as_before(self) -> None:
        controller = await self.controller()
        self.addCleanup(mock.patch.stopall)
        await self.run_maa(controller, controller.start_queue())
        self.assertTrue(controller.paths.waits_task_file.exists())
        resource = controller.settings.resource_dir
        for what, change in (
            ("a broken task file", lambda: (resource / "tasks" / "Waits.json").write_text("{", encoding="utf-8")),
            ("no step of the list", lambda: write_json(resource / "tasks" / "Waits.json", {"Other": {}})),
            ("an error while generating", lambda: mock.patch.object(controller.resource, "waits_sync", side_effect=RuntimeError("boom")).start()),
        ):
            with self.subTest(what):
                change()
                record = await self.run_maa(controller, controller.start_queue())
                self.assertEqual(record["profile"], render_profile(controller.store.config))
                self.assertIsNone(record["user_resource"], "the earlier run's file is gone")
                self.assertEqual([task["type"] for task in record["run"]["tasks"]], ["Award", "Mall"])

    async def test_updates_untouched(self) -> None:
        controller = await self.controller()
        with mock.patch.object(controller.resource, "waits_sync", wraps=controller.resource.waits_sync) as generate:
            with mock.patch.dict(os.environ, {"FAKE_MAA_SLEEP": "0"}):
                await controller.start_update("hot-update")
                await asyncio.wait_for(controller.runner.wait_idle(), 20)
            self.assertEqual(generate.call_count, 0)
            self.assertFalse(controller.paths.waits_task_file.exists())
            await self.run_maa(controller, controller.start_queue())
            self.assertEqual(generate.call_count, 1)


if __name__ == "__main__":
    unittest.main()

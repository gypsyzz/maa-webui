"""The wait for the game's server in the backend (DESIGN 7.3): every run of maa preloads the hook with MAA_WEBUI_SERVER_WAIT=1,
updates never do, and a run is never refused for it.

The fake compiler and MaaCore folder of test_synthesis.py stand in, so these tests need no C compiler
(test_server_wait_hook.py builds the real hook).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import time
import unittest
import warnings
from pathlib import Path
from typing import Any
from unittest import mock

from test_scheduler import local
from test_stock import write_items
from test_synthesis import SynthesisFixture, library_bytes

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui import synthesis
from maa_webui.app import create_app
from maa_webui.controller import Controller
from maa_webui.synthesis import COUNT_ENV, REQUIRED_SYMBOLS, SERVER_WAIT_ENV, SERVER_WAIT_SYMBOLS, SERVER_WAIT_TIMES_ENV, STOCK_SYMBOLS, SynthesisHook

BASE = "http://127.0.0.1:3001"
WRITE = {"X-MAA-WebUI": "1"}
OFF = "the wait for the game's server is off for this run: "


def full_library() -> bytes:
    """A MaaCore with every name the hook replaces or calls."""
    return library_bytes(*REQUIRED_SYMBOLS) + b"\0" + b"\0".join([*STOCK_SYMBOLS.values(), *SERVER_WAIT_SYMBOLS.values()]) + b"\0"


class WaitFixture(SynthesisFixture):
    def make_wait_fixture(self) -> None:
        self.make_fixture()
        self.library.write_bytes(full_library())
        self.asked: list[list[str]] = []
        real = synthesis.run_command

        async def counting(argv: list[str], *args: Any, **kwargs: Any) -> Any:
            if argv[1:3] == ["dir", "library"]:
                self.asked.append(argv)
            return await real(argv, *args, **kwargs)

        patcher = mock.patch.object(synthesis, "run_command", counting)
        patcher.start()
        self.addCleanup(patcher.stop)


class EnvTest(WaitFixture, unittest.TestCase):
    def setUp(self) -> None:
        self.make_wait_fixture()
        self.settings = self.fixture_settings()
        self.hook = SynthesisHook(self.settings)

    def wait_env(self, env: dict[str, str] | None = None, hook: SynthesisHook | None = None) -> tuple[dict[str, str], str | None]:
        return asyncio.run((hook or self.hook).server_wait_env(env if env is not None else self.settings.child_env()))

    def test_on_and_built_once(self) -> None:
        target = str(self.settings.paths.synthesis_hook)
        self.assertEqual(self.wait_env(), ({SERVER_WAIT_ENV: "1", "LD_PRELOAD": target}, None))
        self.assertEqual(len(self.compiles()), 1)
        self.assertRegex(self.compiles()[0], r"\S+/native/server_wait\.c -ldl$")
        # Already built and checked: no compiler, no `maa dir library`, no scan of MaaCore.
        with mock.patch.object(synthesis, "missing_symbols", side_effect=AssertionError("scanned again")):
            started = time.monotonic()
            self.assertEqual(self.wait_env({"LD_PRELOAD": "/opt/other.so"}), ({SERVER_WAIT_ENV: "1", "LD_PRELOAD": f"/opt/other.so:{target}"}, None))
            self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual((len(self.compiles()), len(self.asked)), (1, 1))
        # The crafting parts put the hook there already: it is not added twice.
        self.assertEqual(self.wait_env({"LD_PRELOAD": f"/opt/other.so:{target}"}), ({SERVER_WAIT_ENV: "1"}, None))

    def test_never_raises(self) -> None:
        cases: list[tuple[str, Any, str]] = [
            ("no compiler", lambda: SynthesisHook(self.fixture_settings(cc=str(self.tmp / "no-such-cc"))), "no C compiler to build the hook"),
            ("data path", lambda: SynthesisHook(self.fixture_settings(data_dir=self.tmp / "my data")), "space or colon"),
        ]
        for name, make, reason in cases:
            with self.subTest(case=name):
                env, off = self.wait_env({}, make())
                self.assertEqual(env, {})
                self.assertIn(reason, off or "")
        self.cc_fail.touch()
        env, off = self.wait_env()
        self.assertEqual(env, {})
        self.assertIn("building the hook failed", off or "")
        self.assertFalse(self.settings.paths.synthesis_hook.exists())

    def test_not_linux_or_not_x86_64(self) -> None:
        with mock.patch.object(synthesis.sys, "platform", "darwin"):
            self.assertEqual(self.wait_env(), ({}, "it needs Linux (LD_PRELOAD)"))
        with mock.patch.object(synthesis.platform, "machine", return_value="aarch64"):
            self.assertEqual(self.wait_env(), ({}, "it is written for MaaCore on x86-64, this machine is aarch64"))
        self.assertEqual(self.compiles(), [])

    def test_maacore_without_the_names_needs_no_build(self) -> None:
        self.library.write_bytes(library_bytes(*REQUIRED_SYMBOLS) + b"\0" + b"\0".join(STOCK_SYMBOLS.values()))
        self.assertEqual(self.wait_env(), ({}, "the installed MaaCore has no Controller::get_image, InstHelper::need_exit (MaaCore changed)"))
        self.assertEqual(self.compiles(), [])
        # Crafting does not need them.
        self.assertEqual(asyncio.run(self.hook.run_env(3, {}))[COUNT_ENV], "3")
        asyncio.run(self.hook.check_stock())

    def test_crafting_names_missing_leave_the_wait_on(self) -> None:
        self.library.write_bytes(library_bytes("synthesize_material") + b"\0" + b"\0".join(SERVER_WAIT_SYMBOLS.values()) + b"\0")
        self.assertIsNone(self.wait_env()[1])
        with self.assertRaises(synthesis.HookUnavailable):
            asyncio.run(self.hook.run_env(3, {}))

    def test_maacore_not_found_is_asked_once_until_an_update(self) -> None:
        settings = self.fixture_settings()
        del settings.extra_env["FAKE_MAA_LIBRARY_DIR"]
        hook = SynthesisHook(settings)
        for _ in range(2):
            env, off = self.wait_env({}, hook)
            self.assertEqual(env, {})
            self.assertIn("cannot find MaaCore", off or "")
        self.assertEqual(len(self.asked), 1)
        hook.invalidate()
        self.wait_env({}, hook)
        self.assertEqual(len(self.asked), 2)

    def test_never_inherited(self) -> None:
        with mock.patch.dict(os.environ, {SERVER_WAIT_ENV: "1", SERVER_WAIT_TIMES_ENV: "1,2,3"}):
            env = self.settings.child_env()
        self.assertNotIn(SERVER_WAIT_ENV, env)
        self.assertNotIn(SERVER_WAIT_TIMES_ENV, env)


class RunTest(WaitFixture, unittest.TestCase):
    """Runs through the API with the fake maa: the environment each kind of run gets."""

    def setUp(self) -> None:
        self.make_wait_fixture()
        self.settings = self.fixture_settings()
        write_items(self.settings.resource_dir)
        self.client = TestClient(create_app(self.settings), base_url=BASE)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.hook = str(self.settings.paths.synthesis_hook)

    def wait_idle(self) -> None:
        deadline = time.monotonic() + 20
        while self.client.get("/api/state").json()["run"]["state"] != "idle":
            self.assertLess(time.monotonic(), deadline, "the run did not end")
            time.sleep(0.05)

    def start(self, body: dict[str, Any], path: str = "/api/run") -> dict[str, Any]:
        response = self.client.post(path, json=body, headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        self.wait_idle()
        return self.records()[-1]

    def set_queue(self, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rev = self.client.get("/api/queue").json()["rev"]
        response = self.client.put("/api/queue", json={"tasks": tasks, "rev": rev}, headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["tasks"]

    def log_lines(self) -> list[tuple[str, str]]:
        return [(line["level"], line["text"]) for line in self.client.get("/api/log").json()["lines"]]

    def assert_wait_only(self, record: dict[str, Any]) -> None:
        self.assertEqual((record["LD_PRELOAD"], record["MAA_WEBUI_SERVER_WAIT"], record["hook_env"]), (self.hook, "1", []), record["argv"])

    def test_every_kind_of_run_but_updates(self) -> None:
        tasks = self.set_queue([{"type": "Award", "params": {}, "enabled": True}, {"type": "Mall", "params": {}, "enabled": False}])
        self.assert_wait_only(self.start({"kind": "queue"}))
        self.assert_wait_only(self.start({"kind": "task", "id": tasks[1]["id"]}))
        self.assert_wait_only(self.start({"kind": "niuza", "value": "GreenTicket@Store@Begin", "options": {}}))
        # 缺口材料合成 with 合成数量 0 crafts as MaaCore does: the wait, none of the crafting variables.
        record = self.start({"kind": "niuza", "value": "MiniGame@MaterialSynthesis@Begin", "options": {"count": 0}})
        self.assert_wait_only(record)
        self.assertEqual(record["profile"]["resource"], {"user_resource": True}, "the longer wait for 获得物资 as before")
        before = len(self.records())
        self.start({"target": "all"}, "/api/update")
        updates = self.records()[before:]
        self.assertEqual([entry["argv"] for entry in updates], [["self", "update"], ["update"]])
        for entry in updates:
            self.assertEqual((entry["LD_PRELOAD"], entry["MAA_WEBUI_SERVER_WAIT"]), (None, None))
        self.assertEqual(len(self.compiles()), 1, "built once")
        self.assertFalse([text for level, text in self.log_lines() if text.startswith(OFF)])

    def test_crafting_runs_keep_their_variables(self) -> None:
        record = self.start({"kind": "niuza", "value": "MiniGame@MaterialSynthesis@Begin", "options": {"count": 12}})
        self.assertEqual((record["LD_PRELOAD"], record["MAA_WEBUI_SYNTHESIS_COUNT"], record["MAA_WEBUI_SERVER_WAIT"]), (self.hook, "12", "1"), "the hook once")
        self.assertEqual(record["hook_env"], ["MAA_WEBUI_SYNTHESIS_COUNT", "MAA_WEBUI_SYNTHESIS_READINGS"])
        self.set_queue([{"type": "StockCraft", "params": {"gold": True, "gold_target": 30}, "enabled": True}])
        with mock.patch.dict(os.environ, {"FAKE_MAA_DEPOT": json.dumps([{"30165": 16}])}):
            self.start({"kind": "queue"})
        runs = [entry for entry in self.records() if "run" in entry]
        self.assertEqual((runs[-1]["LD_PRELOAD"], runs[-1]["MAA_WEBUI_SERVER_WAIT"]), (self.hook, "1"))
        self.assertEqual(runs[-1]["hook_env"], ["MAA_WEBUI_STOCK_PLANS", "MAA_WEBUI_STOCK_RUNS", "MAA_WEBUI_SYNTHESIS_READINGS"])
        self.assertEqual(len(self.compiles()), 1)

    def test_a_run_without_the_wait_starts_as_before(self) -> None:
        self.set_queue([{"type": "Award", "params": {}, "enabled": True}])
        for name, prepare, reason in (
            ("no compiler", lambda: setattr(self.client.app.state.controller.synthesis, "settings", dataclasses.replace(self.settings, cc=str(self.tmp / "no-such-cc"))), "no C compiler to build the hook"),
            ("unknown MaaCore", lambda: self.library.write_bytes(library_bytes(*REQUIRED_SYMBOLS)), "the installed MaaCore has no Controller::get_image"),
        ):
            with self.subTest(case=name):
                prepare()
                record = self.start({"kind": "queue"})
                self.assertEqual((record["LD_PRELOAD"], record["MAA_WEBUI_SERVER_WAIT"]), (None, None))
                off = [(level, text) for level, text in self.log_lines() if text.startswith(OFF)]
                self.assertEqual(off[-1][0], "warn")
                self.assertIn(reason, off[-1][1])
        lines = [text for _, text in self.log_lines()]
        self.assertEqual(lines.index(off[-1][1]) + 1, lines.index("run (queue): Award", lines.index(off[-1][1])), "one line before the run's own")
        self.assertEqual(self.compiles(), [])


class TimedRunTest(WaitFixture, unittest.IsolatedAsyncioTestCase):
    async def test_a_timer_run_waits_too(self) -> None:
        self.make_wait_fixture()
        controller = Controller(self.fixture_settings())
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 15)
        items = [{"enabled": True, "time": "07:00"}] + [{"enabled": False, "time": "00:00"}] * 7
        await controller.store.update_config({"timers": {"force": True, "items": items}}, check_rev=False)
        self.assertTrue(await controller.scheduler.tick(local(7, 0, day=16)))
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        record = [entry for entry in self.records() if "run" in entry][-1]
        self.assertEqual((record["LD_PRELOAD"], record["MAA_WEBUI_SERVER_WAIT"]), (str(Path(controller.settings.paths.synthesis_hook)), "1"))
        self.assertEqual(record["run"]["tasks"][0], {"type": "CloseDown", "params": {}}, "a forced timer")


if __name__ == "__main__":
    unittest.main()

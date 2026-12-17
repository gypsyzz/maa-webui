"""合成数量 in the backend (DESIGN 7.1): the field's validation, the build, the MaaCore check and its cache, the run environment, and refusals.

A fake compiler stands in for `cc` here, so these tests need no C compiler (test_synthesis_hook.py builds the real hook).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
import struct
import time
import unittest
import warnings
from pathlib import Path
from typing import Any
from unittest import mock

from support import REPO_DIR, TempDirMixin, make_catalog, make_fake_maa

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui import synthesis
from maa_webui.app import create_app
from maa_webui.catalog import load_catalog
from maa_webui.niuza import build_task
from maa_webui.render import render_profile
from maa_webui.synthesis import COUNT_ENV, READINGS_ENV, REQUIRED_SYMBOLS, SERVER_WAIT_SYMBOLS, STOCK_SYMBOLS, TASK_FILE, HookUnavailable, SynthesisHook, crafts_in_workshop, is_static_elf, missing_symbols, needs_build, preload_value, synthesis_count
from maa_webui.util import ValidationError

BASE = "http://127.0.0.1:3001"
WRITE = {"X-MAA-WebUI": "1"}
ENTRY = "MiniGame@MaterialSynthesis@Begin"
# MaaCore's own tasks that native/synthesis_tasks.json overrides, as MaaCore v6.23.4 has them
# (resource/tasks/MiniGame/MaterialSynthesis.json; the global clients change none of them). A later resource keeps
# the fields it leaves out, so every field the override names replaces MaaCore's: a copied one must stay MaaCore's.
# When MaaCore changes one of these tasks, record its new values here and check the override again.
MAACORE_OVERRIDDEN: dict[str, dict[str, Any]] = {
    "MiniGame@MaterialSynthesis@Start": {"template": "ProcessingStart.png", "roi": [934, 549, 346, 171], "action": "ClickSelf", "postDelay": 3500, "next": ["MiniGame@MaterialSynthesis@Obtain"]},
}
# The fields each override changes, for the reason in its doc.
OVERRIDE_CHANGES: dict[str, set[str]] = {"MiniGame@MaterialSynthesis@Start": {"next"}}


def elf(interpreter: bool) -> bytes:
    """A minimal ELF64 little-endian executable header, with or without a PT_INTERP program header."""
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<HH", header, 16, 2, 62)
    struct.pack_into("<Q", header, 32, 64)  # e_phoff
    struct.pack_into("<HH", header, 54, 56, 1)  # e_phentsize, e_phnum
    program = bytearray(56)
    struct.pack_into("<I", program, 0, 3 if interpreter else 1)
    return bytes(header + program)


def library_bytes(*names: str) -> bytes:
    return b"\x7fELF padding " + b"\0".join(REQUIRED_SYMBOLS[name] for name in names) + b"\0tail"


class SynthesisFixture(TempDirMixin):
    """A fake compiler (records its arguments, writes the -o file, fails while `fail` exists) and a fake MaaCore folder."""

    def make_fixture(self) -> None:
        self.make_tmp()
        self.core_dir = self.tmp / "maacore"
        self.core_dir.mkdir()
        self.library = self.core_dir / "libMaaCore.so"
        self.library.write_bytes(library_bytes(*REQUIRED_SYMBOLS))
        self.cc_log = self.tmp / "cc.log"
        self.cc_fail = self.tmp / "fail"
        compiler = self.tmp / "fake-cc"
        compiler.write_text(
            "#!/bin/sh\n"
            f"printf '%s\\n' \"$*\" >> {shlex.quote(str(self.cc_log))}\n"
            f"if [ -e {shlex.quote(str(self.cc_fail))} ]; then echo 'synthesis_count.c:1:1: error: boom' >&2; exit 1; fi\n"
            'out=""; prev=""\n'
            'for arg in "$@"; do if [ "$prev" = "-o" ]; then out="$arg"; fi; prev="$arg"; done\n'
            'printf stub > "$out"\n',
            encoding="utf-8",
        )
        compiler.chmod(0o755)
        self.compiler = compiler

    def fixture_settings(self, **overrides: Any) -> Any:
        values: dict[str, Any] = {"cc": str(self.compiler)}
        values.update(overrides)
        settings = self.make_settings(**values)
        settings.extra_env["FAKE_MAA_LIBRARY_DIR"] = str(self.core_dir)
        return settings

    def compiles(self) -> list[str]:
        return self.cc_log.read_text(encoding="utf-8").splitlines() if self.cc_log.exists() else []


class CountTest(TempDirMixin, unittest.TestCase):
    def test_validation(self) -> None:
        self.assertEqual(synthesis_count({}), 0)
        for good in (0, 1, 20, 999):
            self.assertEqual(synthesis_count({"count": good}), good)
        for bad in (-1, 1000, True, False, "3", 2.0, None, [3]):
            with self.subTest(count=bad), self.assertRaises(ValidationError) as caught:
                synthesis_count({"count": bad})
            self.assertEqual(caught.exception.field, "options.count")

    def test_task_stays_plain(self) -> None:
        self.make_tmp()
        catalog = load_catalog(make_catalog(self.tmp / "catalog"))
        entry = catalog.entry(ENTRY)
        assert entry is not None
        plain = {"type": "Custom", "params": {"task_names": [ENTRY]}}
        for options in ({}, {"count": 0}, {"count": 7}, {"count": 999}):
            self.assertEqual(build_task(entry, options, "Official", catalog), plain)
        with self.assertRaises(ValidationError):
            build_task(entry, {"count": 1000}, "Official", catalog)

    def test_which_runs_can_craft(self) -> None:
        custom = {"type": "Custom", "params": {"task_names": [ENTRY]}}
        operprogress = {"type": "OperProgress", "params": {"plans": [{"name": "能天使", "elite": 2}]}}
        for entries in ([custom], [{"type": "Award", "params": {}}, operprogress], [{"type": "OperProgress", "params": {}}], [{"type": "Custom", "params": {"task_names": ["GreenTicket@Store@Begin", "MiniGame@MaterialSynthesis@Start"]}}]):
            with self.subTest(entries=entries):
                self.assertTrue(crafts_in_workshop(entries))
        for entries in (
            [],
            [{"type": "Infrast", "params": {}}, {"type": "Mall", "params": {}}],
            [{"type": "Custom", "params": {"task_names": ["GreenTicket@Store@Begin"]}}],
            [{"type": "Custom", "params": {"task_names": ENTRY}}],
            [{"type": "Custom", "params": None}],
            [{"type": "SingleStep", "params": {"task_names": [ENTRY]}}],
        ):
            with self.subTest(entries=entries):
                self.assertFalse(crafts_in_workshop(entries))

    def test_preload_value(self) -> None:
        hook = Path("/data/lib/synthesis_count.so")
        self.assertEqual(preload_value(None, hook), str(hook))
        self.assertEqual(preload_value("  ", hook), str(hook))
        self.assertEqual(preload_value("/opt/other.so", hook), f"/opt/other.so:{hook}")


class FileChecksTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()

    def test_static_elf(self) -> None:
        static, dynamic, script = self.tmp / "static", self.tmp / "dynamic", self.tmp / "script"
        static.write_bytes(elf(False))
        dynamic.write_bytes(elf(True))
        script.write_text('#!/bin/sh\nexec maa "$@"\n', encoding="utf-8")
        self.assertTrue(is_static_elf(static))
        self.assertFalse(is_static_elf(dynamic))
        self.assertFalse(is_static_elf(script), "a wrapper script passes LD_PRELOAD on")

    def test_missing_symbols(self) -> None:
        library = self.tmp / "libMaaCore.so"
        library.write_bytes(library_bytes(*REQUIRED_SYMBOLS))
        self.assertEqual(missing_symbols(library, REQUIRED_SYMBOLS), [])
        self.assertEqual(missing_symbols(library), [*STOCK_SYMBOLS, *SERVER_WAIT_SYMBOLS], "库存合成's two and the server wait's two are looked for as well")
        library.write_bytes(library_bytes("synthesize_material", "run_task", "report_result"))
        self.assertEqual(missing_symbols(library, REQUIRED_SYMBOLS), ["read_number"])
        library.write_bytes(b"")
        self.assertEqual(missing_symbols(library), [*REQUIRED_SYMBOLS, *STOCK_SYMBOLS, *SERVER_WAIT_SYMBOLS])

    def test_needs_build(self) -> None:
        source, target = self.tmp / "hook.c", self.tmp / "hook.so"
        source.write_text("int x;\n", encoding="utf-8")
        other = self.tmp / "other.c"
        other.write_text("int y;\n", encoding="utf-8")
        self.assertTrue(needs_build(target, (source, other)))
        target.write_bytes(b"so")
        os.utime(source, (time.time() - 100, time.time() - 100))
        os.utime(other, (time.time() - 100, time.time() - 100))
        self.assertFalse(needs_build(target, (source, other)))
        os.utime(other, (time.time() + 100, time.time() + 100))
        self.assertTrue(needs_build(target, (source, other)), "older than one of the sources")
        os.utime(other, (time.time() - 100, time.time() - 100))
        os.utime(target, (time.time() - 200, time.time() - 200))
        self.assertTrue(needs_build(target, (source, other)), "older than the source")


class RunEnvTest(SynthesisFixture, unittest.TestCase):
    def setUp(self) -> None:
        self.make_fixture()
        self.settings = self.fixture_settings()
        self.hook = SynthesisHook(self.settings)

    def run_env(self, count: int = 5, env: dict[str, str] | None = None) -> dict[str, str]:
        return asyncio.run(self.hook.run_env(count, env if env is not None else self.settings.child_env()))

    def test_builds_once_then_reuses(self) -> None:
        target = self.settings.paths.synthesis_hook
        env = self.run_env(7, {"LD_PRELOAD": "/opt/other.so"})
        self.assertEqual(env, {"LD_PRELOAD": f"/opt/other.so:{target}", COUNT_ENV: "7", READINGS_ENV: "1"})
        self.assertEqual(target.read_bytes(), b"stub")
        self.assertEqual(len(self.compiles()), 1)
        self.assertIn("-shared -fPIC -O2 -Wall -Wextra -o", self.compiles()[0])
        self.assertRegex(self.compiles()[0], r"-o \S+ \S+/native/synthesis_count\.c \S+/native/stock_craft\.c \S+/native/dual_chip\.c \S+/native/server_wait\.c -ldl$", "one shared object from the four sources, one command line")
        self.assertEqual(self.run_env(3, {}), {"LD_PRELOAD": str(target), COUNT_ENV: "3", READINGS_ENV: "1"})
        self.assertEqual(len(self.compiles()), 1, "built only when missing or older than the source")
        os.utime(target, (0, 0))
        self.run_env()
        self.assertEqual(len(self.compiles()), 2)
        self.assertEqual([path.name for path in target.parent.iterdir()], [target.name], "no partial files left")

    def test_build_failure_refuses(self) -> None:
        self.cc_fail.touch()
        with self.assertRaises(HookUnavailable) as caught:
            self.run_env()
        self.assertEqual((caught.exception.status, caught.exception.field), (400, "options.count"))
        self.assertIn("building the hook failed", caught.exception.message)
        self.assertIn("error: boom", caught.exception.message)
        self.assertFalse(self.settings.paths.synthesis_hook.exists())

    def test_no_compiler_refuses(self) -> None:
        hook = SynthesisHook(self.fixture_settings(cc=str(self.tmp / "no-such-cc")))
        with self.assertRaises(HookUnavailable) as caught:
            asyncio.run(hook.run_env(5, {}))
        self.assertIn("no C compiler", caught.exception.message)

    def test_missing_names_refuse_and_the_check_follows_the_library(self) -> None:
        scans: list[Path] = []
        real = synthesis.missing_symbols

        def counting(path: Path) -> list[str]:
            scans.append(path)
            return real(path)

        with mock.patch.object(synthesis, "missing_symbols", counting):
            self.run_env()
            self.run_env()
            self.assertEqual(scans, [self.library], "cached by path, mtime and size")
            self.library.write_bytes(library_bytes("synthesize_material", "read_number", "report_result"))
            with self.assertRaises(HookUnavailable) as caught:
                self.run_env()
            self.assertIn("no longer has run_task", caught.exception.message)
            self.assertEqual(len(scans), 2, "an updated MaaCore is scanned again")
            self.library.write_bytes(library_bytes(*REQUIRED_SYMBOLS))
            self.run_env()
            self.assertEqual(len(scans), 3)

    def test_maacore_not_found(self) -> None:
        settings = self.fixture_settings()
        del settings.extra_env["FAKE_MAA_LIBRARY_DIR"]
        with self.assertRaises(HookUnavailable) as caught:
            asyncio.run(SynthesisHook(settings).run_env(5, {}))
        self.assertIn("cannot find MaaCore", caught.exception.message)
        self.library.unlink()
        with self.assertRaises(HookUnavailable) as caught:
            self.run_env()
        self.assertIn("not found", caught.exception.message)

    def test_static_maa_refuses(self) -> None:
        static = self.tmp / "static-maa"
        static.write_bytes(elf(False))
        static.chmod(0o755)
        with self.assertRaises(HookUnavailable) as caught:
            asyncio.run(SynthesisHook(self.fixture_settings(maa_bin=str(static))).run_env(5, {}))
        self.assertIn("linked statically", caught.exception.message)

    def test_data_path_that_ld_preload_cannot_take(self) -> None:
        hook = SynthesisHook(self.fixture_settings(data_dir=self.tmp / "my data"))
        with self.assertRaises(HookUnavailable) as caught:
            asyncio.run(hook.run_env(5, {}))
        self.assertIn("space or colon", caught.exception.message)

    def test_count_never_inherited(self) -> None:
        with mock.patch.dict(os.environ, {COUNT_ENV: "5", READINGS_ENV: "1"}):
            env = self.settings.child_env()
        self.assertNotIn(COUNT_ENV, env)
        self.assertNotIn(READINGS_ENV, env)

    def test_readings_only_with_a_maa_cli_that_loads_a_user_resource(self) -> None:
        bin_dir = self.tmp / "old-cli"
        bin_dir.mkdir()
        hook = SynthesisHook(self.fixture_settings(maa_bin=str(make_fake_maa(bin_dir, user_resource=False))))
        self.assertNotIn(READINGS_ENV, asyncio.run(hook.run_env(5, {})))


class TaskFileTest(unittest.TestCase):
    """native/synthesis_tasks.json and the hook use the same task names; the readings are NumberOcrReplace regions."""

    def test_names_match_the_hook(self) -> None:
        tasks = json.loads(TASK_FILE.read_text(encoding="utf-8"))
        source = "".join((REPO_DIR / "native" / name).read_text(encoding="utf-8") for name in ("synthesis_count.c", "stock_craft.c", "dual_chip.c"))
        named = set(re.findall(r'"(MaaWebui(?:Synthesis|Stock)[\w@-]+)"', source)) - {"MaaWebuiStockFind", "MaaWebuiStockMfgProduct", "MaaWebuiStockDualchipSeen-"}
        # Names the dual chip step builds: a product flag per product, a dry-mode look per class.
        named |= {f"MaaWebuiStockMfgProduct{key}" for key in re.findall(r'\{"(\w+)", "[^"]+", (?:"\w+"|NULL)\}', source)}
        named |= {f"MaaWebuiStockDualchipSeen-{role}" for role in re.findall(r'\{"32[0-9]3", "(\w+)"\}', source)}
        # MaaCore's InfrastBegin chain under the web UI's prefix: the two tasks that end it are overridden.
        overrides = {"MaaWebuiStock@InfrastNotification", "MaaWebuiStock@InfrastEnteredFlag"}
        # MaaCore's craft button, waiting longer for the 获得物资 screen.
        waiting = {"MiniGame@MaterialSynthesis@Start", "MaaWebuiSynthesisObtainWait"}
        self.assertEqual(named | overrides | waiting, set(tasks) | {"MaaWebuiStock@InfrastBegin"}, "MaaWebuiStock@InfrastBegin is MaaCore's chain, derived by the prefix")
        for name in ("MaaWebuiSynthesisCount", "MaaWebuiSynthesisMoraleCost", "MaaWebuiSynthesisMoneyCost", "MaaWebuiSynthesisMorale"):
            with self.subTest(task=name):
                task = tasks[name]
                self.assertEqual(task["baseTask"], "NumberOcrReplace")
                x, y, w, h = task["roi"]
                self.assertTrue(0 <= x and 0 <= y and x + w <= 1280 and y + h <= 720)
        self.assertLessEqual(tasks["MaaWebuiSynthesisCount"]["roi"][0] + tasks["MaaWebuiSynthesisCount"]["roi"][2], 1158, "the 需加工 / 已满足 tag stays out")
        self.assertEqual(tasks["MaaWebuiSynthesisLoaded"]["algorithm"], "JustReturn")
        self.assertFalse(any("@" in name for name in set(tasks) - overrides - waiting - {"MaaWebuiStock@InfrastBegin"}), "no template inheritance from an existing task but MaaCore's base view chain")
        for name, task in tasks.items():
            if task.get("algorithm", "MatchTemplate") == "MatchTemplate" and "baseTask" not in task:
                self.assertIn("template", task, f"{name}: a task with a base task or a prefix does not inherit the implicit template name")

    def test_the_reward_screen_is_waited_for(self) -> None:
        tasks = json.loads(TASK_FILE.read_text(encoding="utf-8"))
        obtain, wait = "MiniGame@MaterialSynthesis@Obtain", "MaaWebuiSynthesisObtainWait"
        self.assertEqual(tasks["MiniGame@MaterialSynthesis@Start"]["next"], [obtain, wait], "the screen first, the wait only when it is not there")
        self.assertEqual((tasks[wait]["next"], tasks[wait]["exceededNext"]), ([obtain, wait], [obtain]), "a screen that never comes fails, it does not count as crafted")
        self.assertEqual((tasks[wait]["algorithm"], tasks[wait]["action"]), ("JustReturn", "DoNothing"))

    def test_overrides_keep_maacore_fields(self) -> None:
        tasks = json.loads(TASK_FILE.read_text(encoding="utf-8"))
        self.assertEqual({name for name in tasks if not name.startswith("MaaWebui")}, set(MAACORE_OVERRIDDEN), "every override of a MaaCore task has MaaCore's values recorded here")
        self.assertEqual(set(OVERRIDE_CHANGES), set(MAACORE_OVERRIDDEN))
        for name, recorded in MAACORE_OVERRIDDEN.items():
            with self.subTest(task=name):
                ours, changed = tasks[name], OVERRIDE_CHANGES[name]
                self.assertTrue(ours.get("doc"), "an override says why it changes MaaCore's task")
                self.assertEqual(set(ours) - {"doc"}, set(recorded) | changed, "MaaCore's fields, and others only where the override changes them")
                for key in set(recorded) - changed:
                    self.assertEqual(ours[key], recorded[key], key)
                for key in changed:
                    self.assertNotEqual(ours.get(key), recorded.get(key), f"{key} is listed as changed")
                if "next" in changed:
                    self.assertEqual(ours["next"][: len(recorded["next"])], recorded["next"], "MaaCore's own next tasks first, so a screen that is there at once is taken as before")


class ApiTest(SynthesisFixture, unittest.TestCase):
    def setUp(self) -> None:
        self.make_fixture()
        self.settings = self.fixture_settings()
        self.client = TestClient(create_app(self.settings), base_url=BASE)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def run_niuza(self, value: str, options: dict[str, Any]) -> Any:
        return self.client.post("/api/run", json={"kind": "niuza", "value": value, "options": options}, headers=WRITE)

    def wait_idle(self, client: TestClient | None = None) -> None:
        client = client or self.client
        deadline = time.monotonic() + 10
        while client.get("/api/state").json()["run"]["state"] != "idle":
            if time.monotonic() > deadline:
                self.fail("run did not finish")
            time.sleep(0.05)

    def each_cli(self, start: Any) -> list[dict[str, Any]]:
        """`start(client)` with a maa-cli that loads a user resource, then on the same data with one that does not:
        the record of each run."""
        bin_dir = self.tmp / "old-cli"
        bin_dir.mkdir()
        older = TestClient(create_app(self.fixture_settings(maa_bin=str(make_fake_maa(bin_dir, user_resource=False)))), base_url=BASE)
        records = []
        with older:
            for client in (self.client, older):
                response = start(client)
                self.assertEqual(response.status_code, 200, response.text)
                self.wait_idle(client)
                records.append(self.last_record())
        return records

    def set_queue(self, client: TestClient, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rev = client.get("/api/queue").json()["rev"]
        response = client.put("/api/queue", json={"tasks": tasks, "rev": rev}, headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["tasks"]

    def assert_waits_without_hook(self, records: list[dict[str, Any]]) -> None:
        """A run that can craft: the task file for its longer waits (DESIGN 7.1) when maa-cli loads a user resource,
        else nothing; never the hook, its variables or a build."""
        for record, loaded in zip(records, (True, False), strict=True):
            with self.subTest(user_resource=loaded):
                if loaded:
                    self.assertEqual(record["profile"]["resource"], {"user_resource": True})
                    self.assertEqual(record["user_resource"], ["tasks/maa_webui_synthesis.json"])
                else:
                    self.assertNotIn("resource", record["profile"])
                    self.assertIsNone(record["user_resource"])
                self.assertNotIn("synthesis_count.so", record["LD_PRELOAD"] or "")
                self.assertEqual(record["hook_env"], [])
        self.assertEqual(self.compiles(), [])

    def test_missing_material_synthesis_with_count_0_waits_longer(self) -> None:
        records = self.each_cli(lambda client: client.post("/api/run", json={"kind": "niuza", "value": ENTRY, "options": {"count": 0}}, headers=WRITE))
        self.assertEqual([record["run"]["tasks"] for record in records], [[{"type": "Custom", "params": {"task_names": [ENTRY]}}]] * 2)
        self.assert_waits_without_hook(records)

    def test_queue_with_operator_progress_waits_longer(self) -> None:
        tasks = [{"type": "Award", "params": {}, "enabled": True}, {"type": "OperProgress", "params": {"plans": [{"name": "能天使", "elite": 2}]}, "enabled": True}]

        def start(client: TestClient) -> Any:
            self.set_queue(client, tasks)
            return client.post("/api/run", json={"kind": "queue"}, headers=WRITE)

        records = self.each_cli(start)
        self.assertEqual([[task["type"] for task in record["run"]["tasks"]] for record in records], [["Award", "OperProgress"]] * 2)
        self.assert_waits_without_hook(records)

    def test_single_run_of_a_custom_synthesis_task_waits_longer(self) -> None:
        tasks = [{"type": "Award", "params": {}, "enabled": True}, {"type": "Custom", "name": "合成", "params": {"task_names": [ENTRY]}, "enabled": False}]

        def start(client: TestClient) -> Any:
            task_id = self.set_queue(client, tasks)[1]["id"]
            return client.post("/api/run", json={"kind": "task", "id": task_id}, headers=WRITE)

        records = self.each_cli(start)
        self.assertEqual([record["run"]["tasks"] for record in records], [[{"type": "Custom", "name": "合成", "params": {"task_names": [ENTRY]}}]] * 2)
        self.assert_waits_without_hook(records)

    def test_a_run_that_cannot_craft_is_rendered_as_before(self) -> None:
        tasks = [{"type": "Infrast", "params": {}, "enabled": True}, {"type": "Award", "params": {}, "enabled": True}, {"type": "Custom", "params": {"task_names": ["GreenTicket@Store@Begin"]}, "enabled": True}]

        def start(client: TestClient) -> Any:
            # A run that can craft first, so the second shows that its file is removed again.
            self.assertEqual(client.post("/api/run", json={"kind": "niuza", "value": ENTRY, "options": {"count": 0}}, headers=WRITE).status_code, 200)
            self.wait_idle(client)
            self.set_queue(client, tasks)
            return client.post("/api/run", json={"kind": "queue"}, headers=WRITE)

        records = self.each_cli(start)
        config = self.client.get("/api/config").json()["config"]
        for record in records:
            self.assertEqual([task["type"] for task in record["run"]["tasks"]], ["Infrast", "Award", "Custom"])
            self.assertEqual(record["profile"], render_profile(config), "the profile of every run before: no resource key")
            self.assertIsNone(record["user_resource"], "the user resource folder is gone")
            self.assertNotIn("synthesis_count.so", record["LD_PRELOAD"] or "")
            self.assertEqual(record["hook_env"], [])
        self.assertEqual(self.compiles(), [])

    def last_record(self) -> dict[str, Any]:
        return [entry for entry in self.records() if entry["argv"][:1] == ["run"]][-1]

    def log_texts(self) -> list[str]:
        return [line["text"] for line in self.client.get("/api/log").json()["lines"]]

    def test_count_travels_as_environment_of_that_run_only(self) -> None:
        plain = {"type": "Custom", "params": {"task_names": [ENTRY]}}
        with mock.patch.dict(os.environ, {COUNT_ENV: "9"}):
            self.assertEqual(self.run_niuza(ENTRY, {"count": 0}).status_code, 200)
            self.wait_idle()
            record = self.last_record()
            self.assertEqual(record["run"]["tasks"], [plain])
            self.assertIsNone(record["MAA_WEBUI_SYNTHESIS_COUNT"], "0 loads no hook")
            self.assertEqual(self.compiles(), [])
            # It can craft, so it gets the task file for its longer waits (DESIGN 7.1), without the page readings.
            self.assertEqual((record["profile"]["resource"], record["user_resource"]), ({"user_resource": True}, ["tasks/maa_webui_synthesis.json"]))
            self.assertEqual(record["hook_env"], [])

            self.assertEqual(self.run_niuza(ENTRY, {"count": 12}).status_code, 200)
            self.wait_idle()
            record = self.last_record()
            self.assertEqual(record["run"]["tasks"], [plain], "the task's params stay unchanged")
            self.assertEqual(record["MAA_WEBUI_SYNTHESIS_COUNT"], "12")
            self.assertTrue(record["LD_PRELOAD"].endswith(str(self.settings.paths.synthesis_hook)))
            self.assertIn("number to craft: 12, in batches read back from the page (synthesis_count.so preloaded)", self.log_texts())
            # The page readings: maa-cli's user resource and its profile key, for this run only.
            self.assertEqual(record["MAA_WEBUI_SYNTHESIS_READINGS"], "1")
            self.assertEqual(record["profile"]["resource"], {"user_resource": True})
            self.assertEqual(record["user_resource"], ["tasks/maa_webui_synthesis.json"])
            self.assertEqual(self.settings.paths.synthesis_task_file.read_bytes(), TASK_FILE.read_bytes())

            # Every other run: neither variable from the hook, also with the server's own environment holding the count.
            self.assertEqual(self.run_niuza("GreenTicket@Store@Begin", {}).status_code, 200)
            self.wait_idle()
            task_id = self.client.get("/api/queue").json()["tasks"][0]["id"]
            self.assertEqual(self.client.post("/api/run", json={"kind": "task", "id": task_id}, headers=WRITE).status_code, 200)
            self.wait_idle()
            self.assertEqual(self.client.post("/api/run", json={"kind": "queue"}, headers=WRITE).status_code, 200)
            self.wait_idle()
            self.assertEqual(self.client.post("/api/update", json={"target": "hot-update"}, headers=WRITE).status_code, 200)
            self.wait_idle()
        others = [entry for entry in self.records() if entry["argv"][:2] != ["dir", "library"]][2:]
        self.assertEqual(len(others), 4)
        for entry in others:
            self.assertIsNone(entry["MAA_WEBUI_SYNTHESIS_COUNT"], entry["argv"])
            self.assertFalse((entry["LD_PRELOAD"] or "").endswith("synthesis_count.so"), entry["argv"])
            if entry["argv"][:1] == ["run"]:
                self.assertIsNone(entry["MAA_WEBUI_SYNTHESIS_READINGS"], entry["argv"])
                self.assertNotIn("resource", entry["profile"])
                self.assertIsNone(entry["user_resource"], "the user resource folder is gone")
        saved = self.client.get("/api/config").json()["config"]["niuza"]["options"][ENTRY]
        self.assertEqual(saved, {"count": 12})

    def test_one_unit_at_a_time_with_an_older_maa_cli(self) -> None:
        bin_dir = self.tmp / "old-cli"
        bin_dir.mkdir()
        settings = self.fixture_settings(maa_bin=str(make_fake_maa(bin_dir, user_resource=False)))
        with TestClient(create_app(settings), base_url=BASE) as client:
            response = client.post("/api/run", json={"kind": "niuza", "value": ENTRY, "options": {"count": 4}}, headers=WRITE)
            self.assertEqual(response.status_code, 200)
            deadline = time.monotonic() + 10
            while client.get("/api/state").json()["run"]["state"] != "idle":
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.05)
            texts = [line["text"] for line in client.get("/api/log").json()["lines"]]
        record = self.last_record()
        self.assertEqual((record["MAA_WEBUI_SYNTHESIS_COUNT"], record["MAA_WEBUI_SYNTHESIS_READINGS"], record["user_resource"]), ("4", None, None))
        self.assertNotIn("resource", record["profile"])
        self.assertIn("number to craft: 4, one unit at a time (this maa-cli cannot load the page readings) (synthesis_count.so preloaded)", texts)

    def test_bad_count(self) -> None:
        for bad in (-1, 1000, "5", True):
            with self.subTest(count=bad):
                response = self.run_niuza(ENTRY, {"count": bad})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()["field"], "options.count")
        self.assertEqual(self.records(), [])

    def test_refused_when_the_hook_cannot_be_used(self) -> None:
        self.cc_fail.touch()
        response = self.run_niuza(ENTRY, {"count": 4})
        self.assertEqual((response.status_code, response.json()["field"]), (400, "options.count"))
        self.assertIn("building the hook failed", response.json()["error"])
        self.cc_fail.unlink()
        self.library.write_bytes(library_bytes("synthesize_material"))
        response = self.run_niuza(ENTRY, {"count": 4})
        self.assertEqual(response.status_code, 400)
        self.assertIn("no longer has read_number, run_task, report_result", response.json()["error"])
        self.assertEqual([entry for entry in self.records() if entry["argv"][:1] == ["run"]], [], "never run as 0 instead")
        self.assertEqual(self.client.get("/api/state").json()["run"]["state"], "idle")


if __name__ == "__main__":
    unittest.main()

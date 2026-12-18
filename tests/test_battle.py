"""The 自动战斗 page (DESIGN 6.2, 7.4, 11): its address, the entries each page lists, the stored options and selections,
and the three game modes (自动肉鸽, 生息演算, 卫戍协议), whose settings are the list's first task of their type while the
list has one and the entry's own otherwise: which task is shared, the run from the tab (the same run file as 单次运行),
what happens on add, remove, duplicate, reorder and import, and what a timer does while one plays (section 10)."""

from __future__ import annotations

import asyncio
import json
import time
import unittest
import warnings
from datetime import datetime
from typing import Any

from support import TempDirMixin, write_json

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui.app import create_app
from maa_webui.catalog import load_catalog
from maa_webui.controller import Controller
from maa_webui.gateway import is_page
from maa_webui.settings import PACKAGE_DIR
from maa_webui.store import default_config, kept_settings, shared_task

BASE = "http://127.0.0.1:3001"
WRITE = {"X-MAA-WebUI": "1"}
CATALOG = PACKAGE_DIR / "catalog"
SAMI = {"theme": "Sami", "mode": 5, "squad": "指挥分队", "starts_count": 3, "investment_enabled": False, "use_foldartal": True}
MIZUKI = {"theme": "Mizuki", "mode": 0, "starts_count": 7, "stop_at_max_level": True}
# The entries of the three game modes: value and task type.
MODES = {"Roguelike": "Roguelike", "Reclamation": "Reclamation", "StrongholdProtocol@Farm@Begin": "StrongholdProtocol"}


def task_of(task_id: str, task_type: str, params: dict[str, Any], enabled: bool = False, weekdays: list[int] | None = None) -> dict[str, Any]:
    return {"id": task_id, "type": task_type, "name": "", "enabled": enabled, "weekdays": [1, 2, 3, 4, 5, 6, 7] if weekdays is None else weekdays, "params": dict(params)}


def rogue(task_id: str, params: dict[str, Any], enabled: bool = False) -> dict[str, Any]:
    return task_of(task_id, "Roguelike", params, enabled)


class PureTest(unittest.TestCase):
    def test_which_task_is_shared(self) -> None:
        tasks = [{"id": "a", "type": "Fight"}, rogue("b", SAMI), rogue("c", MIZUKI, enabled=True)]
        self.assertEqual(shared_task(tasks, "Roguelike")["id"], "b")  # the first in list order, ticked or not
        self.assertEqual(shared_task(list(reversed(tasks)), "Roguelike")["id"], "c")
        self.assertIsNone(shared_task(tasks[:1], "Roguelike"))
        # One declared property of the entry, not a list of types in the code.
        self.assertEqual(load_catalog(CATALOG).shared_entries(), {task_type: value for value, task_type in MODES.items()})

    def test_settings_kept_when_the_last_task_goes(self) -> None:
        shared = {task_type: value for value, task_type in MODES.items()}
        both = [rogue("b", SAMI), rogue("c", MIZUKI), task_of("r", "Reclamation", {"theme": "Tales"})]
        self.assertEqual(kept_settings(both, [], shared), {"Roguelike": SAMI, "Reclamation": {"theme": "Tales"}})  # several at once: the shared one's
        self.assertEqual(kept_settings(both, both[1:2], shared), {"Reclamation": {"theme": "Tales"}})  # one 自动肉鸽 is left: it holds them now
        self.assertEqual(kept_settings([], both, shared), {})
        self.assertEqual(kept_settings([{"id": "x", "type": "Roguelike", "params": "odd"}], [], shared), {})  # nothing to keep


class PagesTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()

    def client(self) -> TestClient:
        client = TestClient(create_app(self.make_settings(catalog_dir=CATALOG)), base_url=BASE)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def test_the_page_and_its_address(self) -> None:
        client = self.client()
        page = client.get("/battle")
        self.assertEqual(page.status_code, 200)
        self.assertIn('data-initial-view="battle"', page.text)
        tabs = page.text[page.text.index('<nav class="tabs"') : page.text.index("</nav>")]
        self.assertEqual([part.split('"')[0] for part in tabs.split('data-view="')[1:]], ["farm", "battle", "niuza", "settings"])
        self.assertIn('data-initial-view="niuza"', client.get("/niuza").text)  # the old address works as before
        # A link from elsewhere may open it, on an instance and behind the gateway.
        self.assertEqual(client.get("/battle", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}).status_code, 200)
        self.assertTrue(is_page("/main/battle") and is_page("/second/battle"))

    def test_each_page_lists_its_entries(self) -> None:
        client = self.client()
        entries = client.get("/api/niuza").json()["entries"]
        battle = [(entry["value"], entry["label"]["zh"], entry["usable"]) for entry in entries if entry["page"] == "battle"]
        self.assertEqual(battle, [("Copilot", "理智作业", True), ("SSSCopilot", "保全派驻", True), ("ParadoxCopilot", "悖论模拟", True), ("Roguelike", "自动肉鸽", True), ("Reclamation", "生息演算", True), ("StrongholdProtocol@Farm@Begin", "卫戍协议", True)])
        niuza = [entry for entry in entries if entry["page"] == "niuza"]
        self.assertIn("SS@Store@Begin", [entry["value"] for entry in niuza])
        self.assertEqual([entry["value"] for entry in niuza if entry["category"] == "permanent"], ["MiniGame@SecretFront"])
        self.assertFalse((set(MODES) | {"Copilot", "SSSCopilot", "ParadoxCopilot"}) & {entry["value"] for entry in niuza})
        categories = client.get("/api/catalog").json()["minigames"]["categories"]
        self.assertEqual([(cat["key"], cat["page"]) for cat in categories], [("current_event", "niuza"), ("permanent_feature", "niuza"), ("permanent", "niuza"), ("copilot", "battle"), ("modes", "battle")])

    def test_usable_only_with_a_maa_cli_that_knows_the_type(self) -> None:
        # The installed maa-cli's task types come from its binary (DESIGN 10); this fake knows no StrongholdProtocol.
        bin_dir = self.tmp / "oldbin"
        bin_dir.mkdir()
        old = bin_dir / "maa"
        old.write_text(f"#!/bin/sh\n# task types: StartUp CloseDown Fight Recruit Infrast Mall Award Roguelike Reclamation Copilot SSSCopilot ParadoxCopilot Custom\nexec {self.make_settings().maa_bin} \"$@\"\n", encoding="utf-8")
        old.chmod(0o755)
        client = TestClient(create_app(self.make_settings(catalog_dir=CATALOG, maa_bin=str(old))), base_url=BASE)
        with client:
            entry = next(entry for entry in client.get("/api/niuza").json()["entries"] if entry["value"] == "StrongholdProtocol@Farm@Begin")
        self.assertEqual((entry["usable"], entry["reason"]), (False, "the installed maa-cli does not know task type 'StrongholdProtocol'"))

    def test_stored_options_and_selections_survive(self) -> None:
        # A config of the version before: 抄作业 was a section of 牛杂, 生息演算 and 卫戍协议 were 牛杂 entries.
        stored = default_config()
        before = {"Copilot": {"jobs": [{"id": 40051, "raid": True}], "formation": True}, "SSSCopilot": {"jobs": [{"id": 5}], "loop_times": 2}, "Reclamation": {"theme": "Tales", "mode": 1}, "StrongholdProtocol@Farm@Begin": {"mode": "score", "runs": 4}}
        stored["niuza"] = {"selected": "Copilot", "options": before}
        write_json(self.tmp / "data" / "config.json", stored)
        client = self.client()
        niuza = client.get("/api/config").json()["config"]["niuza"]
        self.assertEqual(niuza["options"], before)
        self.assertEqual((niuza["selected"], niuza["selected_battle"]), ("Copilot", "Copilot"))
        # Each page saves its own selection.
        rev = client.get("/api/config").json()["rev"]
        response = client.put("/api/config", json={"config": {"niuza": {"selected": "GreenTicket@Store@Begin", "selected_battle": "Roguelike"}}, "rev": rev}, headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(client.get("/api/config").json()["config"]["niuza"]["selected_battle"], "Roguelike")
        bad = client.put("/api/config", json={"config": {"niuza": {"selected_battle": 3}}, "rev": response.json()["rev"]}, headers=WRITE)
        self.assertEqual((bad.status_code, bad.json()["field"]), (400, "niuza.selected_battle"))

    def test_the_catalog_checks_the_new_keys(self) -> None:
        root = self.tmp / "catalog"
        for path in CATALOG.rglob("*.json"):
            write_json(root / path.relative_to(CATALOG), json.loads(path.read_text(encoding="utf-8")))
        doc = json.loads((root / "minigames.json").read_text(encoding="utf-8"))
        doc["categories"].append({"key": "odd", "page": "nowhere", "label": {"zh": "怪", "en": "Odd"}})
        shop = next(entry for entry in doc["entries"] if entry["value"] == "SS@Store@Begin")
        shop["shared_with_list"] = True
        doc["entries"].append({**next(entry for entry in doc["entries"] if entry["value"] == "Roguelike"), "value": "Roguelike2"})
        write_json(root / "minigames.json", doc)
        catalog = load_catalog(root)
        problems = "\n".join(catalog.problems)
        self.assertIn("categories.odd: 'page' must be one of niuza, battle (shown on niuza)", problems)
        self.assertEqual(catalog.page_of("odd"), "niuza")
        self.assertIn("entries.SS@Store@Begin: 'shared_with_list' is true or absent, on a build 'task' entry", problems)
        self.assertIn("entries.Roguelike2: another entry already shares the list's Roguelike task", problems)
        self.assertEqual(catalog.shared_entries(), {task_type: value for value, task_type in MODES.items()})


class SharedTest(TempDirMixin, unittest.TestCase):
    """The game modes of 自动战斗 against a real catalog and the fake maa. The first start's list holds an unticked
    自动肉鸽 and an unticked 生息演算 task, no 卫戍协议."""

    def setUp(self) -> None:
        self.make_tmp()

    def start(self, config: dict[str, Any] | None = None) -> None:
        if config is not None:
            write_json(self.tmp / "data" / "config.json", config)
        self.client = TestClient(create_app(self.make_settings(catalog_dir=CATALOG)), base_url=BASE)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.controller = self.client.app.state.controller

    def post(self, path: str, body: Any) -> Any:
        return self.client.post(path, json=body, headers=WRITE)

    def tasks(self) -> list[dict[str, Any]]:
        return self.client.get("/api/queue").json()["tasks"]

    def put_tasks(self, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        response = self.client.put("/api/queue", json={"tasks": tasks, "rev": self.client.get("/api/queue").json()["rev"]}, headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["tasks"]

    def kept(self, value: str = "Roguelike") -> Any:
        return self.client.get("/api/config").json()["config"]["niuza"]["options"].get(value)

    def wait_idle(self) -> None:
        deadline = time.monotonic() + 10
        while self.client.get("/api/state").json()["run"]["state"] != "idle":
            if time.monotonic() > deadline:
                self.fail("the run did not end")
            time.sleep(0.05)

    def run_tab(self, value: str = "Roguelike", options: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Link Start! on 自动战斗 with an entry selected, as the page sends it: the run object and the run file's tasks."""
        response = self.post("/api/run", {"kind": "niuza", "value": value, "options": options if options is not None else {"theme": "Phantom"}})
        self.assertEqual(response.status_code, 200, response.text)
        self.wait_idle()
        return response.json(), self.records()[-1]["run"]["tasks"]

    def run_single(self, task_id: str) -> list[dict[str, Any]]:
        response = self.post("/api/run", {"kind": "task", "id": task_id})
        self.assertEqual(response.status_code, 200, response.text)
        self.wait_idle()
        return self.records()[-1]["run"]["tasks"]

    def test_the_tab_runs_the_lists_task_as_a_single_run_does(self) -> None:
        self.start()
        tasks = self.tasks()
        first = shared_task(tasks, "Roguelike")
        self.assertEqual((first["enabled"], first["params"]), (False, load_catalog(CATALOG).task_defaults("Roguelike")))
        # Unticked, and a weekly schedule that leaves every day out: the tab runs it all the same.
        first.update(params=dict(SAMI), weekdays=[])
        self.put_tasks(tasks)
        run, from_tab = self.run_tab(options={"theme": "Phantom", "starts_count": 99})  # what the page sends is not what runs
        self.assertEqual((run["kind"], run["label"]), ("task", "Roguelike"))
        self.assertEqual(from_tab, [{"type": "Roguelike", "params": SAMI}])
        self.assertEqual(self.run_single(first["id"]), from_tab, "the same run file as 单次运行")
        self.assertIsNone(self.kept(), "nothing is written to the entry's own settings while the list holds them")
        # 生息演算 the same way.
        reclamation = shared_task(self.tasks(), "Reclamation")
        run, from_tab = self.run_tab("Reclamation")
        self.assertEqual((run["kind"], from_tab), ("task", self.run_single(reclamation["id"])))

    def test_edits_on_either_side_are_one_value(self) -> None:
        self.start()
        events = self.controller.runner.subscribe()
        self.addCleanup(self.controller.runner.unsubscribe, events)
        tasks = self.tasks()
        shared_task(tasks, "Roguelike")["params"]["starts_count"] = 12  # 一键长草 or 自动战斗: both save the list
        self.put_tasks(tasks)
        sent: list[str] = []
        while not events.queue.empty():
            sent.append(events.queue.get_nowait()[0])
        self.assertIn("queue", sent, "other open pages take the new list at once")
        self.assertEqual(self.run_tab()[1][0]["params"]["starts_count"], 12)

    def test_several_tasks_reordered(self) -> None:
        self.start()
        tasks = self.tasks()
        index = next(i for i, task in enumerate(tasks) if task["type"] == "Roguelike")
        tasks[index]["params"] = dict(SAMI)
        tasks.insert(index + 1, rogue("dup001", MIZUKI, enabled=True))  # 复制 puts the copy after: the first stays shared
        self.put_tasks(tasks)
        self.assertEqual(self.run_tab()[1][0]["params"], SAMI)
        tasks = self.tasks()
        tasks.insert(0, tasks.pop(index + 1))  # moved to the top: it is the shared one now
        self.put_tasks(tasks)
        self.assertEqual(self.run_tab()[1][0]["params"], MIZUKI)
        self.assertIsNone(self.kept())

    def test_without_a_task_the_entry_keeps_them(self) -> None:
        self.start()
        tasks = [task for task in self.tasks() if task["type"] != "Roguelike"]
        defaults = load_catalog(CATALOG).task_defaults("Roguelike")
        self.put_tasks(tasks)
        self.assertEqual(self.kept(), defaults, "the removed task's settings stay with the entry")
        run, from_tab = self.run_tab(options=dict(MIZUKI))
        self.assertEqual((run["kind"], run["label"]), ("niuza", "Roguelike"))
        self.assertEqual(from_tab, [{"type": "Roguelike", "params": MIZUKI}])
        self.assertEqual(self.kept(), MIZUKI)
        self.assertEqual(self.client.get("/api/config").json()["config"]["niuza"]["selected_battle"], "Roguelike")
        # The same params in a list task, run once: the same run file.
        self.put_tasks([*tasks, rogue("solo01", MIZUKI)])
        self.assertEqual(self.run_single("solo01"), from_tab)
        # Added (the page starts it with the entry's settings, tests/js/shared.test.mjs), it is the shared one from then on.
        tasks = self.tasks()
        tasks[-1]["params"]["starts_count"] = 1
        self.put_tasks(tasks)
        self.assertEqual(self.run_tab(options=dict(SAMI))[1][0]["params"]["starts_count"], 1)
        self.assertEqual(self.kept(), MIZUKI, "the entry's copy is left as it was while the list holds them")
        # Removed again: the task's settings, as last edited, are the entry's.
        self.put_tasks([task for task in self.tasks() if task["type"] != "Roguelike"])
        self.assertEqual(self.kept(), {**MIZUKI, "starts_count": 1})

    def test_options_stored_before_the_move(self) -> None:
        # 牛杂 kept options for 生息演算 and 卫戍协议. The list has a 生息演算 task (the first start's) and no 卫戍协议 task.
        stored = default_config()
        stored["niuza"] = {"selected": "Reclamation", "options": {"Reclamation": {"theme": "Fire", "mode": 1}, "StrongholdProtocol@Farm@Begin": {"mode": "score", "runs": 4}}}
        self.start(stored)
        # No 卫戍协议 task: the options of before are the entry's own settings, and run (as a list task with them would).
        run, from_tab = self.run_tab("StrongholdProtocol@Farm@Begin", {"mode": "score", "runs": 4})
        self.assertEqual((run["kind"], from_tab), ("niuza", [{"type": "StrongholdProtocol", "params": {"mode": "score"}}]))  # 局数 counts for 刷角标 only
        self.assertEqual(self.kept("StrongholdProtocol@Farm@Begin"), {"mode": "score", "runs": 4})
        # A 生息演算 task in the list wins: it is what runs with the list and what 一键长草 shows. The older options stay as stored.
        reclamation = shared_task(self.tasks(), "Reclamation")
        run, from_tab = self.run_tab("Reclamation", {"theme": "Fire", "mode": 1})
        self.assertEqual((run["kind"], from_tab), ("task", self.run_single(reclamation["id"])))
        self.assertNotEqual(from_tab[0]["params"].get("theme"), "Fire")
        self.assertEqual(self.kept("Reclamation"), {"theme": "Fire", "mode": 1})
        # When the last such task goes, its settings (what the tab showed) replace them.
        self.put_tasks([task for task in self.tasks() if task["type"] != "Reclamation"])
        self.assertEqual(self.kept("Reclamation"), reclamation["params"])

    def test_import(self) -> None:
        self.start()
        self.put_tasks([task for task in self.tasks() if task["type"] != "Roguelike"])
        text = json.dumps({"tasks": [{"type": "Roguelike", "params": SAMI}, {"type": "Roguelike", "params": MIZUKI}]})
        self.assertEqual(self.post("/api/queue/import", {"text": text, "mode": "append"}).status_code, 200)
        self.assertEqual(self.run_tab()[1][0]["params"], SAMI, "the first imported one is shared")
        # A replacing import without one: the shared task's settings stay with the entry.
        self.assertEqual(self.post("/api/queue/import", {"text": json.dumps({"tasks": [{"type": "Award"}]}), "mode": "replace"}).status_code, 200)
        self.assertEqual(self.kept(), SAMI)

    def test_opening_the_tab_writes_nothing(self) -> None:
        stored = default_config()
        stored["niuza"]["options"] = {"Reclamation": {"theme": "Fire"}}
        self.start(stored)
        data = self.tmp / "data"
        before = {name: (data / name).read_bytes() for name in ("config.json", "queue.json")}
        for path in ("/battle", "/api/niuza", "/api/queue", "/api/config", "/api/catalog", "/api/options/operators"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertEqual({name: (data / name).read_bytes() for name in before}, before)


def local(hour: int, minute: int, day: int) -> datetime:
    return datetime(2026, 12, day, hour, minute, 5).astimezone()


class TimerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    """A timer while 自动肉鸽 plays from the tab (DESIGN 10): with 强制定时启动 it stops the run and starts the list, and
    the run is not resumed; without, that timed start is skipped and the run goes on. Both ways the tab runs it: from
    its own settings (kind niuza) and as the list's task (kind task)."""

    async def asyncSetUp(self) -> None:
        self.make_tmp()
        settings = self.make_settings(catalog_dir=CATALOG, extra_env={"FAKE_MAA_SLEEP": "0.01", "FAKE_MAA_HOLD": "30", "FAKE_MAA_RECORD": str(self.tmp / "record.jsonl")})
        self.controller = Controller(settings)
        await self.controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, self.controller.shutdown(), 15)

    async def start_rogue(self, in_list: bool) -> str:
        store = self.controller.store
        if not in_list:
            await store.set_tasks([task for task in store.tasks if task["type"] != "Roguelike"], store.queue_rev)
        before = len(self.controller.runner.lines_after(0))
        run = await self.controller.start_niuza("Roguelike", {"theme": "Sami"})
        for _ in range(250):  # until the fake has installed its SIGTERM handler
            if any(line.text == "Connected" for line in self.controller.runner.lines_after(0)[before:]):
                break
            await asyncio.sleep(0.02)
        return run["kind"]

    async def set_timer(self, force: bool) -> None:
        items = [{"enabled": True, "time": "07:00"}] + [{"enabled": False, "time": "00:00"}] * 7
        await self.controller.store.update_config({"timers": {"force": force, "items": items}}, check_rev=False)

    def texts(self) -> list[str]:
        return [line.text for line in self.controller.runner.lines_after(0)]

    async def test_forced_timer_stops_it_and_runs_the_list(self) -> None:
        for day, in_list in ((15, True), (16, False)):
            with self.subTest(in_list=in_list):
                await self.set_timer(force=True)
                kind = await self.start_rogue(in_list)
                self.assertEqual(kind, "task" if in_list else "niuza")
                self.assertTrue(await asyncio.wait_for(self.controller.scheduler.tick(local(7, 0, day)), 15))
                self.assertEqual((self.controller.runner.kind, self.controller.runner.label), ("queue", "StartUp, Fight, Recruit, Infrast, Mall, Award"))
                self.assertIn("timer 07:00: stopping the current run to start the task queue", self.texts())
                runs: list[list[dict[str, Any]]] = []
                for _ in range(250):  # the second fake records its input once Python has started
                    runs = [record["run"]["tasks"] for record in self.records() if "run" in record]
                    if runs and runs[-1][0]["type"] == "CloseDown":
                        break
                    await asyncio.sleep(0.02)
                await self.controller.runner.stop()
                await asyncio.wait_for(self.controller.runner.wait_idle(), 15)
                self.assertEqual([task["type"] for task in runs[-2]], ["Roguelike"])
                self.assertEqual([task["type"] for task in runs[-1]], ["CloseDown", "StartUp", "Fight", "Recruit", "Infrast", "Mall", "Award"], "the unticked list task stays out")
                self.assertTrue(self.controller.runner.idle, "nothing starts it again")

    async def test_timer_without_force_is_skipped(self) -> None:
        await self.set_timer(force=False)
        kind = await self.start_rogue(in_list=False)
        self.assertEqual(kind, "niuza")
        self.assertTrue(await self.controller.scheduler.tick(local(7, 0, 15)))
        self.assertEqual((self.controller.runner.kind, self.controller.runner.label), ("niuza", "Roguelike"))
        self.assertIn("timer 07:00: skipped, a run is active", self.texts())
        await self.controller.runner.stop()
        await asyncio.wait_for(self.controller.runner.wait_idle(), 15)


if __name__ == "__main__":
    unittest.main()

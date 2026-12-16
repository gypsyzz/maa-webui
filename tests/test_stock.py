"""库存合成 in the backend (DESIGN 7.2): the params, the groups and their order, the plan file and the per-item tasks, the
rendering, the plan handshake, the depot's crafted lines (9.4), and runs with the fake maa (which asks for plans as the
hook does). A fake compiler and a fake MaaCore folder stand in for the hook's build and checks (as in test_synthesis)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import unittest
import warnings
from pathlib import Path
from typing import Any
from unittest import mock

from support import REPO_DIR, TempDirMixin, write_json
from test_synthesis import SynthesisFixture, library_bytes

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui import render, stock
from maa_webui.app import create_app
from maa_webui.controller import Controller
from maa_webui.resource import ResourceIndex
from maa_webui.store import default_config
from maa_webui.synthesis import REQUIRED_SYMBOLS, STOCK_SYMBOLS

BASE = "http://127.0.0.1:3001"
WRITE = {"X-MAA-WebUI": "1"}
INSTALLED = Path.home() / ".local" / "share" / "maa" / "resource"


def item(name: str, rarity: int, sort: int, formula: dict[str, int] | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {"name": name, "rarity": rarity, "sortId": sort, "classifyType": "MATERIAL"}
    if formula:
        row["formula"] = formula
    return row


# A small item_index.json in the shape of the resource's: two gold, four purple (one consumed by a gold), the blue and
# green they use, the skill summaries, and chips (no workshop recipe of the plugin's).
ITEMS = {
    "30165": item("重相位对映体", 4, 100001, {"31074": 1, "31084": 1, "31094": 2}),
    "30115": item("聚合剂", 4, 100006, {"30014": 1, "30044": 1, "30054": 1}),
    "31094": item("手性屈光体", 3, 100011, {"30023": 1, "31083": 1}),
    "31084": item("环烃预制体", 3, 100013, {"31083": 1}),
    "31074": item("固化纤维板", 3, 100015, {"30013": 1, "30033": 2}),
    "30014": item("提纯源岩", 3, 100037, {"30013": 4}),
    "30104": item("RMA70-24", 3, 100035, {"30013": 2}),
    "30044": item("异铁块", 3, 100053),
    "30054": item("酮阵列", 3, 100057),
    "30013": item("固源岩组", 2, 100038, {"30012": 5}),
    "30012": item("固源岩", 1, 100039),
    "30023": item("糖组", 2, 100050),
    "30033": item("聚酸酯组", 2, 100046),
    "31083": item("环烃聚质", 2, 100014),
    "3303": item("技巧概要·卷3", 3, 80001, {"3302": 3}),
    "3302": item("技巧概要·卷2", 2, 80002, {"3301": 3}),
    "3301": item("技巧概要·卷1", 1, 80003),
    "3212": item("先锋芯片组", 3, 400010),
    "3213": item("先锋双芯片", 4, 400020, {"3212": 2, "32001": 1}),
    "32001": item("芯片助剂", 4, 400001),
    "3141": item("源石碎片", 3, 20000, {"30012": 2}),
}


def table() -> dict[str, dict[str, Any]]:
    return {key: {"name": row["name"], "rarity": row["rarity"], "sort": row["sortId"], "formula": row.get("formula", {})} for key, row in ITEMS.items()}


def write_items(resource: Path) -> None:
    write_json(resource / "item_index.json", ITEMS)


def consumed(item_id: str, rows: dict[str, dict[str, Any]], seen: set[str] | None = None) -> set[str]:
    """Every item a recipe uses, directly or further down."""
    seen = set() if seen is None else seen
    for ingredient in rows.get(item_id, {}).get("formula") or {}:
        if ingredient not in seen:
            seen.add(ingredient)
            consumed(ingredient, rows, seen)
    return seen


class SelectionTest(unittest.TestCase):
    def test_boxes_and_targets(self) -> None:
        self.assertEqual(stock.selection({}), ([], []))
        self.assertEqual(stock.selection({"gold": True, "gold_target": 30, "skill2": True, "skill2_target": 1}), ([("gold", 30), ("skill2", 1)], []))
        self.assertEqual(stock.selection({"skill2": True, "skill2_target": 9999, "purple": True, "purple_target": 5})[0], [("purple", 5), ("skill2", 9999)], "crafting order, not the params' order")

    def test_strict(self) -> None:
        for params, note in (
            ({"gold": "yes", "gold_target": 3}, "全部金色: gold is not true or false; left out"),
            ({"gold": True, "gold_target": None}, "全部金色: the target (gold_target) is not a whole number from 1 to 9999; left out"),
            ({"gold": True, "gold_target": 0}, "全部金色: the target (gold_target) is not a whole number from 1 to 9999; left out"),
            ({"gold": True, "gold_target": 10000}, "全部金色: the target (gold_target) is not a whole number from 1 to 9999; left out"),
            ({"gold": True, "gold_target": 3.0}, "全部金色: the target (gold_target) is not a whole number from 1 to 9999; left out"),
            ({"gold": True, "gold_target": True}, "全部金色: the target (gold_target) is not a whole number from 1 to 9999; left out"),
            ({"gold": 1, "gold_target": 3}, "全部金色: gold is not true or false; left out"),
        ):
            with self.subTest(params=params):
                self.assertEqual(stock.selection(params), ([], [note]))
        self.assertEqual(stock.selection("x"), ([], []))

    def test_a_target_not_stored_is_the_forms_default(self) -> None:
        self.assertEqual(stock.selection({"gold": True, "dual_chip": True})[0], [("gold", 10), ("dual_chip", 4)])
        schema = json.loads((REPO_DIR / "maa_webui" / "catalog" / "tasks" / "StockCraft.json").read_text(encoding="utf-8"))
        for key, target_key, _, default in stock.GROUPS:
            self.assertEqual((schema["defaults"][key], schema["defaults"][target_key]), (False, default), key)
            field = next(field for field in schema["fields"] if field["key"] == target_key)
            self.assertEqual((field["default"], field["min"], field["max"], field["show_if"]), (default, 1, 9999, {"key": key, "eq": True}))
            self.assertEqual(field["beside"], key, "in the row of its tick box")

    def test_single_run_errors(self) -> None:
        self.assertIsNone(stock.selection_error({"purple": True, "purple_target": 2}))
        self.assertEqual(stock.selection_error({})[1], "params.gold")
        self.assertEqual(stock.selection_error({"gold": False, "skill3": True, "skill3_target": -1}), ("技巧概要·卷3: the target (skill3_target) is not a whole number from 1 to 9999; left out", "params.skill3_target"))


class GroupsTest(unittest.TestCase):
    def test_group_items(self) -> None:
        rows = table()
        self.assertEqual(stock.group_items("gold", rows), ["30165", "30115"])
        self.assertEqual(stock.group_items("purple", rows), ["31094", "31084", "31074", "30104", "30014"], "sortId order; no chips, no item without a recipe")
        self.assertEqual((stock.group_items("skill3", rows), stock.group_items("skill2", rows)), (["3303"], ["3302"]))

    def test_dual_chips(self) -> None:
        rows = table()
        self.assertEqual(stock.group_items("dual_chip", rows), ["3213"], "the eight classes that have a recipe")
        self.assertEqual(stock.kind_of("3213", rows["3213"]), "dualchip")
        self.assertEqual(stock.kind_of("3212", rows["3212"]), "other")
        planned = stock.wants([("dual_chip", 4), ("gold", 30)], rows)
        self.assertEqual(planned[-1], ("3213", 4), "last, after the workshop's items")
        text = stock.plan_text(planned, rows, {"3212": 7, "32001": 3})
        for line in ("item 3213 0 dualchip 先锋双芯片", "item 3212 7 other 先锋芯片组", "item 32001 3 other 芯片助剂", "recipe 3213 3212:2 32001:1", "want 3213 4"):
            self.assertIn(line, text.splitlines())
        self.assertNotIn("MaaWebuiStockFind3213", stock.navigation_tasks(planned, rows), "made in a factory, not found in the workshop's list")
        self.assertEqual(stock.selection({"dual_chip": True, "dual_chip_target": 4, "gold": False}), ([("dual_chip", 4)], []))

    def test_order_puts_products_before_what_they_consume(self) -> None:
        rows = table()
        planned = [item_id for item_id, _ in stock.wants([("skill2", 5), ("gold", 3), ("skill3", 2), ("purple", 4)], rows)]
        self.assertEqual(planned[:2], ["30165", "30115"])
        self.assertEqual(planned[-2:], ["3303", "3302"])
        for index, item_id in enumerate(planned):
            self.assertFalse(consumed(item_id, rows) & set(planned[:index]), f"{item_id} uses an item crafted before it")

    @unittest.skipUnless((INSTALLED / "item_index.json").is_file(), "no installed MAA resource")
    def test_order_against_the_installed_recipes(self) -> None:
        index = ResourceIndex(lambda: [INSTALLED, INSTALLED.parent / "MaaResource" / "resource"])
        rows = index.item_table_sync("Official")
        planned = [item_id for item_id, _ in stock.wants([("gold", 1), ("purple", 1), ("skill3", 1), ("skill2", 1), ("dual_chip", 1)], rows)]
        self.assertEqual(len(planned), 6 + 21 + 2 + 8)
        # The order of the game's list: descending ids in each group.
        self.assertEqual(planned[:6], sorted(planned[:6], key=int, reverse=True))
        self.assertEqual(planned[6:27], sorted(planned[6:27], key=int, reverse=True))
        self.assertEqual(planned[-8:], list(stock.DUAL_CHIPS))
        for index_, item_id in enumerate(planned):
            self.assertFalse(consumed(item_id, rows) & set(planned[:index_]), f"{item_id} uses an item crafted before it")


class PlanTest(unittest.TestCase):
    def test_plan_text(self) -> None:
        rows = table()
        planned = stock.wants([("gold", 30), ("skill3", 5)], rows)
        text = stock.plan_text(planned, rows, {"30165": 16, "31094": 3, "3303": 9})
        lines = text.splitlines()
        self.assertEqual(lines[0], "maa-webui stock plan 1")
        self.assertEqual(lines[-1], "end")
        self.assertTrue(text.endswith("end\n"))
        self.assertIn("item 30165 16 gold 重相位对映体", lines)
        self.assertIn("item 31094 3 purple 手性屈光体", lines)
        self.assertIn("item 30012 0 other 固源岩", lines, "every item the recipes reach, 0 when the scan did not list it")
        self.assertIn("item 3301 0 other 技巧概要·卷1", lines)
        self.assertIn("recipe 30165 31074:1 31084:1 31094:2", lines)
        self.assertIn("recipe 30013 30012:5", lines)
        self.assertEqual([line for line in lines if line.startswith("want")], ["want 30165 30", "want 30115 30", "want 3303 5"])
        ids = [line.split()[1] for line in lines if line.startswith("item")]
        self.assertEqual(len(ids), len(set(ids)))
        first_recipe = next(index for index, line in enumerate(lines) if line.startswith("recipe"))
        self.assertTrue(all(line.startswith("item") for line in lines[1:first_recipe]), "items, then recipes, then wants")

    def test_names_for_the_plan(self) -> None:
        self.assertEqual(stock._plan_name("a\tb\x7fc "), "abc")
        self.assertEqual(len(stock._plan_name("长" * 40).encode()), 63)

    def test_none_and_below_line(self) -> None:
        self.assertEqual(stock.none_text(), "maa-webui stock plan 1\nnone\nend\n")
        rows = table()
        planned = stock.wants([("gold", 30)], rows)
        self.assertEqual(stock.below_line("库存合成", planned, rows, {"30165": 16, "30115": 31}), "stock crafting (库存合成): 1 of 2 items below their target: 重相位对映体 16/30")
        self.assertEqual(stock.below_line("x", planned, rows, {"30165": 30, "30115": 30}), "stock crafting (x): all 2 items are at or above their target")

    def test_navigation_tasks(self) -> None:
        rows = table()
        tasks = stock.navigation_tasks(stock.wants([("gold", 1), ("purple", 1), ("skill3", 1)], rows), rows)
        task = tasks["MaaWebuiStockFind30165"]
        self.assertEqual((task["algorithm"], task["text"], task["fullMatch"], task["action"]), ("OcrDetect", ["重相位对映体"], True, "ClickSelf"))
        self.assertNotIn("ocrReplace", task)
        dot = tasks["MaaWebuiStockFind3303"]["ocrReplace"]
        for reading in ("技巧概要·卷3", "技巧概要.卷3", "技巧概要卷3", "技巧概要•卷3"):
            self.assertEqual(re.sub(dot[0][0], dot[0][1], reading), "技巧概要·卷3", reading)
        ascii_name = tasks["MaaWebuiStockFind30104"]["ocrReplace"]
        for reading in ("RMA70-24", "RMA7O-24", "RMA70—24"):
            self.assertEqual(re.sub(ascii_name[0][0], ascii_name[0][1], reading), "RMA70-24", reading)
        base = (REPO_DIR / "native" / "synthesis_tasks.json").read_bytes()
        merged = json.loads(stock.task_file(base, stock.wants([("gold", 1)], rows), rows))
        self.assertIn("MaaWebuiStockNever", merged)
        self.assertIn("MaaWebuiStockFind30115", merged)


class RenderTest(unittest.TestCase):
    def test_two_maa_cli_tasks_and_which_run_is_ours(self) -> None:
        config = default_config()
        user = {"id": "u", "type": "Custom", "name": "", "enabled": True, "params": {"task_names": ["MiniGame@MaterialSynthesis@Begin"]}}
        ours = {"id": "s", "type": "StockCraft", "name": "", "enabled": True, "params": {"gold": True, "gold_target": 3}}
        named = {"id": "n", "type": "StockCraft", "name": "紫色", "enabled": True, "params": {"purple": True, "purple_target": 9, "gold": "x"}}
        empty = {"id": "e", "type": "StockCraft", "name": "空", "enabled": True, "params": {}}
        fight = {"id": "f", "type": "Fight", "name": "", "enabled": True, "params": {}}
        runs: list[stock.StockRun] = []
        notes: list[str] = []
        doc = render.render_queue(config, [ours, user, fight, empty, named], runs=runs, notes=notes)
        self.assertEqual(
            doc["tasks"],
            [
                {"type": "Depot", "name": "库存合成 (仓库识别)", "params": {}},
                {"type": "Custom", "name": "库存合成", "params": {"task_names": ["MiniGame@MaterialSynthesis@Begin"]}},
                {"type": "Custom", "params": {"task_names": ["MiniGame@MaterialSynthesis@Begin"]}},
                {"type": "Fight", "params": {}},
                {"type": "Depot", "name": "紫色 (仓库识别)", "params": {}},
                {"type": "Custom", "name": "紫色", "params": {"task_names": ["MiniGame@MaterialSynthesis@Begin"]}},
            ],
        )
        self.assertEqual([(run.number, run.name, run.groups) for run in runs], [(1, "库存合成", [("gold", 3)]), (3, "紫色", [("purple", 9)])], "the user's own Custom synthesis counts too")
        self.assertEqual(notes, ["库存合成 (空): no box with a usable target is ticked; left out of this run", "库存合成 (紫色): 全部金色: gold is not true or false; left out"])

    def test_single(self) -> None:
        runs: list[stock.StockRun] = []
        doc = render.render_single(default_config(), {"type": "StockCraft", "name": "", "params": {"skill3": True, "skill3_target": 2}}, runs=runs)
        self.assertEqual([task["type"] for task in doc["tasks"]], ["Depot", "Custom"])
        self.assertEqual(runs[0].number, 1)


class HandshakeTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.lines: list[tuple[str, str]] = []
        self.scans = 0
        self.stock: dict[str, int] = {}
        runs = {1: stock.StockRun(1, "金", [("gold", 30)]), 2: stock.StockRun(2, "卷", [("skill3", 4)])}
        self.handshake = stock.Handshake(self.tmp, runs, table, lambda: self.scans, lambda: self.stock, lambda text, level: self.lines.append((level, text)), scan_wait=0.3)

    async def ask(self, number: int) -> str:
        self.handshake.line(f"[2026-12-16 10:00:00 INFO ] stock crafting: asking for plan {number}", f"stock crafting: asking for plan {number}")
        await self.handshake.flush()
        return (self.tmp / f"{number}.plan").read_text(encoding="utf-8")

    async def test_scan_of_this_run(self) -> None:
        self.scans, self.stock = 1, {"30165": 12}
        text = await self.ask(1)
        self.assertIn("item 30165 12 gold 重相位对映体", text)
        self.assertIn(("info", "stock crafting (金): 2 of 2 items below their target: 重相位对映体 12/30, 聚合剂 0/30"), self.lines)

    async def test_no_scan_is_none(self) -> None:
        self.assertEqual(await self.ask(1), stock.none_text())
        self.assertEqual(self.lines, [("warn", "stock crafting (金): no depot scan completed in this run before it; nothing is crafted (an older stock is never used)")])

    async def test_late_scan(self) -> None:
        async def scan_later() -> None:
            await asyncio.sleep(0.1)
            self.scans, self.stock = 1, {"3303": 1}

        later = asyncio.ensure_future(scan_later())
        text = await self.ask(2)
        await later
        self.assertIn("want 3303 4", text)

    async def test_each_request_needs_its_own_scan(self) -> None:
        self.scans = 1
        self.assertNotEqual(await self.ask(1), stock.none_text())
        self.assertEqual(await self.ask(2), stock.none_text(), "the first task's scan is not the second's")
        self.scans = 2
        (self.tmp / "2.plan").unlink()
        self.assertNotEqual(await self.ask(2), stock.none_text())

    async def test_unknown_run(self) -> None:
        self.scans = 1
        self.assertEqual(await self.ask(7), stock.none_text())
        self.assertEqual(self.lines[0][0], "warn")

    async def test_other_lines_are_ignored(self) -> None:
        self.handshake.line("x", "stock crafting: asking for plan one")
        self.handshake.line("x", "something: stock crafting: asking for plan 1")
        await self.handshake.flush()
        self.assertEqual(list(self.tmp.iterdir()), [])


class DepotCraftedTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.settings = self.make_settings()
        write_items(self.settings.resource_dir)
        self.controller = Controller(self.settings)
        await self.controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, self.controller.shutdown(), 30)
        self.depot = self.controller.depot

    def feed(self, message: str) -> None:
        self.depot.line(f"[2026-12-16 10:00:00 INFO ] {message}", message)

    async def test_crafted_lines_follow_the_recipe(self) -> None:
        self.feed("stock crafting: crafted 3 [30165] (3/14)")
        self.assertEqual(self.depot.items, {}, "nothing without a scanned stock")
        self.depot.items = {"30165": 1, "31074": 10, "31084": 2, "31094": 5}
        self.feed("stock crafting: crafted 3 [30165] (3/14)")
        self.feed("synthesis count: crafted 2 [31094] of the top ingredient (depth 1)")
        self.feed("synthesis count: crafted 2 [99999] ingredients (depth 1)")
        self.feed("stock crafting: crafted x [30165] (3/14)")
        self.assertEqual(self.depot.items, {"30165": 4, "31074": 7, "31084": 0, "31094": 2, "30023": 0, "31083": 0, "99999": 2}, "31094: 5 - 3 * 2, not below 0, then + 2")
        await self.depot.flush()

    async def test_factory_lines_follow_the_recipe(self) -> None:
        self.depot.items = {"3212": 7, "32001": 3}
        self.feed("stock crafting: crafted 2 [3213] in the factory, from 4 [3212] and 2 [32001]")
        self.assertEqual(self.depot.items, {"3212": 3, "32001": 1, "3213": 2})
        await self.depot.flush()

    async def test_scans_are_counted(self) -> None:
        before = self.depot.scans
        self.depot._depot(json.dumps({"what": "DepotInfo", "taskchain": "Depot", "details": {"done": True, "data": '{"30165": 2}'}}))
        self.depot._depot(json.dumps({"what": "DepotInfo", "taskchain": "Depot", "details": {"done": False, "data": '{"30165": 2}'}}))
        self.assertEqual(self.depot.scans, before + 1)
        await self.depot.flush()


class StockRunTest(SynthesisFixture, unittest.TestCase):
    """Runs through the API with the fake maa: the files, the environment, the plan from this run's scan, refusals."""

    def setUp(self) -> None:
        self.make_fixture()
        self.library.write_bytes(library_bytes(*REQUIRED_SYMBOLS) + b"\0" + b"\0".join(STOCK_SYMBOLS.values()))
        self.settings = self.fixture_settings()
        write_items(self.settings.resource_dir)
        self.client = TestClient(create_app(self.settings), base_url=BASE)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def set_queue(self, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rev = self.client.get("/api/queue").json()["rev"]
        response = self.client.put("/api/queue", json={"tasks": tasks, "rev": rev}, headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["tasks"]

    def wait_idle(self) -> None:
        for _ in range(400):
            if self.client.get("/api/state").json()["run"]["state"] == "idle":
                return
            asyncio.run(asyncio.sleep(0.05))
        self.fail("the run did not end")

    def log_texts(self) -> list[str]:
        return [line["text"] for line in self.client.get("/api/log").json()["lines"]]

    def run_queue(self, tasks: list[dict[str, Any]], **env: str) -> Any:
        self.set_queue(tasks)
        with mock.patch.dict(os.environ, {"FAKE_MAA_SLEEP": "0", **env}):
            response = self.client.post("/api/run", json={"kind": "queue"}, headers=WRITE)
            if response.status_code == 200:
                self.wait_idle()
        return response

    def test_queue_run(self) -> None:
        scan = {"30165": 16, "30115": 40, "31094": 2}
        response = self.run_queue(
            [{"type": "StockCraft", "params": {"gold": True, "gold_target": 30}}, {"type": "Award", "params": {}}],
            FAKE_MAA_DEPOT=json.dumps([scan]),
            FAKE_MAA_CRAFTED=json.dumps([[3, "30165"]]),
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["label"], "StockCraft, Award", "the user's tasks, not the rendered ones")
        runs = [entry for entry in self.records() if entry.get("argv", [])[:1] == ["run"]]
        plans = [entry for entry in self.records() if "plan" in entry]
        self.assertEqual([task["type"] for task in runs[0]["run"]["tasks"]], ["Depot", "Custom", "Award"])
        self.assertEqual(runs[0]["profile"]["resource"], {"user_resource": True})
        self.assertEqual(runs[0]["user_resource"], ["tasks/maa_webui_synthesis.json"])
        self.assertTrue(runs[0]["LD_PRELOAD"].endswith("synthesis_count.so"))
        task_file = json.loads(self.settings.paths.synthesis_task_file.read_text(encoding="utf-8"))
        self.assertEqual(sorted(name for name in task_file if name.startswith("MaaWebuiStockFind")), ["MaaWebuiStockFind30115", "MaaWebuiStockFind30165"])
        self.assertEqual(len(plans), 1)
        self.assertIn("item 30165 16 gold 重相位对映体", plans[0]["text"])
        self.assertIn("want 30165 30", plans[0]["text"])
        texts = self.log_texts()
        self.assertIn("stock crafting (库存合成): 1 of 2 items below their target: 重相位对映体 16/30", texts)
        # The crafted line follows the recipe in the depot stock.
        depot = json.loads(self.settings.paths.depot_json.read_text(encoding="utf-8"))["items"]
        self.assertEqual((depot["30165"], depot["31094"], depot["31074"]), (19, 0, 0))
        self.assertEqual(list(self.settings.paths.stock_plans_dir.iterdir()), [self.settings.paths.stock_plans_dir / "1.plan"])

    def test_without_a_scan_nothing_is_crafted(self) -> None:
        response = self.run_queue([{"type": "StockCraft", "params": {"skill3": True, "skill3_target": 3}}])
        self.assertEqual(response.status_code, 200, response.text)
        plans = [entry for entry in self.records() if "plan" in entry]
        self.assertEqual(plans[0]["text"], stock.none_text())

    def test_no_box_left_out(self) -> None:
        response = self.run_queue([{"type": "StockCraft", "params": {"gold": False}}, {"type": "Award", "params": {}}])
        self.assertEqual(response.status_code, 200, response.text)
        runs = [entry for entry in self.records() if entry.get("argv", [])[:1] == ["run"]]
        self.assertEqual([task["type"] for task in runs[0]["run"]["tasks"]], ["Award"])
        self.assertNotIn("resource", runs[0]["profile"])
        self.assertIsNone(runs[0]["LD_PRELOAD"])
        self.assertIn("库存合成 (库存合成): no box is ticked: tick 全部金色, 全部紫色, a 技巧概要 box or 双芯片; left out of this run", self.log_texts())
        response = self.run_queue([{"type": "StockCraft", "params": {}}])
        self.assertEqual(response.status_code, 400)
        self.assertIn("nothing left to run", response.json()["error"])

    def test_hook_unavailable_left_out_of_a_queue_refused_alone(self) -> None:
        self.library.write_bytes(library_bytes(*REQUIRED_SYMBOLS))
        response = self.run_queue([{"type": "StockCraft", "params": {"gold": True, "gold_target": 3}}, {"type": "Award", "params": {}}])
        self.assertEqual(response.status_code, 200, response.text)
        runs = [entry for entry in self.records() if entry.get("argv", [])[:1] == ["run"]]
        self.assertEqual([task["type"] for task in runs[-1]["run"]["tasks"]], ["Award"])
        self.assertTrue(any(text.startswith("库存合成 is not available (the installed MaaCore no longer has verify, recognize_material") for text in self.log_texts()))
        tasks = self.set_queue([{"type": "StockCraft", "params": {"gold": True, "gold_target": 3}}])
        response = self.client.post("/api/run", json={"kind": "task", "id": tasks[0]["id"]}, headers=WRITE)
        self.assertEqual((response.status_code, response.json()["field"]), (400, "type"))
        self.assertIn("库存合成 (stock crafting) is not available", response.json()["error"])
        # 合成数量 does not need the two names.
        response = self.client.post("/api/run", json={"kind": "niuza", "value": "MiniGame@MaterialSynthesis@Begin", "options": {"count": 2}}, headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        self.wait_idle()

    def test_single_run_without_a_box(self) -> None:
        tasks = self.set_queue([{"type": "StockCraft", "params": {"purple": True, "purple_target": 0}}])
        response = self.client.post("/api/run", json={"kind": "task", "id": tasks[0]["id"]}, headers=WRITE)
        self.assertEqual((response.status_code, response.json()["field"]), (400, "params.purple_target"))

    def test_catalog_supports_it_with_depot_and_custom(self) -> None:
        self.assertIn("StockCraft", self.client.get("/api/catalog").json()["cli_types"])


if __name__ == "__main__":
    unittest.main()

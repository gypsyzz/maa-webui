"""Depot stock (DESIGN 9.4): a completed scan read from maa's output, drops of later battles added to it, depot.json,
the stock in the stage suggestions (6.4) and the `depot` event of the log stream. The fake maa prints both as maa-cli
0.7.8 does with MaaCore v6.23.4."""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from datetime import UTC, datetime
from typing import Any
from unittest import mock

from support import TESTS_DIR, TempDirMixin, write_json

from maa_webui.catalog import load_catalog
from maa_webui.controller import Controller
from maa_webui.depot import depot_items, parse_drops
from maa_webui.resource import ResourceIndex
from maa_webui.runner import event_stream
from maa_webui.settings import PACKAGE_DIR
from maa_webui.stages import DropData, stage_options

SCAN = {"30012": 10, "2001": 5, "4001": 1000, "3261": 4}


class ParseTest(unittest.TestCase):
    def test_drops_line(self) -> None:
        self.assertEqual(parse_drops("固源岩 × 2, 龙门币 × 72"), [("固源岩", 2), ("龙门币", 72)])
        self.assertEqual(parse_drops(" Orirock Cube × 1 "), [("Orirock Cube", 1)])
        self.assertEqual(parse_drops("A, B × 2, C × 1"), [("A, B", 2), ("C", 1)])  # a comma in a name
        for text in ("none", "", "固源岩 × x", "固源岩 × 2, oops", "固源岩 2"):
            self.assertEqual(parse_drops(text), [], text)

    def test_depot_details(self) -> None:
        self.assertEqual(depot_items({"data": '{"2001":5,"30012":10}', "done": True}), {"2001": 5, "30012": 10})
        self.assertEqual(depot_items({"data": {"2001": 5, "x": True, "y": -1, "z": "3"}}), {"2001": 5})
        # The older format: arkplanner's list.
        older = {"done": True, "arkplanner": {"object": {"items": [{"id": "2001", "have": 5, "name": "基础作战记录"}, {"id": "", "have": 1}, {"id": "2002"}]}, "data": "not json"}}
        self.assertEqual(depot_items(older), {"2001": 5})
        for details in ({}, {"data": "{}"}, {"data": "[1]"}, {"data": None}, "x", None):
            self.assertIsNone(depot_items(details), details)


class DepotRunTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.data = self.tmp / "data"

    async def controller(self, client_type: str = "Official") -> Controller:
        controller = Controller(self.make_settings())
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 30)
        if client_type != "Official":
            await controller.store.update_config({"client_type": client_type}, check_rev=False)
        return controller

    async def run_queue(self, controller: Controller, tasks: list[str], **env: str) -> list[str]:
        """A queue run of `tasks` with the fake maa's FAKE_MAA_* settings; the texts of its log lines."""
        await controller.store.set_tasks([{"type": task, "params": {}} for task in tasks], controller.store.queue_rev)
        first = controller.runner.last_seq
        with mock.patch.dict(os.environ, {"FAKE_MAA_SLEEP": "0", **{f"FAKE_MAA_{key.upper()}": value for key, value in env.items()}}):
            await controller.start_queue()
            await asyncio.wait_for(controller.runner.wait_idle(), 20)
        await controller.depot.flush()
        return [line.text for line in controller.runner.lines_after(first)]

    def stored(self) -> Any:
        path = self.data / "depot.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def prepare(self, items: dict[str, int], synced_at: str = "2026-12-01T05:00:00+08:00") -> None:
        write_json(self.data / "depot.json", {"version": 1, "items": items, "synced_at": synced_at})

    async def test_completed_scan(self) -> None:
        controller = await self.controller()
        texts = await self.run_queue(controller, ["Depot"], depot=json.dumps([SCAN]))
        doc = self.stored()
        self.assertEqual((doc["version"], doc["items"]), (1, SCAN))
        self.assertIsNotNone(datetime.fromisoformat(doc["synced_at"]).tzinfo)
        self.assertEqual(set(doc), {"version", "items", "synced_at"})
        self.assertEqual(controller.depot.items, SCAN)
        # The log is as maa printed it: both results, their JSON lines included.
        self.assertEqual(sum(text == "Depot: {" for text in texts), 2)
        self.assertIn('    "done": true', texts)
        self.assertEqual(texts.count("}"), 2)

    async def test_interrupted_scan_keeps_the_stock_and_the_next_one_counts(self) -> None:
        self.prepare({"30012": 3})
        controller = await self.controller()
        texts = await self.run_queue(controller, ["Depot"], depot=json.dumps([SCAN]), depot_mode="interrupted")
        self.assertIn("maa exited with code 1", texts)
        self.assertEqual(self.stored()["items"], {"30012": 3})  # the unfinished result (done: false) does not count either
        self.assertEqual(controller.depot.items, {"30012": 3})
        await self.run_queue(controller, ["Depot"], depot=json.dumps([{"2001": 9}]))
        self.assertEqual(self.stored()["items"], {"2001": 9})

    async def test_two_scans_the_last_one_counts(self) -> None:
        controller = await self.controller()
        await self.run_queue(controller, ["Depot", "Depot"], depot=json.dumps([SCAN, {"2001": 7, "30063": 2}]))
        self.assertEqual(self.stored()["items"], {"2001": 7, "30063": 2})

    async def test_interleaved_lines(self) -> None:
        controller = await self.controller()
        texts = await self.run_queue(controller, ["Depot"], depot=json.dumps([SCAN]), depot_mode="interleaved")
        self.assertEqual(texts.count("another message in between"), 2)
        self.assertEqual(self.stored()["items"], SCAN)

    async def test_malformed_result(self) -> None:
        self.prepare({"30012": 3})
        controller = await self.controller()
        await self.run_queue(controller, ["Depot"], depot=json.dumps([SCAN]), depot_mode="malformed")
        self.assertEqual(self.stored()["items"], {"30012": 3})

    async def test_empty_scan_keeps_the_stock(self) -> None:
        self.prepare({"30012": 3})
        controller = await self.controller()
        await self.run_queue(controller, ["Depot"], depot=json.dumps([{}]))
        self.assertEqual(self.stored()["items"], {"30012": 3})

    async def test_drops_per_battle_not_the_summary(self) -> None:
        self.prepare({"30012": 10, "4001": 1000, "3401": 2})
        controller = await self.controller()
        battles = [
            [["固源岩", 2], ["龙门币", 72], ["家具零件", 1], ["声望", 5]],  # furniture parts and EXP are never counted
            [["固源岩", 1], ["全新装置", 1], ["无名之物", 3], ["活动代币", 2]],  # 全新装置 was not scanned: it starts at 1
        ]
        texts = await self.run_queue(controller, ["Fight"], drops=json.dumps([battles]))
        self.assertIn("total drops: 全新装置 × 1, 固源岩 × 3, 声望 × 5, 家具零件 × 1, 无名之物 × 3, 活动代币 × 2, 龙门币 × 72", texts)
        doc = self.stored()
        self.assertEqual(doc["items"], {"30012": 13, "4001": 1072, "3401": 2, "30063": 1})
        self.assertEqual(doc["synced_at"], "2026-12-01T05:00:00+08:00")  # drops do not move the scan time

    async def test_drops_without_a_scan_add_nothing(self) -> None:
        controller = await self.controller()
        await self.run_queue(controller, ["Fight"], drops=json.dumps([[[["固源岩", 2]]]]))
        self.assertIsNone(self.stored())
        self.assertEqual(controller.depot.items, {})
        # A scan, then a battle in the same run.
        await self.run_queue(controller, ["Depot", "Fight"], depot=json.dumps([{"30012": 1}]), drops=json.dumps([[[["固源岩", 2]]]]))
        self.assertEqual(self.stored()["items"], {"30012": 3})

    async def test_names_of_the_client_type(self) -> None:
        self.prepare({"30012": 10})
        controller = await self.controller("YoStarEN")
        await self.run_queue(controller, ["Fight"], drops=json.dumps([[[["Orirock Cube", 2], ["固源岩", 5], ["Integrated Device", 1], ["Compound Cutting Fluid", 1]]]]))
        # YoStarEN's item_index.json: Orirock Cube is 30012, Integrated Device 30063; Chinese names and items it lacks are unknown there.
        self.assertEqual(self.stored()["items"], {"30012": 12, "30063": 1})

    async def test_kept_over_a_restart_and_read_again(self) -> None:
        first = await self.controller()
        await self.run_queue(first, ["Depot"], depot=json.dumps([SCAN]))
        synced = self.stored()["synced_at"]
        await first.shutdown()
        second = await self.controller()
        self.assertEqual((second.depot.items, second.depot.synced_at), (SCAN, synced))
        await second.shutdown()
        # Changed while the service was stopped: read at the next start.
        self.prepare({"2001": 1})
        third = await self.controller()
        self.assertEqual(third.depot.items, {"2001": 1})
        await third.shutdown()
        for broken in ("{", json.dumps({"version": 2, "items": {}, "synced_at": ""}), json.dumps({"version": 1, "items": {"2001": -1}, "synced_at": ""}), json.dumps({"version": 1, "items": {"2001": 1}})):
            with self.subTest(broken=broken):
                (self.data / "depot.json").write_text(broken, encoding="utf-8")
                controller = await self.controller()
                self.assertEqual(controller.depot.items, {})
                self.assertTrue(any(line.level == "warn" and "depot.json" in line.text for line in controller.runner.lines_after(0)))
                await controller.shutdown()

    async def test_live_update_on_the_event_stream_and_in_the_stage_options(self) -> None:
        controller = await self.controller()
        before = await controller.stages.options()
        entries = {entry["value"]: entry for entry in before["options"]}
        self.assertEqual(entries["1-7"]["drops"], [["30012"]])
        self.assertEqual(before["items"]["30012"], {"name": {"zh": "固源岩", "en": "Orirock Cube"}, "count": None})

        async def connected() -> bool:
            return False

        stream = event_stream(controller.runner, controller.runner.last_seq, connected, keepalive=0.2)
        events: list[str] = []

        async def read() -> None:
            async for chunk in stream:
                if chunk.startswith("event: depot"):
                    events.append(chunk)

        reader = asyncio.create_task(read())
        await asyncio.sleep(0.05)
        await self.run_queue(controller, ["Depot", "Fight"], depot=json.dumps([{"30012": 10}]), drops=json.dumps([[[["固源岩", 2]], [["固源岩", 1]]]]))
        await asyncio.sleep(0.1)
        controller.runner.close_streams()
        await asyncio.wait_for(reader, 5)
        self.assertEqual(events, ["event: depot\ndata: {}\n\n"] * 3)  # the scan and two battles
        after = await controller.stages.options()
        self.assertEqual(after["items"]["30012"]["count"], 13)


class StageDropsTest(TempDirMixin, unittest.TestCase):
    """The `drops`, `main_drops` and `items` of the stage suggestions, with the real catalog and the test resource."""

    def setUp(self) -> None:
        self.make_tmp()
        self.settings = self.make_settings()
        self.resource = ResourceIndex(self.settings.resource_dirs)
        self.activity = json.loads((TESTS_DIR / "stage_activity.json").read_text(encoding="utf-8"))
        self.permanent = load_catalog(PACKAGE_DIR / "catalog").stages

    def options(self, stock: dict[str, int], now: datetime = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)) -> dict[str, Any]:
        zh, _ = self.resource.item_index_sync("Official")
        en, _ = self.resource.item_index_sync("YoStarEN")
        names = {item: {lang: name for lang, name in (("zh", zh.get(item)), ("en", en.get(item))) if name} for item in zh.keys() | en.keys()}
        return stage_options(self.permanent, self.activity, "Official", now, frozenset({"OS-9", "OS-OpenOpt"}), "v6.22.1", DropData(names, self.resource.main_drops_sync(), stock))

    def test_entries(self) -> None:
        doc = self.options({"31053": 6, "30012": 0, "3261": 5, "3232": 7})
        entries = {entry["value"]: entry for entry in doc["options"]}
        # The OS rerun of the fixture is open on 2026-11-29: OS-9's Drop is an item, OS-4's a text, SSReopen-OS's too.
        self.assertEqual(entries["OS-9"]["drops"], [["31053"]])
        self.assertEqual((entries["OS-4"]["drops"], entries["SSReopen-OS"]["drops"]), ([], []))
        self.assertEqual((entries["OS-4"]["drop_text"], entries["SSReopen-OS"]["drop_text"]), ("搓玉效率0.69", "代理1~9关"))
        self.assertEqual((entries["OS-9"]["drop_text"], entries["OS-8"]["drop_text"]), ("", ""))  # an item, an id without a name
        self.assertNotIn("drop_text", entries["1-7"])
        self.assertEqual(entries["OS-8"]["drops"], [])  # 30103 is not in the test resource's item index
        self.assertEqual(entries["1-7"]["drops"], [["30012"]])  # no drops in the catalog: the resource's main drop
        self.assertEqual(entries["12-17-HARD"]["drops"], [["31053"]])  # the tough stage drops what 12-17 drops
        self.assertEqual(entries["R8-11"]["drops"], [])  # not in the test resource
        self.assertEqual((entries["CE-6"]["drops"], entries["LS-6"]["drops"], entries["SK-5"]["drops"]), ([], [], []))  # no main drop, two, none known
        chips = [["3261", "3231"], ["3262", "3232"], ["3263", "3233"]]
        self.assertEqual((entries["PR-A-1"]["drops"], entries["PR-A-2"]["drops"]), (chips, chips))
        self.assertEqual(entries["CA-5"]["drops"], [["3301", "3302", "3303"]])
        self.assertEqual(entries["OF-1"]["drops"], [])
        items = doc["items"]
        self.assertEqual(items["31053"], {"name": {"zh": "化合切削液"}, "count": 6})
        self.assertEqual(items["30012"], {"name": {"zh": "固源岩", "en": "Orirock Cube"}, "count": 0})
        self.assertEqual(items["3261"], {"name": {"zh": "医疗芯片", "en": "Medic Chip"}, "count": 5})
        self.assertEqual(items["3231"]["count"], None)  # not listed by the scan
        self.assertEqual(items["3251"], {"name": {}, "count": None})  # a catalog id the resource does not name

    def test_main_drops_for_codes_typed_by_hand(self) -> None:
        doc = self.options({})
        # 10-4: normal and tough stage disagree; LS-6 has two main drops, CE-6 none; XX-1's is not a numeric item.
        self.assertEqual(doc["main_drops"], {"1-7": "30012", "4-10": "30063", "12-17": "31053", "DS-8": "31093"})
        self.assertEqual(doc["items"]["30063"], {"name": {"zh": "全新装置", "en": "Integrated Device"}, "count": None})
        self.assertTrue(all(item["count"] is None for item in doc["items"].values()))  # no stock: nothing is known

    def test_without_item_data(self) -> None:
        doc = stage_options(self.permanent, self.activity, "Official", datetime(2026, 11, 29, 12, 0, tzinfo=UTC), frozenset(), "v6.22.1")
        self.assertTrue(all(entry["drops"] == [] or entry["value"].startswith("PR-") or entry["value"] == "CA-5" for entry in doc["options"]))
        self.assertEqual(doc["main_drops"], {})


class ItemIndexTest(TempDirMixin, unittest.TestCase):
    def test_overlay_first_and_ambiguous_names(self) -> None:
        self.make_tmp()
        base = self.tmp / "maa" / "resource"
        overlay = self.tmp / "maa" / "MaaResource" / "resource"
        write_json(base / "item_index.json", {"1": {"name": "Old"}, "2": {"name": "Two"}})
        write_json(overlay / "item_index.json", {"1": {"name": "One"}, "2": {"name": "Same"}, "3": {"name": "Same"}, "tok": {"name": "One"}})
        index = ResourceIndex(lambda: [base, overlay])
        names, ids = index.item_index_sync("Bilibili")
        self.assertEqual(names, {"1": "One", "2": "Same", "3": "Same", "tok": "One"})
        self.assertEqual(ids, {"One": "1"})  # "Same" names two items; "tok" is not a numeric id
        self.assertEqual(index.item_index_sync("txwy"), ({}, {}))  # no global/txwy file
        (overlay / "item_index.json").write_text("{", encoding="utf-8")
        self.assertEqual(index.item_index_sync("Official")[1], {"Old": "1", "Two": "2"})  # a broken overlay copy: the base one


if __name__ == "__main__":
    unittest.main()

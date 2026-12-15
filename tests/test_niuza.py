from __future__ import annotations

import asyncio
import json
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any

from support import TempDirMixin, make_catalog, make_resource, write_json

from maa_webui.catalog import load_catalog
from maa_webui.niuza import ActivitySource, Niuza, annotate, build_task, merge_entries, open_activity_entries, parse_activity_entry
from maa_webui.resource import ResourceIndex, has_task
from maa_webui.util import ValidationError

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

ACTIVITY = {
    "Official": {
        "miniGame": [
            {"Display": "开放中", "Value": "MiniGame@Open@Begin", "Tip": "tip", "UtcStartTime": "2026/11/20 16:00:00", "UtcExpireTime": "2026/12/20 03:59:59", "TimeZone": 8, "MinimumRequired": "v6.0.0"},
            {"Display": "已结束", "Value": "MiniGame@Old@Begin", "UtcStartTime": "2026/10/01 16:00:00", "UtcExpireTime": "2026/11/01 03:59:59", "TimeZone": 8},
            {"Display": "未开始", "Value": "MiniGame@Future@Begin", "UtcStartTime": "2027/01/01 16:00:00", "UtcExpireTime": "2027/02/01 03:59:59", "TimeZone": 8},
            {"DisplayKey": "Toolbox.MiniGame.Store", "Value": "SS@Store@Begin", "UtcStartTime": "2026/11/20 16:00:00", "UtcExpireTime": "2026/12/20 03:59:59", "TimeZone": 8},
            "MiniGame@NoTimes@Begin",
        ]
    },
    "YoStarEN": {"miniGame": {"Display": "PF", "Value": "MiniGame@PF@Begin", "UtcStartTime": "2026/11/23 08:00:00", "UtcExpireTime": "2026/12/07 03:59:59", "TimeZone": -7}},
}


class ActivityParsingTest(unittest.TestCase):
    def test_time_zone_applied(self) -> None:
        entry = parse_activity_entry({"Display": "x", "Value": "v", "UtcStartTime": "2026/11/23 08:00:00", "UtcExpireTime": "2026/12/07 03:59:59", "TimeZone": -7})
        assert entry is not None
        self.assertEqual(entry["start"], datetime(2026, 11, 23, 15, 0, tzinfo=UTC))
        self.assertEqual(entry["expire"], datetime(2026, 12, 7, 10, 59, 59, tzinfo=UTC))

    def test_only_open_entries_of_the_client_block(self) -> None:
        entries = open_activity_entries(ACTIVITY, "Official", NOW)
        self.assertEqual([entry["value"] for entry in entries], ["MiniGame@Open@Begin", "SS@Store@Begin"])
        first = entries[0]
        self.assertEqual(first["category"], "current_event")
        self.assertEqual(first["build"], "plain")
        self.assertEqual(first["check_task"], "MiniGame@Open@Begin")
        self.assertEqual(first["label"], {"zh": "开放中", "en": "开放中"})
        self.assertEqual(first["tip"], {"zh": "tip", "en": "tip"})
        self.assertEqual(first["start"], "2026-11-20T08:00:00Z")
        self.assertEqual(first["expire"], "2026-12-19T19:59:59Z")
        self.assertEqual(first["minimum_required"], "v6.0.0")
        # DisplayKey without Display falls back to the value, as in the GUI without the key's translation.
        self.assertEqual(entries[1]["label"]["zh"], "SS@Store@Begin")

    def test_bilibili_reads_official_and_single_object_block(self) -> None:
        self.assertEqual(len(open_activity_entries(ACTIVITY, "Bilibili", NOW)), 2)
        self.assertEqual([entry["value"] for entry in open_activity_entries(ACTIVITY, "YoStarEN", NOW)], ["MiniGame@PF@Begin"])
        self.assertEqual(open_activity_entries(ACTIVITY, "txwy", NOW), [])
        self.assertEqual(open_activity_entries(None, "Official", NOW), [])
        self.assertEqual(open_activity_entries({"Official": {"miniGame": [1, None, {"TimeZone": "x"}]}}, "Official", NOW), [])


class EntriesTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.catalog = load_catalog(make_catalog(self.tmp / "catalog"))
        self.resource = ResourceIndex(lambda: [make_resource(self.tmp / "resource")])

    def test_merge_activity_first_and_catalog_entry_takes_over(self) -> None:
        merged = merge_entries(self.catalog, open_activity_entries(ACTIVITY, "Official", NOW))
        values = [entry["value"] for entry in merged]
        self.assertEqual(values[:2], ["MiniGame@Open@Begin", "SS@Store@Begin"])
        self.assertEqual(values.count("SS@Store@Begin"), 1)
        store = merged[1]
        self.assertEqual(store["category"], "current_event")
        self.assertEqual(store["build"], "event_shop")
        self.assertEqual(store["label"]["en"], "Event shop")
        self.assertEqual(store["expire"], "2026-12-19T19:59:59Z")

    def test_usability(self) -> None:
        self.assertTrue(has_task("GreenTicket@Store@Begin", {"Store@Begin"}))
        self.assertFalse(has_task("Green@Begin", {"Begin"}))
        names = self.resource.task_names_sync()
        entries = annotate(merge_entries(self.catalog, []), names, ["StartUp", "Fight"])
        usable = {entry["value"]: (entry["usable"], entry["reason"]) for entry in entries}
        self.assertEqual(usable["SS@Store@Begin"], (True, ""))
        self.assertEqual(usable["GreenTicket@Store@Begin"], (True, ""))
        self.assertTrue(usable["MiniGame@SecretFront"][0])
        self.assertFalse(usable["Missing@Thing"][0])
        self.assertIn("not in the installed resource", usable["Missing@Thing"][1])
        self.assertFalse(usable["StrongholdProtocol@Farm@Begin"][0])
        self.assertIn("does not know task type", usable["StrongholdProtocol@Farm@Begin"][1])
        entries = annotate(merge_entries(self.catalog, []), frozenset(), ["StrongholdProtocol"])
        usable = {entry["value"]: entry["usable"] for entry in entries}
        self.assertFalse(usable["SS@Store@Begin"])
        self.assertTrue(usable["StrongholdProtocol@Farm@Begin"])

    def entry(self, value: str) -> dict[str, Any]:
        entry = self.catalog.entry(value)
        assert entry is not None
        return entry

    def test_builds(self) -> None:
        plain = build_task(self.entry("GreenTicket@Store@Begin"), {}, "Official", self.catalog)
        self.assertEqual(plain, {"type": "Custom", "params": {"task_names": ["GreenTicket@Store@Begin"]}})

        shop = self.entry("SS@Store@Begin")
        self.assertEqual(build_task(shop, {}, "Official", self.catalog), {"type": "Custom", "params": {"task_names": ["SS@Store@Begin"]}})
        task = build_task(shop, {"custom": " 家具 ; ;招聘许可;家具", "presets": ["lmd", "furniture", "unknown"]}, "Official", self.catalog)
        self.assertEqual(task["params"]["params"], {"event_shop": {"blacklist": ["家具", "招聘许可", "龙门币"]}})
        task = build_task(shop, {"presets": ["lmd"]}, "YoStarEN", self.catalog)
        self.assertEqual(task["params"]["params"]["event_shop"]["blacklist"], ["LMD"])

        potential = self.entry("MiniGame@AutoRaisePotential@Begin")
        self.assertNotIn("params", build_task(potential, {}, "Official", self.catalog)["params"])
        self.assertEqual(build_task(potential, {"use_normal_token": True}, "Official", self.catalog)["params"]["params"], {"auto_raise_potential": {"use_normal_token": True}})

        front = self.entry("MiniGame@SecretFront")
        self.assertEqual(build_task(front, {}, "Official", self.catalog)["params"]["task_names"], ["MiniGame@SecretFront@Begin@EndingA"])
        self.assertEqual(build_task(front, {"ending": "B", "event": "游侠"}, "Official", self.catalog)["params"]["task_names"], ["MiniGame@SecretFront@Begin@EndingB@游侠"])

        stronghold = self.entry("StrongholdProtocol@Farm@Begin")
        self.assertEqual(build_task(stronghold, {}, "Official", self.catalog), {"type": "StrongholdProtocol", "params": {"mode": "badge", "runs": 1}})
        self.assertEqual(build_task(stronghold, {"mode": "score"}, "Official", self.catalog), {"type": "StrongholdProtocol", "params": {"mode": "score"}})

        with self.assertRaises(ValidationError):
            build_task(shop, {"custom": 3}, "Official", self.catalog)
        with self.assertRaises(ValidationError):
            build_task(shop, [], "Official", self.catalog)


class ActivitySourceTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.calls = 0
        self.fail = False
        self.now = NOW

    async def fetch(self, url: str) -> Any:
        self.calls += 1
        if self.fail:
            raise OSError("network down")
        return ACTIVITY

    def source(self) -> ActivitySource:
        return ActivitySource("http://127.0.0.1:9/x", self.tmp / "cache" / "activity.json", ttl=6 * 3600, retry=600, fetch=self.fetch, clock=lambda: self.now)

    def test_ttl_cache_and_fallback(self) -> None:
        async def scenario() -> None:
            source = self.source()
            data, fetched_at, origin, error = await source.get()
            self.assertEqual((origin, error, self.calls, fetched_at), ("remote", "", 1, NOW))
            cached = json.loads((self.tmp / "cache" / "activity.json").read_text())
            self.assertEqual(cached["fetched_at"], "2026-12-01T12:00:00Z")
            self.assertEqual(cached["data"], ACTIVITY)
            _, _, origin, _ = await source.get()
            self.assertEqual((origin, self.calls), ("cache", 1))
            # After the TTL a failing fetch falls back to the cache and backs off.
            self.now = NOW + timedelta(hours=7)
            self.fail = True
            data, fetched_at, origin, error = await source.get()
            self.assertEqual((origin, fetched_at, self.calls), ("cache", NOW, 2))
            self.assertIn("network down", error)
            self.assertEqual(data, ACTIVITY)
            await source.get()
            self.assertEqual(self.calls, 2)
            await source.get(force=True)
            self.assertEqual(self.calls, 3)

        asyncio.run(scenario())

    def test_cache_survives_restart_and_bad_data_never_raises(self) -> None:
        write_json(self.tmp / "cache" / "activity.json", {"fetched_at": "2026-12-01T11:00:00Z", "data": ACTIVITY})

        async def scenario() -> None:
            source = self.source()
            data, fetched_at, origin, _ = await source.get()
            self.assertEqual((origin, self.calls), ("cache", 0))
            self.assertEqual(fetched_at, datetime(2026, 12, 1, 11, 0, tzinfo=UTC))

            async def bad(url: str) -> Any:
                return ["not", "an", "object"]

            empty = ActivitySource("u", self.tmp / "other.json", ttl=1, retry=1, fetch=bad)
            self.assertEqual((await empty.get())[2], "none")

        asyncio.run(scenario())

    def test_service_reports_source(self) -> None:
        self.fail = True
        niuza = Niuza(self.source(), ResourceIndex(lambda: [make_resource(self.tmp / "resource")]))
        result = asyncio.run(niuza.entries(load_catalog(make_catalog(self.tmp / "catalog")), "Official", ["StrongholdProtocol"]))
        self.assertEqual(result["source"], "none")
        self.assertIsNone(result["fetched_at"])
        self.assertIn("network down", result["error"])
        self.assertEqual(len(result["entries"]), 7)


if __name__ == "__main__":
    unittest.main()

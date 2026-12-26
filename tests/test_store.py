from __future__ import annotations

import asyncio
import json
import unittest

from support import TempDirMixin, make_catalog, write_json

from maa_webui.catalog import load_catalog
from maa_webui.settings import Paths
from maa_webui.store import Store, default_config, fill_config, merge_config, parse_task_file, validate_config, validate_tasks
from maa_webui.util import ApiError, ValidationError, content_rev


class ConfigValidationTest(unittest.TestCase):
    def test_defaults_are_valid_and_have_eight_timers(self) -> None:
        config = validate_config(default_config())
        self.assertEqual(len(config["timers"]["items"]), 8)
        self.assertEqual(config["connection"]["preset"], "ADB")
        self.assertEqual(config["static_options"], {"gpu_ocr": None})
        self.assertEqual(config["ui"], {"lang": "zh", "theme": "system", "hide_closed_stages": True})
        self.assertEqual(config["updates"], {"auto": False, "interval_hours": 24})
        for hours in (1, 168):
            self.assertEqual(merge_config(config, {"updates": {"interval_hours": hours}})["updates"]["interval_hours"], hours)

    def test_unknown_top_level_key_rejected(self) -> None:
        with self.assertRaises(ValidationError) as ctx:
            merge_config(default_config(), {"bogus": 1})
        self.assertEqual(ctx.exception.field, "bogus")

    def test_wrong_type_reports_path(self) -> None:
        cases = [
            ({"connection": {"preset": "USB"}}, "connection.preset"),
            ({"instance_options": {"adb_lite_enabled": "yes"}}, "instance_options.adb_lite_enabled"),
            ({"static_options": {"gpu_ocr": True}}, "static_options.gpu_ocr"),
            ({"static_options": {"gpu_ocr": -1}}, "static_options.gpu_ocr"),
            ({"static_options": {"cpu_ocr": True}}, "static_options.cpu_ocr"),  # legacy key: only a stored config loses it on load
            ({"client_type": "CN"}, "client_type"),
            ({"post_action": "shutdown"}, "post_action"),
            ({"timers": {"items": []}}, "timers.items"),
            ({"timers": {"items": [{"enabled": False, "time": "7:00"}] * 8}}, "timers.items.0.time"),
            ({"timers": {"items": [{"enabled": "no", "time": "07:00"}] * 8}}, "timers.items.0.enabled"),
            ({"niuza": {"options": {"x": []}}}, "niuza.options.x"),
            ({"ui": {"lang": "fr"}}, "ui.lang"),
            ({"ui": {"theme": "blue"}}, "ui.theme"),
            ({"ui": {"hide_closed_stages": "yes"}}, "ui.hide_closed_stages"),
            ({"updates": {"auto": "yes"}}, "updates.auto"),
            ({"updates": {"interval_hours": 0}}, "updates.interval_hours"),
            ({"updates": {"interval_hours": 169}}, "updates.interval_hours"),
            ({"updates": {"interval_hours": 4.5}}, "updates.interval_hours"),
            ({"updates": {"interval_hours": "4"}}, "updates.interval_hours"),
            ({"updates": {"interval_hours": True}}, "updates.interval_hours"),
            ({"updates": {"every": 4}}, "updates.every"),
            ({"connection": {"extra": 1}}, "connection.extra"),
            ({"version": 2}, "version"),
        ]
        for partial, field in cases:
            with self.subTest(field=field), self.assertRaises(ValidationError) as ctx:
                merge_config(default_config(), partial)
            self.assertEqual(ctx.exception.field, field)

    def test_partial_merge_keeps_other_keys(self) -> None:
        merged = merge_config(default_config(), {"connection": {"address": "192.0.2.10:5555"}, "static_options": {"gpu_ocr": 0}})
        self.assertEqual(merged["connection"]["address"], "192.0.2.10:5555")
        self.assertEqual(merged["connection"]["preset"], "ADB")
        self.assertEqual(merged["static_options"], {"gpu_ocr": 0})

    def test_niuza_options_merge_per_entry(self) -> None:
        config = merge_config(default_config(), {"niuza": {"options": {"a": {"x": 1}, "b": {"y": 2}}}})
        config = merge_config(config, {"niuza": {"options": {"a": {"z": 3}, "b": None}}})
        self.assertEqual(config["niuza"]["options"], {"a": {"z": 3}})


class QueueValidationTest(unittest.TestCase):
    def test_ids_assigned_and_defaults_filled(self) -> None:
        tasks = validate_tasks([{"type": "Fight"}, {"id": "abc", "type": "Mall", "enabled": False}])
        self.assertEqual(tasks[1]["id"], "abc")
        self.assertRegex(tasks[0]["id"], r"^[a-z0-9]{6}$")
        self.assertEqual(tasks[0], {"id": tasks[0]["id"], "type": "Fight", "name": "", "enabled": True, "weekdays": [1, 2, 3, 4, 5, 6, 7], "params": {}})

    def test_weekdays_sorted_without_duplicates_and_empty_allowed(self) -> None:
        tasks = validate_tasks([{"type": "Fight", "weekdays": [7, 1, 3, 1]}, {"type": "Mall", "weekdays": []}])
        self.assertEqual([task["weekdays"] for task in tasks], [[1, 3, 7], []])
        self.assertEqual(list(tasks[0]), ["id", "type", "name", "enabled", "weekdays", "params"])

    def test_errors_carry_paths(self) -> None:
        cases = [
            ([{"type": "Nope"}], "tasks.0.type"),
            ([{"type": "Fight", "params": []}], "tasks.0.params"),
            ([{"type": "Fight", "enabled": 1}], "tasks.0.enabled"),
            ([{"type": "Fight", "id": "a"}, {"type": "Fight", "id": "a"}], "tasks.1.id"),
            ([{"type": "Fight", "extra": 1}], "tasks.0.extra"),
            ([{"name": "x"}], "tasks.0.type"),
            ([{"type": "Fight", "weekdays": [0]}], "tasks.0.weekdays.0"),
            ([{"type": "Fight", "weekdays": [1, 8]}], "tasks.0.weekdays.1"),
            ([{"type": "Fight", "weekdays": ["1"]}], "tasks.0.weekdays.0"),
            ([{"type": "Fight", "weekdays": [True]}], "tasks.0.weekdays.0"),
            ([{"type": "Fight", "weekdays": [1.0]}], "tasks.0.weekdays.0"),
            ([{"type": "Fight", "weekdays": "1-7"}], "tasks.0.weekdays"),
            ([{"type": "Fight", "weekdays": None}], "tasks.0.weekdays"),
            ([{"type": "Fight", "weekdays": {"1": True}}], "tasks.0.weekdays"),
        ]
        for tasks, field in cases:
            with self.subTest(field=field), self.assertRaises(ValidationError) as ctx:
                validate_tasks(tasks)
            self.assertEqual(ctx.exception.field, field)

    def test_unknown_params_kept(self) -> None:
        tasks = validate_tasks([{"type": "Fight", "params": {"stage": "1-7", "future_key": {"a": 1}}}])
        self.assertEqual(tasks[0]["params"]["future_key"], {"a": 1})


class TaskFileImportTest(unittest.TestCase):
    def test_reads_type_name_params_and_warns(self) -> None:
        text = json.dumps(
            {
                "$schema": "x",
                "client_type": "Official",
                "tasks": [
                    {"type": "StartUp", "params": {"start_game_enabled": True}},
                    {"type": "Fight", "name": "Daily", "strategy": "merge", "variants": [{"params": {"stage": "1-7"}}], "params": {"medicine": 1}},
                ],
            }
        )
        tasks, warnings = parse_task_file(text)
        self.assertEqual([task["type"] for task in tasks], ["StartUp", "Fight"])
        self.assertEqual(tasks[1]["name"], "Daily")
        self.assertEqual(tasks[1]["params"], {"medicine": 1})
        self.assertTrue(any("variants and strategy ignored" in warning for warning in warnings))
        self.assertTrue(any("client_type" in warning for warning in warnings))

    def test_errors(self) -> None:
        for text, field in [("{", "text"), ('{"tasks": {}}', "tasks"), ('{"tasks": [{"type": "X"}]}', "tasks.0.type"), ('{"tasks": [{"type": "Fight", "params": 3}]}', "tasks.0.params")]:
            with self.subTest(text=text), self.assertRaises(ValidationError) as ctx:
                parse_task_file(text)
            self.assertEqual(ctx.exception.field, field)


class StoreTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.catalog = load_catalog(make_catalog(self.tmp / "catalog"))
        self.paths = Paths(self.tmp / "data")
        self.store = Store(self.paths, self.catalog.task_defaults)

    def test_first_start_seeds_default_queue_from_catalog(self) -> None:
        self.assertEqual(self.store.load(), [])
        tasks = self.store.tasks
        self.assertEqual([task["type"] for task in tasks], ["StartUp", "Fight", "Recruit", "Infrast", "Mall", "Award", "Roguelike", "Reclamation"])
        self.assertEqual([task["enabled"] for task in tasks], [True] * 6 + [False] * 2)
        self.assertEqual(tasks[1]["params"], {"stage": "", "medicine": 0})
        self.assertEqual(len({task["id"] for task in tasks}), 8)
        self.assertEqual({tuple(task["weekdays"]) for task in tasks}, {(1, 2, 3, 4, 5, 6, 7)})
        stored = json.loads(self.paths.queue_json.read_text())
        self.assertEqual(stored, {"version": 1, "tasks": tasks})
        self.assertEqual(json.loads(self.paths.config_json.read_text()), default_config())

    def test_reload_keeps_ids_and_fills_missing_config_keys(self) -> None:
        self.store.load()
        ids = [task["id"] for task in self.store.tasks]
        config = default_config()
        del config["ui"]
        del config["connection"]["config"]
        write_json(self.paths.config_json, config)
        again = Store(self.paths, self.catalog.task_defaults)
        self.assertEqual(again.load(), [])
        self.assertEqual([task["id"] for task in again.tasks], ids)
        self.assertEqual(again.config, default_config())
        self.assertEqual(json.loads(self.paths.config_json.read_text()), default_config())

    def test_stored_queue_without_weekdays_loads_with_every_day(self) -> None:
        # Written before the weekday schedule existed: it loads with all seven days, keeps everything else and is not set aside.
        old = [
            {"id": "wake01", "type": "StartUp", "name": "", "enabled": True, "params": {"start_game_enabled": True}},
            {"id": "farm01", "type": "Fight", "name": "CE", "enabled": False, "params": {"stage": "CE-6", "future_key": [1, 2]}},
        ]
        write_json(self.paths.queue_json, {"version": 1, "tasks": old})
        self.assertEqual(self.store.load(), [])
        expected = [{**task, "weekdays": [1, 2, 3, 4, 5, 6, 7]} for task in old]
        self.assertEqual(self.store.tasks, expected)
        self.assertEqual(json.loads(self.paths.queue_json.read_text()), {"version": 1, "tasks": expected})
        self.assertFalse(any(path.name.startswith("queue.json.invalid-") for path in self.paths.data.iterdir()))

    def test_stored_config_without_updates_loads_with_defaults(self) -> None:
        stored = default_config()
        del stored["updates"]  # written before automatic updates existed
        stored["connection"]["address"] = "192.0.2.10:5555"
        write_json(self.paths.config_json, stored)
        self.assertEqual(self.store.load(), [])
        self.assertEqual(self.store.config["updates"], {"auto": False, "interval_hours": 24})
        self.assertEqual(self.store.config["connection"]["address"], "192.0.2.10:5555")
        self.assertEqual(json.loads(self.paths.config_json.read_text())["updates"], {"auto": False, "interval_hours": 24})

    def test_config_change_hook_gets_old_and_new(self) -> None:
        self.store.load()
        seen: list[tuple[bool, bool]] = []

        async def hook(old: dict, new: dict) -> None:
            seen.append((old["updates"]["auto"], new["updates"]["auto"]))

        self.store.on_config_change.append(hook)
        asyncio.run(self.store.update_config({"updates": {"auto": True}}, check_rev=False))
        asyncio.run(self.store.update_config({"updates": {"auto": True}}, check_rev=False))  # no change: no call
        self.assertEqual(seen, [(False, True)])

    def test_stored_ui_without_hide_closed_stages_loads(self) -> None:
        stored = default_config()
        stored["ui"] = {"lang": "en"}  # written before the stage option existed
        write_json(self.paths.config_json, stored)
        self.assertEqual(self.store.load(), [])
        self.assertEqual(self.store.config["ui"], {"lang": "en", "theme": "system", "hide_closed_stages": True})
        self.assertEqual(json.loads(self.paths.config_json.read_text())["ui"], {"lang": "en", "theme": "system", "hide_closed_stages": True})

    def test_macos_values_get_the_default_on_load(self) -> None:
        for preset, touch in (("PlayCover", "MacPlayTools"), ("MuMuPro", "MiniTouch")):
            with self.subTest(preset=preset):
                stored = default_config()
                stored["connection"].update(preset=preset, address="127.0.0.1:5999")
                stored["instance_options"]["touch_mode"] = touch
                with self.assertRaises(ValidationError):  # as the API sees it
                    validate_config(stored)
                loaded = validate_config(fill_config(stored))
                self.assertEqual((loaded["connection"]["preset"], loaded["connection"]["address"]), ("ADB", "127.0.0.1:5999"))
                self.assertEqual(loaded["instance_options"]["touch_mode"], "MaaTouch" if touch == "MacPlayTools" else touch)

    def test_legacy_startup_first_dropped_on_load(self) -> None:
        # The removed 先启动游戏 of 牛杂: such a config must load with every other setting kept, not be set aside.
        stored = default_config()
        stored["niuza"] = {"selected": "GreenTicket@Store@Begin", "startup_first": True, "options": {"X": {"count": 3}}}
        stored["timers"]["items"][0] = {"enabled": True, "time": "04:02"}
        write_json(self.paths.config_json, stored)
        store = Store(self.paths, self.catalog.task_defaults)
        self.assertEqual(store.load(), [])
        # A config of before the 自动战斗 page gets that page's selection (DESIGN 3).
        self.assertEqual(store.config["niuza"], {"selected": "GreenTicket@Store@Begin", "options": {"X": {"count": 3}}, "selected_battle": "Copilot"})
        self.assertEqual(store.config["timers"]["items"][0], {"enabled": True, "time": "04:02"})

    def test_legacy_cpu_ocr_dropped_on_load_and_written_back(self) -> None:
        # Older versions stored static_options.cpu_ocr; such a config must load with every other setting kept, not be set aside.
        absent = object()
        for cpu_ocr in (True, False):
            for gpu_ocr in (None, 0, 2, absent):
                with self.subTest(cpu_ocr=cpu_ocr, gpu_ocr=gpu_ocr):
                    stored = default_config()
                    stored["connection"]["address"] = "192.0.2.10:5555"
                    stored["timers"]["items"][2] = {"enabled": True, "time": "07:30"}
                    stored["static_options"] = {"cpu_ocr": cpu_ocr} if gpu_ocr is absent else {"cpu_ocr": cpu_ocr, "gpu_ocr": gpu_ocr}
                    write_json(self.paths.config_json, stored)
                    store = Store(self.paths, self.catalog.task_defaults)
                    self.assertEqual(store.load(), [])
                    expected = default_config()
                    expected["connection"]["address"] = "192.0.2.10:5555"
                    expected["timers"]["items"][2] = {"enabled": True, "time": "07:30"}
                    expected["static_options"] = {"gpu_ocr": None if gpu_ocr is absent else gpu_ocr}
                    self.assertEqual(store.config, expected)
                    self.assertEqual(json.loads(self.paths.config_json.read_text()), expected)
                    self.assertFalse(any(path.name.startswith("config.json.invalid-") for path in self.paths.data.iterdir()))

    def test_address_and_adb_path_are_one_word(self) -> None:
        for address in ("127.0.0.1:5555", "emulator-5554", "[fe80::1%en0]:5555", "adb-R58M._adb-tls-connect._tcp", " 127.0.0.1:5555 ", ""):
            merge_config(default_config(), {"connection": {"address": address}})
        for address in ("127.0.0.1:5555 x", "a;b", "$(x)", "a|b", "a&b", "a>b", "a`b`", "\nx", "a'b", 'a"b'):
            with self.assertRaises(ValidationError) as ctx:
                merge_config(default_config(), {"connection": {"address": address}})
            self.assertEqual(ctx.exception.field, "connection.address")
        for adb_path in ("adb", "/usr/bin/adb", "~/Android/Sdk/platform-tools/adb", ""):
            merge_config(default_config(), {"connection": {"adb_path": adb_path}})
        for adb_path in ("adb x", "x;adb", "/sbin/reboot", "$(x)/adb", "adb\nx", "/tmp/a b/adb"):
            with self.assertRaises(ValidationError) as ctx:
                merge_config(default_config(), {"connection": {"adb_path": adb_path}})
            self.assertEqual(ctx.exception.field, "connection.adb_path")

    def test_stored_address_of_two_words_keeps_the_settings(self) -> None:
        config = default_config()
        config["connection"]["address"] = "a;b"
        config["client_type"] = "YoStarEN"
        write_json(self.paths.config_json, config)
        self.assertEqual(self.store.load(), [])
        self.assertEqual(self.store.config, config)
        # Other settings can still be saved; the connection only once it is mended.
        self.assertEqual(merge_config(self.store.config, {"client_type": "txwy"})["client_type"], "txwy")

    def test_invalid_config_set_aside(self) -> None:
        write_json(self.paths.config_json, {"bogus": True})
        warnings = self.store.load()
        self.assertEqual(len(warnings), 1)
        self.assertIn("config.json was invalid", warnings[0])
        self.assertEqual(self.store.config, default_config())
        self.assertTrue(any(path.name.startswith("config.json.invalid-") for path in self.paths.data.iterdir()))

    def test_rev_conflict_and_update(self) -> None:
        self.store.load()
        rev = self.store.config_rev
        self.assertEqual(rev, content_rev(default_config()))
        doc = asyncio.run(self.store.update_config({"client_type": "YoStarEN"}, rev))
        self.assertEqual(doc["config"]["client_type"], "YoStarEN")
        self.assertNotEqual(doc["rev"], rev)
        with self.assertRaises(ApiError) as ctx:
            asyncio.run(self.store.update_config({"client_type": "txwy"}, rev))
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(json.loads(self.paths.config_json.read_text())["client_type"], "YoStarEN")

    def test_queue_put_and_import(self) -> None:
        self.store.load()
        rev = self.store.queue_rev
        tasks = self.store.tasks[:2]
        tasks[1]["weekdays"] = [6, 7]
        tasks.append({"type": "Mall", "name": "shop"})
        doc = asyncio.run(self.store.set_tasks(tasks, rev))
        self.assertEqual(len(doc["tasks"]), 3)
        self.assertEqual([task["weekdays"] for task in doc["tasks"]], [[1, 2, 3, 4, 5, 6, 7], [6, 7], [1, 2, 3, 4, 5, 6, 7]])
        self.assertEqual(doc["tasks"][0]["id"], tasks[0]["id"])
        with self.assertRaises(ApiError) as ctx:
            asyncio.run(self.store.set_tasks(tasks, rev))
        self.assertEqual(ctx.exception.status, 409)
        imported, _ = parse_task_file('{"tasks": [{"type": "Award"}]}')
        doc = asyncio.run(self.store.import_tasks(imported, "append"))
        self.assertEqual([task["type"] for task in doc["tasks"]], ["StartUp", "Fight", "Mall", "Award"])
        self.assertEqual((doc["tasks"][1]["weekdays"], doc["tasks"][3]["weekdays"]), ([6, 7], [1, 2, 3, 4, 5, 6, 7]))
        doc = asyncio.run(self.store.import_tasks(imported, "replace"))
        self.assertEqual([task["type"] for task in doc["tasks"]], ["Award"])
        self.assertFalse(any(path.suffix == ".tmp" for path in self.paths.data.iterdir()))

    def test_update_task(self) -> None:
        # The server's own change of one task (the next base plan, DESIGN 9.6): under the lock, with a new rev.
        self.store.load()
        tasks = self.store.tasks
        rev = self.store.queue_rev

        def plan(task: dict) -> dict:
            task["params"]["plan_index"] = 1
            return task

        self.assertFalse(asyncio.run(self.store.update_task("nope", plan)))
        self.assertFalse(asyncio.run(self.store.update_task(tasks[1]["id"], lambda task: None)))
        self.assertFalse(asyncio.run(self.store.update_task(tasks[1]["id"], lambda task: task)), "nothing changed")
        self.assertEqual(self.store.queue_rev, rev)
        self.assertTrue(asyncio.run(self.store.update_task(tasks[1]["id"], plan)))
        self.assertNotEqual(self.store.queue_rev, rev)
        stored = json.loads(self.paths.queue_json.read_text())["tasks"]
        self.assertEqual(stored[1]["params"], {**tasks[1]["params"], "plan_index": 1})
        self.assertEqual([task for index, task in enumerate(stored) if index != 1], [task for index, task in enumerate(tasks) if index != 1])


if __name__ == "__main__":
    unittest.main()

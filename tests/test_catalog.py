from __future__ import annotations

import asyncio
import json
import os
import time
import unittest
from pathlib import Path
from typing import Any

from support import TempDirMixin, make_catalog, make_fake_maa, make_resource, write_json

from maa_webui.catalog import CatalogLoader, load_catalog, validate_fields
from maa_webui.constants import FIELD_KINDS, TASK_TYPES
from maa_webui.resource import ResourceIndex
from maa_webui.settings import Settings
from maa_webui.updates import MaaInfo


class CatalogLoaderTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()

    def test_empty_or_missing_directory(self) -> None:
        for directory in (self.tmp / "missing", self.tmp):
            catalog = load_catalog(directory)
            self.assertEqual(catalog.tasks, {})
            self.assertEqual(catalog.order, [])
            self.assertEqual(catalog.minigames, {"categories": [], "event_shop_presets": [], "entries": []})
            self.assertEqual(catalog.i18n, {"zh": {}, "en": {}})
            self.assertEqual(len(catalog.problems), 1)  # only "no schema for ..."

    def test_fixture_catalog_is_clean_apart_from_missing_types(self) -> None:
        catalog = load_catalog(make_catalog(self.tmp / "catalog"))
        self.assertEqual([problem for problem in catalog.problems if not problem.startswith("tasks: no schema")], [])
        self.assertEqual(catalog.order[:3], ["StartUp", "Fight", "Recruit"])
        self.assertEqual(catalog.task_defaults("Fight"), {"stage": "", "medicine": 0})
        self.assertIsNone(catalog.task_defaults("Copilot"))
        self.assertEqual(len(catalog.minigames["entries"]), 7)
        self.assertFalse(catalog.entry("GreenTicket@Store@Begin")["spends_currency"] is None)
        self.assertEqual([stage["value"] for stage in catalog.stages], ["1-7", "CE-6"])

    def test_bad_stages_dropped_and_reported(self) -> None:
        root = make_catalog(self.tmp / "catalog")
        label = {"zh": "x", "en": "x"}
        stages = [
            {"value": "CE-6", "label": label, "days": [7, 2]},
            {"value": "CE-6", "label": label, "days": []},
            {"value": "AP-5", "label": label, "days": [0, 8]},
            {"value": "SK-5", "label": {"zh": "x"}},
            {"value": "LS-6", "label": label, "hidden": "yes"},
            {"value": "1-7", "label": label, "colour": "red"},
            "PR-A-1",
        ]
        write_json(root / "stages.json", {"permanent": stages})
        catalog = load_catalog(root)
        problems = "\n".join(catalog.problems)
        self.assertEqual([(stage["value"], stage["days"], stage["hidden"]) for stage in catalog.stages], [("CE-6", [2, 7], False), ("1-7", [], False)])
        for text in ("permanent.CE-6: needs a unique", "permanent.AP-5: 'days'", "permanent.SK-5: 'label'", "permanent.LS-6: 'hidden'", "permanent.1-7: unknown key 'colour'", "permanent.6: needs a unique"):
            self.assertIn(text, problems)
        write_json(root / "stages.json", ["CE-6"])
        self.assertEqual(load_catalog(root).stages, [])
        self.assertIn("stages.json: must be an object with a 'permanent' list", load_catalog(root).problems)

    def test_beside_names_a_tick_box_before_it(self) -> None:
        label = {"zh": "x", "en": "x"}

        def problems(*fields: dict[str, Any]) -> list[str]:
            found: list[str] = []
            validate_fields([{"label": label, "default": 0, **field} for field in fields], "f", found)
            return found

        box, number = {"key": "a", "kind": "bool"}, {"key": "n", "kind": "int", "beside": "a"}
        self.assertEqual(problems(box, number), [])
        self.assertEqual(problems({**box, "tab": "advanced"}, {**number, "tab": "advanced"}), [])
        for fields in ((number, box), (box, {**number, "beside": "b"}), (box, {**number, "kind": "string"}), ({**box, "kind": "int"}, number), ({**box, "tab": "advanced"}, number)):
            with self.subTest(fields=fields):
                self.assertTrue(any("'beside'" in text for text in problems(*fields)))

    def test_invalid_parts_dropped_and_reported(self) -> None:
        root = make_catalog(self.tmp / "catalog")
        write_json(root / "tasks" / "Mall.json", {"type": "Shop", "label": {"zh": "x", "en": "y"}, "addable": True, "defaults": {}, "fields": []})
        write_json(
            root / "tasks" / "Award.json",
            {
                "type": "Award",
                "label": {"zh": "领取", "en": "Award"},
                "addable": True,
                "defaults": {},
                "fields": [
                    {"key": "a", "kind": "enum", "label": {"zh": "a", "en": "a"}, "default": 1},
                    {"key": "b", "kind": "bool", "label": {"zh": "b"}, "default": False},
                    {"key": "c", "kind": "bool", "label": {"zh": "c", "en": "c"}, "default": False, "show_if": {"key": "zzz", "eq": 1}, "colour": "red"},
                ],
            },
        )
        (root / "tasks" / "Depot.json").write_text("{ not json", encoding="utf-8")
        write_json(root / "i18n" / "en.json", {"page.farm": "Farming"})
        write_json(root / "tasks" / "_order.json", ["Fight", "Nope"])
        catalog = load_catalog(root)
        problems = "\n".join(catalog.problems)
        self.assertNotIn("Mall", catalog.tasks)
        self.assertIn("tasks/Mall.json: 'type' must equal the file name", problems)
        self.assertEqual([field["key"] for field in catalog.tasks["Award"]["fields"]], ["c"])
        self.assertIn("tasks/Award.a: kind 'enum' needs 'options' (dropped)", problems)
        self.assertIn("tasks/Award.b:", problems)
        self.assertIn("'key' 'zzz' is not a field", problems)
        self.assertIn("unknown key 'colour'", problems)
        self.assertIn("tasks/Depot.json: cannot read", problems)
        self.assertIn("keys only in zh.json: page.niuza", problems)
        self.assertIn("'Nope' is not a loaded task type", problems)
        self.assertEqual(catalog.order[0], "Fight")
        self.assertIn("StartUp", catalog.order)

    def test_operator_kinds(self) -> None:
        # The operator lists (DESIGN 6.5, 6.6) go with the operator source, a list default and no options; a string field
        # may take the source as suggestions, no other kind.
        root = make_catalog(self.tmp / "catalog")
        label = {"zh": "计划", "en": "Plans"}
        fields = [
            {"key": "plans", "kind": "oper_plans", "label": label, "default": [], "options_from": "operators"},
            {"key": "a", "kind": "oper_plans", "label": label, "default": []},
            {"key": "b", "kind": "oper_plans", "label": label, "default": {}, "options_from": "operators"},
            {"key": "c", "kind": "oper_plans", "label": label, "default": [], "options_from": "operators", "options": [{"value": 1, "label": label}]},
            {"key": "d", "kind": "oper_plans", "label": label, "default": [], "options_from": "stages"},
            {"key": "e", "kind": "string", "label": label, "default": "", "options_from": "operators"},
            {"key": "f", "kind": "oper_skills", "label": label, "default": [], "options_from": "operators"},
            {"key": "g", "kind": "oper_support", "label": label, "default": None, "options_from": "operators"},
            {"key": "h", "kind": "oper_support", "label": label, "default": []},
            {"key": "i", "kind": "int", "label": label, "default": 0, "options_from": "operators"},
        ]
        write_json(root / "tasks" / "Award.json", {"type": "Award", "label": {"zh": "领取", "en": "Award"}, "addable": True, "defaults": {"plans": []}, "fields": fields})
        catalog = load_catalog(root)
        self.assertEqual([field["key"] for field in catalog.tasks["Award"]["fields"]], ["plans", "e", "f"])
        problems = "\n".join(catalog.problems)
        for key in "abcdghi":
            self.assertIn(f"tasks/Award.{key}: ", problems)
        self.assertIn("kind 'oper_plans' needs options_from 'operators' (dropped)", problems)
        self.assertIn("kind 'oper_plans' needs a list as 'default' and no 'options'", problems)
        self.assertIn("tasks/Award.g: kind 'oper_support' needs a list as 'default'", problems)
        self.assertIn("tasks/Award.i: options_from 'operators' goes with an operator list kind or a string field", problems)

    def test_no_raw_json_field(self) -> None:
        # No form shows raw JSON (DESIGN 6.1): a field of kind `json` does not load, in a task schema or a 牛杂 entry.
        root = make_catalog(self.tmp / "catalog")
        label = {"zh": "参数", "en": "Params"}
        write_json(root / "tasks" / "Award.json", {"type": "Award", "label": {"zh": "领取", "en": "Award"}, "addable": True, "defaults": {}, "fields": [{"key": "params", "kind": "json", "label": label, "default": None}, {"key": "award", "kind": "bool", "label": label, "default": True}]})
        doc = json.loads((root / "minigames.json").read_text(encoding="utf-8"))
        doc["entries"][0]["fields"].append({"key": "raw", "kind": "json", "label": label, "default": None})
        write_json(root / "minigames.json", doc)
        catalog = load_catalog(root)
        self.assertEqual([field["key"] for field in catalog.tasks["Award"]["fields"]], ["award"])
        self.assertNotIn("raw", [field["key"] for field in catalog.minigames["entries"][0]["fields"]])
        problems = "\n".join(catalog.problems)
        self.assertIn("tasks/Award.params: kind 'json' is not offered: no form shows raw JSON", problems)
        self.assertIn(f"minigames/{doc['entries'][0]['value']}.raw: kind 'json' is not offered", problems)
        self.assertNotIn("json", FIELD_KINDS)

    def test_drops_and_readonly_kinds(self) -> None:
        # 指定材料 (DESIGN 6.7) goes with the item source and null as default; a shown-only field has no options.
        root = make_catalog(self.tmp / "catalog")
        label = {"zh": "材料", "en": "Material"}
        fields = [
            {"key": "drops", "kind": "drops", "label": label, "default": None, "options_from": "items", "omit": "empty"},
            {"key": "a", "kind": "drops", "label": label, "default": None},
            {"key": "b", "kind": "drops", "label": label, "default": {}, "options_from": "items"},
            {"key": "c", "kind": "string", "label": label, "default": "", "options_from": "items"},
            {"key": "shown", "kind": "readonly", "label": label, "default": None},
            {"key": "d", "kind": "readonly", "label": label, "default": None, "options_from": "stages"},
        ]
        write_json(root / "tasks" / "Award.json", {"type": "Award", "label": {"zh": "领取", "en": "Award"}, "addable": True, "defaults": {}, "fields": fields})
        catalog = load_catalog(root)
        self.assertEqual([field["key"] for field in catalog.tasks["Award"]["fields"]], ["drops", "shown"])
        problems = "\n".join(catalog.problems)
        self.assertIn("tasks/Award.a: kind 'drops' and options_from 'items' go together", problems)
        self.assertIn("tasks/Award.b: kind 'drops' needs null as 'default'", problems)
        self.assertIn("tasks/Award.c: kind 'drops' and options_from 'items' go together", problems)
        self.assertIn("tasks/Award.d: kind 'readonly' has no 'options' and no 'options_from'", problems)

    def test_copilot_entries(self) -> None:
        # 抄作业 Copilot (DESIGN 7.3): `build: copilot` with one of the three copilot types and no check_task.
        root = make_catalog(self.tmp / "catalog")
        doc = json.loads((root / "minigames.json").read_text(encoding="utf-8"))
        base = {"label": {"zh": "自动战斗", "en": "Copilot"}, "category": "permanent", "build": "copilot", "fields": []}
        doc["entries"] += [{**base, "value": "Copilot", "task_type": "Copilot"}, {**base, "value": "X1", "task_type": "Fight"}, {**base, "value": "X2", "task_type": "SSSCopilot", "check_task": "Y"}]
        write_json(root / "minigames.json", doc)
        catalog = load_catalog(root)
        self.assertEqual([entry["value"] for entry in catalog.minigames["entries"] if entry["build"] == "copilot"], ["Copilot"])
        problems = "\n".join(catalog.problems)
        self.assertIn("entries.X1: build 'copilot' needs a 'task_type' of Copilot, SSSCopilot, ParadoxCopilot", problems)
        self.assertIn("entries.X2: build 'copilot' has no 'check_task'", problems)

    def test_weekly_schedule_flag(self) -> None:
        root = make_catalog(self.tmp / "catalog")
        write_json(root / "tasks" / "Mall.json", {"type": "Mall", "label": {"zh": "信用", "en": "Mall"}, "addable": True, "weekly_schedule": "yes", "defaults": {}, "fields": []})
        catalog = load_catalog(root)
        self.assertIn("tasks/Mall.json: 'weekly_schedule' must be true or false (treated as false)", catalog.problems)
        self.assertEqual({name: schema["weekly_schedule"] for name, schema in catalog.tasks.items() if name in ("Fight", "Mall", "Award")}, {"Fight": True, "Mall": False, "Award": False})
        self.assertEqual(catalog.weekly_types(), frozenset({"Fight", "Infrast"}))
        self.assertTrue(catalog.to_api()["tasks"]["Fight"]["weekly_schedule"])

    def test_derived_fields_and_options_that_ask(self) -> None:
        root = make_catalog(self.tmp / "catalog")
        options = [{"value": value, "label": {"zh": str(value), "en": str(value)}} for value in (3, 4, 5, 6)]
        ask = {"zh": "确定？", "en": "Sure?"}
        fields = [
            {"key": "confirm", "kind": "multi", "label": {"zh": "确认", "en": "Confirm"}, "default": [3, 4], "options": [*options[:3], {**options[3], "ask": ask}]},
            {"key": "select", "kind": "multi", "label": {"zh": "选择", "en": "Select"}, "default": [4], "from": "confirm", "options": options[1:]},
            {"key": "loop", "kind": "multi", "label": {"zh": "a", "en": "a"}, "default": [], "from": "loop", "options": options},
            {"key": "chain", "kind": "multi", "label": {"zh": "b", "en": "b"}, "default": [], "from": "select", "options": options},
            {"key": "text", "kind": "string", "label": {"zh": "c", "en": "c"}, "default": "", "from": "confirm"},
            {"key": "missing", "kind": "multi", "label": {"zh": "d", "en": "d"}, "default": [], "from": "nope", "options": options},
            {"key": "bad_ask", "kind": "multi", "label": {"zh": "e", "en": "e"}, "default": [], "options": [{**options[0], "ask": "sure?"}]},
            {"key": "enum_ask", "kind": "enum", "label": {"zh": "f", "en": "f"}, "default": 3, "options": [{**options[0], "ask": ask}]},
        ]
        write_json(root / "tasks" / "Recruit.json", {"type": "Recruit", "label": {"zh": "公招", "en": "Recruit"}, "addable": True, "defaults": {}, "fields": fields})
        catalog = load_catalog(root)
        kept = {field["key"]: field for field in catalog.tasks["Recruit"]["fields"]}
        self.assertEqual(kept["select"]["from"], "confirm")
        self.assertEqual(kept["confirm"]["options"][3]["ask"], ask)
        for key in ("loop", "chain", "text", "missing"):
            self.assertNotIn("from", kept[key], key)
            self.assertIn(f"tasks/Recruit.{key}: 'from' derives a multi field", "\n".join(catalog.problems))
        self.assertNotIn("bad_ask", kept)
        self.assertNotIn("enum_ask", kept)
        self.assertIn("an option's 'ask' is", "\n".join(catalog.problems))

    def test_info_of_a_form(self) -> None:
        root = make_catalog(self.tmp / "catalog")
        write_json(root / "tasks" / "Recruit.json", {"type": "Recruit", "label": {"zh": "公招", "en": "Recruit"}, "info": "permits", "addable": True, "defaults": {}, "fields": []})
        write_json(root / "tasks" / "Mall.json", {"type": "Mall", "label": {"zh": "信用", "en": "Mall"}, "info": "credit", "addable": True, "defaults": {}, "fields": []})
        catalog = load_catalog(root)
        self.assertEqual(catalog.tasks["Recruit"]["info"], "permits")
        self.assertNotIn("info", catalog.tasks["Mall"])
        self.assertIn("tasks/Mall.json: unknown info 'credit' (dropped)", catalog.problems)

    def test_loader_reloads_on_change(self) -> None:
        root = make_catalog(self.tmp / "catalog")
        loader = CatalogLoader(root)
        first = loader.get_sync()
        self.assertIs(loader.get_sync(), first)
        path = root / "tasks" / "Fight.json"
        write_json(path, {"type": "Fight", "label": {"zh": "战", "en": "Fight"}, "addable": True, "defaults": {"stage": "1-7"}, "fields": []})
        stamp = time.time() + 5
        os.utime(path, (stamp, stamp))
        second = asyncio.run(loader.get())
        self.assertIsNot(second, first)
        self.assertEqual(second.task_defaults("Fight"), {"stage": "1-7"})


class CliTypesTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()

    def info(self, maa_bin: str) -> MaaInfo:
        settings = Settings(data_dir=self.tmp / "data", maa_bin=maa_bin, resource_dir=make_resource(self.tmp / "resource"), command_timeout=10)
        return MaaInfo(settings, ResourceIndex(settings.resource_dirs))

    def test_scan_and_cache_by_mtime(self) -> None:
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        maa = make_fake_maa(bin_dir, known_types=("StartUp", "Fight", "Custom"))
        info = self.info(str(maa))
        types, found = asyncio.run(info.cli_types())
        self.assertTrue(found)
        self.assertEqual(types, ["StartUp", "Fight", "Custom"])
        make_fake_maa(bin_dir, known_types=("StartUp", "Fight", "Custom", "StrongholdProtocol"))
        stamp = time.time() + 5
        os.utime(maa, (stamp, stamp))
        types, _ = asyncio.run(info.cli_types())
        self.assertIn("StrongholdProtocol", types)

    def test_missing_binary_assumes_all_types_and_versions_say_so(self) -> None:
        info = self.info(str(self.tmp / "no-such-maa"))
        types, found = asyncio.run(info.cli_types())
        self.assertFalse(found)
        self.assertEqual(types, list(TASK_TYPES))
        versions = asyncio.run(info.versions())
        self.assertEqual(versions["maa_cli"], "")
        self.assertIn("maa-cli not found", versions["notes"][0])
        self.assertEqual(versions["resource"], {"last_updated": "2026-01-02 03:04:05.000", "activity": "Test Event"})

    def test_versions_from_fake(self) -> None:
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        info = self.info(str(make_fake_maa(bin_dir)))
        versions = asyncio.run(info.versions())
        self.assertEqual((versions["maa_cli"], versions["maa_core"], versions["notes"]), ("v0.0.0-fake", "v0.0.0-fake", []))


class ResourceTest(TempDirMixin, unittest.TestCase):
    def test_task_names_and_overlay(self) -> None:
        self.make_tmp()
        base = make_resource(self.tmp / "maa" / "resource")
        settings = Settings(resource_dir=base)
        index = ResourceIndex(settings.resource_dirs)
        self.assertIn("DS-8", index.task_names_sync())  # stage navigation tasks under tasks/Stages count too
        overlay = self.tmp / "maa" / "MaaResource" / "resource"
        write_json(overlay / "version.json", {"activity": {"name": "Newer"}, "last_updated": "2026-02-01 00:00:00.000"})
        write_json(overlay / "tasks" / "hotfix" / "x.json", {"Hotfix@Task": {}})
        self.assertEqual(settings.resource_dirs(), [base, overlay])
        self.assertEqual(index.version_sync()["activity"], "Newer")
        self.assertIn("Hotfix@Task", index.task_names_sync())
        self.assertIn("SS@Store@Begin", index.task_names_sync())

    def test_tasks_changed_between_releases_come_last(self) -> None:
        self.make_tmp()
        base = make_resource(self.tmp / "maa" / "resource")
        quick = self.tmp / "cache" / "resource"
        settings = Settings(resource_dir=base, quick_resource_dir=quick)
        self.assertEqual(settings.resource_dirs(), [base], "nothing fetched yet")
        overlay = self.tmp / "maa" / "MaaResource" / "resource"
        write_json(overlay / "version.json", {})
        write_json(quick / "tasks" / "tasks.json", {"Quick@Task": {}})
        self.assertEqual(settings.resource_dirs(), [base, overlay, quick])
        self.assertIn("Quick@Task", ResourceIndex(settings.resource_dirs).task_names_sync())
        for env, expected in (({"MAA_CACHE_DIR": "/c"}, "/c/resource"), ({"XDG_CACHE_HOME": "/x", "HOME": "/h"}, "/x/maa/resource"), ({"HOME": "/h"}, "/h/.cache/maa/resource")):
            self.assertEqual(Settings.from_env(env).quick_resource_dir, Path(expected))


if __name__ == "__main__":
    unittest.main()

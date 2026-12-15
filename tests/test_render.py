from __future__ import annotations

import json
import unittest

from support import TempDirMixin, make_catalog

from maa_webui import render
from maa_webui.catalog import load_catalog
from maa_webui.settings import Paths
from maa_webui.store import default_config, merge_config
from maa_webui.util import get_path, json_equal, remove_path, set_path


class ProfileTest(unittest.TestCase):
    def test_sections_copied_without_empty_and_null(self) -> None:
        profile = render.render_profile(default_config())
        self.assertEqual(
            profile,
            {
                "connection": {"preset": "ADB", "adb_path": "adb", "address": "127.0.0.1:5555"},
                "instance_options": {"touch_mode": "MaaTouch", "deployment_with_pause": False, "adb_lite_enabled": False, "kill_adb_on_exit": False},
                "static_options": {"cpu_ocr": True},
            },
        )
        config = merge_config(default_config(), {"connection": {"config": "CompatPOSIXShell"}, "static_options": {"cpu_ocr": False, "gpu_ocr": 1}})
        profile = render.render_profile(config)
        self.assertEqual(profile["connection"]["config"], "CompatPOSIXShell")
        self.assertEqual(profile["static_options"], {"cpu_ocr": False, "gpu_ocr": 1})


class RunFileTest(unittest.TestCase):
    tasks = [
        {"id": "a", "type": "StartUp", "name": "", "enabled": True, "params": {"start_game_enabled": True}},
        {"id": "b", "type": "Fight", "name": "Daily", "enabled": True, "params": {"stage": "1-7"}},
        {"id": "c", "type": "Mall", "name": "", "enabled": False, "params": {}},
    ]

    def test_queue_only_enabled_in_order_without_empty_names(self) -> None:
        run = render.render_queue(default_config(), self.tasks)
        self.assertEqual(run, {"client_type": "Official", "tasks": [{"type": "StartUp", "params": {"start_game_enabled": True}}, {"type": "Fight", "name": "Daily", "params": {"stage": "1-7"}}]})
        self.assertNotIn("startup", run)
        self.assertNotIn("closedown", run)
        self.assertNotIn("client_type", run["tasks"][0]["params"])

    def test_exit_game_appends_closedown_once(self) -> None:
        config = merge_config(default_config(), {"post_action": "exit_game", "client_type": "Bilibili"})
        run = render.render_queue(config, self.tasks)
        self.assertEqual(run["client_type"], "Bilibili")
        self.assertEqual(run["tasks"][-1], {"type": "CloseDown", "params": {}})
        tasks = [*self.tasks, {"id": "d", "type": "CloseDown", "name": "", "enabled": True, "params": {}}]
        run = render.render_queue(config, tasks)
        self.assertEqual([task["type"] for task in run["tasks"]], ["StartUp", "Fight", "CloseDown"])

    def test_single_task_with_and_without_startup(self) -> None:
        config = merge_config(default_config(), {"post_action": "exit_game"})
        run = render.render_single(config, self.tasks[2], False)
        self.assertEqual(run["tasks"], [{"type": "Mall", "params": {}}])
        run = render.render_single(config, self.tasks[1], True)
        self.assertEqual(run["tasks"], [{"type": "StartUp", "params": {"start_game_enabled": True}}, {"type": "Fight", "name": "Daily", "params": {"stage": "1-7"}}])

    def test_argv(self) -> None:
        self.assertEqual(render.run_argv("/opt/maa"), ["/opt/maa", "run", "run", "-p", "default", "--batch"])


def field(key: str, default: object, show_if: dict | None = None) -> dict:
    item = {"key": key, "kind": "json", "label": {"zh": key, "en": key}, "default": default}
    if show_if is not None:
        item["show_if"] = show_if
    return item


class ShowIfTest(unittest.TestCase):
    fields = [
        field("mode", 0),
        field("flag", False),
        field("name", ""),
        field("recruitment_time.3", 540, {"key": "mode", "eq": 1}),
        field("recruitment_time.4", 540, {"key": "mode", "eq": 1}),
        field("extra.level", 1, {"key": "mode", "in": [2, 3]}),
        field("note", "", {"key": "name", "ne": ""}),
        field("both", 0, {"all": [{"key": "mode", "eq": 1}, {"key": "flag", "eq": True}]}),
        field("either", 0, {"any": [{"key": "mode", "eq": 2}, {"key": "flag", "eq": True}]}),
    ]

    def visible(self, params: dict) -> dict:
        return render.visible_params(params, self.fields)

    def test_hidden_params_left_out_and_parents_emptied_by_pruning_removed(self) -> None:
        params = {"mode": 0, "recruitment_time": {"3": 460, "4": 540}, "extra": {"level": 2}, "note": "x", "both": 1, "either": 1, "unknown": {"a": 1}}
        self.assertEqual(self.visible(params), {"mode": 0, "unknown": {"a": 1}})
        self.assertEqual(params["recruitment_time"], {"3": 460, "4": 540})  # the stored params are not touched

    def test_shown_params_kept(self) -> None:
        params = {"mode": 1, "flag": True, "recruitment_time": {"3": 460}, "both": 1, "either": 1, "name": "n", "note": "x"}
        self.assertEqual(self.visible(params), params)
        params = {"mode": 3, "extra": {"level": 2, "other": 1}, "either": 5}
        self.assertEqual(self.visible(params), {"mode": 3, "extra": {"level": 2, "other": 1}})
        self.assertEqual(self.visible({"mode": 2, "extra": {"level": 1}, "either": 5}), {"mode": 2, "extra": {"level": 1}, "either": 5})

    def test_absent_key_uses_field_default(self) -> None:
        # mode absent -> default 0 -> recruitment_time hidden; name absent -> "" -> note hidden.
        self.assertEqual(self.visible({"recruitment_time": {"3": 1}, "note": "x"}), {})
        fields = [field("mode", 1), field("t", 0, {"key": "mode", "eq": 1})]
        self.assertEqual(render.visible_params({"t": 5}, fields), {"t": 5})

    def test_only_pruning_removes_parents(self) -> None:
        # The other key in recruitment_time keeps it; an object that was already empty stays.
        params = {"mode": 0, "recruitment_time": {"3": 1, "9": 2}, "extra": {}}
        self.assertEqual(self.visible(params), {"mode": 0, "recruitment_time": {"9": 2}, "extra": {}})

    def test_bool_is_not_a_number(self) -> None:
        self.assertFalse(json_equal(True, 1))
        self.assertFalse(json_equal(0, False))
        self.assertTrue(json_equal(1, 1.0))
        self.assertFalse(json_equal([1], [True]))
        self.assertEqual(self.visible({"mode": True, "recruitment_time": {"3": 1}}), {"mode": True})

    def test_numeric_segments_are_object_keys(self) -> None:
        params: dict = {"recruitment_time": [1, 2, 3, 4]}
        self.assertIsNone(get_path(params, "recruitment_time.3"))
        self.assertFalse(remove_path(params, "recruitment_time.3"))
        set_path(params, "a.3", 5)
        self.assertEqual(params["a"], {"3": 5})
        self.assertEqual(get_path(params, "a.3"), 5)

    def test_render_uses_catalog_fields_per_type(self) -> None:
        fields = {"Fight": self.fields}
        tasks = [
            {"id": "a", "type": "Fight", "name": "", "enabled": True, "params": {"mode": 0, "recruitment_time": {"3": 1}}},
            {"id": "b", "type": "Mall", "name": "", "enabled": True, "params": {"recruitment_time": {"3": 1}}},
        ]
        run = render.render_queue(default_config(), tasks, fields)
        self.assertEqual([task["params"] for task in run["tasks"]], [{"mode": 0}, {"recruitment_time": {"3": 1}}])
        self.assertEqual(render.render_single(default_config(), tasks[0], True, fields)["tasks"][1]["params"], {"mode": 0})
        self.assertEqual(render.render_single(default_config(), tasks[0], False)["tasks"][0]["params"], tasks[0]["params"])


class FixtureCatalogShowIfTest(TempDirMixin, unittest.TestCase):
    def test_fixture_fields(self) -> None:
        self.make_tmp()
        catalog = load_catalog(make_catalog(self.tmp / "catalog"))
        fields = catalog.fields_by_type()
        fight = {"id": "f", "type": "Fight", "name": "", "enabled": True, "params": {"stage": "1-7", "medicine": 0, "drops": {"30012": 5}}}
        self.assertEqual(render.task_entry(fight, fields)["params"], {"stage": "1-7", "medicine": 0})
        fight["params"]["medicine"] = 2
        self.assertEqual(render.task_entry(fight, fields)["params"]["drops"], {"30012": 5})
        stronghold = {"id": "s", "type": "StrongholdProtocol", "name": "", "enabled": True, "params": {"mode": "score", "target": 6, "runs": 2}}
        self.assertEqual(render.task_entry(stronghold, fields)["params"], {"mode": "score", "runs": 2})


class WriteFilesTest(TempDirMixin, unittest.TestCase):
    def test_files_written(self) -> None:
        self.make_tmp()
        paths = Paths(self.tmp / "data")
        render.write_run_files(paths, {"connection": {"address": "x"}}, {"client_type": "Official", "tasks": []})
        self.assertEqual(json.loads((paths.data / "maa" / "profiles" / "default.json").read_text()), {"connection": {"address": "x"}})
        self.assertEqual(json.loads((paths.data / "maa" / "tasks" / "run.json").read_text())["tasks"], [])
        self.assertTrue((paths.data / "state").is_dir())


if __name__ == "__main__":
    unittest.main()

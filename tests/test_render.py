from __future__ import annotations

import json
import unittest

from support import TempDirMixin, make_catalog

from maa_webui import render
from maa_webui.baseplan import BaseShift, base_shift
from maa_webui.catalog import load_catalog
from maa_webui.settings import PACKAGE_DIR, Paths
from maa_webui.store import default_config, merge_config, parse_task_file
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
        config = merge_config(default_config(), {"connection": {"config": "CompatPOSIXShell"}, "static_options": {"gpu_ocr": 1}})
        profile = render.render_profile(config)
        self.assertEqual(profile["connection"]["config"], "CompatPOSIXShell")
        self.assertEqual(profile["static_options"], {"gpu_ocr": 1})

    def test_waydroid_is_a_plain_adb_device_for_maa_cli(self) -> None:
        # DESIGN 9.5: maa-cli's preset Waydroid would start and stop the session itself and use its own address.
        config = merge_config(default_config(), {"connection": {"preset": "Waydroid"}})
        connection = render.render_profile(config, address="192.168.240.112:5555")["connection"]
        self.assertEqual(connection, {"preset": "ADB", "adb_path": "adb", "address": "192.168.240.112:5555", "config": "Waydroid"})
        self.assertEqual(render.render_profile(config)["connection"]["address"], "127.0.0.1:5555")
        general = merge_config(config, {"connection": {"config": "General"}})
        self.assertEqual(render.render_profile(general, address="192.168.240.112:5555")["connection"]["config"], "General")
        self.assertEqual(config["connection"]["preset"], "Waydroid")  # the stored config keeps its preset
        self.assertEqual(render.render_profile(default_config(), address="10.0.0.1:5555")["connection"]["address"], "127.0.0.1:5555")

    def test_ocr_on_cpu_or_gpu_never_both(self) -> None:
        # maa-cli treats cpu_ocr and gpu_ocr as alternatives; GPU index 0 is a real GPU, not "off".
        self.assertEqual(render.render_profile(default_config())["static_options"], {"cpu_ocr": True})
        for index in (0, 1):
            with self.subTest(gpu_ocr=index):
                config = merge_config(default_config(), {"static_options": {"gpu_ocr": index}})
                self.assertEqual(render.render_profile(config)["static_options"], {"gpu_ocr": index})


class RunFileTest(unittest.TestCase):
    # `weekdays` decides whether the controller passes a task in (tests/test_weekdays.py); it is never rendered.
    tasks = [
        {"id": "a", "type": "StartUp", "name": "", "enabled": True, "weekdays": [1, 2, 3, 4, 5, 6, 7], "params": {"start_game_enabled": True}},
        {"id": "b", "type": "Fight", "name": "Daily", "enabled": True, "weekdays": [6, 7], "params": {"stage": "1-7"}},
        {"id": "c", "type": "Mall", "name": "", "enabled": False, "weekdays": [], "params": {}},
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

    def test_exit_container_closes_the_game_only_without_a_device_to_stop(self) -> None:
        # 退出容器 (DESIGN 5): the web UI stops the container or Waydroid afterwards, which ends the game anyway.
        config = merge_config(default_config(), {"post_action": "exit_container"})
        self.assertEqual([task["type"] for task in render.render_queue(config, self.tasks, device_stops=True)["tasks"]], ["StartUp", "Fight"])
        self.assertEqual([task["type"] for task in render.render_queue(config, self.tasks)["tasks"]], ["StartUp", "Fight", "CloseDown"])
        self.assertEqual([task["type"] for task in render.render_queue(config, self.tasks, restart_game=True, device_stops=True)["tasks"]], ["CloseDown", "StartUp", "Fight"])
        own = [*self.tasks, {"id": "d", "type": "CloseDown", "name": "", "enabled": True, "params": {}}]
        self.assertEqual([task["type"] for task in render.render_queue(config, own, device_stops=True)["tasks"]], ["StartUp", "Fight", "CloseDown"])
        exit_game = merge_config(default_config(), {"post_action": "exit_game"})
        self.assertEqual([task["type"] for task in render.render_queue(exit_game, self.tasks, device_stops=True)["tasks"]], ["StartUp", "Fight", "CloseDown"])
        self.assertEqual(render.render_single(config, self.tasks[1])["tasks"], [{"type": "Fight", "name": "Daily", "params": {"stage": "1-7"}}])  # whole lists only

    def test_restart_game_closes_first_and_adds_no_start(self) -> None:
        # A timed start with timers.force (DESIGN section 10): CloseDown in front. Only the list's own StartUp starts the game.
        close = {"type": "CloseDown", "params": {}}
        config = default_config()
        for params in ({"start_game_enabled": True}, {"start_game_enabled": False}, {}):
            with self.subTest(params=params):
                tasks = [dict(self.tasks[0], params=params), *self.tasks[1:]]
                run = render.render_queue(config, tasks, restart_game=True)
                self.assertEqual(run["tasks"], [close, {"type": "StartUp", "params": params}, {"type": "Fight", "name": "Daily", "params": {"stage": "1-7"}}])
        no_startup = [dict(self.tasks[0], enabled=False), *self.tasks[1:]]
        self.assertEqual([task["type"] for task in render.render_queue(config, no_startup, restart_game=True)["tasks"]], ["CloseDown", "Fight"])
        exit_game = merge_config(config, {"post_action": "exit_game"})
        self.assertEqual([task["type"] for task in render.render_queue(exit_game, self.tasks, restart_game=True)["tasks"]], ["CloseDown", "StartUp", "Fight", "CloseDown"])
        self.assertEqual([task["type"] for task in render.render_queue(exit_game, self.tasks)["tasks"]], ["StartUp", "Fight", "CloseDown"])

    def test_single_task_alone(self) -> None:
        config = merge_config(default_config(), {"post_action": "exit_game"})
        self.assertEqual(render.render_single(config, self.tasks[2])["tasks"], [{"type": "Mall", "params": {}}])
        self.assertEqual(render.render_single(config, self.tasks[1])["tasks"], [{"type": "Fight", "name": "Daily", "params": {"stage": "1-7"}}])

    def test_argv(self) -> None:
        self.assertEqual(render.run_argv("/opt/maa"), ["/opt/maa", "run", "run", "-p", "default", "--batch"])


def field(key: str, default: object, show_if: dict | None = None, omit: str | None = None) -> dict:
    item = {"key": key, "kind": "json", "label": {"zh": key, "en": key}, "default": default}
    if show_if is not None:
        item["show_if"] = show_if
    if omit is not None:
        item["omit"] = omit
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
        return render.sent_params(params, self.fields)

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
        self.assertEqual(render.sent_params({"t": 5}, fields), {"t": 5})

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
        self.assertEqual(render.render_single(default_config(), tasks[0], fields)["tasks"][0]["params"], {"mode": 0})
        self.assertEqual(render.render_single(default_config(), tasks[0])["tasks"][0]["params"], tasks[0]["params"])


class OmitTest(unittest.TestCase):
    """The renderer drops what the form's `omit` would have dropped on save (schema.js isOmitted / writeField)."""

    fields = [
        field("times", 0, omit="default"),
        field("flag", False, omit="default"),
        field("count", 0, omit="never"),
        field("plain", 0),
        field("drops", None, omit="empty"),
        field("tags", ["x"], omit="empty"),
        field("name", "", omit="empty"),
        field("recruitment_time.3", 540, omit="default"),
        field("recruitment_time.4", 540, omit="default"),
    ]

    def sent(self, params: dict) -> dict:
        return render.sent_params(params, self.fields)

    def test_default_dropped_when_equal_kept_when_different(self) -> None:
        self.assertEqual(self.sent({"times": 0}), {})
        self.assertEqual(self.sent({"times": 0.0}), {})  # numbers compare by value, as in jsonEqual
        self.assertEqual(self.sent({"times": 3}), {"times": 3})
        self.assertEqual(self.sent({"flag": False}), {})
        self.assertEqual(self.sent({"flag": True}), {"flag": True})
        params = {"times": 0, "stage": "1-7"}
        self.assertEqual(self.sent(params), {"stage": "1-7"})
        self.assertEqual(params, {"times": 0, "stage": "1-7"})  # the stored params are not touched

    def test_absent_stays_absent(self) -> None:
        self.assertEqual(self.sent({}), {})
        self.assertEqual(self.sent({"unknown": 0}), {"unknown": 0})

    def test_empty_drops_empty_string_null_and_empty_list_only(self) -> None:
        self.assertEqual(self.sent({"drops": None, "tags": [], "name": ""}), {})
        kept = {"drops": {}, "tags": ["x"], "name": " "}
        self.assertEqual(self.sent(kept), kept)
        self.assertEqual(self.sent({"drops": 0, "name": False}), {"drops": 0, "name": False})

    def test_never_and_no_omit_keep_everything(self) -> None:
        params = {"count": 0, "plain": 0}
        self.assertEqual(self.sent(params), params)
        self.assertEqual(self.sent({"count": None, "plain": ""}), {"count": None, "plain": ""})

    def test_false_is_not_zero(self) -> None:
        self.assertFalse(json_equal(False, 0))
        self.assertFalse(json_equal(0, False))
        self.assertFalse(render.is_omitted({"key": "f", "kind": "bool", "default": False, "omit": "default"}, 0))
        self.assertEqual(self.sent({"flag": 0}), {"flag": 0})
        self.assertEqual(self.sent({"times": False}), {"times": False})

    def test_absent_default_counts_as_null(self) -> None:
        item = {"key": "x", "kind": "json", "label": {"zh": "x", "en": "x"}, "omit": "default"}
        self.assertTrue(render.is_omitted(item, None))
        self.assertFalse(render.is_omitted(item, 0))
        self.assertFalse(render.is_omitted(item, ""))

    def test_dot_paths_and_parents_emptied_by_the_removal(self) -> None:
        # Same as paths.js deletePath: a parent this removal leaves empty goes too; one that was already empty stays.
        self.assertEqual(self.sent({"recruitment_time": {"3": 540}}), {})
        self.assertEqual(self.sent({"recruitment_time": {"3": 540, "4": 540}}), {})
        self.assertEqual(self.sent({"recruitment_time": {"3": 540, "4": 300}}), {"recruitment_time": {"4": 300}})
        self.assertEqual(self.sent({"recruitment_time": {"3": 540, "9": 1}}), {"recruitment_time": {"9": 1}})
        self.assertEqual(self.sent({"recruitment_time": {}}), {"recruitment_time": {}})
        self.assertEqual(self.sent({"recruitment_time": [540]}), {"recruitment_time": [540]})

    def test_with_show_if(self) -> None:
        fields = [
            field("name", "x", omit="empty"),
            field("note", 0, {"key": "name", "eq": ""}),
            field("mode", 0, omit="default"),
            field("level", 1, {"key": "mode", "eq": 0}),
            field("extra.a", 0, {"key": "mode", "eq": 1}),
            field("extra.b", 0, omit="default"),
        ]
        # `name` is dropped by omit, but `note`'s condition still sees the stored "" (not the default "x").
        self.assertEqual(render.sent_params({"name": "", "note": 1}, fields), {"note": 1})
        self.assertEqual(render.sent_params({"mode": 0, "level": 5}, fields), {"level": 5})
        self.assertEqual(render.sent_params({"mode": 1, "level": 5}, fields), {"mode": 1})
        # One sibling hidden by show_if, the other dropped by omit: the parent they leave empty goes too.
        self.assertEqual(render.sent_params({"extra": {"a": 1, "b": 0}}, fields), {})
        self.assertEqual(render.sent_params({"mode": 1, "extra": {"a": 1, "b": 0}}, fields), {"mode": 1, "extra": {"a": 1}})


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


class ShippedCatalogTest(unittest.TestCase):
    def test_fight_times_zero_means_no_limit(self) -> None:
        # To MaaCore `times: 0` is zero battles; no limit is `times` left out. 0 in the form must never be sent.
        catalog = load_catalog(PACKAGE_DIR / "catalog")
        fields = catalog.fields_by_type()
        defaults = catalog.task_defaults("Fight")
        assert defaults is not None
        fresh = {"id": "f", "type": "Fight", "name": "", "enabled": True, "params": defaults}
        self.assertNotIn("times", render.task_entry(fresh, fields)["params"])
        zero = {**fresh, "params": {**defaults, "stage": "1-7", "times": 0}}
        self.assertNotIn("times", render.task_entry(zero, fields)["params"])
        three = {**fresh, "params": {**defaults, "stage": "1-7", "times": 3}}
        self.assertEqual(render.task_entry(three, fields)["params"]["times"], 3)

    def test_operator_plans_sent_as_stored(self) -> None:
        # 干员培养 (DESIGN 6.5): the plan list is MaaCore's `plans`, sent as stored, entries the form keeps included.
        catalog = load_catalog(PACKAGE_DIR / "catalog")
        plans = [
            {"role": "Sniper", "name": "能天使", "elite": 2, "skill_level": 7, "skill_mastery": [3, 3, 3]},
            {"role": "WARRIOR", "name": "银灰"},
            {"name": "芬", "skill_mastery": [0, 0, 0]},
            {"role": "Sniper", "name": "能天使", "elite": 9, "note": "kept"},
            "kept",
        ]
        task = {"id": "o", "type": "OperProgress", "name": "", "enabled": True, "params": {"plans": json.loads(json.dumps(plans))}}
        self.assertEqual(render.task_entry(task, catalog.fields_by_type()), {"type": "OperProgress", "params": {"plans": plans}})
        empty = {**task, "params": catalog.task_defaults("OperProgress")}
        self.assertEqual(render.task_entry(empty, catalog.fields_by_type())["params"], {"plans": []})

    def test_infrast_tasks_handed_over_with_their_ids_in_order(self) -> None:
        # The next base plan (DESIGN 9.6): the n-th Infrast chain of a run is the n-th Infrast task rendered.
        catalog = load_catalog(PACKAGE_DIR / "catalog")
        defaults = catalog.task_defaults("Infrast")
        assert defaults is not None

        def task(task_id: str, task_type: str, **params: object) -> dict:
            base = defaults if task_type == "Infrast" else {}
            return {"id": task_id, "type": task_type, "name": "", "enabled": task_id != "off", "params": {**base, **params}}

        tasks = [
            task("s", "StockCraft", gold=True),
            task("a", "Infrast", mode=10000, filename="two.json", plan_index=0),
            task("off", "Infrast", mode=10000, filename="two.json"),
            task("f", "Fight", stage="1-7"),
            task("b", "Infrast", filename="kept.json", plan_index=1),
            task("c", "Infrast", mode=10000, filename="/plans/three.json", plan_index=2),
        ]
        config = merge_config(default_config(), {"post_action": "exit_game"})
        infrast: list[tuple[str, dict]] = []
        run = render.render_queue(config, tasks, catalog.fields_by_type(), restart_game=True, infrast=infrast)
        self.assertEqual([entry["type"] for entry in run["tasks"]], ["CloseDown", "Depot", "Custom", "Infrast", "Fight", "Infrast", "Infrast", "CloseDown"])
        self.assertEqual([task_id for task_id, _ in infrast], ["a", "b", "c"])
        self.assertEqual([params for _, params in infrast], [entry["params"] for entry in run["tasks"] if entry["type"] == "Infrast"])
        self.assertNotIn("plan_index", infrast[0][1], "0 is the field's default and not sent")
        self.assertEqual([base_shift(task_id, params) for task_id, params in infrast], [BaseShift("a", "two.json", 0), None, BaseShift("c", "/plans/three.json", 2)])
        single: list[tuple[str, dict]] = []
        render.render_single(config, tasks[5], catalog.fields_by_type(), infrast=single)
        self.assertEqual([(task_id, base_shift(task_id, params)) for task_id, params in single], [("c", BaseShift("c", "/plans/three.json", 2))])


class DerivedTest(unittest.TestCase):
    """`from` (DESIGN 6.1): Recruit's `select` is sent as the GUI builds it from `confirm`, whatever is stored."""

    def setUp(self) -> None:
        self.catalog = load_catalog(PACKAGE_DIR / "catalog")
        self.fields = self.catalog.fields_by_type()

    def sent(self, params: dict) -> dict:
        return render.task_entry({"id": "r", "type": "Recruit", "name": "", "enabled": True, "params": params}, self.fields)["params"]

    def test_select_follows_confirm(self) -> None:
        defaults = self.catalog.task_defaults("Recruit")
        assert defaults is not None
        self.assertEqual((self.sent(defaults)["confirm"], self.sent(defaults)["select"]), ([3, 4], [4]), "the default")
        for confirm, select in (([3], []), ([], []), ([3, 4, 5, 6], [4, 5, 6]), ([6, 5, 3], [5, 6]), ([4, 4, 7], [4]), ("broken", [])):
            with self.subTest(confirm=confirm):
                sent = self.sent({**defaults, "confirm": confirm, "select": [3, 4, 5, 6]})
                self.assertEqual((sent["confirm"], sent["select"]), (confirm, select), "a stored select that disagrees is sent by the rule")
        without_select = {key: value for key, value in defaults.items() if key != "select"}
        self.assertEqual(self.sent({**without_select, "confirm": [3, 5]})["select"], [5])
        without_confirm = {key: value for key, value in defaults.items() if key != "confirm"}
        self.assertEqual(self.sent({**without_confirm, "select": [6]})["select"], [4], "an absent confirm is its default")
        stored = {**defaults, "confirm": [3, 6], "select": [3]}
        self.sent(stored)
        self.assertEqual(stored["select"], [3], "the stored task is not changed by rendering")

    def test_an_imported_maa_cli_task(self) -> None:
        tasks, _ = parse_task_file(json.dumps({"tasks": [{"type": "Recruit", "params": {"select": [3, 4], "confirm": [3, 4, 5], "times": 4}}]}))
        self.assertEqual(tasks[0]["params"]["select"], [3, 4], "kept as given")
        run = render.render_queue(merge_config(default_config(), {}), [{**tasks[0], "id": "i", "enabled": True}], self.fields)
        self.assertEqual(run["tasks"][0]["params"], {"select": [4, 5], "confirm": [3, 4, 5], "times": 4})

    def test_other_task_types_untouched(self) -> None:
        self.assertEqual(render.task_entry({"id": "c", "type": "Custom", "name": "", "params": {"select": [3], "confirm": [3]}}, self.fields)["params"], {"select": [3], "confirm": [3]})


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

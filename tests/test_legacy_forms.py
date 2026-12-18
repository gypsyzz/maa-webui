"""What the old forms stored keeps its meaning (DESIGN 6.1): no field of the catalog is raw JSON any more, and every value
of every shape the old JSON boxes took is sent to maa-cli exactly as before; a 自定任务 without a task name is left out
of a run with one line (section 5) and the types that cannot be added any more still run as stored."""

from __future__ import annotations

import json
import time
import unittest
import warnings
from typing import Any

from support import TempDirMixin

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui import render
from maa_webui.app import create_app
from maa_webui.catalog import load_catalog
from maa_webui.settings import PACKAGE_DIR
from maa_webui.store import default_config

BASE = "http://127.0.0.1:3001"
WRITE = {"X-MAA-WebUI": "1"}

# The fields that were raw JSON boxes, as the catalog had them before (key, default, omit, show_if): the renderer looks at
# nothing else, so a value sent through these and through today's catalog must come out the same.
OLD_FIELDS: dict[str, list[dict[str, Any]]] = {
    "Fight": [{"key": "drops", "kind": "json", "default": None, "omit": "empty"}],
    "Roguelike": [
        {"key": "theme", "kind": "enum", "default": "Phantom", "omit": "never"},
        {"key": "mode", "kind": "enum", "default": 0, "omit": "never"},
        {"key": "use_foldartal", "kind": "json", "default": None, "omit": "empty", "show_if": {"key": "theme", "eq": "Sami"}},
        {"key": "check_collapsal_paradigms", "kind": "json", "default": None, "omit": "empty", "show_if": {"key": "theme", "eq": "Sami"}},
        {"key": "double_check_collapsal_paradigms", "kind": "json", "default": None, "omit": "empty", "show_if": {"key": "theme", "eq": "Sami"}},
        {"key": "core_char_list", "kind": "json", "default": None, "omit": "empty", "show_if": {"key": "mode", "ne": 6}},
        {"key": "collectible_mode_core_char_list", "kind": "json", "default": None, "omit": "empty", "show_if": {"all": [{"key": "theme", "eq": "BlackFlow"}, {"key": "mode", "eq": 30003}]}},
    ],
    "Copilot": [
        {"key": "formation", "kind": "bool", "default": False, "omit": "never"},
        {"key": "copilot_list", "kind": "json", "default": None, "omit": "empty"},
        {"key": "user_additional", "kind": "json", "default": [], "omit": "empty", "show_if": {"key": "formation", "eq": True}},
    ],
    "ParadoxCopilot": [{"key": "list", "kind": "json", "default": None, "omit": "empty"}],
    "Custom": [{"key": "task_names", "kind": "list", "default": [], "omit": "never"}, {"key": "params", "kind": "json", "default": None, "omit": "empty"}],
    "SingleStep": [{"key": "details", "kind": "json", "default": None, "omit": "empty"}],
}
# Every shape the old JSON box took (JSON.parse of anything), and what the new controls cannot show.
SHAPES: list[Any] = [
    None,
    "",
    [],
    {},
    {"30012": 10},
    {"30012": 10, "31013": 5},
    {"abc": "x"},
    {"30012": 0},
    {"30012": "10"},
    {"30012": 1.5},
    [{"name": "能天使", "use_support": True}, {"name": "芬"}],
    [{"name": "能天使", "skill": 3, "module": 1}, {"name": "x", "skill": 9}, "银灰", 3, None],
    [1, 2],
    "text",
    "true",
    0,
    1,
    True,
    False,
    {"event_shop": {"blacklist": ["家具"]}, "n": [1, {"b": None}]},
]


class SentAsBeforeTest(unittest.TestCase):
    def test_every_shape_is_sent_as_before(self) -> None:
        catalog = load_catalog(PACKAGE_DIR / "catalog")
        self.assertEqual(catalog.problems, [])
        for task_type, old in OLD_FIELDS.items():
            new = catalog.tasks[task_type]["fields"]
            for field in old:
                if field["kind"] != "json":
                    continue
                for contexts in ({}, {"theme": "Sami", "mode": 5}, {"theme": "BlackFlow", "mode": 30003}, {"mode": 6}, {"formation": True}):
                    for value in SHAPES:
                        params = {**contexts, field["key"]: value, "other": {"kept": True}}
                        with self.subTest(task=task_type, field=field["key"], value=value, context=contexts):
                            self.assertEqual(json.dumps(render.sent_params(params, new), ensure_ascii=False), json.dumps(render.sent_params(params, old), ensure_ascii=False))
                            self.assertEqual(params[field["key"]], value, "rendering never changes what is stored")

    def test_no_field_is_raw_json(self) -> None:
        catalog = load_catalog(PACKAGE_DIR / "catalog")
        kinds = {field["kind"] for schema in catalog.tasks.values() for field in schema["fields"]} | {field["kind"] for entry in catalog.minigames["entries"] for field in entry["fields"]}
        self.assertNotIn("json", kinds)

    def test_custom_tasks_without_a_name(self) -> None:
        config = default_config()
        config["post_action"] = "none"
        tasks = [
            {"type": "Custom", "name": "", "enabled": True, "params": {"task_names": ["SS@Store@Begin"], "params": {"event_shop": {"blacklist": ["家具"]}}}},
            {"type": "Custom", "name": "空的", "enabled": True, "params": {"task_names": []}},
            {"type": "Custom", "name": "", "enabled": True, "params": {}},
            {"type": "Custom", "name": "空白", "enabled": True, "params": {"task_names": ["", "  "]}},
            {"type": "Custom", "name": "奇怪", "enabled": True, "params": {"task_names": "SS@Store@Begin"}},
            {"type": "Fight", "name": "", "enabled": True, "params": {}},
        ]
        notes: list[str] = []
        doc = render.render_queue(config, tasks, notes=notes)
        self.assertEqual(
            doc["tasks"],
            [
                {"type": "Custom", "params": {"task_names": ["SS@Store@Begin"], "params": {"event_shop": {"blacklist": ["家具"]}}}},
                {"type": "Custom", "name": "奇怪", "params": {"task_names": "SS@Store@Begin"}},  # not a list: MaaCore decides, as before
                {"type": "Fight", "params": {}},
            ],
        )
        self.assertEqual(notes, ["空的: no task name, nothing to run; left out of this run", "Custom: no task name, nothing to run; left out of this run", "空白: no task name, nothing to run; left out of this run"])
        self.assertIsNone(render.nothing_to_do({"type": "Fight", "params": {}}))
        # What the web UI builds itself with maa-cli's Custom (牛杂, 库存合成) never meets the rule: those have names.
        self.assertEqual(render.render_single(config, {"type": "Custom", "params": {"task_names": ["GreenTicket@Store@Begin"]}})["tasks"], [{"type": "Custom", "params": {"task_names": ["GreenTicket@Store@Begin"]}}])


class ApiTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.client = TestClient(create_app(self.make_settings(catalog_dir=PACKAGE_DIR / "catalog")), base_url=BASE)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def post(self, path: str, body: Any = None) -> Any:
        return self.client.post(path, json=body, headers=WRITE)

    def wait_idle(self) -> None:
        deadline = time.monotonic() + 10
        while self.client.get("/api/state").json()["run"]["state"] != "idle":
            if time.monotonic() > deadline:
                self.fail("run did not finish")
            time.sleep(0.05)

    def queue(self, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        current = self.client.get("/api/queue").json()
        full = [{"id": f"t{index}", "name": "", "enabled": True, **task} for index, task in enumerate(tasks)]
        response = self.client.put("/api/queue", json={"tasks": full, "rev": current["rev"]}, headers=WRITE)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["tasks"]

    def test_custom_is_not_addable_and_shows_read_only(self) -> None:
        catalog = self.client.get("/api/catalog").json()
        addable = [name for name in catalog["order"] if catalog["tasks"][name]["addable"]]
        for name in ("Custom", "Copilot", "SSSCopilot", "ParadoxCopilot", "SingleStep", "VideoRecognition"):
            self.assertNotIn(name, addable)
            self.assertIn(name, catalog["tasks"], "a list that holds one still has its schema")
        self.assertIn("StockCraft", addable)

    def test_a_queue_run_leaves_out_an_empty_custom_task_with_one_line(self) -> None:
        self.client.put("/api/config", json={"config": {"post_action": "none"}, "rev": self.client.get("/api/config").json()["rev"]}, headers=WRITE)
        self.queue([{"type": "Custom", "name": "旧的", "params": {"task_names": []}}, {"type": "Custom", "params": {"task_names": ["SS@Store@Begin"]}}, {"type": "Award", "params": {"award": True}}])
        run = self.post("/api/run", {"kind": "queue"}).json()
        self.assertNotIn("旧的", run["label"])
        self.wait_idle()
        self.assertEqual(self.records()[-1]["run"]["tasks"], [{"type": "Custom", "params": {"task_names": ["SS@Store@Begin"]}}, {"type": "Award", "params": {"award": True}}])
        lines = [line for line in self.client.get("/api/log").json()["lines"] if "nothing to run" in line["text"]]
        self.assertEqual([(line["level"], line["text"]) for line in lines], [("warn", "旧的: no task name, nothing to run; left out of this run")])

    def test_nothing_left_and_a_single_run(self) -> None:
        tasks = self.queue([{"type": "Custom", "name": "旧的", "params": {"task_names": []}}])
        response = self.post("/api/run", {"kind": "queue"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("nothing left to run: 旧的: no task name", response.json()["error"])
        response = self.post("/api/run", {"kind": "task", "id": tasks[0]["id"]})
        self.assertEqual((response.status_code, response.json()["field"]), (400, "params.task_names"))
        self.assertEqual(self.records(), [])

    def test_stored_values_are_kept_and_sent_as_before(self) -> None:
        # A list saved with the old forms: loaded and written back unchanged, sent byte for byte as before.
        tasks = [
            {"type": "Fight", "params": {"stage": "1-7", "drops": {"30012": 10, "31013": 5}}},
            {"type": "Fight", "params": {"stage": "", "drops": {"abc": "x"}}},
            {"type": "Roguelike", "params": {"theme": "Sami", "mode": 5, "use_foldartal": "true", "check_collapsal_paradigms": False, "double_check_collapsal_paradigms": None, "core_char_list": [{"name": "能天使", "use_support": True}, {"name": "x", "y": 1}]}},
            {"type": "Copilot", "params": {"filename": "/p/a.json", "formation": True, "user_additional": [{"name": "能天使", "skill": 3, "module": 2}]}},
            {"type": "Custom", "params": {"task_names": ["A"], "params": [1, {"b": None}]}},
            {"type": "SingleStep", "params": {"type": "copilot", "subtype": "stage", "details": {"stage_name": "1-7"}}},
        ]
        stored = self.queue(tasks)
        self.assertEqual([task["params"] for task in stored], [task["params"] for task in tasks])
        self.post("/api/run", {"kind": "queue"})
        self.wait_idle()
        sent = self.records()[-1]["run"]["tasks"]
        expected = [task["params"] for task in tasks]
        expected[2] = {key: value for key, value in expected[2].items() if value is not None}
        self.assertEqual([task["params"] for task in sent if task["type"] != "CloseDown"], expected)


if __name__ == "__main__":
    unittest.main()

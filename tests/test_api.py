from __future__ import annotations

import json
import os
import re
import time
import unittest
import warnings
from datetime import UTC, datetime
from typing import Any
from unittest import mock

from support import TESTS_DIR, TempDirMixin, write_json

with warnings.catch_warnings():
    warnings.simplefilter("ignore")  # starlette suggests httpx2 for the test client; httpx works
    from starlette.testclient import TestClient

from maa_webui.app import create_app
from maa_webui.guards import PAGE_CSP, SECURITY_HEADERS
from maa_webui.settings import PACKAGE_DIR

BASE = "http://127.0.0.1:3001"
WRITE = {"X-MAA-WebUI": "1"}


def static_url() -> str:
    """Some file the front end ships under static/ (the front end owns that directory)."""
    first = min(path for path in (PACKAGE_DIR / "static").rglob("*") if path.is_file())
    return "/static/" + first.relative_to(PACKAGE_DIR / "static").as_posix()


class ApiTestCase(TempDirMixin, unittest.TestCase):
    settings_overrides: dict[str, Any] = {}

    def setUp(self) -> None:
        self.make_tmp()
        self.settings = self.make_settings(**self.settings_overrides)
        self.client = TestClient(create_app(self.settings), base_url=BASE)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def post(self, path: str, body: Any = None, **kwargs: Any) -> Any:
        headers = {**WRITE, **kwargs.pop("headers", {})}
        if body is None:
            return self.client.post(path, headers=headers, **kwargs)
        return self.client.post(path, json=body, headers=headers, **kwargs)

    def put(self, path: str, body: Any) -> Any:
        return self.client.put(path, json=body, headers=WRITE)

    def wait_idle(self, timeout: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            run = self.client.get("/api/state").json()["run"]
            if run["state"] == "idle":
                return run
            if time.monotonic() > deadline:
                self.fail(f"run did not finish: {run}")
            time.sleep(0.05)

    def wait_line(self, text: str, timeout: float = 10.0) -> None:
        deadline = time.monotonic() + timeout
        while not any(text in line["text"] for line in self.client.get("/api/log").json()["lines"]):
            if time.monotonic() > deadline:
                self.fail(f"no log line containing {text!r}")
            time.sleep(0.05)


class GuardTest(ApiTestCase):
    settings_overrides = {"allowed_hosts": ("maa.example", "192.0.2.5:8080")}

    def test_host_header(self) -> None:
        for host in ("127.0.0.1:3001", "localhost:3001", "[::1]:3001", "maa.example", "192.0.2.5:8080", "LOCALHOST:3001"):
            with self.subTest(host=host):
                self.assertEqual(self.client.get("/api/state", headers={"Host": host}).status_code, 200)
        for host in ("evil.example:3001", "127.0.0.1", "127.0.0.1:3002", "192.0.2.5:3001", ""):
            with self.subTest(host=host):
                response = self.client.get("/api/state", headers={"Host": host})
                self.assertEqual(response.status_code, 421)
                self.assertIn("error", response.json())
        self.assertEqual(self.client.get("/", headers={"Host": "evil.example"}).status_code, 421)
        self.assertEqual(self.client.get(static_url(), headers={"Host": "evil.example"}).status_code, 421)

    def test_origin(self) -> None:
        self.assertEqual(self.client.get("/api/state", headers={"Origin": "http://127.0.0.1:3001"}).status_code, 200)
        self.assertEqual(self.client.get("/api/state", headers={"Origin": "https://maa.example"}).status_code, 200)
        for origin in ("http://evil.example", "http://127.0.0.1:3002", "null", "file://", "http://maa.example.evil.example"):
            with self.subTest(origin=origin):
                self.assertEqual(self.client.get("/api/state", headers={"Origin": origin}).status_code, 403)
                self.assertEqual(self.post("/api/stop", headers={"Origin": origin}).status_code, 403)

    def test_custom_header_and_content_type(self) -> None:
        self.assertEqual(self.client.post("/api/stop").status_code, 403)
        self.assertEqual(self.client.post("/api/stop", headers={"X-MAA-WebUI": "0"}).status_code, 403)
        self.assertEqual(self.client.put("/api/config", json={"config": {}}).status_code, 403)
        self.assertEqual(self.post("/api/stop").status_code, 200)
        response = self.client.post("/api/run", content=b'{"kind": "queue"}', headers={**WRITE, "Content-Type": "text/plain"})
        self.assertEqual(response.status_code, 415)
        response = self.client.post("/api/run", data={"kind": "queue"}, headers=WRITE)
        self.assertEqual(response.status_code, 415)
        response = self.client.put("/api/config", content=b"{}", headers={**WRITE, "Content-Type": "application/json; charset=utf-8"})
        self.assertEqual(response.status_code, 400)  # passes the guard; fails on the missing "config"
        self.assertEqual(response.json()["field"], "config")

    def test_options_preflight_refused(self) -> None:
        self.assertEqual(self.client.options("/api/run", headers={"Origin": "http://evil.example"}).status_code, 403)


class PagesTest(ApiTestCase):
    """Checks the template context, not the markup: the front end owns templates/index.html."""

    def test_pages_share_one_shell(self) -> None:
        for path, view in (("/", "farm"), ("/niuza", "niuza"), ("/settings", "settings")):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.template.name, "index.html")
                self.assertEqual((response.context["initial_view"], response.context["lang"]), (view, "zh"))
                self.assertEqual(response.headers["content-security-policy"], PAGE_CSP)
        self.assertEqual(self.client.get("/?lang=en").context["lang"], "en")
        self.assertEqual(self.client.get("/?lang=fr").context["lang"], "zh")
        self.assertEqual(self.client.get(static_url()).status_code, 200)
        self.assertEqual(self.client.get("/nope").status_code, 404)


    def test_static_files_are_asked_for_again(self) -> None:
        first = self.client.get(static_url())
        self.assertEqual((first.status_code, first.headers["cache-control"]), (200, "no-cache"))
        again = self.client.get(static_url(), headers={"If-None-Match": first.headers["etag"]})
        self.assertEqual((again.status_code, again.headers["cache-control"], again.content), (304, "no-cache", b""))

    def test_theme(self) -> None:
        self.assertIn('data-theme="system"', self.client.get("/farm").text)
        for theme, scheme in (("dark", "dark"), ("light", "light"), ("system", "light dark")):
            with self.subTest(theme=theme):
                self.assertEqual(self.put("/api/config", {"config": {"ui": {"theme": theme}}, "rev": self.client.get("/api/config").json()["rev"]}).status_code, 200)
                page = self.client.get("/settings").text
                self.assertIn(f'data-theme="{theme}"', page)
                self.assertIn(f'<meta name="color-scheme" content="{scheme}">', page)

    def test_both_dark_palettes_are_the_same(self) -> None:
        css = (PACKAGE_DIR / "static" / "app.css").read_text(encoding="utf-8")
        chosen, system = (dict(re.findall(r"(--[a-z0-9-]+): ([^;]+);", css.split(start, 1)[1].split("}", 1)[0])) for start in (':root[data-theme="dark"] {', ':root:not([data-theme="light"]) {'))
        self.assertGreater(len(chosen), 20)
        self.assertEqual(chosen, system)


class HeadersTest(ApiTestCase):
    def assert_security_headers(self, response: Any) -> None:
        for name, value in SECURITY_HEADERS.items():
            self.assertEqual(response.headers.get(name), value, name)

    def test_security_headers_everywhere(self) -> None:
        responses = {
            "page": self.client.get("/"),
            "api": self.client.get("/api/state"),
            "static": self.client.get(static_url()),
            "not found": self.client.get("/nope"),
            "api error": self.client.get("/api/options/nope"),
            "post": self.post("/api/stop"),
            "png": self.client.get("/api/screenshot.png"),
            "guard 421": self.client.get("/api/state", headers={"Host": "evil.example"}),
            "guard 403": self.client.post("/api/stop"),
            "guard 415": self.client.post("/api/run", content=b"x", headers={**WRITE, "Content-Type": "text/plain"}),
        }
        for name, response in responses.items():
            with self.subTest(name):
                self.assert_security_headers(response)
        self.assertEqual([response.status_code for response in responses.values()], [200, 200, 200, 404, 404, 200, 200, 421, 403, 415])
        self.assertNotIn("content-security-policy", responses["api"].headers)
        self.assertNotIn("content-security-policy", responses["static"].headers)

    def test_sec_fetch_site(self) -> None:
        cross = {"Sec-Fetch-Site": "cross-site"}
        navigate = {**cross, "Sec-Fetch-Mode": "navigate"}
        for path in ("/", "/niuza", "/settings"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path, headers=navigate).status_code, 200)
                self.assertEqual(self.client.get(path, headers=cross).status_code, 403)
                self.assertEqual(self.client.get(path, headers={**cross, "Sec-Fetch-Mode": "no-cors"}).status_code, 403)
        self.assertEqual(self.client.get("/api/state", headers=navigate).status_code, 403)
        self.assertEqual(self.client.get(static_url(), headers=navigate).status_code, 403)
        self.assertEqual(self.client.get("/api/state", headers={**cross, "Sec-Fetch-Mode": "cors"}).status_code, 403)
        self.assertEqual(self.post("/api/stop", headers=navigate).status_code, 403)
        self.assertEqual(self.client.post("/", headers={**navigate, **WRITE}).status_code, 403)
        response = self.client.get("/api/state", headers=cross)
        self.assertEqual(response.json(), {"error": "cross-site request refused"})
        for site in ("same-origin", "same-site", "none"):
            with self.subTest(site=site):
                self.assertEqual(self.client.get("/api/state", headers={"Sec-Fetch-Site": site}).status_code, 200)
                self.assertEqual(self.post("/api/stop", headers={"Sec-Fetch-Site": site}).status_code, 200)

    def test_boot_id(self) -> None:
        state = self.client.get("/api/state").json()
        log = self.client.get("/api/log").json()
        self.assertRegex(state["boot"], r"^[0-9a-f]{16}$")
        self.assertEqual(log["boot"], state["boot"])
        self.assertGreater(log["last_seq"], 0)
        last = log["last_seq"]
        self.assertEqual(self.client.get(f"/api/log?after={last}&boot={state['boot']}").json()["lines"], [])
        self.assertEqual(len(self.client.get(f"/api/log?after={last}&boot=0123456789abcdef").json()["lines"]), last)
        self.assertEqual(len(self.client.get(f"/api/log?after={last + 100}").json()["lines"]), last)
        other = TestClient(create_app(self.make_settings(data_dir=self.tmp / "data2")), base_url=BASE)
        with other:
            self.assertNotEqual(other.get("/api/state").json()["boot"], state["boot"])


class ConfigQueueApiTest(ApiTestCase):
    def test_config_get_put(self) -> None:
        doc = self.client.get("/api/config").json()
        self.assertEqual(doc["config"]["client_type"], "Official")
        response = self.put("/api/config", {"config": {"connection": {"address": "192.0.2.7:5555"}, "ui": {"lang": "en"}}, "rev": doc["rev"]})
        self.assertEqual(response.status_code, 200)
        new = response.json()
        self.assertEqual(new["config"]["connection"], {"preset": "ADB", "adb_path": "adb", "address": "192.0.2.7:5555", "config": ""})
        self.assertNotEqual(new["rev"], doc["rev"])
        stale = self.put("/api/config", {"config": {"client_type": "txwy"}, "rev": doc["rev"]})
        self.assertEqual(stale.status_code, 409)
        bad = self.put("/api/config", {"config": {"timers": {"items": [{"enabled": True, "time": "25:00"}] * 8}}, "rev": new["rev"]})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["field"], "timers.items.0.time")
        self.assertEqual(self.put("/api/config", {"config": {"x": 1}, "rev": new["rev"]}).json()["field"], "x")
        legacy = self.put("/api/config", {"config": {"static_options": {"cpu_ocr": True}}, "rev": new["rev"]})
        self.assertEqual((legacy.status_code, legacy.json()["field"]), (400, "static_options.cpu_ocr"))
        self.assertEqual(self.put("/api/config", {"config": {}}).json()["field"], "rev")
        self.assertEqual(self.client.get("/").context["lang"], "en")

    def test_two_words_are_neither_saved_nor_run(self) -> None:
        rev = self.client.get("/api/config").json()["rev"]
        bad = self.put("/api/config", {"config": {"connection": {"address": "a;b"}}, "rev": rev})
        self.assertEqual((bad.status_code, bad.json()["field"]), (400, "connection.address"))
        # As a file from before the check, or one written by hand, has it.
        self.client.app.state.controller.store._config["connection"]["address"] = "a;b"
        run = self.post("/api/run", {"kind": "queue"})
        self.assertEqual((run.status_code, run.json()["field"]), (400, "connection.address"))
        self.assertEqual(self.client.get("/api/state").json()["run"]["state"], "idle")

    def test_queue_put_and_import(self) -> None:
        doc = self.client.get("/api/queue").json()
        self.assertEqual(len(doc["tasks"]), 8)
        tasks = doc["tasks"][:3]
        tasks[0]["name"] = "wake"
        response = self.put("/api/queue", {"tasks": tasks, "rev": doc["rev"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["tasks"][0]["name"], "wake")
        self.assertEqual(self.put("/api/queue", {"tasks": tasks, "rev": doc["rev"]}).status_code, 409)
        bad = self.put("/api/queue", {"tasks": [{"type": "Fly"}], "rev": response.json()["rev"]})
        self.assertEqual((bad.status_code, bad.json()["field"]), (400, "tasks.0.type"))
        text = json.dumps({"tasks": [{"type": "Fight", "name": "CE", "params": {"stage": "CE-6"}, "variants": []}]})
        imported = self.post("/api/queue/import", {"text": text, "mode": "append"}).json()
        self.assertEqual([task["type"] for task in imported["tasks"]], ["StartUp", "Fight", "Recruit", "Fight"])
        self.assertEqual(imported["tasks"][-1]["params"], {"stage": "CE-6"})
        self.assertEqual(len(imported["warnings"]), 1)
        self.assertEqual(self.post("/api/queue/import", {"text": "[", "mode": "append"}).json()["field"], "text")
        self.assertEqual(self.post("/api/queue/import", {"text": "[]", "mode": "merge"}).json()["field"], "mode")
        self.assertEqual(self.post("/api/queue/import", {"text": text, "mode": "replace"}).json()["tasks"][0]["name"], "CE")

    def test_catalog_options_versions(self) -> None:
        catalog = self.client.get("/api/catalog").json()
        self.assertEqual(set(catalog), {"tasks", "order", "minigames", "i18n", "cli_types", "problems"})
        self.assertIn("Fight", catalog["tasks"])
        self.assertEqual(catalog["cli_types"][0], "StartUp")
        # No activity file (the URL is unreachable, nothing cached): permanent stages only.
        stages = self.client.get("/api/options/stages").json()
        self.assertEqual(([entry["value"] for entry in stages["options"]], stages["source"], stages["activity"]), (["1-7", "CE-6"], "none", False))
        self.assertEqual(self.client.get("/api/options/nope").status_code, 404)
        operators = self.client.get("/api/options/operators").json()
        self.assertEqual(operators, {"options": [{"name": "能天使", "name_en": "Exusiai", "role": "Sniper", "rarity": 6}, {"name": "芬", "name_en": "Fang", "role": "Pioneer", "rarity": 3}], "available": True})
        (self.settings.resource_dir / "battle_data.json").unlink()
        self.assertEqual(self.client.get("/api/options/operators").json(), {"options": [], "available": False})
        versions = self.client.get("/api/versions").json()
        self.assertEqual((versions["maa_cli"], versions["maa_core"]), ("v0.0.0-fake", "v0.0.0-fake"))
        self.assertEqual(versions["resource"]["activity"], "Test Event")
        log = self.client.get("/api/log?after=0").json()
        self.assertEqual(log["last_seq"], len(log["lines"]))
        self.assertEqual(self.client.get("/api/log?after=x").status_code, 400)

    def test_device_endpoints_with_fake_adb(self) -> None:
        response = self.client.get("/api/screenshot.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertTrue(response.content.startswith(b"\x89PNG"))
        result = self.post("/api/connection/test").json()
        self.assertTrue(result["ok"])
        self.assertEqual([step["name"] for step in result["steps"]], ["adb", "connect", "device", "boot_completed"])
        with mock.patch.dict(os.environ, {"FAKE_ADB_MODE": "offline"}):
            time.sleep(1.1)  # past the one-second screenshot reuse
            response = self.client.get("/api/screenshot.png")
            self.assertEqual(response.status_code, 503)
            self.assertIn("error", response.json())
            result = self.post("/api/connection/test").json()
            self.assertFalse(result["ok"])
            self.assertEqual(result["steps"][-1]["name"], "connect")
        with mock.patch.dict(os.environ, {"FAKE_ADB_MODE": "booting"}):
            result = self.post("/api/connection/test").json()
            self.assertEqual((result["ok"], result["steps"][-1]["detail"]), (False, "sys.boot_completed=(empty)"))


class UpdatesApiTest(ApiTestCase):
    def test_automatic_update_settings_and_next_update(self) -> None:
        self.assertIsNone(self.client.get("/api/state").json()["next_update"])
        config = self.client.get("/api/config").json()
        self.assertEqual(config["config"]["updates"], {"auto": False, "interval_hours": 24})
        response = self.put("/api/config", {"config": {"updates": {"auto": True, "interval_hours": 6}}, "rev": config["rev"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/api/config").json()["config"]["updates"], {"auto": True, "interval_hours": 6})
        due = datetime.fromisoformat(self.client.get("/api/state").json()["next_update"])
        self.assertLess(abs((due - datetime.now(UTC)).total_seconds() - 6 * 3600), 60)
        bad = self.put("/api/config", {"config": {"updates": {"interval_hours": 169}}, "rev": response.json()["rev"]})
        self.assertEqual((bad.status_code, bad.json()["field"]), (400, "updates.interval_hours"))

    def test_update_all_runs_both_commands(self) -> None:
        self.assertEqual(self.post("/api/update", {"target": "auto"}).status_code, 400)
        run = self.post("/api/update", {"target": "all"}).json()
        self.assertEqual((run["kind"], run["label"]), ("update", "all"))
        run = self.wait_idle()
        self.assertEqual(run["exit_code"], 0)
        self.assertEqual([record["argv"] for record in self.records()], [["self", "update"], ["update"]])


class StageOptionsApiTest(ApiTestCase):
    def test_stage_options_follow_client_type(self) -> None:
        controller = self.client.app.state.controller
        controller.stages.clock = lambda: datetime(2026, 12, 15, 14, 30, tzinfo=UTC)  # 22:30 in China: game day Tuesday 2026-12-15
        data = json.loads((TESTS_DIR / "stage_activity.json").read_text(encoding="utf-8"))
        write_json(controller.paths.activity_json, {"fetched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "url": self.settings.activity_url, "data": data})
        with mock.patch.dict(os.environ, {"FAKE_MAA_CORE_VERSION": "v6.22.0"}):
            doc = self.client.get("/api/options/stages").json()
        self.assertEqual((doc["source"], doc["game_day"], doc["weekday"], doc["activity"]), ("cache", "2026-12-15", 2, True))
        entries = {entry["value"]: entry for entry in doc["options"]}
        self.assertEqual(list(entries), ["DS-8", "DS-7", "DS-6", "1-7", "CE-6"])
        self.assertEqual([(entries[value]["open"], entries[value]["usable"], entries[value]["reason"]) for value in ("DS-8", "DS-6")], [(True, True, ""), (True, False, "not_in_resource")])  # DS-6 has no task in the fake resource
        self.assertEqual((entries["CE-6"]["kind"], entries["CE-6"]["open"], entries["CE-6"]["days"]), ("permanent", True, [2, 4, 6, 7]))
        config = self.client.get("/api/config").json()
        self.put("/api/config", {"config": {"client_type": "YoStarEN"}, "rev": config["rev"]})
        doc = self.client.get("/api/options/stages").json()
        self.assertEqual(([entry["value"] for entry in doc["options"]], doc["game_day"]), (["1-7", "CE-6"], "2026-12-15"))  # the EN events ended on 2026-12-10


class RunApiTest(ApiTestCase):
    def test_queue_run_and_conflict(self) -> None:
        tasks = self.client.get("/api/queue").json()
        tasks["tasks"][1]["name"] = "Daily"
        tasks["tasks"][1]["params"]["drops"] = {"30012": 5}  # shown only when medicine != 0
        self.put("/api/queue", tasks)
        config = self.client.get("/api/config").json()
        self.put("/api/config", {"config": {"post_action": "exit_game", "static_options": {"gpu_ocr": 0}}, "rev": config["rev"]})
        with mock.patch.dict(os.environ, {"FAKE_MAA_HOLD": "0.5"}):
            run = self.post("/api/run", {"kind": "queue"})
            self.assertEqual(run.status_code, 200)
            self.assertIn(run.json()["state"], ("starting", "running"))
            self.assertEqual(run.json()["kind"], "queue")
            self.assertEqual(self.post("/api/run", {"kind": "queue"}).status_code, 409)
            self.assertEqual(self.post("/api/update", {"target": "hot-update"}).status_code, 409)
            run = self.wait_idle()
        self.assertEqual(run["exit_code"], 0)
        record = next(record for record in self.records() if "run" in record)
        data = self.settings.data_dir
        self.assertEqual(record["argv"], ["run", "run", "-p", "default", "--batch"])
        self.assertEqual((record["MAA_CONFIG_DIR"], record["MAA_STATE_DIR"]), (str(data / "maa"), str(data / "state")))
        self.assertEqual([task["type"] for task in record["run"]["tasks"]], ["StartUp", "Fight", "Recruit", "Infrast", "Mall", "Award", "CloseDown"])
        self.assertEqual(record["run"]["tasks"][1]["name"], "Daily")
        self.assertEqual(record["run"]["tasks"][1]["params"], {"stage": "", "medicine": 0})
        self.assertEqual(self.client.get("/api/queue").json()["tasks"][1]["params"]["drops"], {"30012": 5})
        self.assertEqual(record["profile"]["static_options"], {"gpu_ocr": 0})
        self.assertNotIn("config", record["profile"]["connection"])
        texts = [line["text"] for line in self.client.get("/api/log").json()["lines"]]
        self.assertIn("Fight Completed", texts)  # maa-cli names the task chain, not the task
        self.assertEqual(texts[-1], "maa exited with code 0")

    def test_task_run_stop_and_update(self) -> None:
        task = self.client.get("/api/queue").json()["tasks"][6]  # Roguelike, disabled: one-off runs ignore the flag
        with mock.patch.dict(os.environ, {"FAKE_MAA_HOLD": "30"}):
            # startup_first: a page of an older version may still send it; nothing starts the game but a StartUp task.
            run = self.post("/api/run", {"kind": "task", "id": task["id"], "startup_first": True}).json()
            self.assertEqual((run["kind"], run["label"]), ("task", "Roguelike"))
            self.wait_line("colored warning")
            stopped = self.post("/api/stop").json()
            self.assertEqual(stopped["state"], "stopping")
            run = self.wait_idle()
        self.assertEqual(run["exit_code"], 1)
        record = next(record for record in self.records() if "run" in record)
        self.assertEqual(record["run"]["tasks"], [{"type": "Roguelike", "params": {"theme": "Sami"}}])
        self.assertEqual(self.post("/api/run", {"kind": "task", "id": "nope"}).status_code, 404)
        self.assertEqual(self.post("/api/run", {"kind": "dance"}).json()["field"], "kind")

        self.assertEqual(self.post("/api/update", {"target": "everything"}).json()["field"], "target")
        for target, argv in (("hot-update", ["hot-update"]), ("core", ["update"]), ("cli", ["self", "update"])):
            run = self.post("/api/update", {"target": target}).json()
            self.assertEqual((run["kind"], run["label"]), ("update", target))
            self.assertEqual(self.wait_idle()["exit_code"], 0)
            self.assertEqual(self.records()[-1]["argv"], argv)

    def test_niuza_run(self) -> None:
        listing = self.client.get("/api/niuza").json()
        self.assertEqual(listing["source"], "none")
        usable = {entry["value"]: entry["usable"] for entry in listing["entries"]}
        self.assertTrue(usable["SS@Store@Begin"])
        self.assertFalse(usable["Missing@Thing"])
        self.assertEqual(self.post("/api/niuza/refresh").json()["source"], "none")
        options = {"custom": "家具;招聘许可", "presets": ["lmd"]}
        run = self.post("/api/run", {"kind": "niuza", "value": "SS@Store@Begin", "options": options}).json()
        self.assertEqual(run["kind"], "niuza")
        self.wait_idle()
        record = next(record for record in self.records() if "run" in record)
        self.assertEqual(record["run"]["tasks"], [{"type": "Custom", "params": {"task_names": ["SS@Store@Begin"], "params": {"event_shop": {"blacklist": ["家具", "招聘许可", "龙门币"]}}}}])
        niuza = self.client.get("/api/config").json()["config"]["niuza"]
        self.assertEqual(niuza, {"selected": "SS@Store@Begin", "selected_battle": "Copilot", "options": {"SS@Store@Begin": options}})
        # Without options the stored ones are used.
        self.post("/api/run", {"kind": "niuza", "value": "SS@Store@Begin"})
        self.wait_idle()
        self.assertEqual(self.records()[-1]["run"]["tasks"][0]["params"]["params"]["event_shop"]["blacklist"], ["家具", "招聘许可", "龙门币"])
        # build: task entries are pruned by the schema of their task type.
        self.post("/api/run", {"kind": "niuza", "value": "StrongholdProtocol@Farm@Begin", "options": {"mode": "score", "target": 6, "runs": 2}})
        self.wait_idle()
        self.assertEqual(self.records()[-1]["run"]["tasks"][-1], {"type": "StrongholdProtocol", "params": {"mode": "score", "runs": 2}})
        self.assertEqual(self.client.get("/api/config").json()["config"]["niuza"]["options"]["StrongholdProtocol@Farm@Begin"]["target"], 6)
        response = self.post("/api/run", {"kind": "niuza", "value": "Missing@Thing"})
        self.assertEqual((response.status_code, response.json()["field"]), (400, "value"))
        self.assertEqual(self.post("/api/run", {"kind": "niuza", "value": "Nope"}).status_code, 404)

    def test_pause_and_continue(self) -> None:
        """POST /api/pause (DESIGN 9.8): exactly `{"paused": bool}`, 409 when nothing can be paused, the run object."""
        self.assertEqual(self.client.post("/api/pause", json={"paused": True}).status_code, 403)  # the usual guard for changing requests
        for body, field in (({}, "paused"), ({"paused": "true"}, "paused"), ({"paused": 1}, "paused"), ({"paused": None}, "paused"), ({"paused": True, "for": 60}, "for")):
            with self.subTest(body=body):
                response = self.post("/api/pause", body)
                self.assertEqual((response.status_code, response.json()["field"]), (400, field))
        self.assertEqual(self.client.post("/api/pause", content=b"[true]", headers={**WRITE, "Content-Type": "application/json"}).status_code, 400)
        response = self.post("/api/pause", {"paused": True})
        self.assertEqual((response.status_code, response.json()["error"]), (409, "cannot pause: no task is running"))
        idle = self.post("/api/pause", {"paused": False})  # nothing is paused: the run object, no error
        self.assertEqual((idle.status_code, idle.json()["state"], idle.json()["paused"]), (200, "idle", False))
        self.assertEqual(self.client.get("/api/state").json()["run"]["resume_in"], None)
        task = self.client.get("/api/queue").json()["tasks"][1]
        with mock.patch.dict(os.environ, {"FAKE_MAA_HOLD": "30"}):
            self.post("/api/run", {"kind": "task", "id": task["id"]})
            self.wait_line("colored warning")
            run = self.post("/api/pause", {"paused": True}).json()
            self.assertEqual((run["state"], run["kind"], run["paused"]), ("running", "task", True))
            self.assertTrue(0 < run["resume_in"] <= 300)
            state = self.client.get("/api/state").json()["run"]
            self.assertEqual((state["paused"], state["resume_at"]), (True, run["resume_at"]))
            self.assertLessEqual(state["resume_in"], run["resume_in"])
            self.assertEqual(self.post("/api/pause", {"paused": True}).json()["resume_at"], run["resume_at"])  # no longer
            run = self.post("/api/pause", {"paused": False}).json()
            self.assertEqual((run["state"], run["paused"], run["resume_at"], run["resume_in"]), ("running", False, None, None))
            self.post("/api/pause", {"paused": True})
            # 停止 while paused: maa wakes up into the SIGTERM (through lockhold.py, DESIGN 9.1) well before the SIGKILL.
            self.assertEqual(self.post("/api/stop").json()["paused"], False)
            run = self.wait_idle()
        self.assertEqual(run["exit_code"], 1)
        texts = [line["text"] for line in self.client.get("/api/log").json()["lines"]]
        self.assertIn("Interrupted by user!", texts)
        self.assertNotIn("sending SIGKILL", " ".join(texts))


WEEK = [1, 2, 3, 4, 5, 6, 7]
WEDNESDAY = datetime(2026, 12, 15, 20, 30, tzinfo=UTC)  # 04:30 on Wednesday 2026-12-16 in China (client type Official)


class WeekdaysApiTest(ApiTestCase):
    def runs(self) -> list[dict[str, Any]]:
        return [record["run"] for record in self.records() if "run" in record]

    def test_queue_weekdays_default_and_validation(self) -> None:
        doc = self.client.get("/api/queue").json()
        self.assertEqual({tuple(task["weekdays"]) for task in doc["tasks"]}, {tuple(WEEK)})
        tasks = doc["tasks"]
        tasks[0]["weekdays"] = [7, 1, 1]
        tasks[1]["weekdays"] = []
        del tasks[2]["weekdays"]
        saved = self.put("/api/queue", {"tasks": tasks, "rev": doc["rev"]}).json()
        self.assertEqual([task["weekdays"] for task in saved["tasks"][:3]], [[1, 7], [], WEEK])
        for value, field in (([0], "tasks.0.weekdays.0"), ([1, 8], "tasks.0.weekdays.1"), (["2"], "tasks.0.weekdays.0"), ([True], "tasks.0.weekdays.0"), ("1,2", "tasks.0.weekdays"), (None, "tasks.0.weekdays")):
            with self.subTest(value=value):
                response = self.put("/api/queue", {"tasks": [dict(tasks[0], weekdays=value)], "rev": saved["rev"]})
                self.assertEqual((response.status_code, response.json()["field"]), (400, field))
        self.assertEqual(self.client.get("/api/queue").json()["rev"], saved["rev"])

    def test_queue_run_skips_tasks_not_scheduled_today(self) -> None:
        self.client.app.state.controller.clock = lambda: WEDNESDAY
        doc = self.client.get("/api/queue").json()
        tasks = doc["tasks"]  # StartUp, Fight, Recruit, Infrast, Mall, Award, Roguelike (off), Reclamation (off)
        tasks[1]["weekdays"] = [6, 7]  # Fight and Infrast have a weekly schedule in the test catalog
        tasks[3]["name"] = "Base"
        tasks[3]["weekdays"] = []
        tasks[2]["name"] = "Hire"
        tasks[2]["weekdays"] = []  # Recruit has none: the stored days do not count
        tasks[6]["weekdays"] = [1]  # disabled: not mentioned
        self.put("/api/queue", {"tasks": tasks, "rev": doc["rev"]})
        config = self.client.get("/api/config").json()
        self.put("/api/config", {"config": {"post_action": "exit_game"}, "rev": config["rev"]})
        run = self.post("/api/run", {"kind": "queue"}).json()
        self.assertEqual(run["label"], "StartUp, Hire, Mall, Award")
        self.wait_idle()
        [rendered] = self.runs()
        self.assertEqual([task["type"] for task in rendered["tasks"]], ["StartUp", "Recruit", "Mall", "Award", "CloseDown"])
        self.assertFalse(any("weekdays" in task for task in rendered["tasks"]))
        texts = [line["text"] for line in self.client.get("/api/log").json()["lines"]]
        start = texts.index("run (queue): StartUp, Hire, Mall, Award, CloseDown")
        self.assertEqual(texts[start - 1], "not scheduled for Wednesday (game day 2026-12-16), skipped: Fight, Base")

    def test_nothing_scheduled_today(self) -> None:
        self.client.app.state.controller.clock = lambda: WEDNESDAY
        doc = self.client.get("/api/queue").json()
        # Only Fight and Infrast stay enabled, both at weekends only.
        tasks = [dict(task, weekdays=[6, 7], enabled=task["type"] in ("Fight", "Infrast")) for task in doc["tasks"]]
        doc = self.put("/api/queue", {"tasks": tasks, "rev": doc["rev"]}).json()
        config = self.client.get("/api/config").json()
        self.put("/api/config", {"config": {"post_action": "exit_game"}, "rev": config["rev"]})
        response = self.post("/api/run", {"kind": "queue"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": "no enabled task is scheduled for Wednesday (game day 2026-12-16); nothing was started", "field": "weekdays", "weekday": 3, "game_day": "2026-12-16"})
        self.assertEqual(self.client.get("/api/state").json()["run"]["state"], "idle")
        self.assertEqual(self.runs(), [])  # nothing started, not even the CloseDown of post_action
        # Running one task once and 牛杂 runs do not look at the days.
        run = self.post("/api/run", {"kind": "task", "id": tasks[1]["id"]})
        self.assertEqual((run.status_code, run.json()["label"]), (200, "Fight"))
        self.wait_idle()
        self.assertEqual(self.runs()[-1]["tasks"], [{"type": "Fight", "params": {"stage": "", "medicine": 0}}])
        self.assertEqual(self.post("/api/run", {"kind": "niuza", "value": "GreenTicket@Store@Begin"}).status_code, 200)
        self.wait_idle()
        self.assertEqual(len(self.runs()), 2)
        # No enabled task at all keeps its own message.
        doc = self.put("/api/queue", {"tasks": [dict(task, enabled=False) for task in tasks], "rev": doc["rev"]}).json()
        self.assertEqual(self.post("/api/run", {"kind": "queue"}).json(), {"error": "no task is enabled"})
        # Only a task without a weekly schedule, with no day ticked in its stored list: it runs.
        only = [dict(task, enabled=task["type"] == "Recruit", weekdays=[]) for task in tasks]
        self.put("/api/queue", {"tasks": only, "rev": doc["rev"]})
        run = self.post("/api/run", {"kind": "queue"})
        self.assertEqual((run.status_code, run.json()["label"]), (200, "Recruit"))
        self.wait_idle()
        self.assertEqual([task["type"] for task in self.runs()[-1]["tasks"]], ["Recruit", "CloseDown"])


class MissingMaaTest(ApiTestCase):
    def setUp(self) -> None:
        self.settings_overrides = {"maa_bin": "/nonexistent/maa"}
        super().setUp()

    def test_runs_refused_and_versions_explain(self) -> None:
        response = self.post("/api/run", {"kind": "queue"})
        self.assertEqual(response.status_code, 503)
        self.assertIn("maa-cli not found", response.json()["error"])
        self.assertEqual(self.client.get("/api/state").json()["run"]["state"], "idle")
        versions = self.client.get("/api/versions").json()
        self.assertEqual(versions["maa_cli"], "")
        self.assertTrue(versions["notes"])
        self.assertEqual(len(self.client.get("/api/catalog").json()["cli_types"]), 21, "maa-cli's 20 types and StockCraft (Depot and Custom known)")


if __name__ == "__main__":
    unittest.main()

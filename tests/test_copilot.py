"""抄作业 Copilot (maa_webui/copilot.py, DESIGN 7.3) against a fake prts.plus on a local port: the forms of code, a 作业,
a set, 保全派驻, 悖论模拟, the wrong kind, an unknown id, network errors, invalid and oversized answers, the task each
entry sends to maa-cli, the files and their pruning, and the old copilot tasks of a list, which run as before."""

from __future__ import annotations

import json
import os
import threading
import time
import unittest
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from support import TempDirMixin, free_port, make_resource, write_json

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui import __version__
from maa_webui.app import create_app
from maa_webui.copilot import MAX_FILES, MAX_JOBS, CopilotError, Copilots, check_content, jobs_of, kind_of, parse_code, referenced_ids, task_params
from maa_webui.resource import ResourceIndex
from maa_webui.settings import DEFAULT_COPILOT_URL, PACKAGE_DIR, Settings
from maa_webui.util import ValidationError

BASE = "http://127.0.0.1:3001"
WRITE = {"X-MAA-WebUI": "1"}


def job(stage: str, title: str = "", difficulty: int | None = None, **extra: Any) -> dict[str, Any]:
    """A 作业 as prts.plus keeps it (the shape of maa-cli's fixture 40051)."""
    content: dict[str, Any] = {
        "minimum_required": "v4.0.0",
        "stage_name": stage,
        "actions": [{"type": "SpeedUp"}, {"type": "Deploy", "name": "煌", "location": [8, 3], "direction": "Left"}],
        "doc": {"title": title, "details": "此作业全员专三\n原视频：https://example.invalid/v"},
        "groups": [],
        "opers": [{"name": "煌", "skill": 2, "skill_usage": 0}, {"name": "泥岩", "skill": 2}],
    }
    if difficulty is not None:
        content["difficulty"] = difficulty
    content.update(extra)
    return content


SSS = {"type": "SSS", "minimum_required": "v4.9.0", "stage_name": "多索雷斯在建地块", "doc": {"title": "保全 · 多索雷斯", "details": "说明"}, "buff": "自适应补给元件", "opers": [{"name": "棘刺", "skill": 3}], "tool_men": {"Pioneer": 2, "Medic": 1}, "stages": []}


def answer(number: int, content: Any) -> dict[str, Any]:
    return {"status_code": 200, "data": {"id": number, "type": "PRTS", "uploader": "someone", "views": 1, "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)}}


class FakePrts:
    """`/copilot/get/<id>` and `/set/get?id=<id>` on 127.0.0.1, answered from `jobs` and `sets`; `special` overrides one
    path with (status, body bytes). Every request's path and headers are kept."""

    def __init__(self) -> None:
        self.jobs: dict[int, Any] = {}
        self.sets: dict[int, dict[str, Any]] = {}
        self.special: dict[str, tuple[int, bytes]] = {}
        self.requests: list[tuple[str, dict[str, str]]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                fake.requests.append((self.path, {key.lower(): value for key, value in self.headers.items()}))
                url = urlparse(self.path)
                if self.path in fake.special:
                    status, body = fake.special[self.path]
                elif url.path.startswith("/copilot/get/") and int(url.path.rsplit("/", 1)[1]) in fake.jobs:
                    status, body = 200, json.dumps(fake.jobs[int(url.path.rsplit("/", 1)[1])], ensure_ascii=False).encode()
                elif url.path == "/set/get" and int(parse_qs(url.query)["id"][0]) in fake.sets:
                    number = int(parse_qs(url.query)["id"][0])
                    status, body = 200, json.dumps({"status_code": 200, "data": {"id": number, **fake.sets[number]}}, ensure_ascii=False).encode()
                else:
                    status, body = 404, b'{"status_code": 404, "message": "Not found"}'
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def add(self, number: int, content: Any) -> None:
        self.jobs[number] = answer(number, content)


def tile(root: Path, name: str, code: str, title: str, stage_id: str) -> None:
    write_json(root / "Arknights-Tile-Pos" / name, {"code": code, "name": title, "stageId": stage_id, "levelId": "x/y", "height": 1, "width": 1, "tiles": [], "view": []})


def make_copilot_resource(root: Path) -> Path:
    """The test resource plus Tile-Pos files of four stages (one with its tough variant) and 悖论模拟's operator."""
    make_resource(root)
    tile(root, "act35side_ex01#f#-activities-act35side-level_act35side_ex01.json", "AS-EX-1", "小偷与收款人", "act35side_ex01#f#")
    tile(root, "act35side_ex01-activities-act35side-level_act35side_ex01.json", "AS-EX-1", "小偷与收款人", "act35side_ex01")
    tile(root, "act35side_ex02-activities-act35side-level_act35side_ex02.json", "AS-EX-2", "第二关", "act35side_ex02")
    tile(root, "main_01-07-obt-main-level_main_01-07.json", "1-7", "暴君", "main_01-07")
    tile(root, "mem_absin_1-obt-memory-level_memory_absin_1.json", "mem_absin_1", "接力行动", "mem_absin_1")
    battle = json.loads((root / "battle_data.json").read_text(encoding="utf-8"))
    battle["chars"]["char_405_absin"] = {"name": "苦艾", "name_en": "Absinthe", "profession": "CASTER", "rarity": 5}
    write_json(root / "battle_data.json", battle)
    return root


class CodeTest(unittest.TestCase):
    def test_the_forms_the_gui_accepts(self) -> None:
        for text, expected in (
            ("prts://40051", ("job", 40051)),
            ("PRTS://40051", ("job", 40051)),
            ("maa://40051", ("job", 40051)),
            ("40051", ("job", 40051)),
            ("  prts://40051 \n", ("job", 40051)),
            ("prts://s23125", ("set", 23125)),
            ("maa://23125s", ("set", 23125)),
            ("MAA://23125S", ("set", 23125)),
            ("prts://S23125", ("set", 23125)),
            ("s23125", ("set", 23125)),
            ("S23125", ("set", 23125)),
            ("2147483647", ("job", 2147483647)),
        ):
            with self.subTest(text=text):
                self.assertEqual(parse_code(text), expected)
        for bad in ("", "prts://", "prts://s", "prts://x1", "prts://12345s", "s12345s", "12345s", "0", "prts://0", "2147483648", "../1", "1 2", "https://prts.plus/1", "prts://-5", "１２", None, 12, "1" * 201):
            with self.subTest(bad=bad), self.assertRaises(CopilotError) as caught:
                parse_code(bad)
            self.assertEqual((caught.exception.status, caught.exception.code), (400, "bad_code"))

    def test_what_looks_like_a_job(self) -> None:
        check_content(job("main_01-07"))
        check_content(SSS)  # 保全派驻 has stages instead of actions
        for bad in ([], {"actions": []}, {"stage_name": "", "actions": []}, {"stage_name": "x"}, {"stage_name": "x", "actions": {}}, {"stage_name": "x", "actions": [], "opers": {}}, {"stage_name": "x" * 201, "actions": []}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_content(bad)

    def test_kinds_as_the_gui_tells_them_apart(self) -> None:
        self.assertEqual(kind_of(SSS, None), "SSSCopilot")
        self.assertEqual(kind_of({**SSS, "TYPE": "SSS", "type": "x"}, None), "SSSCopilot")  # the key in any case, as the GUI reads it
        self.assertEqual(kind_of(job("mem_absin_1"), None), "ParadoxCopilot")
        self.assertEqual(kind_of(job("x"), {"code": "c", "stageId": "mem_x_1"}), "ParadoxCopilot")
        self.assertEqual(kind_of(job("act35side_ex01"), None), "Copilot")

    def test_the_url_setting(self) -> None:
        self.assertEqual(Settings.from_env({}).copilot_url, DEFAULT_COPILOT_URL)
        self.assertEqual(Settings.from_env({"MAA_WEBUI_COPILOT_URL": "http://127.0.0.1:6013/"}).copilot_url, "http://127.0.0.1:6013")
        self.assertEqual(Settings.from_env({"MAA_WEBUI_COPILOT_URL": "https://mirror.example/prts"}).copilot_url, "https://mirror.example/prts")
        for bad in ("ftp://prts.maa.plus", "prts.maa.plus", "https://x/?a=1", "https://x/#y", "https:// x", "file:///etc"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                Settings.from_env({"MAA_WEBUI_COPILOT_URL": bad})
        self.assertEqual(Settings().copilot_url, "")  # built in code (the tests): no address


class LoadTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.prts = FakePrts()
        self.addCleanup(self.prts.close)
        resource = make_copilot_resource(self.tmp / "resource")
        self.copilots = Copilots(self.tmp / "data" / "copilot", self.prts.url, lambda: [resource], ResourceIndex(lambda: [resource]).paradox_names_sync)

    async def refused(self, task_type: str, code: str) -> CopilotError:
        with self.assertRaises(CopilotError) as caught:
            await self.copilots.load(task_type, code)
        return caught.exception

    async def test_one_job(self) -> None:
        self.prts.add(40051, job("act35side_ex01", "太阳甩在身后 - AS-EX-1", difficulty=3))
        result = await self.copilots.load("Copilot", "prts://40051")
        self.assertEqual((result["kind"], result["jobs"], result["set"], result["skipped"]), ("job", [{"id": 40051, "raid": False}], None, []))
        item = result["items"]["40051"]
        self.assertEqual((item["kind"], item["title"], item["difficulty"]), ("Copilot", "太阳甩在身后 - AS-EX-1", 3))
        # The stage's own file, not the tough variant's, as maa-cli's copilot finds it.
        self.assertEqual(item["stage"], {"name": "act35side_ex01", "code": "AS-EX-1", "title": "小偷与收款人", "known": True})
        self.assertEqual(item["opers"], [{"name": "煌", "skill": 2}, {"name": "泥岩", "skill": 2}])
        stored = json.loads((self.tmp / "data" / "copilot" / "40051.json").read_text(encoding="utf-8"))
        self.assertEqual(stored["stage_name"], "act35side_ex01")
        path, headers = self.prts.requests[0]
        self.assertEqual((path, headers["user-agent"]), ("/copilot/get/40051", f"maa-webui/{__version__}"))
        # A raid-only 作业 comes with 突袭 ticked.
        self.prts.add(2, job("act35side_ex02", difficulty=2))
        self.assertEqual((await self.copilots.load("Copilot", "2"))["jobs"], [{"id": 2, "raid": True}])

    async def test_a_set_as_the_gui_adds_it(self) -> None:
        self.prts.add(1, job("act35side_ex01", "一", difficulty=3))
        self.prts.add(2, job("act35side_ex02", "二", difficulty=1))
        self.prts.add(3, job("main_01-07", "三"))
        self.prts.sets[23125] = {"name": "【太阳甩在身后】AS-EX-1至AS-EX-8挂机流", "description": "此作业全员专三", "copilot_ids": [1, 2, 404, 3, 2]}
        result = await self.copilots.load("Copilot", "prts://s23125")
        # One row per difficulty of each 作业 (normal and 突袭 for 3), in the set's order; a deleted member is skipped.
        self.assertEqual(result["jobs"], [{"id": 1, "raid": False}, {"id": 1, "raid": True}, {"id": 2, "raid": False}, {"id": 3, "raid": False}])
        self.assertEqual(result["set"], {"id": 23125, "name": "【太阳甩在身后】AS-EX-1至AS-EX-8挂机流", "description": "此作业全员专三"})
        self.assertEqual(result["skipped"], [404])
        self.assertEqual(sorted(result["items"]), ["1", "2", "3"])
        self.assertEqual(sorted(path.name for path in (self.tmp / "data" / "copilot").iterdir()), ["1.json", "2.json", "3.json"])

    async def test_sss_and_paradox(self) -> None:
        self.prts.add(5, SSS)
        result = await self.copilots.load("SSSCopilot", "prts://5")
        self.assertEqual(result["jobs"], [{"id": 5}])
        sss = result["items"]["5"]
        self.assertEqual((sss["kind"], sss["stage"]["known"], sss["sss"]["buff"], sss["sss"]["tool_men"]), ("SSSCopilot", False, "自适应补给元件", [{"role": "Pioneer", "count": 2}, {"role": "Medic", "count": 1}]))
        self.assertEqual((await self.refused("SSSCopilot", "s9")).code, "set_not_supported")
        self.prts.add(6, job("mem_absin_1", "苦艾"))
        self.prts.add(7, job("mem_absin_1", "苦艾 2"))
        paradox = await self.copilots.load("ParadoxCopilot", "6")
        self.assertEqual((paradox["jobs"], paradox["items"]["6"]["operator"]), ([{"id": 6}], {"zh": "苦艾", "en": "Absinthe"}))
        self.prts.sets[8] = {"name": "悖论", "description": "", "copilot_ids": [6, 7]}
        self.assertEqual((await self.copilots.load("ParadoxCopilot", "s8"))["jobs"], [{"id": 6}, {"id": 7}])

    async def test_the_wrong_kind_names_the_right_entry(self) -> None:
        self.prts.add(5, SSS)
        self.prts.add(6, job("mem_absin_1"))
        self.prts.add(1, job("act35side_ex01"))
        for task_type, code, right in (("Copilot", "5", "SSSCopilot"), ("Copilot", "6", "ParadoxCopilot"), ("SSSCopilot", "1", "Copilot"), ("ParadoxCopilot", "1", "Copilot")):
            with self.subTest(task_type=task_type, code=code):
                error = await self.refused(task_type, code)
                self.assertEqual((error.status, error.code, error.values["entry"]), (400, "wrong_kind", right))
                self.assertIn(right, error.message)
        self.prts.sets[9] = {"name": "混合", "description": "", "copilot_ids": [1, 6]}
        self.assertEqual((await self.refused("Copilot", "s9")).code, "mixed_set")
        self.assertFalse((self.tmp / "data" / "copilot").exists(), "nothing refused is kept")

    async def test_unknown_ids(self) -> None:
        error = await self.refused("Copilot", "prts://99")
        self.assertEqual((error.status, error.code, error.values), (404, "not_found", {"id": 99, "set": False}))
        self.prts.special["/copilot/get/98"] = (200, b'{"status_code": 404, "message": "Task not found"}')
        self.assertEqual((await self.refused("Copilot", "98")).code, "not_found")
        error = await self.refused("Copilot", "s97")
        self.assertEqual((error.code, error.values["set"]), ("not_found", True))
        self.prts.sets[96] = {"name": "空", "description": "", "copilot_ids": []}
        self.assertEqual((await self.refused("Copilot", "s96")).code, "empty_set")
        self.prts.sets[95] = {"name": "删光", "description": "", "copilot_ids": [91, 92]}
        self.assertEqual((await self.refused("Copilot", "s95")).code, "not_found")

    async def test_network_errors(self) -> None:
        dead = Copilots(self.tmp / "dead", f"http://127.0.0.1:{free_port()}", lambda: [], dict)
        with self.assertRaises(CopilotError) as caught:
            await dead.load("Copilot", "1")
        self.assertEqual((caught.exception.status, caught.exception.code), (502, "network"))
        none = Copilots(self.tmp / "none", "", lambda: [], dict)
        with self.assertRaises(CopilotError) as caught:
            await none.load("Copilot", "1")
        self.assertEqual(caught.exception.code, "not_configured")

    async def test_invalid_and_oversized_answers(self) -> None:
        cases = {
            "/copilot/get/1": (200, b"not json"),
            "/copilot/get/2": (500, b"oops"),
            "/copilot/get/3": (200, b'{"status_code": 500, "data": null}'),
            "/copilot/get/4": (200, json.dumps({"status_code": 200, "data": {"content": "{not json"}}).encode()),
            "/copilot/get/5": (200, json.dumps({"status_code": 200, "data": {"content": json.dumps({"stage_name": "x"})}}).encode()),
            "/copilot/get/6": (200, json.dumps({"status_code": 200, "data": {"content": "[1, 2]"}}).encode()),
            "/copilot/get/7": (200, json.dumps({"status_code": 200, "data": {"content": '{"stage_name": "x", "actions": [], "n": NaN}'}}).encode()),
            "/copilot/get/8": (200, json.dumps({"status_code": 200, "data": {"content": 12}}).encode()),
            "/copilot/get/9": (200, b"[" * 100000),
            "/copilot/get/10": (200, json.dumps(answer(10, job("main_01-07", "x" * (3 * 1024 * 1024)))).encode()),
            "/copilot/get/11": (301, b""),
            "/set/get?id=12": (200, json.dumps({"status_code": 200, "data": {"name": "x", "copilot_ids": ["1"]}}).encode()),
            "/set/get?id=13": (200, json.dumps({"status_code": 200, "data": {"name": "x", "copilot_ids": [True]}}).encode()),
        }
        self.prts.special.update(cases)
        for path in cases:
            code = f"s{path.rsplit('=', 1)[1]}" if "set" in path else path.rsplit("/", 1)[1]
            with self.subTest(path=path):
                error = await self.refused("Copilot", code)
                self.assertEqual((error.status, error.code), (502, "invalid"))
        self.assertIn("larger than 2 MiB", (await self.refused("Copilot", "10")).message)

    async def test_too_many(self) -> None:
        self.prts.sets[1] = {"name": "大", "description": "", "copilot_ids": list(range(1, MAX_JOBS + 2))}
        error = await self.refused("Copilot", "s1")
        self.assertEqual((error.code, error.values), ("too_many", {"count": MAX_JOBS + 1, "max": MAX_JOBS}))
        self.assertEqual(len(self.prts.requests), 1, "nothing more is asked")

    async def test_summary_texts_are_bounded(self) -> None:
        long = job("main_01-07", "标题" * 200, details="x", opers=[{"name": f"干员{index}" * 10, "skill": 9} for index in range(40)])
        long["doc"]["details"] = "说明\r\n" * 1000
        self.prts.add(1, long)
        item = (await self.copilots.load("Copilot", "1"))["items"]["1"]
        self.assertLessEqual(len(item["title"]), 120)
        self.assertLessEqual(len(item["details"]), 600)
        self.assertNotIn("\r", item["details"])
        self.assertEqual(len(item["opers"]), 24)
        self.assertTrue(all(len(oper["name"]) <= 40 and oper["skill"] is None for oper in item["opers"]))

    async def test_pruning(self) -> None:
        folder = self.tmp / "data" / "copilot"
        folder.mkdir(parents=True)
        old = time.time() - 7200
        for number in range(1, MAX_FILES + 11):
            path = folder / f"{number}.json"
            path.write_text("{}", encoding="utf-8")
            os.utime(path, (old, old))
        (folder / "notes.txt").write_text("x", encoding="utf-8")
        (folder / f"{MAX_FILES + 50}.json").write_text("{}", encoding="utf-8")  # new: no option names it yet
        keep = referenced_ids({"Copilot": {"jobs": [{"id": 3}, {"id": 4, "raid": True}]}, "SSSCopilot": {"jobs": "x"}, "Other": []}, [{"params": {"filename": str(folder / "7.json")}}])
        self.assertEqual(keep, {3, 4, 7})
        removed = self.copilots.prune(keep)
        left = {path.name for path in folder.iterdir()}
        self.assertEqual(removed, MAX_FILES + 10 - 3)
        self.assertEqual(left, {"3.json", "4.json", "7.json", "notes.txt", f"{MAX_FILES + 50}.json"})
        self.assertEqual(self.copilots.prune(set()), 0, "below the limit nothing is removed")


class TaskTest(unittest.TestCase):
    FIELDS = json.loads((PACKAGE_DIR / "catalog" / "minigames.json").read_text(encoding="utf-8"))["entries"]

    def fields(self, value: str) -> list[dict[str, Any]]:
        return next(entry["fields"] for entry in self.FIELDS if entry["value"] == value)

    def test_rows(self) -> None:
        self.assertEqual(jobs_of({"jobs": [{"id": 1}, {"id": 2, "raid": True}]}, "Copilot"), [{"id": 1, "raid": False}, {"id": 2, "raid": True}])
        self.assertEqual(jobs_of({"jobs": [{"id": 2, "raid": True}]}, "ParadoxCopilot"), [{"id": 2, "raid": False}])
        for options in ({}, {"jobs": []}, {"jobs": None}, {"jobs": "1"}, {"jobs": [{"id": "1"}]}, {"jobs": [{"id": 0}]}, {"jobs": [{"id": 1, "raid": 1}]}, {"jobs": [{"id": 1, "path": "/etc/passwd"}]}, {"jobs": [{"id": 1}] * (MAX_JOBS + 1)}):
            with self.subTest(options=options), self.assertRaises(ValidationError):
                jobs_of(options, "Copilot")
        with self.assertRaises(ValidationError):
            jobs_of({"jobs": [{"id": 1}, {"id": 2}]}, "SSSCopilot")

    def test_params_of_each_entry(self) -> None:
        files = {1: Path("/d/copilot/1.json"), 2: Path("/d/copilot/2.json")}
        single = task_params("Copilot", {"jobs": [{"id": 1, "raid": False}], "formation": True, "user_additional": [{"name": "能天使", "skill": 3}]}, self.fields("Copilot"), files)
        self.assertEqual(single, {"loop_times": 1, "use_sanity_potion": False, "formation": True, "formation_index": 0, "support_unit_usage": 0, "add_trust": False, "ignore_requirements": False, "user_additional": [{"name": "能天使", "skill": 3}], "filename": "/d/copilot/1.json"})
        # 突袭 on one 作业, or several: MaaCore's list, without loop_times; the formation options hidden by show_if stay out.
        raid = task_params("Copilot", {"jobs": [{"id": 1, "raid": True}], "loop_times": 3}, self.fields("Copilot"), files)
        self.assertEqual(raid, {"use_sanity_potion": False, "formation": False, "copilot_list": [{"id": 0, "filename": "/d/copilot/1.json", "is_raid": True}]})
        listed = task_params("Copilot", {"jobs": [{"id": 1}, {"id": 1, "raid": True}, {"id": 2}], "formation": True, "support_unit_usage": 2, "support_unit_name": "艾雅法拉"}, self.fields("Copilot"), files)
        self.assertEqual(listed["copilot_list"], [{"id": 0, "filename": "/d/copilot/1.json", "is_raid": False}, {"id": 1, "filename": "/d/copilot/1.json", "is_raid": True}, {"id": 2, "filename": "/d/copilot/2.json", "is_raid": False}])
        self.assertEqual((listed["support_unit_usage"], listed["support_unit_name"], "loop_times" in listed, "filename" in listed), (2, "艾雅法拉", False, False))
        self.assertEqual(task_params("SSSCopilot", {"jobs": [{"id": 2}], "loop_times": 4}, self.fields("SSSCopilot"), files), {"loop_times": 4, "filename": "/d/copilot/2.json"})
        self.assertEqual(task_params("ParadoxCopilot", {"jobs": [{"id": 1}]}, [], files), {"filename": "/d/copilot/1.json"})
        self.assertEqual(task_params("ParadoxCopilot", {"jobs": [{"id": 2}, {"id": 1}]}, [], files), {"list": [{"id": 0, "filename": "/d/copilot/2.json"}, {"id": 1, "filename": "/d/copilot/1.json"}]})


class ApiTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.prts = FakePrts()
        self.addCleanup(self.prts.close)
        self.settings = self.make_settings(catalog_dir=PACKAGE_DIR / "catalog", resource_dir=make_copilot_resource(self.tmp / "resource"), copilot_url=self.prts.url)
        self.client = TestClient(create_app(self.settings), base_url=BASE)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def post(self, path: str, body: Any) -> Any:
        return self.client.post(path, json=body, headers=WRITE)

    def wait_idle(self) -> dict[str, Any]:
        deadline = time.monotonic() + 10
        while (run := self.client.get("/api/state").json()["run"])["state"] != "idle":
            if time.monotonic() > deadline:
                self.fail(f"run did not finish: {run}")
            time.sleep(0.05)
        return run

    def run_entry(self, value: str, options: dict[str, Any]) -> dict[str, Any]:
        response = self.post("/api/run", {"kind": "niuza", "value": value, "options": options})
        self.assertEqual(response.status_code, 200, response.text)
        self.wait_idle()
        return self.records()[-1]["run"]["tasks"]

    def test_the_entries_of_the_new_section(self) -> None:
        listing = self.client.get("/api/niuza").json()["entries"]
        ours = [entry for entry in listing if entry["category"] == "copilot"]
        self.assertEqual([(entry["value"], entry["build"], entry["task_type"], entry["usable"], entry["page"]) for entry in ours], [("Copilot", "copilot", "Copilot", True, "battle"), ("SSSCopilot", "copilot", "SSSCopilot", True, "battle"), ("ParadoxCopilot", "copilot", "ParadoxCopilot", True, "battle")])
        catalog = self.client.get("/api/catalog").json()
        self.assertIn({"key": "copilot", "page": "battle", "label": {"zh": "作业", "en": "Jobs"}}, catalog["minigames"]["categories"])
        self.assertNotIn("Copilot", [name for name in catalog["order"] if catalog["tasks"][name]["addable"]])

    def test_load_and_run_one_job(self) -> None:
        self.prts.add(40051, job("act35side_ex01", "AS-EX-1", difficulty=3))
        response = self.post("/api/copilot/load", {"entry": "Copilot", "code": "prts://40051"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["jobs"], [{"id": 40051, "raid": False}])
        summary = self.client.get("/api/copilot/summary?ids=40051,7").json()["items"]
        self.assertEqual((summary["40051"]["stage"]["code"], summary["7"]), ("AS-EX-1", None))
        tasks = self.run_entry("Copilot", {"jobs": [{"id": 40051, "raid": False}], "loop_times": 2})
        path = str((self.tmp / "data" / "copilot" / "40051.json").absolute())
        self.assertEqual(tasks, [{"type": "Copilot", "params": {"loop_times": 2, "use_sanity_potion": False, "formation": False, "filename": path}}])
        stored = self.client.get("/api/config").json()["config"]["niuza"]
        # The entry is selected on its own page (自动战斗); 牛杂 keeps its selection.
        self.assertEqual((stored["selected_battle"], stored["selected"], stored["options"]["Copilot"]["jobs"]), ("Copilot", "SS@Store@Begin", [{"id": 40051, "raid": False}]))

    def test_run_a_list_with_raid(self) -> None:
        self.prts.add(1, job("act35side_ex01", difficulty=3))
        self.prts.add(2, job("act35side_ex02"))
        self.prts.sets[3] = {"name": "集", "description": "", "copilot_ids": [1, 2]}
        rows = self.post("/api/copilot/load", {"entry": "Copilot", "code": "prts://s3"}).json()["jobs"]
        tasks = self.run_entry("Copilot", {"jobs": rows, "formation": True, "add_trust": True})
        folder = (self.tmp / "data" / "copilot").absolute()
        self.assertEqual(
            tasks,
            [
                {
                    "type": "Copilot",
                    "params": {
                        "use_sanity_potion": False,
                        "formation": True,
                        "formation_index": 0,
                        "support_unit_usage": 0,
                        "add_trust": True,
                        "ignore_requirements": False,
                        "copilot_list": [{"id": 0, "filename": str(folder / "1.json"), "is_raid": False}, {"id": 1, "filename": str(folder / "1.json"), "is_raid": True}, {"id": 2, "filename": str(folder / "2.json"), "is_raid": False}],
                    },
                }
            ],
        )

    def test_run_sss_and_paradox(self) -> None:
        self.prts.add(5, SSS)
        self.prts.add(6, job("mem_absin_1"))
        self.prts.add(7, job("mem_absin_1"))
        folder = (self.tmp / "data" / "copilot").absolute()
        self.post("/api/copilot/load", {"entry": "SSSCopilot", "code": "5"})
        self.assertEqual(self.run_entry("SSSCopilot", {"jobs": [{"id": 5}], "loop_times": 3}), [{"type": "SSSCopilot", "params": {"loop_times": 3, "filename": str(folder / "5.json")}}])
        self.post("/api/copilot/load", {"entry": "ParadoxCopilot", "code": "6"})
        self.assertEqual(self.run_entry("ParadoxCopilot", {"jobs": [{"id": 6}]}), [{"type": "ParadoxCopilot", "params": {"filename": str(folder / "6.json")}}])
        self.assertEqual(self.run_entry("ParadoxCopilot", {"jobs": [{"id": 6}, {"id": 7}]}), [{"type": "ParadoxCopilot", "params": {"list": [{"id": 0, "filename": str(folder / "6.json")}, {"id": 1, "filename": str(folder / "7.json")}]}}])

    def test_a_missing_file_is_downloaded_again_at_the_start(self) -> None:
        self.prts.add(9, job("main_01-07"))
        tasks = self.run_entry("Copilot", {"jobs": [{"id": 9}]})
        self.assertTrue((self.tmp / "data" / "copilot" / "9.json").is_file())
        self.assertEqual(tasks[0]["params"]["filename"], str((self.tmp / "data" / "copilot" / "9.json").absolute()))
        # Gone from prts.plus too: the run is refused, naming the 作业.
        response = self.post("/api/run", {"kind": "niuza", "value": "Copilot", "options": {"jobs": [{"id": 77}]}})
        body = response.json()
        self.assertEqual((response.status_code, body["field"], body["code"], body["vars"]["id"]), (404, "options.jobs", "not_found", 77))
        # A file of another kind (put there by hand) is refused as well.
        write_json(self.tmp / "data" / "copilot" / "78.json", SSS)
        body = self.post("/api/run", {"kind": "niuza", "value": "Copilot", "options": {"jobs": [{"id": 78}]}}).json()
        self.assertEqual((body["code"], body["vars"]["entry"]), ("wrong_kind", "SSSCopilot"))
        self.assertEqual(self.client.get("/api/state").json()["run"]["state"], "idle")

    def test_start_without_a_job_is_refused(self) -> None:
        for options in ({}, {"jobs": []}, {"jobs": [{"id": "../x"}]}):
            with self.subTest(options=options):
                response = self.post("/api/run", {"kind": "niuza", "value": "Copilot", "options": options})
                self.assertEqual((response.status_code, response.json()["field"].split(".")[:2]), (400, ["options", "jobs"]))

    def test_errors_of_the_load_route(self) -> None:
        self.prts.add(5, SSS)
        cases = [
            ({"entry": "Copilot", "code": "abc"}, 400, "bad_code"),
            ({"entry": "Copilot", "code": "5"}, 400, "wrong_kind"),
            ({"entry": "Copilot", "code": "404"}, 404, "not_found"),
        ]
        for body, status, code in cases:
            with self.subTest(body=body):
                response = self.post("/api/copilot/load", body)
                self.assertEqual((response.status_code, response.json()["code"]), (status, code))
        for body, field in (({"entry": "Fight", "code": "1"}, "entry"), ({"entry": "Copilot", "code": "1", "path": "/x"}, "path"), ({"code": "1"}, "entry")):
            with self.subTest(body=body):
                response = self.post("/api/copilot/load", body)
                self.assertEqual((response.status_code, response.json()["field"]), (400, field))
        for query in ("", "?ids=", "?ids=a", "?ids=0", "?ids=1,../2", "?ids=" + ",".join(["1"] * 51), "?ids=99999999999"):
            with self.subTest(query=query):
                self.assertEqual(self.client.get(f"/api/copilot/summary{query}").status_code, 400)

    def test_the_write_guards_apply(self) -> None:
        self.assertEqual(self.client.post("/api/copilot/load", json={"entry": "Copilot", "code": "1"}).status_code, 403)
        response = self.client.post("/api/copilot/load", content=b'{"entry": "Copilot", "code": "1"}', headers={**WRITE, "Content-Type": "text/plain"})
        self.assertEqual(response.status_code, 415)
        self.assertEqual(self.client.post("/api/copilot/load", json={"entry": "Copilot", "code": "1"}, headers={**WRITE, "Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(self.prts.requests, [])

    def test_old_copilot_tasks_of_a_list_run_as_before(self) -> None:
        # A list that still holds the old task types (an older installation, an imported task file): sent as stored.
        tasks = [
            {"type": "Copilot", "params": {"filename": "/srv/jobs/a.json", "loop_times": 2, "formation": True, "user_additional": [{"name": "能天使", "skill": 3}], "copilot_list": None}},
            {"type": "Copilot", "params": {"copilot_list": [{"filename": "a.json", "is_raid": True}], "formation": False, "user_additional": [{"name": "x"}]}},
            {"type": "SSSCopilot", "params": {"filename": "sss/plan.json", "loop_times": 1}},
            {"type": "ParadoxCopilot", "params": {"list": ["/p/a.json", {"id": 1, "filename": "/p/b.json"}], "filename": ""}},
        ]
        imported = self.post("/api/queue/import", {"text": json.dumps({"tasks": tasks}), "mode": "replace"}).json()
        self.assertEqual(self.post("/api/run", {"kind": "queue"}).status_code, 200)
        self.wait_idle()
        sent = self.records()[-1]["run"]["tasks"]
        self.assertEqual(
            sent,
            [
                {"type": "Copilot", "params": {"filename": "/srv/jobs/a.json", "loop_times": 2, "formation": True, "user_additional": [{"name": "能天使", "skill": 3}]}},
                {"type": "Copilot", "params": {"copilot_list": [{"filename": "a.json", "is_raid": True}], "formation": False}},
                {"type": "SSSCopilot", "params": {"filename": "sss/plan.json", "loop_times": 1}},
                {"type": "ParadoxCopilot", "params": {"list": ["/p/a.json", {"id": 1, "filename": "/p/b.json"}]}},
            ],
        )
        self.assertEqual([task["type"] for task in imported["tasks"]], ["Copilot", "Copilot", "SSSCopilot", "ParadoxCopilot"])

    def test_timers_never_start_an_entry(self) -> None:
        # Timers start the task list only (DESIGN 10): the scheduler holds no reference to 牛杂.
        scheduler = self.client.app.state.controller.scheduler
        self.assertIs(scheduler.start_queue.__func__, type(self.client.app.state.controller).start_queue)


if __name__ == "__main__":
    unittest.main()

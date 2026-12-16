"""Stage drops from the game's stage table (maa_webui/stagedrops.py, DESIGN 6.4): the extract's rules, the child process
against a local HTTP server, the second source, the back-off and the lock shared through the folder, the extract kept
on failure, and the stage suggestions that MAA's data still decides."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import gzip
import json
import os
import threading
import time
import unittest
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from support import TempDirMixin, write_json

from maa_webui.catalog import load_catalog
from maa_webui.controller import Controller
from maa_webui.runner import event_stream
from maa_webui.settings import DEFAULT_STAGE_TABLE_URLS, PACKAGE_DIR, Settings
from maa_webui.stagedrops import ATTEMPT_NAME, EXTRACT_NAME, LOCK_NAME, StageDrops, extract_drops, read_extract
from maa_webui.stages import DropData, stage_options, table_gaps


def reward(item: str, drop_type: Any = "NORMAL", kind: str = "MATERIAL") -> dict[str, Any]:
    return {"occPercent": "ALWAYS", "type": kind, "id": item, "dropType": drop_type}


def stage(code: Any, *rewards: dict[str, Any]) -> dict[str, Any]:
    return {"code": code, "apCost": 12, "stageDropInfo": {"displayRewards": [], "displayDetailRewards": list(rewards)}}


# A trimmed stage table: the UR rerun, a main stage with its story-mode copy and tough variant, a code of two events.
TABLE = {
    "stages": {
        "act47side_05": stage("UR-5", reward("act47side_token", kind="ACTIVITY_ITEM"), reward("30012"), reward("30022"), reward("4002", "COMPLETE", "DIAMOND")),
        "act47side_05#f#": stage("UR-5", reward("30013")),
        "act47side_03": stage("UR-3", reward("30022"), reward("30052"), reward("31013", "ADDITIONAL")),
        "act47side_08": stage("UR-8", reward("31093")),
        "act47side_04": stage("UR-4", reward("act47side_token", kind="ACTIVITY_ITEM")),
        "act47side_st01": stage("UR-ST-1"),
        "main_01-07": stage("1-7", reward("30012")),
        "easy_01-07": stage("1-7"),
        "act18d3_01": stage("SV-1", reward("30011"), reward("30021")),
        "act10d5_01": stage("SV-1", reward("30021")),
    },
    "mapThemes": {},
}
WANTED = ["UR-3", "UR-5"]


def numeric(table: dict[str, Any]) -> dict[str, Any]:
    """The table as the first source writes it: enums as numbers (NORMAL 2, ADDITIONAL 4, COMPLETE 8)."""
    numbers = {"NORMAL": 2, "ADDITIONAL": 4, "COMPLETE": 8}
    text = json.dumps(table)
    for name, number in numbers.items():
        text = text.replace(f'"dropType": "{name}"', f'"dropType": {number}')
    return json.loads(text)


class TableServer:
    """A local HTTP server: `routes` maps a path to (status, body, extra headers, delay before the body). Every
    request's path is recorded."""

    def __init__(self) -> None:
        self.routes: dict[str, tuple[int, bytes, dict[str, str], float]] = {}
        self.requests: list[str] = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                server.requests.append(self.path)
                status, body, headers, delay = server.routes.get(self.path, (404, b"not found", {}, 0.0))
                self.send_response(status)
                for key, value in {"Content-Length": str(len(body)), **headers}.items():
                    self.send_header(key, value)
                self.end_headers()
                with contextlib.suppress(OSError):
                    if delay:
                        self.wfile.write(body[:10])
                        self.wfile.flush()
                        time.sleep(delay)
                    self.wfile.write(body[10:] if delay else body)

            def log_message(self, *args: Any) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}{path}"

    def serve(self, path: str, table: Any, gzipped: bool = True, delay: float = 0.0, status: int = 200) -> str:
        body = json.dumps(table).encode() if not isinstance(table, bytes) else table
        headers = {"Content-Encoding": "gzip"} if gzipped else {}
        self.routes[path] = (status, gzip.compress(body) if gzipped else body, headers, delay)
        return self.url(path)

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class ExtractTest(unittest.TestCase):
    def test_rules(self) -> None:
        drops = extract_drops(TABLE)
        # MATERIAL and NORMAL only, in the table's order; tough variants skipped.
        self.assertEqual((drops["UR-5"], drops["UR-3"], drops["UR-8"]), (["30012", "30022"], ["30022", "30052"], ["31093"]))
        self.assertEqual(drops["1-7"], ["30012"])  # the story-mode copy without a drop is left aside
        self.assertEqual(drops["SV-1"], [])  # two events name different items: no clear winner
        self.assertEqual((drops["UR-ST-1"], drops["UR-4"]), ([], []))  # listed without a drop: known, nothing to fetch for it
        self.assertEqual(extract_drops(numeric(TABLE)), drops)  # the first source's numbers mean the same

    def test_repeats_that_agree(self) -> None:
        table = {"stages": {"a": stage("X-1", reward("1"), reward("2")), "b": stage("X-1", reward("2"), reward("1")), "c": stage("X-1")}}
        self.assertEqual(extract_drops(table), {"X-1": ["1", "2"]})

    def test_malformed(self) -> None:
        for doc in (None, [], "x", {}, {"stages": []}, {"stages": {"a": stage("X-1")}}, {"stages": {"a": "x", "b": stage(None, reward("1")), "c": stage("<b>", reward("1")), "d": stage("X" * 40, reward("1"))}}):
            with self.subTest(doc=doc), self.assertRaises(ValueError):
                extract_drops(doc)
        odd = [reward("bad id"), reward("1" * 65), reward(7), reward("2", True), reward("3", 2.0), reward("4", "normal"), "x", None, {"type": "MATERIAL", "dropType": "NORMAL"}, reward("5"), reward("5")]
        table = {"stages": {"a": stage("X-1", *odd), "b": {"code": "X-2", "stageDropInfo": {"displayDetailRewards": "x"}}, "c": {"code": "X-3", "stageDropInfo": None}, "d": {"code": "X-4"}, 7: stage("X-5", reward("6"))}}
        self.assertEqual(extract_drops(table), {"X-1": ["5"], "X-2": [], "X-3": [], "X-4": []})


class StoredExtractTest(TempDirMixin, unittest.TestCase):
    def test_checked_when_read(self) -> None:
        path = self.make_tmp() / EXTRACT_NAME
        self.assertIsNone(read_extract(path))
        good = {"version": 1, "checked_at": "2026-12-16T00:00:00Z", "url": "u", "drops": {"UR-5": ["30012"], "UR-ST-1": []}}
        write_json(path, good)
        self.assertEqual(read_extract(path), good["drops"])
        for bad in ({**good, "version": 2}, {**good, "drops": []}, {**good, "drops": {"UR 5": []}}, {**good, "drops": {"UR-5": ["a b"]}}, {**good, "drops": {"UR-5": "30012"}}, [1]):
            with self.subTest(bad=bad):
                write_json(path, bad)
                self.assertIsNone(read_extract(path))
        path.write_text("{", encoding="utf-8")
        self.assertIsNone(read_extract(path))


class SettingsTest(unittest.TestCase):
    def test_from_env(self) -> None:
        settings = Settings.from_env({"HOME": "/home/someone"})
        self.assertEqual((settings.stage_table_urls, settings.shared_cache), (DEFAULT_STAGE_TABLE_URLS, Path("/home/someone/.cache/maa-webui")))
        self.assertEqual(Settings.from_env({"HOME": "/h", "XDG_CACHE_HOME": "/c"}).shared_cache, Path("/c/maa-webui"))
        self.assertEqual(Settings.from_env({"HOME": "/h", "XDG_CACHE_HOME": "rel"}).shared_cache, Path("/h/.cache/maa-webui"))
        self.assertEqual(Settings.from_env({"MAA_WEBUI_SHARED_CACHE": "/s"}).shared_cache, Path("/s"))
        self.assertEqual(Settings.from_env({"MAA_WEBUI_STAGE_TABLE_URLS": ""}).stage_table_urls, ())
        self.assertEqual(Settings.from_env({"MAA_WEBUI_STAGE_TABLE_URLS": " http://a/x , ,https://b/y"}).stage_table_urls, ("http://a/x", "https://b/y"))
        with self.assertRaises(SystemExit):
            Settings.from_env({"MAA_WEBUI_STAGE_TABLE_URLS": "file:///etc/passwd"})
        # Built in code, as the tests do: nothing to fetch and no folder outside the test's own.
        self.assertEqual((Settings().stage_table_urls, Settings().shared_cache), ((), None))


class FetchTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.server = TableServer()
        self.addCleanup(self.server.close)
        self.folder = self.tmp / "shared"
        self.now = time.time()
        self.notified = 0

    def drops(self, *urls: str, timeout: float = 20.0, max_bytes: int = 1 << 20) -> StageDrops:
        def notify() -> None:
            self.notified += 1

        return StageDrops(urls, self.folder, on_new=notify, timeout=timeout, max_bytes=max_bytes, clock=lambda: self.now)

    async def attempt(self, source: StageDrops, wanted: list[str] = WANTED) -> None:
        with self.assertLogs("maa_webui.stagedrops", "INFO") as logs:
            source.want(wanted)
            await asyncio.wait_for(source.wait(), 30)
        self.logs = logs.output

    def attempt_record(self) -> dict[str, Any]:
        return json.loads((self.folder / ATTEMPT_NAME).read_text(encoding="utf-8"))

    async def test_child_process_fetches_and_shares_the_extract(self) -> None:
        source = self.drops(self.server.serve("/a.json", numeric(TABLE)), self.server.serve("/b.json", TABLE))
        self.assertEqual(source.table(), {})
        await self.attempt(source)
        self.assertEqual(self.server.requests, ["/a.json"])  # the first source had them: the second is not asked
        self.assertEqual(source.table(), extract_drops(TABLE))
        self.assertEqual(self.notified, 1)
        self.assertEqual(len(self.logs), 1)
        self.assertIn("INFO:maa_webui.stagedrops:stage drops: 7 stages (4 with a drop) from http://127.0.0.1:", self.logs[0])
        stored = json.loads((self.folder / EXTRACT_NAME).read_text(encoding="utf-8"))
        self.assertEqual((stored["version"], stored["url"], set(stored)), (1, self.server.url("/a.json"), {"version", "checked_at", "url", "drops"}))
        self.assertEqual(self.attempt_record()["ok"], True)
        # Another instance on the same folder reads it; codes that the extract has are never fetched (the check under the lock).
        other = self.drops(self.server.url("/a.json"))
        self.assertEqual(other.table()["UR-5"], ["30012", "30022"])
        other.want(WANTED)
        await other.wait()
        self.assertEqual(self.server.requests, ["/a.json"])

    async def test_second_source(self) -> None:
        lacking = {"stages": {key: value for key, value in TABLE["stages"].items() if not value["code"].startswith("UR-")}}
        # The first fails; then: the first works but lacks the wanted stages.
        for first, expected in ((self.server.url("/missing.json"), ["/missing.json", "/b.json"]), (self.server.serve("/old.json", lacking), ["/old.json", "/b.json"])):
            with self.subTest(first=first):
                self.server.requests.clear()
                for name in (EXTRACT_NAME, ATTEMPT_NAME):
                    (self.folder / name).unlink(missing_ok=True)
                source = self.drops(first, self.server.serve("/b.json", TABLE, gzipped=False))
                await self.attempt(source)
                self.assertEqual(self.server.requests, expected)
                self.assertEqual(json.loads((self.folder / EXTRACT_NAME).read_text(encoding="utf-8"))["url"], self.server.url("/b.json"))
                self.assertEqual(source.table()["UR-3"], ["30022", "30052"])

    async def test_failures_keep_the_extract_and_hold_off_every_instance(self) -> None:
        good = {"version": 1, "checked_at": "2026-12-01T00:00:00Z", "url": "x", "drops": {"UR-8": ["31093"], "1-7": ["30012"], "AA-1": ["30011"]}}
        write_json(self.folder / EXTRACT_NAME, good)
        before = (self.folder / EXTRACT_NAME).read_bytes()
        too_big = self.server.serve("/big.json", {"stages": {"a": stage("X-1", reward("1"))}, "pad": "x" * 4000})
        worse = self.server.serve("/worse.json", {"stages": {"a": stage("X-1", reward("1"))}})
        source = self.drops(self.server.url("/missing.json"), self.server.serve("/broken.json", b"{not json", gzipped=False), too_big, worse, max_bytes=1000)
        await self.attempt(source)
        self.assertEqual((self.folder / EXTRACT_NAME).read_bytes(), before)  # a worse table does not replace it
        self.assertEqual(len(self.logs), 1)
        self.assertTrue(self.logs[0].startswith("WARNING:maa_webui.stagedrops:stage drops: "))
        for text in ("/missing.json: HTTPStatusError: Client error '404 Not Found'", "/broken.json: JSONDecodeError", "/big.json: ValueError: larger than 1000 bytes", "not in the stage table: UR-3, UR-5", "next attempt after"):
            self.assertIn(text, self.logs[0])
        self.assertEqual(self.attempt_record()["ok"], False)
        self.assertEqual(self.notified, 0)
        # This instance and a new one (another instance, a restart) wait 6 hours.
        count = len(self.server.requests)
        task = source._task
        source.want(WANTED)
        self.assertIs(source._task, task)
        other = self.drops(self.server.serve("/b.json", TABLE))
        other.want(WANTED)
        await other.wait()
        self.assertEqual(len(self.server.requests), count)
        self.now += 6 * 3600 + 1
        await self.attempt(other)
        self.assertEqual(self.server.requests[-1], "/b.json")
        self.assertEqual(other.table()["UR-5"], ["30012", "30022"])

    async def test_timeout_kills_the_child(self) -> None:
        source = self.drops(self.server.serve("/slow.json", TABLE, gzipped=False, delay=5.0), timeout=0.6)
        started = time.monotonic()
        await self.attempt(source)
        self.assertLess(time.monotonic() - started, 4)
        self.assertIn("/slow.json: timed out after 0.6 s", self.logs[0])
        self.assertEqual(children(self.server.url("/slow.json")), [])

    async def test_close_kills_the_child(self) -> None:
        url = self.server.serve("/slow.json", TABLE, gzipped=False, delay=5.0)
        source = self.drops(url)
        source.want(WANTED)
        for _ in range(100):
            if children(url):
                break
            await asyncio.sleep(0.05)
        self.assertNotEqual(children(url), [])
        await asyncio.wait_for(source.close(), 5)
        self.assertEqual(children(url), [])

    async def test_lock_shared_with_another_instance(self) -> None:
        self.folder.mkdir(parents=True)
        fd = os.open(self.folder / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)  # another instance is fetching
        source = self.drops(self.server.serve("/b.json", TABLE))
        source.want(WANTED)
        await asyncio.sleep(0.3)
        self.assertFalse(source._task is None or source._task.done())
        # It writes its result and lets go: the waiting instance takes that one and fetches nothing.
        write_json(self.folder / EXTRACT_NAME, {"version": 1, "checked_at": "2026-12-16T00:00:00Z", "url": "x", "drops": extract_drops(TABLE)})
        fcntl.flock(fd, fcntl.LOCK_UN)
        await asyncio.wait_for(source.wait(), 5)
        self.assertEqual(self.server.requests, [])
        self.assertEqual((source.table()["UR-3"], self.notified), (["30022", "30052"], 1))

    async def test_off(self) -> None:
        write_json(self.folder / EXTRACT_NAME, {"version": 1, "checked_at": "", "url": "x", "drops": {"UR-5": ["30012"]}})
        for source in (StageDrops((), self.folder), StageDrops((self.server.url("/b.json"),), None)):
            self.assertFalse(source.enabled)
            self.assertEqual(source.table(), {})
            source.want(WANTED)
            self.assertIsNone(source._task)
        self.assertEqual(self.server.requests, [])


def children(url: str) -> list[int]:
    """Processes whose command line names `url` (the child of an attempt)."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            with contextlib.suppress(OSError):
                if url.encode() in (entry / "cmdline").read_bytes():
                    found.append(int(entry.name))
    return found


NAMES = {"30012": {"zh": "固源岩", "en": "Orirock Cube"}, "30022": {"zh": "糖", "en": "Sugar"}, "30052": {"zh": "酮凝集"}, "31093": {"zh": "类凝结核"}, "31053": {"zh": "化合切削液"}}
# The UR rerun as the activity file lists it, open on 2026-12-16 (China).
ACTIVITY = {
    "Official": {
        "sideStoryStage": {
            "SSReopen": {
                "MinimumRequired": "v6.0.0",
                "Activity": {"Tip": "复刻", "StageName": "UR", "UtcStartTime": "2026/12/10 16:00:00", "UtcExpireTime": "2026/12/24 03:59:59", "TimeZone": 8},
                "Stages": [{"Display": "SSReopen-UR", "Value": "SSReopen-UR", "Drop": "代理1~9关"}, {"Display": "UR-8", "Value": "UR-8", "Drop": "31093"}, {"Display": "UR-5", "Value": "UR-5", "Drop": "每理智0.7玉"}, {"Display": "UR-4", "Value": "UR-4", "Drop": "act47side_token"}],
            }
        }
    },
    "YoStarJP": {"sideStoryStage": {"SSReopen": {"MinimumRequired": "v6.0.0", "Activity": {"StageName": "UR", "UtcStartTime": "2026/12/10 16:00:00", "UtcExpireTime": "2026/12/24 03:59:59", "TimeZone": 9}, "Stages": [{"Display": "UR-5", "Value": "UR-5", "Drop": "每理智0.7玉"}]}}},
}
NOW = datetime(2026, 12, 16, 6, 0, tzinfo=UTC)
TASKS = frozenset({"UR-8", "UR-5", "UR-4", "UR-OpenOpt"})


class OptionsTest(unittest.TestCase):
    """The stage suggestions with the table: it fills gaps only; MAA's data keeps today's output."""

    permanent = load_catalog(PACKAGE_DIR / "catalog").stages

    def options(self, table: dict[str, list[str]], client: str = "Official") -> dict[str, Any]:
        return stage_options(self.permanent, ACTIVITY, client, NOW, TASKS, "v6.23.4", DropData(NAMES, {"1-7": "30012", "12-17": "31053"}, {"30012": 540, "30022": 2885}, table))

    def test_fills_gaps_only(self) -> None:
        table = {**extract_drops(TABLE), "UR-4": ["30012"], "12-17": ["30013"], "CE-6": ["30012"], "SSReopen-UR": ["30012"], "ZZ-1": ["99999"]}
        doc = self.options(table)
        without = self.options({})
        entries = {entry["value"]: entry for entry in doc["options"]}
        self.assertEqual(entries["UR-5"]["table_drops"], ["30012", "30022"])
        self.assertEqual(entries["UR-5"]["drop_text"], "每理智0.7玉")
        self.assertEqual(entries["UR-4"]["table_drops"], ["30012"])  # its Drop is an id MAA does not name
        # An event stage whose Drop is a known item, SSReopen-XX and every permanent stage: exactly as without the table.
        for value in ("UR-8", "SSReopen-UR", "1-7", "CE-6", "PR-A-1", "CA-5"):
            self.assertEqual(entries[value], next(entry for entry in without["options"] if entry["value"] == value), value)
        # Codes typed by hand: only those MAA has no main drop for and that are not listed, only named ids.
        self.assertEqual(doc["table_drops"], {"UR-3": ["30022", "30052"]})
        self.assertEqual(doc["main_drops"], without["main_drops"])
        self.assertEqual(doc["items"]["30022"], {"name": {"zh": "糖", "en": "Sugar"}, "count": 2885})
        self.assertEqual(doc["items"]["30052"], {"name": {"zh": "酮凝集"}, "count": None})
        self.assertNotIn("99999", doc["items"])
        self.assertEqual({key: value for key, value in without.items() if key != "table_drops"}, {key: value for key, value in self.options({}).items() if key != "table_drops"})
        self.assertEqual(without["table_drops"], {})

    def test_gaps(self) -> None:
        self.assertEqual(table_gaps(self.options({}), {}), ["UR-5", "UR-4"])  # not UR-8 (an item), not SSReopen-UR
        self.assertEqual(table_gaps(self.options({}), {"UR-5": [], "UR-4": ["30012"]}), [])
        unusable = stage_options(self.permanent, ACTIVITY, "Official", NOW, frozenset({"UR-8"}), "v6.23.4", DropData(NAMES))
        self.assertEqual(table_gaps(unusable, {}), [])


class ControllerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    """GET /api/options/stages through the controller: the answer never waits, the extract arrives in the background and
    open pages hear of it; a JP client never fetches."""

    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.server = TableServer()
        self.addCleanup(self.server.close)
        self.url = self.server.serve("/b.json", TABLE, delay=0.6)

    async def controller(self, client_type: str = "Official", urls: tuple[str, ...] | None = None) -> Controller:
        settings = self.make_settings(data_dir=self.tmp / f"data-{client_type}-{len(urls or ())}", stage_table_urls=(self.url,) if urls is None else urls, shared_cache=self.tmp / "shared")
        settings.extra_env["FAKE_MAA_CORE_VERSION"] = "v6.23.4"  # the event asks for v6.0.0
        resource = settings.resource_dir
        write_json(resource / "tasks" / "Stages" / "UR.json", {value: {} for value in TASKS})
        index = json.loads((resource / "item_index.json").read_text(encoding="utf-8"))
        write_json(resource / "item_index.json", {**index, "30022": {"name": "糖"}, "30052": {"name": "酮凝集"}})
        controller = Controller(settings)
        controller.stages.clock = lambda: NOW
        write_json(controller.paths.activity_json, {"fetched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "url": settings.activity_url, "data": ACTIVITY})
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 30)
        if client_type != "Official":
            await controller.store.update_config({"client_type": client_type}, check_rev=False)
        return controller

    async def test_background_fetch_and_stream_event(self) -> None:
        controller = await self.controller()

        async def connected() -> bool:
            return False

        events: list[str] = []

        async def read() -> None:
            async for chunk in event_stream(controller.runner, controller.runner.last_seq, connected, keepalive=0.2):
                if chunk.startswith("event: stages"):
                    events.append(chunk)

        reader = asyncio.create_task(read())
        await controller.maa.versions()  # cached from here on
        first = await controller.stages.options()
        # The source sends its table after 0.6 s: the answer has not waited for it.
        self.assertFalse(controller.stage_drops._task is None or controller.stage_drops._task.done())
        self.assertNotIn("table_drops", {key for entry in first["options"] for key in entry})
        await asyncio.wait_for(controller.stage_drops.wait(), 30)
        await asyncio.sleep(0.1)
        controller.runner.close_streams()
        await asyncio.wait_for(reader, 5)
        self.assertEqual(events, ["event: stages\ndata: {}\n\n"])
        after = await controller.stages.options()
        entries = {entry["value"]: entry for entry in after["options"]}
        self.assertEqual((entries["UR-5"]["table_drops"], entries["UR-5"]["drop_text"]), (["30012", "30022"], "每理智0.7玉"))
        self.assertEqual(after["table_drops"]["UR-3"], ["30022", "30052"])
        self.assertEqual(self.server.requests, ["/b.json"])
        self.assertFalse(any("stage" in line.text for line in controller.runner.lines_after(0)))  # nothing in the page's log

    async def test_jp_client_and_feature_off(self) -> None:
        write_json(self.tmp / "shared" / EXTRACT_NAME, {"version": 1, "checked_at": "", "url": "x", "drops": {"UR-5": ["30012"], "UR-3": ["30022"]}})
        for client, urls in (("YoStarJP", None), ("Official", ())):
            with self.subTest(client=client, urls=urls):
                controller = await self.controller(client, urls)
                doc = await controller.stages.options()
                self.assertEqual(doc["table_drops"], {})
                self.assertFalse(any("table_drops" in entry for entry in doc["options"]))
                self.assertIsNone(controller.stage_drops._task)
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()

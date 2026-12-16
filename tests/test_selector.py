"""The instance selector (DESIGN 12.3): the list of extra instances read through scripts/common.sh, their states from
fake servers, the page routes on a main and on an extra instance, the badge link and the escaping of names."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import socket
import threading
import time
import unittest
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from support import REPO_DIR, TempDirMixin

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui.app import create_app
from maa_webui.instances import Instance, InstanceList, StatusBoard, run_status, state_url, url_on_port
from maa_webui.settings import PACKAGE_DIR, Settings

COMMON_SH = REPO_DIR / "scripts" / "common.sh"
BASE = "http://127.0.0.1:3001"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class InstanceListTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "project"
        write(self.root / "local.env", "MAA_WEBUI_HOST=0.0.0.0\nMAA_WEBUI_PORT=3001\nMAA_WEBUI_NAME=main\n")
        self.list = InstanceList(self.root, COMMON_SH)

    def instance(self, name: str, text: str) -> Path:
        path = self.root / "instances" / name / "local.env"
        write(path, text)
        return path

    def test_order_names_and_broken_files(self) -> None:
        self.instance("second", "MAA_WEBUI_PORT=3003\nMAA_WEBUI_NAME='Second device'\n")
        self.instance("third", "MAA_WEBUI_PORT=3002\n")  # no name: the instance's own
        self.instance("noisy", "echo hello\nMAA_WEBUI_PORT=3005\nMAA_WEBUI_HOST=127.0.0.1\n")  # output of the file is ignored
        self.instance("noport", "MAA_WEBUI_NAME=noport\n")
        self.instance("badport", "MAA_WEBUI_PORT=abc\n")
        self.instance("bigport", "MAA_WEBUI_PORT=70000\n")
        self.instance("failing", "MAA_WEBUI_PORT=3006\nreturn 3\n")  # stops its own sourcing; the port is still set
        self.instance("-bad", "MAA_WEBUI_PORT=3007\n")  # not a valid instance name
        (self.root / "instances" / "nofile").mkdir()
        with self.assertLogs("maa_webui.instances", "WARNING") as logs:
            found = self.list.extras()
        self.assertEqual(found, [Instance("third", "0.0.0.0", 3002), Instance("Second device", "0.0.0.0", 3003), Instance("noisy", "127.0.0.1", 3005), Instance("failing", "0.0.0.0", 3006)])
        text = "\n".join(logs.output)
        for name in ("noport", "badport", "bigport"):
            self.assertIn(f"instance {name} left out", text)

    def test_this_instances_own_settings_do_not_leak(self) -> None:
        self.instance("second", "MAA_WEBUI_PORT=3002\n")
        with mock.patch.dict(os.environ, {"MAA_WEBUI_NAME": "leaked", "MAA_WEBUI_PORT": "9999", "MAA_WEBUI_MAIN_PORT": "1"}):
            self.assertEqual(self.list.extras(), [Instance("second", "0.0.0.0", 3002)])

    def test_added_changed_and_removed_without_a_restart(self) -> None:
        self.assertEqual(self.list.extras(), [])
        self.instance("second", "MAA_WEBUI_PORT=3002\n")
        with mock.patch.object(self.list, "_read", wraps=self.list._read) as read:
            self.assertEqual([item.port for item in self.list.extras()], [3002])
            self.assertEqual([item.port for item in self.list.extras()], [3002])
            self.assertEqual(read.call_count, 1)  # cached by file time
            path = self.instance("second", "MAA_WEBUI_PORT=3012\n")
            stamp = time.time() + 5
            os.utime(path, (stamp, stamp))
            self.assertEqual([item.port for item in self.list.extras()], [3012])
            self.assertEqual(read.call_count, 2)
        (self.root / "instances" / "second" / "local.env").unlink()
        self.assertEqual(self.list.extras(), [])
        self.assertEqual(InstanceList(self.tmp / "nowhere", COMMON_SH).extras(), [])

    def test_a_hanging_file_is_left_out(self) -> None:
        self.instance("slow", "sleep 5\nMAA_WEBUI_PORT=3002\n")
        quick = InstanceList(self.root, COMMON_SH, timeout=0.5)
        started = time.monotonic()
        with self.assertLogs("maa_webui.instances", "WARNING"):
            self.assertEqual(quick.extras(), [])
        self.assertLess(time.monotonic() - started, 3)


class HelpersTest(unittest.TestCase):
    def test_main_port_setting(self) -> None:
        # Set by scripts/run.sh NAME only: present means an extra instance.
        self.assertIsNone(Settings.from_env({}).main_port)
        self.assertIsNone(Settings.from_env({"MAA_WEBUI_MAIN_PORT": " "}).main_port)
        self.assertEqual(Settings.from_env({"MAA_WEBUI_MAIN_PORT": "6001"}).main_port, 6001)
        for bad in ("abc", "0", "70000", "\u00b2", "-1"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                Settings.from_env({"MAA_WEBUI_MAIN_PORT": bad})

    def test_run_status(self) -> None:
        running = {"run": {"state": "running", "label": "StartUp, Fight", "kind": "queue"}, "next_timer": "2026-12-16T07:00:00+08:00", "container": {"configured": True}}
        self.assertEqual(run_status(running), {"state": "running", "label": "StartUp, Fight", "next_timer": "2026-12-16T07:00:00+08:00", "enabled": True})  # an older instance: timers on
        idle = {"run": {"state": "idle", "label": "the last run"}, "next_timer": None}
        self.assertEqual(run_status(idle), {"state": "idle", "label": "", "next_timer": None, "enabled": True})
        off = {"run": {"state": "running", "label": "Fight"}, "next_timer": "2026-12-16T07:00:00+08:00", "enabled": False}
        self.assertEqual(run_status(off), {"state": "running", "label": "Fight", "next_timer": None, "enabled": False})
        self.assertTrue(run_status({**off, "enabled": "no"})["enabled"])
        for doc in (None, [], "x", {}, {"run": None}, {"run": {"state": "dancing"}}, {"run": {"state": 1}}):
            with self.subTest(doc=doc):
                self.assertEqual(run_status(doc), {"state": "offline", "label": "", "next_timer": None, "enabled": None})
        self.assertEqual(run_status({"run": {"state": "running", "label": 5}, "next_timer": "soon"}), {"state": "running", "label": "", "next_timer": None, "enabled": True})
        self.assertEqual(len(run_status({"run": {"state": "running", "label": "x" * 1000}})["label"]), 200)

    def test_state_url(self) -> None:
        self.assertEqual(state_url("0.0.0.0", 3002), ("http://127.0.0.1:3002/api/state", "127.0.0.1:3002"))
        self.assertEqual(state_url("", 3002), ("http://127.0.0.1:3002/api/state", "127.0.0.1:3002"))
        self.assertEqual(state_url("::", 3002), ("http://[::1]:3002/api/state", "[::1]:3002"))
        self.assertEqual(state_url("192.0.2.5", 3002), ("http://192.0.2.5:3002/api/state", "192.0.2.5:3002"))
        self.assertEqual(state_url("2001:db8::5", 3002), ("http://[2001:db8::5]:3002/api/state", "[2001:db8::5]:3002"))
        self.assertEqual(state_url("localhost", 3002), ("http://localhost:3002/api/state", "localhost:3002"))

    def test_url_on_port(self) -> None:
        self.assertEqual(url_on_port("192.0.2.5:6002", "http", 6001, "/"), "http://192.0.2.5:6001/")
        self.assertEqual(url_on_port("[::1]:6002", "http", 6001, "/"), "http://[::1]:6001/")
        self.assertEqual(url_on_port("maa.example", "http", 6001, "/"), "http://maa.example:6001/")
        self.assertEqual(url_on_port("localhost:3002", "https", 3001, "/farm"), "https://localhost:3001/farm")


class FakeInstances:
    """HTTP servers on loopback answering /api/state like instances would, or not."""

    def __init__(self) -> None:
        self.behaviour: dict[int, tuple[float, int, bytes]] = {}
        self.hosts: list[str] = []
        self.servers: list[ThreadingHTTPServer] = []

    def add(self, body: Any, delay: float = 0.0, status: int = 200) -> int:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                fake.hosts.append(self.headers.get("Host", ""))
                wait, code, payload = fake.behaviour[self.server.server_address[1]]
                time.sleep(wait)
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: Any) -> None:
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        port = server.server_address[1]
        self.behaviour[port] = (delay, status, body if isinstance(body, bytes) else json.dumps(body).encode())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        return port

    def close(self) -> None:
        for server in self.servers:
            server.shutdown()
            server.server_close()


class StatusBoardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeInstances()
        self.addCleanup(self.fake.close)

    def test_states_merged_within_the_timeout(self) -> None:
        running = self.fake.add({"run": {"state": "running", "label": "Fight"}, "next_timer": "2026-12-16T07:00:00+08:00"})
        idle = self.fake.add({"run": {"state": "idle", "label": "old"}, "next_timer": None})
        slow = self.fake.add({"run": {"state": "stopping", "label": "Mall"}, "next_timer": None}, delay=0.4)
        too_slow = self.fake.add({"run": {"state": "idle"}}, delay=3.0)
        garbage = self.fake.add(b"<html>not json</html>")
        refused = self.fake.add({"error": "Host not accepted"}, status=421)
        dead = free_port()
        instances = [Instance(str(port), "0.0.0.0", port) for port in (running, idle, slow, too_slow, garbage, refused, dead)]
        board = StatusBoard(timeout=1.0)
        started = time.monotonic()
        result = asyncio.run(board.statuses(instances))
        self.assertLess(time.monotonic() - started, 2.0)  # in parallel, bounded by the timeout
        self.assertEqual(
            result,
            [
                {"state": "running", "label": "Fight", "next_timer": "2026-12-16T07:00:00+08:00", "enabled": True},
                {"state": "idle", "label": "", "next_timer": None, "enabled": True},
                {"state": "stopping", "label": "Mall", "next_timer": None, "enabled": True},
                {"state": "offline", "label": "", "next_timer": None, "enabled": None},
                {"state": "offline", "label": "", "next_timer": None, "enabled": None},
                {"state": "offline", "label": "", "next_timer": None, "enabled": None},
                {"state": "offline", "label": "", "next_timer": None, "enabled": None},
            ],
        )
        # Asked on loopback, with a Host value the instance's guard accepts.
        self.assertIn(f"127.0.0.1:{running}", self.fake.hosts)

    def test_one_result_shared_for_a_moment(self) -> None:
        port = self.fake.add({"run": {"state": "idle"}, "next_timer": None})
        instances = [Instance("second", "127.0.0.1", port)]
        board = StatusBoard(timeout=1.0, ttl=60)

        async def twice() -> None:
            first, second = await asyncio.gather(board.statuses(instances), board.statuses(instances))
            self.assertIs(first, second)
            await board.statuses(instances)

        asyncio.run(twice())
        self.assertEqual(len(self.fake.hosts), 1)
        self.assertEqual(asyncio.run(StatusBoard().statuses([])), [])


class SelectorRoutesTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "project"
        self.root.mkdir()

    def client(self, **overrides: Any) -> TestClient:
        settings = self.make_settings(instances_root=self.root, catalog_dir=PACKAGE_DIR / "catalog", **overrides)  # the shipped UI strings
        client = TestClient(create_app(settings), base_url=BASE)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def add_instance(self, name: str, port: int, label: str | None = None) -> None:
        text = f"MAA_WEBUI_PORT={port}\n" + (f"MAA_WEBUI_NAME={shlex.quote(label)}\n" if label is not None else "")
        write(self.root / "instances" / name / "local.env", text)

    def test_main_without_extra_instances(self) -> None:
        client = self.client(name="")
        for path in ("/", "/farm"):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual((response.template.name, response.context["initial_view"], response.context["selector_url"]), ("index.html", "farm", None))
        self.assertNotIn('class="instance-name"', client.get("/farm").text)
        self.assertEqual(client.get("/api/instances").json(), [{"name": "", "port": 3001, "main": True, "state": "idle", "label": "", "next_timer": None, "enabled": True}])
        # With a name and no selector, the badge stays plain text.
        named = self.client(name="main")
        self.assertIn('<span class="instance-name" title="main">main</span>', named.get("/farm").text)

    def test_main_with_extra_instances(self) -> None:
        fake = FakeInstances()
        self.addCleanup(fake.close)
        running = fake.add({"run": {"state": "running", "label": "StartUp, Fight"}, "next_timer": None})
        dead = free_port()
        self.add_instance("second", running, "second")
        self.add_instance("third", dead)
        client = self.client(name="")
        page = client.get("/")
        self.assertEqual(page.template.name, "selector.html")
        self.assertEqual(page.context["instances"], [{"name": "", "port": 3001, "main": True}, *sorted(({"name": "second", "port": running, "main": False}, {"name": "third", "port": dead, "main": False}), key=lambda item: item["port"])])
        self.assertIn("default-src 'self'", page.headers["content-security-policy"])
        self.assertEqual(page.context["strings"]["selector.title"], "选择实例")
        self.assertEqual(client.get("/?lang=en").context["strings"]["selector.title"], "Choose an instance")
        farm = client.get("/farm")
        self.assertEqual((farm.template.name, farm.context["initial_view"], farm.context["selector_url"]), ("index.html", "farm", "/"))
        # Without MAA_WEBUI_NAME the main instance's badge says what it is; it links to its selector.
        self.assertIn('<a class="instance-name" href="/" title="返回实例列表">主实例</a>', farm.text)
        self.assertIn('href="/farm" data-view="farm"', farm.text)
        states = {entry["port"]: entry for entry in client.get("/api/instances").json()}
        self.assertEqual(list(states)[0], 3001)
        self.assertEqual(states[running], {"name": "second", "port": running, "main": False, "state": "running", "label": "StartUp, Fight", "next_timer": None, "enabled": True})
        self.assertEqual(states[dead]["state"], "offline")
        self.assertEqual(set(states[3001]), {"name", "port", "main", "state", "label", "next_timer", "enabled"})  # nothing else, no paths
        # Removed: / shows 一键长草 again, without a restart.
        for name in ("second", "third"):
            (self.root / "instances" / name / "local.env").unlink()
        self.assertEqual(client.get("/").template.name, "index.html")

    def test_extra_instance(self) -> None:
        self.add_instance("second", 3002)
        client = self.client(name="second", main_port=6001)
        for path in ("/", "/farm"):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual((response.template.name, response.context["initial_view"]), ("index.html", "farm"))
                self.assertEqual(response.context["selector_url"], "http://127.0.0.1:6001/")
        self.assertIn('<a class="instance-name" href="http://127.0.0.1:6001/" title="返回实例列表">second</a>', client.get("/farm").text)
        # The host name the page was opened with.
        self.assertEqual(client.get("/farm", headers={"Host": "localhost:3001"}).context["selector_url"], "http://localhost:6001/")
        response = client.get("/api/instances")
        self.assertEqual(response.status_code, 404)

    def test_names_are_escaped(self) -> None:
        nasty = "<b>\"x'&amp;"
        self.add_instance("second", free_port(), nasty)
        client = self.client(name=nasty)
        page = client.get("/")
        self.assertEqual(page.template.name, "selector.html")
        self.assertNotIn("<b>", page.text)
        self.assertIn("data-instances='[", page.text)
        attribute = page.text.split("data-instances='", 1)[1].split("'", 1)[0]
        self.assertEqual([entry["name"] for entry in json.loads(attribute.replace("&#34;", '"'))], [nasty, nasty])
        farm = client.get("/farm").text
        self.assertNotIn("<b>", farm)
        self.assertIn("&lt;b&gt;&#34;x&#39;&amp;amp;</a>", farm)

    def test_cross_site_navigation_to_farm(self) -> None:
        client = self.client()
        headers = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
        self.assertEqual(client.get("/farm", headers=headers).status_code, 200)
        self.assertEqual(client.get("/api/instances", headers=headers).status_code, 403)


if __name__ == "__main__":
    unittest.main()

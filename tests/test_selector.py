"""The instance selector (DESIGN 12.3) on the gateway (12.5): the list of instances read through scripts/common.sh with
their slugs, their states from fake servers, the selector page and its escaping; and on the instance side the path
prefix the gateway names, put into the page only when it has the strict form."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import threading
import time
import unittest
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
from support import REPO_DIR, TempDirMixin, free_port

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui.app import create_app
from maa_webui.gateway import GatewaySettings, create_gateway
from maa_webui.instances import Instance, InstanceList, StatusBoard, instance_url, run_status
from maa_webui.settings import PACKAGE_DIR

COMMON_SH = REPO_DIR / "scripts" / "common.sh"
BASE = "http://127.0.0.1:3001"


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

    def test_order_names_slugs_and_broken_files(self) -> None:
        self.instance("second", "MAA_WEBUI_PORT=3003\nMAA_WEBUI_NAME='Second device'\nMAA_WEBUI_SLUG=ignored\n")  # an extra one's slug is its folder's
        self.instance("Third", "MAA_WEBUI_PORT=3002\n")  # no name: the instance's own; the slug in lower case
        self.instance("noisy", "echo hello\nMAA_WEBUI_PORT=3005\nMAA_WEBUI_HOST=127.0.0.1\n")  # output of the file is ignored
        self.instance("noport", "MAA_WEBUI_NAME=noport\n")
        self.instance("badport", "MAA_WEBUI_PORT=abc\n")
        self.instance("bigport", "MAA_WEBUI_PORT=70000\n")
        self.instance("failing", "MAA_WEBUI_PORT=3006\nreturn 3\n")  # stops its own sourcing; the port is still set
        self.instance("-bad", "MAA_WEBUI_PORT=3007\n")  # not a valid instance name
        (self.root / "instances" / "nofile").mkdir()
        with self.assertLogs("maa_webui.instances", "WARNING") as logs:
            found = self.list.all()
        self.assertEqual(
            found,
            [
                Instance("main", "main", "0.0.0.0", 3001, main=True),
                Instance("third", "Third", "0.0.0.0", 3002),
                Instance("second", "Second device", "0.0.0.0", 3003),
                Instance("noisy", "noisy", "127.0.0.1", 3005),
                Instance("failing", "failing", "0.0.0.0", 3006),
            ],
        )
        text = "\n".join(logs.output)
        for name in ("noport", "badport", "bigport"):
            self.assertIn(f"instance {name} left out", text)

    def test_the_main_instance_and_its_slug(self) -> None:
        write(self.root / "local.env", "MAA_WEBUI_PORT=3001\nMAA_WEBUI_SLUG=' Home '\n")
        self.assertEqual(self.list.all(), [Instance("home", "", "127.0.0.1", 3001, main=True)])
        write(self.root / "local.env", "MAA_WEBUI_NAME=x\n")  # no port: the app's default
        self.assertEqual(self.list.all(), [Instance("main", "x", "127.0.0.1", 3001, main=True)])
        (self.root / "local.env").unlink()
        self.assertEqual(self.list.all(), [Instance("main", "", "127.0.0.1", 3001, main=True)])
        for slug, reason in (("my home", "MAA_WEBUI_SLUG is not"), ("-x", "MAA_WEBUI_SLUG is not"), ("x" * 33, "MAA_WEBUI_SLUG is not"), ("API", "/api is reserved"), ("static", "/static is reserved"), ("login", "/login is reserved")):
            with self.subTest(slug=slug):
                write(self.root / "local.env", f"MAA_WEBUI_PORT=3001\nMAA_WEBUI_SLUG={shlex.quote(slug)}\n")
                with self.assertLogs("maa_webui.instances", "WARNING") as logs:
                    self.assertEqual(self.list.all(), [])
                self.assertIn(reason, "\n".join(logs.output))

    def test_reserved_and_duplicate_slugs_are_left_out(self) -> None:
        self.instance("static", "MAA_WEBUI_PORT=3002\n")
        self.instance("Auth", "MAA_WEBUI_PORT=3003\n")
        self.instance("twin", "MAA_WEBUI_PORT=3004\n")
        self.instance("TWIN", "MAA_WEBUI_PORT=3005\n")
        self.instance("Main", "MAA_WEBUI_PORT=3006\n")  # the main instance's default slug
        self.instance("fine", "MAA_WEBUI_PORT=3007\n")
        with self.assertLogs("maa_webui.instances", "WARNING") as logs:
            self.assertEqual([item.slug for item in self.list.all()], ["fine"])
        text = "\n".join(logs.output)
        for part in ("instance static left out of the gateway: /static is reserved", "instance Auth left out of the gateway: /auth is reserved", "/twin left out of the gateway: more than one instance", "/main left out"):
            self.assertIn(part, text)
        # Logged once per change, not on every look.
        with self.assertNoLogs("maa_webui.instances", "WARNING"):
            self.list.all()
        write(self.root / "local.env", "MAA_WEBUI_PORT=3001\nMAA_WEBUI_SLUG=home\n")
        with self.assertLogs("maa_webui.instances", "WARNING"):
            self.assertEqual([item.slug for item in self.list.all()], ["home", "main", "fine"])

    def test_the_callers_own_settings_do_not_leak(self) -> None:
        self.instance("second", "MAA_WEBUI_PORT=3002\n")
        with mock.patch.dict(os.environ, {"MAA_WEBUI_NAME": "leaked", "MAA_WEBUI_PORT": "9999", "MAA_WEBUI_SLUG": "leaked", "MAA_WEBUI_GATEWAY_PORT": "3000"}):
            self.assertEqual(self.list.all(), [Instance("main", "main", "0.0.0.0", 3001, main=True), Instance("second", "second", "0.0.0.0", 3002)])

    def test_added_changed_and_removed_without_a_restart(self) -> None:
        self.assertEqual(len(self.list.all()), 1)
        self.instance("second", "MAA_WEBUI_PORT=3002\n")
        with mock.patch.object(self.list, "_read", wraps=self.list._read) as read:
            self.assertEqual([item.port for item in self.list.all()], [3001, 3002])
            self.assertEqual([item.port for item in self.list.all()], [3001, 3002])
            self.assertEqual(read.call_count, 1)  # cached by file time
            path = self.instance("second", "MAA_WEBUI_PORT=3012\n")
            stamp = time.time() + 5
            os.utime(path, (stamp, stamp))
            self.assertEqual([item.port for item in self.list.all()], [3001, 3012])
            self.assertEqual(read.call_count, 2)
        (self.root / "instances" / "second" / "local.env").unlink()
        self.assertEqual(len(self.list.all()), 1)
        self.assertEqual(InstanceList(self.tmp / "nowhere", COMMON_SH).all(), [])  # no checkout there

    def test_a_hanging_file_is_left_out(self) -> None:
        self.instance("slow", "sleep 5\nMAA_WEBUI_PORT=3002\n")
        quick = InstanceList(self.root, COMMON_SH, timeout=0.5)
        started = time.monotonic()
        with self.assertLogs("maa_webui.instances", "WARNING"):
            self.assertEqual([item.slug for item in quick.all()], ["main"])
        self.assertLess(time.monotonic() - started, 3)


class HelpersTest(unittest.TestCase):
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

    def test_instance_url(self) -> None:
        self.assertEqual(instance_url("0.0.0.0", 3002, "/api/state"), ("http://127.0.0.1:3002/api/state", "127.0.0.1:3002"))
        self.assertEqual(instance_url("", 3002), ("http://127.0.0.1:3002", "127.0.0.1:3002"))
        self.assertEqual(instance_url("::", 3002), ("http://[::1]:3002", "[::1]:3002"))
        self.assertEqual(instance_url("192.0.2.5", 3002), ("http://192.0.2.5:3002", "192.0.2.5:3002"))
        self.assertEqual(instance_url("2001:db8::5", 3002), ("http://[2001:db8::5]:3002", "[2001:db8::5]:3002"))
        self.assertEqual(instance_url("localhost", 3002), ("http://localhost:3002", "localhost:3002"))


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
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass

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
        instances = [Instance(str(port), str(port), "0.0.0.0", port) for port in (running, idle, slow, too_slow, garbage, refused, dead)]
        board = StatusBoard(timeout=1.0)

        async def ask() -> list[dict[str, Any]]:
            async with httpx.AsyncClient(trust_env=False) as client:
                return await board.statuses(client, instances)

        started = time.monotonic()
        result = asyncio.run(ask())
        self.assertLess(time.monotonic() - started, 2.0)  # in parallel, bounded by the timeout
        offline = {"state": "offline", "label": "", "next_timer": None, "enabled": None}
        self.assertEqual(
            result,
            [
                {"state": "running", "label": "Fight", "next_timer": "2026-12-16T07:00:00+08:00", "enabled": True},
                {"state": "idle", "label": "", "next_timer": None, "enabled": True},
                {"state": "stopping", "label": "Mall", "next_timer": None, "enabled": True},
                offline,
                offline,
                offline,
                offline,
            ],
        )
        # Asked on loopback, with a Host value the instance's guard accepts.
        self.assertIn(f"127.0.0.1:{running}", self.fake.hosts)

    def test_one_result_shared_for_a_moment(self) -> None:
        port = self.fake.add({"run": {"state": "idle"}, "next_timer": None})
        instances = [Instance("second", "second", "127.0.0.1", port)]
        board = StatusBoard(timeout=1.0, ttl=60)

        async def twice() -> None:
            async with httpx.AsyncClient(trust_env=False) as client:
                first, second = await asyncio.gather(board.statuses(client, instances), board.statuses(client, instances))
                self.assertIs(first, second)
                await board.statuses(client, instances)
                self.assertEqual(await StatusBoard().statuses(client, []), [])

        asyncio.run(twice())
        self.assertEqual(len(self.fake.hosts), 1)


class SelectorPageTest(TempDirMixin, unittest.TestCase):
    """The gateway's `/`, through the in-process client (the real sockets are in test_gateway)."""

    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "project"
        self.root.mkdir()
        self.fake = FakeInstances()
        self.addCleanup(self.fake.close)

    def client(self) -> TestClient:
        client = TestClient(create_gateway(GatewaySettings(port=3000, root=self.root, list_ttl=0, status_ttl=0)), base_url="http://127.0.0.1:3000")
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def add_instance(self, name: str, port: int, label: str | None = None) -> None:
        text = f"MAA_WEBUI_PORT={port}\n" + (f"MAA_WEBUI_NAME={shlex.quote(label)}\n" if label is not None else "")
        write(self.root / "instances" / name / "local.env", text)

    def instances_on_page(self, text: str) -> list[dict[str, Any]]:
        attribute = text.split("data-instances='", 1)[1].split("'", 1)[0]
        return json.loads(attribute.replace("&#34;", '"').replace("&amp;", "&"))

    def test_the_selector_lists_the_main_instance_and_the_others(self) -> None:
        main = self.fake.add({"run": {"state": "idle"}, "next_timer": None, "enabled": False})
        running = self.fake.add({"run": {"state": "running", "label": "StartUp, Fight"}, "next_timer": None})
        write(self.root / "local.env", f"MAA_WEBUI_PORT={main}\n")
        self.add_instance("second", running, "Second device")
        self.add_instance("third", free_port())
        client = self.client()
        page = client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("default-src 'self'", page.headers["content-security-policy"])
        listed = self.instances_on_page(page.text)
        self.assertEqual(listed[0], {"slug": "main", "name": "", "main": True})
        self.assertEqual(sorted(entry["slug"] for entry in listed[1:]), ["second", "third"])
        self.assertIn("选择实例", page.text)
        self.assertIn("Choose an instance", client.get("/?lang=en").text)
        states = {entry["slug"]: entry for entry in client.get("/api/instances").json()}
        self.assertEqual(list(states)[0], "main")
        self.assertEqual(states["main"], {"slug": "main", "name": "", "main": True, "state": "idle", "label": "", "next_timer": None, "enabled": False})
        self.assertEqual(states["second"], {"slug": "second", "name": "Second device", "main": False, "state": "running", "label": "StartUp, Fight", "next_timer": None, "enabled": True})
        self.assertEqual(states["third"]["state"], "offline")
        self.assertEqual(set(states["main"]), {"slug", "name", "main", "state", "label", "next_timer", "enabled"})  # nothing else: no ports, no paths
        # Strings for the page: the selector's, the timer switch's and the network error of their requests, nothing else.
        attribute = page.text.split("data-strings='", 1)[1].split("'", 1)[0]
        strings = json.loads(attribute.replace("&#34;", '"'))
        self.assertTrue(strings and all(key.startswith(("selector.", "timers.")) or key == "msg.network_error" for key in strings))
        self.assertEqual(strings["msg.network_error"], "无法连接到服务器")
        self.assertEqual((strings["timers.on"], strings["timers.off"]), ("定时已启用", "定时已停用"))
        # Removed: gone from the list without a restart. With one instance left, / goes straight to it, and only
        # /?list (where the instance's badge and the gateway's own pages link) shows the list of one.
        for name in ("second", "third"):
            (self.root / "instances" / name / "local.env").unlink()
        self.assertEqual([entry["slug"] for entry in self.instances_on_page(client.get("/?list").text)], ["main"])
        single = client.get("/?lang=en", follow_redirects=False)
        self.assertEqual((single.status_code, single.headers["location"]), (302, "/main/farm?lang=en"))
        self.assertEqual(client.head("/", follow_redirects=False).status_code, 302)
        # Two again: the list.
        self.add_instance("second", running, "Second device")
        self.assertEqual(client.get("/", follow_redirects=False).status_code, 200)

    def test_names_are_escaped(self) -> None:
        nasty = "<b>\"x'&amp;"
        write(self.root / "local.env", f"MAA_WEBUI_PORT={free_port()}\nMAA_WEBUI_NAME={shlex.quote(nasty)}\n")
        self.add_instance("second", free_port(), nasty)
        page = self.client().get("/")
        self.assertNotIn("<b>", page.text)
        self.assertEqual([entry["name"] for entry in self.instances_on_page(page.text)], [nasty, nasty])


class InstancePageTest(TempDirMixin, unittest.TestCase):
    """An instance's pages on its own port and behind the gateway (the prefix it names in X-Forwarded-Prefix)."""

    def client(self, **overrides: Any) -> TestClient:
        self.make_tmp()
        client = TestClient(create_app(self.make_settings(catalog_dir=PACKAGE_DIR / "catalog", **overrides)), base_url=BASE)  # the shipped UI strings
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def test_on_its_own_port(self) -> None:
        client = self.client(name="")
        for path in ("/", "/farm"):
            with self.subTest(path=path):
                response = client.get(path)
                self.assertEqual((response.template.name, response.context["initial_view"], response.context["prefix"], response.context["selector_url"]), ("index.html", "farm", "", None))
        text = client.get("/farm").text
        self.assertNotIn('class="instance-name"', text)
        self.assertIn('href="/static/app.css"', text)
        self.assertIn('href="/farm" data-view="farm"', text)
        self.assertEqual(client.get("/api/instances").status_code, 404)
        self.assertEqual(client.post("/api/instances/enabled", json={"slug": "main", "enabled": False}, headers={"X-MAA-WebUI": "1"}).status_code, 404)
        # With a name and no gateway, the badge stays plain text.
        named = self.client(name="second")
        self.assertIn('<span class="instance-name" title="second">second</span>', named.get("/farm").text)

    def test_behind_the_gateway(self) -> None:
        client = self.client(name="")
        response = client.get("/niuza", headers={"X-Forwarded-Prefix": "/main"})
        self.assertEqual((response.context["prefix"], response.context["selector_url"], response.context["initial_view"]), ("/main", "/?list", "niuza"))
        text = response.text
        self.assertIn('data-prefix="/main"', text)
        for url in ("/main/static/icon.svg", "/main/static/app.css", "/main/static/js/main.js", "/main/farm", "/main/niuza", "/main/settings"):
            self.assertIn(f'"{url}"', text)
        # Without MAA_WEBUI_NAME the main instance's badge says what it is; it links back to the selector.
        # `/?list`: the selector also when this is the gateway's only instance, whose `/` would lead back here.
        self.assertIn('<a class="instance-name" href="/?list" title="返回实例列表">主实例</a>', text)
        named = self.client(name="Second device")
        self.assertIn('<a class="instance-name" href="/?list" title="Back to all instances">Second device</a>', named.get("/farm?lang=en", headers={"X-Forwarded-Prefix": "/second"}).text)

    def test_only_a_strict_prefix_is_taken(self) -> None:
        client = self.client(name="second")
        for value in ("/second", "/a", "/0-x_y", "/" + "a" * 32):
            with self.subTest(value=value):
                self.assertEqual(client.get("/farm", headers={"X-Forwarded-Prefix": value}).context["prefix"], value)
        for value in ("", "/", "second", "/Second", "/second/", "/second/x", "//second", "/-x", "/_x", "/" + "a" * 33, "/x\"><script>", "/x y", "/../x", "/x%2f", "https://evil.example/x"):
            with self.subTest(value=value):
                response = client.get("/farm", headers={"X-Forwarded-Prefix": value})
                self.assertEqual((response.context["prefix"], response.context["selector_url"]), ("", None))
                self.assertIn('href="/static/app.css"', response.text)

    def test_names_are_escaped(self) -> None:
        nasty = "<b>\"x'&amp;"
        client = self.client(name=nasty)
        farm = client.get("/farm", headers={"X-Forwarded-Prefix": "/second"}).text
        self.assertNotIn("<b>", farm)
        self.assertIn("&lt;b&gt;&#34;x&#39;&amp;amp;</a>", farm)

    def test_cross_site_navigation_to_farm(self) -> None:
        client = self.client()
        headers = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
        self.assertEqual(client.get("/farm", headers=headers).status_code, 200)
        self.assertEqual(client.get("/api/state", headers=headers).status_code, 403)


if __name__ == "__main__":
    unittest.main()

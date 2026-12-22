"""Adding a user from the gateway's page (DESIGN 12.5, 12.3): `POST /api/instances` in a temporary checkout with the real
scripts, a fake systemctl first on the scripts' PATH and a temporary HOME and XDG_CONFIG_HOME, so that nothing reaches
the user's own systemd. The folder and slug (pinyin from a child process), the port, the touch value, names stored as
text, the undoing of a failed step, the limit, two requests at once, the guards and whether the page offers it."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import unittest
import warnings
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
from support import REPO_DIR, ServerThread, TempDirMixin, free_port
from test_selector import FakeInstances

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui import adduser, setup
from maa_webui.adduser import FAILED, MAX_INSTANCES, AddUser, choose_port, choose_slug
from maa_webui.gateway import GatewaySettings, create_gateway
from maa_webui.guards import SLUG_RE
from maa_webui.instances import Instance, StatusBoard

WRITE = {"X-MAA-WebUI": "1"}
HAS_PINYIN = importlib.util.find_spec("pypinyin") is not None
NO_PINYIN = "pypinyin is not installed in this Python (pip install -r requirements.txt)"
FAILING_CHILD = (sys.executable, "-c", "import sys; sys.exit(1)")
# Logs every call; fails (exit code 1) the one named in FAKE_SYSTEMCTL_FAIL, such as `start`.
FAKE_SYSTEMCTL = """#!/bin/sh
printf '%s\\n' "$*" >>"$FAKE_SYSTEMCTL_LOG"
case " $* " in
  *" ${FAKE_SYSTEMCTL_FAIL:-no such command} "*) echo "Failed to ${FAKE_SYSTEMCTL_FAIL} unit: fake failure" >&2; exit 1 ;;
esac
exit 0
"""
# $1 common.sh, $2 the checkout, $3 the instance: its MAA_WEBUI_* settings as scripts/run.sh loads them.
LOAD = '. "$1" && load_settings "$2" "$3" >/dev/null && for v in ${!MAA_WEBUI_@}; do printf "%s=%s\\0" "$v" "${!v}"; done'


def write_exe(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def listed(instances: list[str]) -> list[Instance]:
    return [Instance(slug, slug, "127.0.0.1", 3001 + index, main=index == 0) for index, slug in enumerate(instances)]


class SlugTest(TempDirMixin, unittest.TestCase):
    """The folder and slug of a new user, and the port, without the gateway."""

    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "project"
        (self.root / "instances").mkdir(parents=True)

    def test_from_the_name_with_a_number_when_taken(self) -> None:
        self.assertEqual(choose_slug("zhangsan", listed(["main"]), self.root), "zhangsan")
        self.assertEqual(choose_slug("zhangsan", listed(["main", "zhangsan"]), self.root), "zhangsan2")
        (self.root / "instances" / "ZhangSan2").mkdir()  # an entry of instances/ in any letter case, without local.env too
        self.assertEqual(choose_slug("zhangsan", listed(["main", "zhangsan"]), self.root), "zhangsan3")
        self.assertEqual(choose_slug("Bob", listed(["main", "bob"]), self.root), "bob2")  # ASCII names alike
        self.assertEqual(choose_slug("Mary Ann!", listed(["main"]), self.root), "mary-ann")
        self.assertEqual(choose_slug("API", listed(["main"]), self.root), "api2")  # reserved
        self.assertEqual(choose_slug("Main", listed(["main"]), self.root), "main2")

    def test_nothing_left_of_the_name_is_user_n(self) -> None:
        self.assertEqual(choose_slug("かな😀", listed(["main", "second"]), self.root), "user3")
        (self.root / "instances" / "user3").write_text("not even a folder", encoding="utf-8")
        self.assertEqual(choose_slug("かな😀", listed(["main", "second"]), self.root), "user4")
        self.assertEqual(choose_slug("😀", listed(["main", "second", "user4"]), self.root), "user5")  # no number added to user<N>

    def test_at_most_32_also_with_a_number(self) -> None:
        base = "x" * 40
        self.assertEqual(choose_slug(base, [], self.root), "x" * 32)
        self.assertEqual(choose_slug(base, listed(["x" * 32]), self.root), "x" * 31 + "2")
        taken = listed(["x" * 32, *("x" * 31 + str(number) for number in range(2, 10))])
        self.assertEqual(choose_slug(base, taken, self.root), "x" * 30 + "10")
        for slug in ("x" * 32, "x" * 31 + "2", "x" * 30 + "10"):
            self.assertTrue(SLUG_RE.fullmatch(slug))

    def test_the_port(self) -> None:
        instances = [Instance("main", "", "127.0.0.1", 4000, main=True), Instance("second", "", "127.0.0.1", 4001), Instance("third", "", "127.0.0.1", 3900)]
        self.assertEqual(choose_port(instances, 4002, lambda port: port != 4003), 4004)
        self.assertEqual(choose_port([Instance("main", "", "127.0.0.1", 65534, main=True)], 3000, lambda port: True), 65535)
        self.assertIsNone(choose_port([Instance("main", "", "127.0.0.1", 65535, main=True)], 3000, lambda port: True))
        self.assertEqual(choose_port([], 3000, lambda port: True), 3002)


class PinyinTest(TempDirMixin, unittest.TestCase):
    """Chinese characters as pinyin, from the child `python -m maa_webui.pinyin`; the name as it is when that fails."""

    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "project"
        (self.root / "instances").mkdir(parents=True)

    def slug(self, name: str, taken: list[str] | None = None) -> str:
        return choose_slug(AddUser(self.root, 3000).transliterate(name), listed(taken or ["main"]), self.root)

    @unittest.skipUnless(HAS_PINYIN, NO_PINYIN)
    def test_chinese_names(self) -> None:
        adder = AddUser(self.root, 3000)
        self.assertEqual(adder.transliterate("张三"), "zhangsan")
        self.assertEqual(adder.transliterate("小明 A"), "xiaoming A")
        self.assertEqual(adder.transliterate("かな😀"), "かな😀")
        self.assertEqual(self.slug("张三"), "zhangsan")
        self.assertEqual(self.slug("张三", ["main", "zhangsan"]), "zhangsan2")
        self.assertEqual(self.slug("小明 A"), "xiaoming-a")
        self.assertEqual(self.slug("吕布"), "lvbu")
        self.assertEqual(self.slug("女"), "nv")
        self.assertEqual(self.slug("Ann 张三!"), "ann-zhangsan")
        self.assertEqual(self.slug("かな😀", ["main", "second"]), "user3")
        long = "张三李四" * 10
        self.assertEqual(len(long), 40)
        first = self.slug(long)
        self.assertTrue(SLUG_RE.fullmatch(first) and len(first) == 32)
        second = self.slug(long, ["main", first])
        self.assertTrue(SLUG_RE.fullmatch(second) and len(second) == 32 and second.endswith("2"))

    def test_ascii_names_need_no_child(self) -> None:
        adder = AddUser(self.root, 3000, pinyin=FAILING_CHILD)
        with self.assertNoLogs("maa_webui.adduser", "WARNING"):
            self.assertEqual(adder.transliterate("Bob Smith"), "Bob Smith")

    def test_a_failing_child_leaves_the_name_as_it_is(self) -> None:
        bad_output = (sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')")
        for command in (FAILING_CHILD, (str(self.tmp / "no-such-python"),), bad_output, (sys.executable, "-c", "pass")):
            with self.subTest(command=command[-1]), self.assertLogs("maa_webui.adduser", "WARNING") as logs:
                self.assertEqual(AddUser(self.root, 3000, pinyin=command).transliterate("张三"), "张三")
            self.assertEqual(len(logs.output), 1)
            self.assertIn("pinyin for a new user's name failed", logs.output[0])
        with mock.patch.object(adduser, "PINYIN_TIMEOUT", 0.3), self.assertLogs("maa_webui.adduser", "WARNING"):
            started = time.monotonic()
            self.assertEqual(AddUser(self.root, 3000, pinyin=(sys.executable, "-c", "import time; time.sleep(5)")).transliterate("张三"), "张三")
            self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(choose_slug("张三", listed(["main"]), self.root), "user2")  # what is left: nothing

    def test_the_child_reads_and_writes_utf8_whatever_the_locale(self) -> None:
        if not HAS_PINYIN:
            self.skipTest(NO_PINYIN)
        env = {key: value for key, value in os.environ.items() if not key.startswith(("LC_", "LANG", "PYTHONIO", "PYTHONUTF8"))}
        env.update(LC_ALL="C", PYTHONPATH=str(REPO_DIR))
        done = subprocess.run([sys.executable, "-m", "maa_webui.pinyin"], input="张三 A".encode(), env=env, cwd=self.tmp, capture_output=True, timeout=30, check=True)
        self.assertEqual(done.stdout.decode("utf-8"), "zhangsan A")


class AddUserTestBase(TempDirMixin, unittest.TestCase):
    """A checkout with the real scripts and a main instance on a free port (nothing listens there), and a gateway in
    front of it whose scripts find the fake systemctl."""

    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "project"
        for name in ("common.sh", "add-instance.sh"):
            target = self.root / "scripts" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_DIR / "scripts" / name, target)
        (self.root / "systemd").mkdir()
        shutil.copy2(REPO_DIR / "systemd" / "maa-webui@.service.template", self.root / "systemd")
        self.bin = self.tmp / "bin"
        write_exe(self.bin / "systemctl", FAKE_SYSTEMCTL)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.systemctl_log = self.tmp / "systemctl.log"
        self.main_port = free_port()
        self.write("local.env", f"MAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_PORT={self.main_port}\n")
        self.busy: set[int] = set()

    def write(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def script_env(self, **extra: str) -> dict[str, str]:
        env = {key: value for key, value in os.environ.items() if not key.startswith(("MAA_", "XDG_"))}
        env.update({"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"), "PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_SYSTEMCTL_LOG": str(self.systemctl_log)})
        env.update(extra)
        return env

    def free(self, port: int) -> bool:
        return port not in self.busy and setup.port_free(port)

    def settings(self, gateway_port: int = 3000, **overrides: Any) -> GatewaySettings:
        values: dict[str, Any] = {"port": gateway_port, "root": self.root, "status_ttl": 0, "script_env": self.script_env(), "port_free": self.free, "add_wait": 0.0, **overrides}
        return GatewaySettings(**values)

    def client(self, **overrides: Any) -> TestClient:
        settings = self.settings(**overrides)
        client = TestClient(create_gateway(settings), base_url=f"http://127.0.0.1:{settings.port}")
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    @staticmethod
    def add(client: TestClient, body: Any) -> httpx.Response:
        return client.post("/api/instances", json=body, headers=WRITE)

    def added(self, client: TestClient, name: str) -> str:
        response = self.add(client, {"name": name})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["slug"]

    def slugs(self, client: TestClient) -> list[str]:
        return [entry["slug"] for entry in client.get("/api/instances").json()]

    def page_data(self, client: TestClient, attribute: str) -> str:
        text = client.get("/?list").text
        quote = "'" if f"{attribute}='" in text else '"'
        return text.split(f"{attribute}={quote}", 1)[1].split(quote, 1)[0].replace("&#34;", '"').replace("&amp;", "&")

    def env_text(self, slug: str) -> str:
        return (self.root / "instances" / slug / "local.env").read_text(encoding="utf-8")

    def loaded(self, slug: str) -> dict[str, str]:
        """The instance's settings as scripts/run.sh would load them."""
        done = subprocess.run(["bash", "-c", LOAD, "bash", str(self.root / "scripts" / "common.sh"), str(self.root), slug], env={"PATH": "/usr/bin:/bin", "HOME": str(self.home)}, capture_output=True, timeout=10, check=True)
        return dict(item.decode("utf-8").split("=", 1) for item in done.stdout.split(b"\0") if item)

    def systemctl_calls(self) -> list[str]:
        return self.systemctl_log.read_text().splitlines() if self.systemctl_log.exists() else []

    def next_free(self, start: int, taken: set[int]) -> int:
        port = start
        while port in taken or not self.free(port):
            port += 1
        return port


class AddUserApiTest(AddUserTestBase):
    def test_an_ascii_name(self) -> None:
        client = self.client()
        before = client.get("/api/instances").json()  # the list is now kept for a second (list_ttl)
        self.assertEqual([entry["slug"] for entry in before], ["main"])
        response = self.add(client, {"name": "  Bob Smith "})
        self.assertEqual((response.status_code, response.json()), (201, {"slug": "bob-smith", "name": "Bob Smith"}))
        port = self.next_free(self.main_port + 1, {3000})
        file = self.root / "instances" / "bob-smith" / "local.env"
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(file.parent.stat().st_mode), 0o700)
        text = file.read_text(encoding="utf-8")
        self.assertIn(f"MAA_WEBUI_PORT={port}\nMAA_WEBUI_NAME='Bob Smith'\n", text)
        self.assertIn("#MAA_WEBUI_TOUCH=\n#MAA_WEBUI_ALLOWED_HOSTS=", text)  # the main instance has no touch input: nothing set
        self.assertNotIn("Set by", text)
        env = self.loaded("bob-smith")
        self.assertEqual((env["MAA_WEBUI_PORT"], env["MAA_WEBUI_NAME"]), (str(port), "Bob Smith"))
        self.assertNotIn("MAA_WEBUI_TOUCH", env)
        # The service, through the fake systemctl, with the unit in the temporary config folder.
        self.assertEqual(self.systemctl_calls(), ["--user daemon-reload", "--user enable maa-webui@bob-smith.service", "--user start maa-webui@bob-smith.service"])
        self.assertIn(f"WorkingDirectory={self.root}\n", (self.home / ".config" / "systemd" / "user" / "maa-webui@.service").read_text())
        # At once in the list (no waiting for list_ttl) and in the page's data; nothing but slugs, names and states.
        entries = {entry["slug"]: entry for entry in client.get("/api/instances").json()}
        self.assertEqual(entries["bob-smith"], {"slug": "bob-smith", "name": "Bob Smith", "main": False, "state": "offline", "label": "", "next_timer": None, "enabled": None})
        self.assertIn({"slug": "bob-smith", "name": "Bob Smith", "main": False}, json.loads(self.page_data(client, "data-instances")))
        self.assertEqual(self.page_data(client, "data-can-add"), "true")

    @unittest.skipUnless(HAS_PINYIN, NO_PINYIN)
    def test_a_chinese_name_as_pinyin(self) -> None:
        client = self.client()
        self.assertEqual(self.added(client, "张三"), "zhangsan")
        self.assertEqual(self.added(client, "章三"), "zhangsan2")  # another name, the same reading
        self.assertEqual(self.added(client, "张叁"), "zhangsan3")
        self.assertEqual(self.added(client, "かな"), "user5")
        self.assertEqual(self.loaded("zhangsan")["MAA_WEBUI_NAME"], "张三")
        self.assertEqual(self.slugs(client), ["main", "zhangsan", "zhangsan2", "zhangsan3", "user5"])

    def test_a_chinese_name_when_the_child_fails(self) -> None:
        client = self.client(pinyin_command=FAILING_CHILD)
        with self.assertLogs("maa_webui.adduser", "WARNING") as logs:
            self.assertEqual(self.added(client, "张三"), "user2")
        self.assertIn("pinyin for a new user's name failed", "\n".join(logs.output))
        self.assertEqual(self.loaded("user2")["MAA_WEBUI_NAME"], "张三")

    def test_names_that_are_taken(self) -> None:
        self.write("local.env", f"MAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_PORT={self.main_port}\nMAA_WEBUI_NAME=Straße\n")
        self.write("instances/second/local.env", f"MAA_WEBUI_PORT={self.main_port + 1}\n")  # no name: shown as its slug
        self.write("instances/third/local.env", f"MAA_WEBUI_PORT={self.main_port + 2}\nMAA_WEBUI_NAME='Third device'\n")
        client = self.client()
        for name in ("STRASSE", "straße", " Second ", "SECOND", "third DEVICE"):
            with self.subTest(name=name):
                response = self.add(client, {"name": name})
                self.assertEqual((response.status_code, response.json()["field"], response.json()["code"]), (409, "name", "name_taken"))
        # The slug of an instance shown under another name is not a name: it is added, in a folder of its own.
        self.assertEqual(self.added(client, "Third"), "third2")
        self.assertEqual(self.systemctl_calls().count("--user start maa-webui@third2.service"), 1)
        # The main instance without a name is shown as its slug.
        self.write("local.env", f"MAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_PORT={self.main_port}\n")
        self.assertEqual(self.add(self.client(), {"name": "Main"}).json()["code"], "name_taken")

    def test_bodies_and_names_that_are_refused(self) -> None:
        client = self.client()
        for body, field in (({}, "name"), ({"name": 5}, "name"), ({"name": None}, "name"), ({"name": ["x"]}, "name"), ({"name": "x", "port": 3002}, "port"), ({"name": "x", "slug": "x"}, "slug"), ({"slug": "x"}, "slug")):
            with self.subTest(body=body):
                response = self.add(client, body)
                self.assertEqual((response.status_code, response.json()["field"]), (400, field))
                self.assertNotIn("code", response.json())
        for raw in (b"[1]", b"not json", b'"x"'):
            with self.subTest(raw=raw):
                self.assertEqual(client.post("/api/instances", content=raw, headers={**WRITE, "Content-Type": "application/json"}).status_code, 400)
        for name in ("", "   ", "x" * 41, "a\tb", "a\nb", "a\x00b", "a\u200bb", "\x7f", "a\u3000\u3000b"):
            with self.subTest(name=name):
                response = self.add(client, {"name": name})
                self.assertEqual((response.status_code, response.json()["field"], response.json()["code"]), (400, "name", "name_bad"))
        self.assertFalse((self.root / "instances").exists())
        self.assertEqual(self.systemctl_calls(), [])
        self.assertEqual(self.added(client, " " + "x" * 40 + " "), "x" * 32)  # 40 is allowed

    def test_an_entry_of_instances_is_never_reused(self) -> None:
        (self.root / "instances" / "bob").mkdir(parents=True)  # a folder without local.env
        (self.root / "instances" / "Carol").write_text("a file\n", encoding="utf-8")
        client = self.client()
        self.assertEqual(self.added(client, "Bob"), "bob2")
        self.assertEqual(self.added(client, "carol"), "carol2")
        self.assertEqual(list((self.root / "instances" / "bob").iterdir()), [])
        self.assertEqual((self.root / "instances" / "Carol").read_text(encoding="utf-8"), "a file\n")

    def test_the_port_skips_taken_busy_and_the_gateways(self) -> None:
        port = self.main_port
        self.write("instances/second/local.env", f"MAA_WEBUI_PORT={port + 1}\n")
        self.busy.add(port + 3)
        client = self.client(gateway_port=port + 2)
        self.added(client, "Fourth")
        self.assertEqual(self.loaded("fourth")["MAA_WEBUI_PORT"], str(self.next_free(port + 4, set())))
        # Past 65535: nothing is created.
        self.write("local.env", "MAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_PORT=65535\n")
        (self.root / "instances" / "second" / "local.env").unlink()
        (self.root / "instances" / "fourth" / "local.env").unlink()
        with self.assertLogs("maa_webui.adduser", "ERROR"):
            response = self.add(self.client(gateway_port=port + 2), {"name": "Fifth"})
        self.assertEqual(response.json(), {"error": FAILED, "code": "add_failed"})
        self.assertEqual(response.status_code, 500)
        self.assertFalse((self.root / "instances" / "fifth").exists())

    def test_touch_input_as_the_main_instance_has_it(self) -> None:
        self.write("local.env", f"MAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_PORT={self.main_port}\nMAA_WEBUI_TOUCH=1\n")
        client = self.client()
        self.added(client, "Alpha")
        text = self.env_text("alpha")
        self.assertIn("#MAA_WEBUI_TOUCH=\nMAA_WEBUI_TOUCH=1\n", text)
        self.assertNotIn("Set by", text)
        self.assertEqual(self.loaded("alpha")["MAA_WEBUI_TOUCH"], "1")
        self.write("local.env", f"MAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_PORT={self.main_port}\nMAA_WEBUI_TOUCH=0\n")
        self.added(client, "Beta")
        self.assertNotIn("MAA_WEBUI_TOUCH=1", self.env_text("beta"))
        self.assertNotIn("MAA_WEBUI_TOUCH", self.loaded("beta"))

    def test_hostile_names_are_stored_as_text(self) -> None:
        names = ["$(touch m1)", "`touch m2`", "'; rm -rf ~ #", '"; touch m3 #', "x; touch m4", "a'b\"c $HOME \\ d", "${IFS}$(id)"]
        client = self.client()
        slugs = [self.added(client, name) for name in names]
        place, victim = self.tmp / "place", self.tmp / "victim"
        place.mkdir()
        (victim / "keep").mkdir(parents=True)
        for name, slug in zip(names, slugs, strict=True):
            with self.subTest(name=name):
                file = self.root / "instances" / slug / "local.env"
                done = subprocess.run(["bash", "-c", 'set -a; . "$1"; printf "%s" "$MAA_WEBUI_NAME"', "bash", str(file)], env={"PATH": "/usr/bin:/bin", "HOME": str(victim)}, cwd=place, capture_output=True, timeout=10, check=True)
                self.assertEqual(done.stdout.decode("utf-8"), name)
                self.assertEqual(self.loaded(slug)["MAA_WEBUI_NAME"], name)
        self.assertEqual(list(place.iterdir()), [])
        self.assertTrue((victim / "keep").is_dir())
        self.assertEqual([entry["name"] for entry in client.get("/api/instances").json()[1:]], names)

    def test_a_failing_systemctl_is_undone(self) -> None:
        self.write("instances/other/local.env", f"MAA_WEBUI_PORT={self.main_port + 1}\n")
        client = self.client(script_env=self.script_env(FAKE_SYSTEMCTL_FAIL="start"))
        self.assertEqual(self.slugs(client), ["main", "other"])
        with self.assertLogs("maa_webui.adduser", "ERROR") as logs:
            response = self.add(client, {"name": "Bob"})
        self.assertEqual((response.status_code, response.json()), (500, {"error": FAILED, "code": "add_failed"}))
        for secret in (str(self.root), str(self.tmp), "instances/", str(self.main_port + 2)):
            self.assertNotIn(secret, response.text)
        log = "\n".join(logs.output)
        self.assertIn("Failed to start unit: fake failure", log)  # the script's output, in the gateway's log only
        self.assertEqual(self.systemctl_calls(), ["--user daemon-reload", "--user enable maa-webui@bob.service", "--user start maa-webui@bob.service", "--user disable --now maa-webui@bob.service"])
        self.assertFalse((self.root / "instances" / "bob").exists())
        self.assertTrue((self.root / "instances" / "other" / "local.env").exists())
        self.assertEqual(self.slugs(client), ["main", "other"])
        self.assertNotIn("bob", self.page_data(client, "data-instances"))

    def test_a_failing_first_step_leaves_nothing(self) -> None:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            busy = listener.getsockname()[1]
            self.write("local.env", f"MAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_PORT={busy - 1}\n")
            client = self.client(port_free=lambda port: True)  # the gateway's check is fooled; the script's is not
            with self.assertLogs("maa_webui.adduser", "ERROR") as logs:
                response = self.add(client, {"name": "Bob"})
        self.assertEqual((response.status_code, response.json()["code"]), (500, "add_failed"))
        self.assertIn(f"port {busy} is in use by another program", "\n".join(logs.output))
        self.assertEqual(self.systemctl_calls(), [])  # step d. was never reached: nothing to disable
        self.assertFalse((self.root / "instances" / "bob").exists())

    def test_the_limit(self) -> None:
        for number in range(1, MAX_INSTANCES):
            self.write(f"instances/e{number}/local.env", f"MAA_WEBUI_PORT={self.main_port + number}\n")
        client = self.client()
        self.assertEqual(len(self.slugs(client)), MAX_INSTANCES)
        response = self.add(client, {"name": "One more"})
        self.assertEqual((response.status_code, response.json()["code"]), (409, "too_many"))
        self.assertEqual(self.systemctl_calls(), [])

    def test_unavailable_without_systemctl_or_the_script(self) -> None:
        empty = self.tmp / "nothing"
        empty.mkdir()
        client = self.client(script_env=self.script_env(PATH=str(empty)))
        response = self.add(client, {"name": "Bob"})
        self.assertEqual((response.status_code, response.json()["code"]), (503, "add_unavailable"))
        self.assertEqual(self.page_data(client, "data-can-add"), "false")
        (self.root / "scripts" / "add-instance.sh").unlink()
        client = self.client()
        self.assertEqual(self.add(client, {"name": "Bob"}).json()["code"], "add_unavailable")
        self.assertEqual(self.page_data(client, "data-can-add"), "false")
        self.assertFalse((self.root / "instances").exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_two_requests_at_once_with_the_same_name(self) -> None:
        server = ServerThread(lambda port: create_gateway(self.settings(gateway_port=port, add_wait=0.3))).start()
        self.addCleanup(server.stop)
        barrier = threading.Barrier(2)
        answers: list[tuple[int, dict[str, Any]]] = []

        def send() -> None:
            barrier.wait()
            with httpx.Client(trust_env=False, timeout=60) as http:
                response = http.post(f"http://127.0.0.1:{server.port}/api/instances", json={"name": "Twin"}, headers=WRITE)
            answers.append((response.status_code, response.json()))

        threads = [threading.Thread(target=send) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(sorted(status for status, _ in answers), [201, 409])
        self.assertEqual([body.get("code") for status, body in answers if status == 409], ["name_taken"])
        self.assertEqual(sorted(path.name for path in (self.root / "instances").iterdir()), ["twin"])
        self.assertEqual(self.systemctl_calls().count("--user start maa-webui@twin.service"), 1)

    def test_guards_and_methods(self) -> None:
        client = self.client()
        self.assertEqual(client.post("/api/instances", json={"name": "Bob"}).status_code, 403)  # no X-MAA-WebUI
        self.assertEqual(client.post("/api/instances", content=b'{"name": "Bob"}', headers={**WRITE, "Content-Type": "text/plain"}).status_code, 415)
        self.assertEqual(client.post("/api/instances", json={"name": "Bob"}, headers={**WRITE, "Origin": "http://evil.example"}).status_code, 403)
        response = client.put("/api/instances", json={"name": "Bob"}, headers=WRITE)
        self.assertEqual((response.status_code, response.headers["allow"]), (405, "GET, HEAD, POST"))
        self.assertFalse((self.root / "instances").exists())
        answer = client.get("/api/instances").json()  # unchanged: an array
        self.assertIsInstance(answer, list)
        self.assertEqual(set(answer[0]), {"slug", "name", "main", "state", "label", "next_timer", "enabled"})
        strings = json.loads(self.page_data(client, "data-strings"))
        self.assertEqual((strings["selector.add"], strings["selector.add.error.name_taken"]), ("添加用户", "这个名字已经有了。"))


class WaitTest(unittest.TestCase):
    """The wait for a new instance: until its /api/state answers, at most a given time."""

    def test_answers_or_gives_up(self) -> None:
        fake = FakeInstances()
        self.addCleanup(fake.close)
        port = fake.add({"run": {"state": "idle"}, "next_timer": None})
        board = StatusBoard(timeout=1.0)

        async def wait(target: int, limit: float) -> tuple[bool, float]:
            async with httpx.AsyncClient(trust_env=False) as client:
                started = time.monotonic()
                answered = await board.wait_until_answers(client, Instance("new", "new", "127.0.0.1", target), limit, interval=0.05)
                return answered, time.monotonic() - started

        answered, took = asyncio.run(wait(port, 5))
        self.assertTrue(answered)
        self.assertLess(took, 1)
        answered, took = asyncio.run(wait(free_port(), 0.4))
        self.assertFalse(answered)
        self.assertGreaterEqual(took, 0.4)
        self.assertLess(took, 3)


if __name__ == "__main__":
    unittest.main()

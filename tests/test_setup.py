"""The questions of the installation, writing the answers and the readiness check (DESIGN 12.6): python -m
maa_webui.setup with scripted answers, in a temporary copy of the project, with fakes for docker, waydroid, adb,
loginctl, systemctl, ip and xdg-open first on PATH and a temporary HOME. Also the first-visit hint (DESIGN 11)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import httpx
from setup_support import FakeWorld, Script, copy_project, python_fake, run_in_pty, sandbox_env, tree
from starlette.testclient import TestClient
from support import ServerThread, TempDirMixin, free_port, make_resource

from maa_webui import setup
from maa_webui.app import create_app
from maa_webui.settings import PACKAGE_DIR, Settings


class SetupTestBase(TempDirMixin, unittest.TestCase):
    """A project copy, the fakes' world, and this process's environment replaced by the sandbox's for the test."""

    # Ports the questions take as used. Nothing listening on this computer changes an answer (a live maa-webui on 3001
    # does not), except with `real_ports`: SeveralUsersTest, whose scripts/add-instance.sh checks the ports for real.
    busy_ports: set[int] = set()
    real_ports = False

    def free(self, port: int) -> bool:
        return port not in self.busy_ports and (not self.real_ports or setup.port_free(port))

    def setUp(self) -> None:
        self.make_tmp()
        self.world = FakeWorld(self.tmp / "world")
        self.root = copy_project(self.tmp / "project")
        self.home = self.tmp / "home"
        patcher = mock.patch.dict(os.environ, sandbox_env(self.world, self.home), clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plan_file = self.tmp / "plan.json"

    def console(self, answers: list[Any], lang: str = "en") -> tuple[setup.Console, Script]:
        script = Script(answers)
        return setup.Console(lang, script.read, script.write), script

    def ask(self, answers: list[Any], *extra: str) -> tuple[int, Script]:
        console, script = self.console(answers)
        code = setup.main(["ask", "--root", str(self.root), "--plan", str(self.plan_file), *extra], console=console, free=self.free)
        return code, script

    def apply(self, *extra: str) -> Script:
        console, script = self.console([])
        code = setup.main(["apply", "--root", str(self.root), "--plan", str(self.plan_file), *extra], console=console)
        self.assertEqual(code, 0, script.text)
        return script

    def plan(self) -> setup.Plan:
        return setup.Plan.load(self.plan_file.read_text())

    def config(self, relative: str = "data") -> dict[str, Any]:
        return json.loads((self.root / relative / "config.json").read_text())

    def sourced(self, relative: str, key: str) -> str:
        """A value as `source` reads it back (the file runs nothing else)."""
        done = subprocess.run(["bash", "-c", f'set -a; . "$1"; printf %s "${{{key}:-}}"', "bash", str(self.root / relative)], capture_output=True, text=True, timeout=10, check=True)
        return done.stdout


class OneUserTest(SetupTestBase):
    def test_one_user_with_a_redroid_container(self) -> None:
        self.world.container("android-a", 5555)
        # Language, one user, device (the container found), the container, start and stop, game version, access, linger, confirm.
        code, script = self.ask(["2", "", "", "", "", "", "", "", ""])
        self.assertEqual(code, 0, script.text)
        for line in (
            "Before you start: the Android device should be set up, with Arknights installed and logged in.",
            "1) Docker container (Redroid): 1 found",
            "android-a: redroid/redroid:13.0.0-latest, running, adb 127.0.0.1:5555",
            "✓ Connected, Android has booted",
            "✓ Resolution 1280x720",
            "✓ Runs ARM64 apps",
            "✓ Arknights installed: Official (CN)",
            "1) Official (CN) (installed)",
            "Device: container android-a, adb 127.0.0.1:5555, started before a run, stopped after",
        ):
            self.assertIn(line, script.text)
        self.assertNotIn("browser", script.text)  # no graphical session
        self.assertEqual(stat.S_IMODE(self.plan_file.stat().st_mode), 0o600)
        user = self.plan().users[0]
        self.assertEqual((user.device.kind, user.device.address, user.device.container, user.device.start, user.device.stop, user.client, user.checked), ("container", "127.0.0.1:5555", "android-a", True, True, "Official", True))
        self.assertEqual(self.world.calls("systemctl"), [])
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), [".venv", "gateway.env.example", "local.env.example", "native", "requirements.txt", "scripts", "systemd"])

        self.apply()
        local = (self.root / "local.env").read_text()
        self.assertEqual(stat.S_IMODE((self.root / "local.env").stat().st_mode), 0o600)
        self.assertEqual([line for line in local.splitlines() if line != "MAA_WEBUI_CONTAINER=android-a"], (self.root / "local.env.example").read_text().splitlines())
        self.assertIn("#MAA_WEBUI_CONTAINER=\nMAA_WEBUI_CONTAINER=android-a\n", local)  # under its commented example
        config = self.config()
        self.assertEqual((config["connection"]["address"], config["connection"]["preset"], config["container"], config["client_type"], config["ui"]["lang"]), ("127.0.0.1:5555", "ADB", {"name": None, "start": True, "stop": True, "stop_delay_minutes": 6}, "Official", "en"))
        self.assertEqual([task["type"] for task in json.loads((self.root / "data" / "queue.json").read_text())["tasks"]][:2], ["StartUp", "Fight"])
        self.assertEqual(self.world.calls("loginctl")[-1], f"enable-linger {setup.pwd.getpwuid(os.getuid()).pw_name}")
        self.assertEqual(self.world.calls("systemctl"), [])  # the main instance's service is scripts/install.sh's step 6
        self.assertFalse((self.root / "gateway.env").exists() or (self.root / "instances").exists())

    def test_an_answer_overrides_a_container_chosen_on_the_page(self) -> None:
        """The container chosen under 设置 → 容器 is the one --setup starts from; a device chosen in the questions sets
        MAA_WEBUI_CONTAINER and puts the page's choice back to null, so the answer rules (DESIGN 9.2)."""
        self.world.container("android-a", 5555)
        self.world.container("android-b", 5556)
        code, script = self.ask(["2", "", "", "", "", "", "", "", ""])
        self.assertEqual(code, 0, script.text)
        self.apply()
        setup.write_config(self.root / "data", {"container": {"name": "android-b"}})  # as the page would have
        self.assertEqual(setup.plan_of(self.root).users[0].device.container, "android-b")
        plan = setup.plan_of(self.root)
        plan.users[0].device = setup.Device("container", "127.0.0.1:5555", "android-a", True, True)
        self.plan_file.write_text(plan.dump())
        self.apply()
        self.assertIsNone(self.config()["container"]["name"])
        self.assertEqual(self.sourced("local.env", "MAA_WEBUI_CONTAINER"), "android-a")  # unchanged, and now in effect again
        self.assertEqual(setup.plan_of(self.root).users[0].device.container, "android-a")

    def test_waydroid_not_running(self) -> None:
        self.world.drop("docker")
        # No docker, Waydroid installed but stopped, nothing on adb: the default is to set it later.
        code, script = self.ask(["2", "", "2", "1", "2", "", "", "2", ""])
        self.assertEqual(code, 0, script.text)
        for line in ("1) Docker container (Redroid): not installed", "2) Waydroid: not running", "Choose [4]: 2", "! Waydroid is not running. Start it", "Device: Waydroid (its address once it runs)"):
            self.assertIn(line, script.text)
        self.assertEqual(script.text.count("! Waydroid is not running"), 2)  # checked again once
        self.apply("--no-service")
        config = self.config()
        self.assertEqual((config["connection"]["preset"], config["connection"]["address"]), ("Waydroid", ""))  # empty: looked up each time
        self.assertNotIn("MAA_WEBUI_CONTAINER=", (self.root / "local.env").read_text().replace("#MAA_WEBUI_CONTAINER=", ""))
        self.assertEqual(self.world.calls("loginctl"), ["show-user " + setup.pwd.getpwuid(os.getuid()).pw_name + " --property=Linger"])  # asked, answered no

        # The readiness check without services: in-process, one verdict with what is missing and the next step. On a
        # port where nothing listens, whatever runs on this computer.
        port = free_port()
        setup.update_env_file(self.root / "local.env", {"MAA_WEBUI_PORT": str(port)})
        console, check = self.console([])
        self.assertEqual(setup.main(["check", "--root", str(self.root), "--plan", str(self.plan_file), "--no-service"], console=console), 1)
        self.assertIn("! not ready yet:", check.text)
        self.assertIn(f"- The web UI does not answer (http://127.0.0.1:{port}/) → start it: scripts/run.sh", check.text)
        self.assertIn("- Waydroid is off, so its device was not checked now → start Waydroid, then check again", check.text)
        self.assertIn("When that is done, check again: scripts/install.sh --check", check.text)

    def test_waydroid_running_with_a_wrong_resolution_and_another_client(self) -> None:
        self.world.set_waydroid(True)
        self.world.device("192.168.240.112:5555", size="1080x2400", abi="x86_64,x86", packages=("com.YoStarEN.Arknights",), waydroid=True)
        code, script = self.ask(["2", "", "", "", "2", "", "", "2", ""])
        self.assertEqual(code, 0, script.text)
        for line in (
            "Choose [2]: \n",
            "Checking 192.168.240.112:5555:",
            "! Resolution 1080x2400: 16:9 and at least 1280x720 are needed",
            "waydroid prop set persist.waydroid.width 1280",
            "waydroid prop set persist.waydroid.height 720",
            "! Cannot run ARM64 apps (x86_64,x86)",
            "✓ Arknights installed: YostarEN",
            "Choose [4]: ",
        ):
            self.assertIn(line, script.text)
        user = self.plan().users[0]
        self.assertEqual((user.device.kind, user.device.address, user.client, user.checked), ("waydroid", "192.168.240.112:5555", "YoStarEN", False))

    def test_phone_over_adb_unauthorized_then_accepted(self) -> None:
        self.world.drop("docker", "waydroid")
        self.world.device("192.168.50.60:5555", state="unauthorized", packages=())

        def accept() -> str:
            self.world.set_state("192.168.50.60:5555", "device")
            return "1"

        code, script = self.ask(["2", "", "3", "1", "not an address!", "192.168.50.60:5555", accept, "", "", "", ""])
        self.assertEqual(code, 0, script.text)
        for line in (
            "3) Emulator or phone over adb (AVD, Genymotion, USB or network): none found",
            "Not a valid address",
            "! The device has not allowed this computer: accept the USB debugging prompt",
            "✓ Connected, Android has booted",
            "! No Arknights client found (none of the six)",
            "Game version (client) of this device:",
        ):
            self.assertIn(line, script.text)
        user = self.plan().users[0]
        self.assertEqual((user.device.kind, user.device.address, user.client), ("adb", "192.168.50.60:5555", "Official"))

    def test_missing_tools_refusals_and_wrong_answers(self) -> None:
        self.world.drop("docker", "waydroid", "adb")
        code, script = self.ask(["2", "x", "9", "", "1", "2", "3", "4", "", "", "", "2"])
        self.assertEqual(code, 1, script.text)
        for line in (
            "Enter a number from 1 to 2.",
            "docker is not installed.",
            "Waydroid is not installed.",
            "adb is not installed (Ubuntu or Debian: sudo apt install adb).",
            "Set the device's address later under Settings → Connection; how to connect a device: docs/DEVICES.en.md.",
            "Device: set later on the page",
            "Cancelled; nothing was written.",
        ):
            self.assertIn(line, script.text)
        self.assertFalse(self.plan_file.exists())
        for error, line in (("denied", "No permission to use docker. Add yourself to the docker group"), ("daemon", "The docker daemon is not running.")):
            with self.subTest(error=error):
                python_fake(self.world.bin, "docker", "fake_docker.py")
                self.world.docker_error(error)
                code, script = self.ask(["2", "", "1"])
                self.assertEqual(code, 1)
                self.assertIn(line, script.text)
                self.assertFalse(self.plan_file.exists())

    def test_eof_at_every_question_writes_nothing(self) -> None:
        self.world.container("android-a", 5555, running=False)
        answers = ["2", "", "", "", "", "1", "", "", "", ""]  # the check: start it (yes), then the device is fine
        code, script = self.ask(answers)
        self.assertEqual(code, 0, script.text)
        self.assertIn("The container was started for the check; stopping it again.", script.text)
        self.assertFalse(self.world.running("android-a"))
        self.plan_file.unlink()
        before = tree(self.root)
        for count in range(script.asked):
            with self.subTest(answers=count):
                code, partial = self.ask(answers[:count])
                self.assertEqual(code, 1)
                self.assertTrue(partial.text.endswith("Cancelled; nothing was written."), partial.text[-300:])
                self.assertFalse(self.plan_file.exists())
                self.assertEqual(tree(self.root), before)
                self.assertFalse(self.world.running("android-a"))  # started for the check: stopped again
                self.assertEqual(self.world.calls("systemctl"), [])
                self.assertFalse(any("enable-linger" in call for call in self.world.calls("loginctl")))

    def test_declined_container_start_skips_the_check(self) -> None:
        self.world.container("android-a", 5555, running=False)
        code, script = self.ask(["2", "", "", "", "", "2", "", "", "", ""])
        self.assertEqual(code, 0, script.text)
        self.assertIn("The device was not checked.", script.text)
        self.assertNotIn("Checking", script.text)
        self.assertFalse(self.world.running("android-a"))
        self.assertNotIn("start", [json.loads(line)["argv"][0] for line in self.world.calls("docker")])


class SeveralUsersTest(SetupTestBase):
    busy_ports = {3002}
    real_ports = True

    def three_users(self) -> Script:
        self.world.container("android-a", 5555)
        self.world.container("android-b", 5556, running=False)
        self.world.container("android-c", 5557)
        self.world.set_ip([("docker0", "172.17.0.1/16"), ("eth0", "192.168.50.20/24"), ("wlan0", "10.0.0.5/24"), ("waydroid0", "192.168.240.1/24")])
        answers = ["1", "2", "甲", "Bob", "bob", "Dr. Who", "", "", ""]  # names: a duplicate refused; slugs for 甲 and Dr. Who
        answers += ["", "", "", ""]  # 甲: container, android-a, start and stop, Official
        answers += ["", "2", "2", "1", ""]  # Bob: container, android-b (stopped), start only, start it for the check, Official
        answers += ["", "", "3", ""]  # Dr. Who: container, android-c, neither
        answers += ["2", "1", "", ""]  # the home network, 192.168.50.20; linger; confirm
        code, script = self.ask(answers)
        self.assertEqual(code, 0, script.text)
        return script

    def expected_ports(self) -> tuple[int, int, int, int]:
        """The ports the defaults give here (main 3001, then 3002 and up, the gateway 3000), skipping those in use:
        3002 in the test, and whatever this machine uses itself."""
        free = [port for port in range(3000, 3100) if port not in self.busy_ports and setup.port_free(port)]
        main = next(port for port in free if port >= 3001)
        bob, who = [port for port in free if port >= 3002 and port != main][:2]
        gateway = next(port for port in free if port not in (main, bob, who))
        return main, bob, who, gateway

    def test_three_users_behind_the_gateway(self) -> None:
        main, bob, who, gateway_port = self.expected_ports()
        self.assertGreater(bob, 3002)  # in use
        script = self.three_users()
        for line in (
            "这个名字已经有了。",
            "「甲」的短名，用在地址和文件夹里（字母、数字、- 和 _） [user1]：",
            "「Dr. Who」的短名，用在地址和文件夹里（字母、数字、- 和 _） [dr-who]：",
            "1) Docker 容器（Redroid）：找到 2 个",
            "用哪个局域网地址？\n  1) 192.168.50.20\n  2) 10.0.0.5\n",
            "注意：网页没有登录",
            f"甲 · 网址：http://192.168.50.20:{gateway_port}/user1/",
            f"所有人的入口（网关）：http://192.168.50.20:{gateway_port}/",
        ):
            self.assertIn(line, script.text)
        self.assertNotIn("bob [", script.text)  # Bob's short name comes from the name as it is
        plan = self.plan()
        self.assertEqual([(user.slug, user.name, user.port, user.device.container) for user in plan.users], [("user1", "甲", main, "android-a"), ("bob", "Bob", bob, "android-b"), ("dr-who", "Dr. Who", who, "android-c")])
        self.assertEqual((plan.lan, plan.gateway_port, plan.linger), ("192.168.50.20", gateway_port, True))
        self.assertFalse(self.world.running("android-b"))

        self.apply()
        self.assertEqual(self.sourced("local.env", "MAA_WEBUI_NAME"), "甲")
        self.assertEqual((self.sourced("local.env", "MAA_WEBUI_SLUG"), self.sourced("local.env", "MAA_WEBUI_HOST"), self.sourced("local.env", "MAA_WEBUI_CONTAINER")), ("user1", "127.0.0.1", "android-a"))
        for folder, name, port, container in (("bob", "Bob", str(bob), "android-b"), ("dr-who", "Dr. Who", str(who), "android-c")):
            relative = f"instances/{folder}/local.env"
            self.assertEqual(stat.S_IMODE((self.root / relative).stat().st_mode), 0o600)
            self.assertEqual((self.sourced(relative, "MAA_WEBUI_NAME"), self.sourced(relative, "MAA_WEBUI_PORT"), self.sourced(relative, "MAA_WEBUI_CONTAINER")), (name, port, container))
        self.assertEqual(self.config("instances/bob/data")["container"], {"name": None, "start": True, "stop": False, "stop_delay_minutes": 6})
        self.assertEqual(self.config("instances/dr-who/data")["container"]["start"], False)
        self.assertEqual({self.config(path)["ui"]["lang"] for path in ("data", "instances/bob/data", "instances/dr-who/data")}, {"zh"})
        gateway = self.root / "gateway.env"
        self.assertEqual(stat.S_IMODE(gateway.stat().st_mode), 0o600)
        self.assertEqual([self.sourced("gateway.env", key) for key in ("MAA_WEBUI_GATEWAY_HOST", "MAA_WEBUI_GATEWAY_PORT", "MAA_WEBUI_GATEWAY_ALLOWED_HOSTS")], ["192.168.50.20", str(gateway_port), f"192.168.50.20:{gateway_port}"])
        calls = self.world.calls("systemctl")
        for unit in ("maa-webui@bob.service", "maa-webui@dr-who.service"):
            self.assertIn(f"--user enable {unit}", calls)
            self.assertIn(f"--user start {unit}", calls)
        self.assertIn("--user restart maa-webui-gateway.service", calls)
        self.assertFalse(any("maa-webui.service" in call for call in calls))  # scripts/install.sh's step 6

    def test_setup_on_an_existing_installation(self) -> None:
        self.three_users()
        self.apply("--no-service")
        before = tree(self.root)
        # Every default kept: nothing changes, nothing is written.
        keep = ["", "", "", "", "", ""] + ["", ""] + ["", "", ""] + ["", ""] + ["", "", "", ""]  # Bob's container is off: start it for the check
        code, script = self.ask(keep, "--setup")
        self.assertEqual(code, 0, script.text)
        self.assertIn("1) 保持现在的设置：容器 android-b，adb 127.0.0.1:5556，运行前启动", script.text)
        self.assertIn("没有要修改的设置。", script.text)
        self.apply("--no-service")
        self.assertEqual(tree(self.root), before)
        # One change, Bob's game version: the summary says old → new; only Bob's config.json changes and only Bob restarts.
        change = ["", "", "", "", "", ""] + ["", ""] + ["", "", "4"] + ["", ""] + ["", "", "", ""]
        code, script = self.ask(change, "--setup")
        self.assertEqual(code, 0, script.text)
        self.assertIn("将要修改：\n  Bob · 游戏版本：官服 → 国际服 (YostarEN)\n", script.text)
        self.world.log("systemctl").unlink(missing_ok=True)
        self.apply()
        after = tree(self.root)
        changed = sorted(path for path in after if after[path] != before.get(path))
        self.assertEqual(changed, ["instances/bob/data/config.json"])
        self.assertEqual(self.config("instances/bob/data")["client_type"], "YoStarEN")
        self.assertIn("--user restart maa-webui@bob.service", self.world.calls("systemctl"))
        self.assertFalse(any("dr-who" in call for call in self.world.calls("systemctl")))
        # The main instance runs a task: scripts/install.sh would restart it, so the confirmation waits or ends here.
        with mock.patch.object(setup, "instance_state", lambda instance, timeout=3.0: {"run": {"state": "running" if instance.main else "idle"}}):
            code, script = self.ask([*keep[:-1], "1", "2"], "--setup")
        self.assertEqual((code, tree(self.root)), (1, after))
        # Fewer users this time: the others are left as they are, nothing is deleted.
        code, script = self.ask(["", "1"], "--setup")
        self.assertEqual(code, 1)
        self.assertIn("其他实例保持不变：Bob, Dr. Who", script.text)

    def test_odd_names(self) -> None:
        self.world.drop("docker", "waydroid", "adb")
        nasty = 'O\'Brien "$(touch pwned)" `id`'
        answers = ["2", "2", "Bell\x07", "x" * 41, nasty, "", "api", "", "", ""] + [""] * 7
        code, script = self.ask(answers)
        self.assertEqual(code, 0, script.text)
        self.assertEqual(script.text.count("A name has no control characters and at most 40 characters."), 2)
        self.assertIn(f"Short name for {nasty}, used in the address and the folder (letters, digits, - and _) [o-brien-touch-pwned-id]: ", script.text)
        self.assertIn("Short name for api, used in the address and the folder (letters, digits, - and _) [user2]: ", script.text)  # reserved
        self.apply("--no-service")
        self.assertEqual(self.sourced("local.env", "MAA_WEBUI_NAME"), nasty)
        self.assertEqual(self.sourced("instances/user2/local.env", "MAA_WEBUI_NAME"), "api")
        self.assertFalse((self.root / "pwned").exists() or (self.tmp / "pwned").exists())
        self.assertEqual(setup.load_instance(self.root, "").name, nasty)


class EnvFileTest(SetupTestBase):
    def test_update_env_file(self) -> None:
        path = self.root / "some.env"
        path.write_text("# comment\n#MAA_WEBUI_NAME=\nexport MAA_WEBUI_PORT=1\nMAA_WEBUI_PORT=2\nOTHER=x\n")
        path.chmod(0o640)
        setup.update_env_file(path, {"MAA_WEBUI_PORT": "3005", "MAA_WEBUI_NAME": "a b", "MAA_WEBUI_SLUG": "s", "MAA_WEBUI_HOST": ""})
        self.assertEqual(path.read_text(), "# comment\n#MAA_WEBUI_NAME=\nMAA_WEBUI_NAME='a b'\nexport MAA_WEBUI_PORT=1\nMAA_WEBUI_PORT=3005\nOTHER=x\n\n# Set by scripts/install.sh (the questions of the installation).\nMAA_WEBUI_SLUG=s\nMAA_WEBUI_HOST=\n")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        with self.assertRaises(setup.SetupError):
            setup.update_env_file(path, {"MAA_WEBUI_NAME": "a\nMAA_WEBUI_PORT=1"})
        new = self.root / "new.env"
        setup.update_env_file(new, {"MAA_WEBUI_NAME": "x"})
        self.assertEqual(stat.S_IMODE(new.stat().st_mode), 0o600)

    def test_derive_slug(self) -> None:
        for name, expected in (("Bob", ("bob", True)), ("two words", ("two-words", True)), ("Dr. Who", ("dr-who", False)), ("甲", ("", False)), ("甲abc", ("abc", False)), ("-x", ("x", False)), ("a" * 40, ("a" * 32, False))):
            with self.subTest(name=name):
                self.assertEqual(setup.derive_slug(name), expected)

    def test_a_plan_with_bad_values_is_refused(self) -> None:
        good = setup.Plan("en", False, [setup.User("main", "", True, 3001, device=setup.Device("container", "127.0.0.1:5555", "android-a"))])
        self.assertIs(good.checked(), good)
        for change in ({"container": "a;rm -rf x"}, {"address": "127.0.0.1:5555 && x"}):
            with self.subTest(change=change):
                bad = setup.Plan.load(good.dump())
                for key, value in change.items():
                    setattr(bad.users[0].device, key, value)
                with self.assertRaises(setup.SetupError):
                    bad.checked()


class ReadinessTest(SetupTestBase):
    """The readiness check against a real instance (fake maa, the fakes' adb) on a free port of 127.0.0.1."""

    def serve(self, local_env: str) -> ServerThread:
        resource = make_resource(self.tmp / "resource")
        maa = self.world.bin / "maa"
        python_fake(self.world.bin, "maa", "fake_maa.py")

        def factory(port: int) -> Any:
            (self.root / "local.env").write_text(f"MAA_WEBUI_PORT={port}\nMAA_WEBUI_MAA_BIN={maa}\nMAA_WEBUI_RESOURCE_DIR={resource}\nMAA_WEBUI_ACTIVITY_URL=http://127.0.0.1:9/a.json\nMAA_WEBUI_STAGE_TABLE_URLS=\n{local_env}")
            instance = setup.load_instance(self.root, "")
            assert instance is not None
            return create_app(Settings.from_env({**os.environ, **instance.env}))

        os.environ["FAKE_MAA_CORE_VERSION"] = "v6.0.0"
        server = ServerThread(factory).start()
        self.addCleanup(server.stop)
        return server

    def check(self, plan: setup.Plan | None = None, *extra: str) -> tuple[int, str]:
        if plan is not None:
            self.plan_file.write_text(plan.dump())
            extra = ("--plan", str(self.plan_file), *extra)
        console, script = self.console([])
        return setup.main(["check", "--root", str(self.root), *extra], console=console), script.text

    def test_ready_and_not_ready(self) -> None:
        self.world.container("android-a", 5555)
        server = self.serve("MAA_WEBUI_CONTAINER=android-a\n")
        app_data = self.root / "data"
        self.assertTrue(json.loads((app_data / "state.json").read_text())["setup_hint"])
        client = f"http://127.0.0.1:{server.port}"
        httpx.put(f"{client}/api/config", json={"config": {"container": {"start": True, "stop": True}}, "rev": httpx.get(f"{client}/api/config").json()["rev"]}, headers={"X-MAA-WebUI": "1"})
        # The container is off and its device has never answered: that is the missing step.
        self.world.containers[0]["running"] = False
        self.world.save_docker()
        code, text = self.check()
        self.assertEqual(code, 1)
        self.assertIn("- The container is off, so the device was not checked now → start the container (docker start android-a), then check again", text)
        self.world.containers[0]["running"] = True
        self.world.save_docker()
        code, text = self.check()
        self.assertEqual(code, 0, text)
        for line in (
            "✓ The web UI is running",
            "✓ maa-cli v0.0.0-fake, MaaCore v6.0.0, resource 2026-01-02 03:04:05.000",
            "✓ Device 127.0.0.1:5555 is connected",
            "✓ Resolution 1280x720",
            "✓ Arknights (Official (CN)) is installed",
            f"✓ ready: open http://127.0.0.1:{server.port}/ and press Link Start!",
            "Before the first run, look through the task list",
        ):
            self.assertIn(line, text)
        # The app's own connection test has reached the device: the first-visit hint is gone for good.
        self.assertFalse(json.loads((app_data / "state.json").read_text())["setup_hint"])

        # Off again, but its device has answered before: a run starts it. The same after a setup that checked it.
        self.world.containers[0]["running"] = False
        self.world.save_docker()
        code, text = self.check()
        self.assertEqual(code, 0, text)
        plan = setup.Plan("en", False, [setup.User("main", "", True, server.port, existing=True, device=setup.Device("container", "127.0.0.1:5555", "android-a", True, True), checked=True)])
        code, text = self.check(plan)
        self.assertEqual(code, 0, text)
        self.assertIn("✓ The container is off now; a run starts it (its device was checked before)", text)

        # Running, but the game of the chosen client type is missing, and the adb prompt is not accepted elsewhere.
        self.world.containers[0]["running"] = True
        self.world.save_docker()
        self.world.device("127.0.0.1:5555", container="android-a", packages=("com.hypergryph.arknights.bilibili",))
        code, text = self.check()
        self.assertEqual(code, 1)
        self.assertIn("- Arknights (Official (CN)) is not on the device → install Arknights (Official (CN)) on the device and log in, or choose the installed version under Settings → Game", text)
        self.world.set_state("127.0.0.1:5555", "unauthorized")
        code, text = self.check()
        self.assertIn("→ accept the USB debugging prompt on the device (tick Always allow)", text)

    def test_the_container_chosen_on_the_page(self) -> None:
        """The check starts from the container in effect: the one chosen on the page, not MAA_WEBUI_CONTAINER."""
        self.world.container("android-a", 5555)
        self.world.container("android-b", 5556, running=False)
        server = self.serve("MAA_WEBUI_CONTAINER=android-a\n")
        client = f"http://127.0.0.1:{server.port}"
        response = httpx.put(f"{client}/api/config", json={"config": {"connection": {"address": "127.0.0.1:5556"}, "container": {"name": "android-b", "start": True}}, "rev": httpx.get(f"{client}/api/config").json()["rev"]}, headers={"X-MAA-WebUI": "1"})
        self.assertEqual(response.status_code, 200, response.text)
        code, text = self.check()
        self.assertEqual(code, 1)
        self.assertIn("→ start the container (docker start android-b), then check again", text)
        self.assertNotIn("android-a", text)

    def test_waydroid_off_and_on(self) -> None:
        """With an empty address Waydroid's device is checked at its own; off, it counts like a container that
        is off: ready when its device has answered before, since a run starts it (DESIGN 9.5)."""
        self.world.device("192.168.240.112:5555", waydroid=True)
        server = self.serve("")
        client = f"http://127.0.0.1:{server.port}"
        httpx.put(f"{client}/api/config", json={"config": {"connection": {"preset": "Waydroid", "address": ""}}, "rev": httpx.get(f"{client}/api/config").json()["rev"]}, headers={"X-MAA-WebUI": "1"})
        code, text = self.check()
        self.assertEqual(code, 1, text)
        self.assertIn("- Waydroid is off, so its device was not checked now → start Waydroid, then check again", text)
        self.world.set_waydroid(True)
        code, text = self.check()
        self.assertEqual(code, 0, text)
        self.assertIn("✓ Device 192.168.240.112:5555 is connected", text)
        self.assertNotIn("127.0.0.1:5555", text)
        self.world.set_waydroid(False)
        code, text = self.check()
        self.assertEqual(code, 0, text)
        self.assertIn("✓ Waydroid is off now; a run starts it (its device was checked before)", text)
        self.assertNotIn("session", " ".join(self.world.calls("waydroid")))  # checked, never started

    def test_nothing_answers(self) -> None:
        (self.root / "local.env").write_text("MAA_WEBUI_PORT=9\n")
        code, text = self.check()
        self.assertEqual(code, 1)
        self.assertIn("- The web UI does not answer (http://127.0.0.1:9/) → see systemctl --user status maa-webui.service and journalctl --user -u maa-webui.service", text)
        self.assertIn("- maa-cli not found → run scripts/install.sh again", text)
        self.assertFalse((self.root / "data").exists())  # changes nothing


class InstallScriptTest(TempDirMixin, unittest.TestCase):
    """scripts/install.sh end to end in a temporary copy of the project: on a terminal (a pty), through a pipe, again
    on the installation it made, and --check. Fakes for maa, docker, adb, systemctl, loginctl, curl and sudo; nothing
    is downloaded."""

    def setUp(self) -> None:
        self.make_tmp()
        self.world = FakeWorld(self.tmp / "world")
        self.world.container("android-a", 5555)
        python_fake(self.world.bin, "maa", "fake_maa.py")
        self.env = sandbox_env(self.world, self.tmp / "home", FAKE_MAA_LIBRARY_DIR=str(self.tmp / "core"), MAA_WEBUI_SETUP_WAIT="0", CC=str(self.tmp / "no-cc"), TERM="dumb")

    def install(self, root: Path, *args: str, answers: list[str] | None = None) -> tuple[int, str]:
        argv = ["bash", str(root / "scripts" / "install.sh"), *args]
        if answers is not None:
            return run_in_pty(argv, self.env, root, answers)
        done = subprocess.run(argv, env=self.env, cwd=root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, check=False)
        return done.returncode, done.stdout + done.stderr

    def test_on_a_terminal_then_again_then_without_one(self) -> None:
        root = copy_project(self.tmp / "project", package=True)
        # The setup takes the first free port from 3001 on this computer (a live maa-webui may have 3001), so the check
        # never reaches anything that runs here.
        port = next(number for number in range(setup.MAIN_PORT, setup.MAIN_PORT + 100) if setup.port_free(number))
        code, text = self.install(root, answers=["2", "", "", "", "", "", "", "", ""])
        self.assertEqual(code, 0, text)
        order = [
            "Step 1/6: Python environment",
            "Before you start: the Android device should be set up",
            "✓ Connected, Android has booted",
            "—— Summary ——",
            "Step 2/6: maa-cli",
            "Using maa-cli on PATH",
            "Step 4/6: local.env",
            "Writing the answers",
            "local.env: " + ("" if port == setup.MAIN_PORT else f"MAA_WEBUI_PORT={port}, ") + "MAA_WEBUI_CONTAINER=android-a",
            "Step 6/6: user service",
            "Checking that everything is ready",
            "! The web UI does not answer",
            "✓ Device 127.0.0.1:5555 is connected",
            "check again: scripts/install.sh --check",
        ]
        positions = [text.find(line) for line in order]
        self.assertNotIn(-1, positions, text)
        self.assertEqual(positions, sorted(positions), text)
        local = root / "local.env"
        self.assertEqual(stat.S_IMODE(local.stat().st_mode), 0o600)
        self.assertIn("MAA_WEBUI_CONTAINER=android-a\n", local.read_text())
        self.assertIn(f"MAA_WEBUI_MAA_BIN={self.world.bin / 'maa'}\n", local.read_text())
        config = json.loads((root / "data" / "config.json").read_text())
        self.assertEqual((config["container"]["start"], config["ui"]["lang"]), (True, "en"))
        self.assertIn('ExecStart="' + str(root) + '/scripts/run.sh"', (self.tmp / "home" / ".config" / "systemd" / "user" / "maa-webui.service").read_text())
        self.assertEqual(self.world.calls("systemctl"), ["--user daemon-reload", "--user enable maa-webui.service", "--user restart maa-webui.service"])
        self.assertIn("enable-linger", self.world.calls("loginctl")[-1])
        self.assertEqual(self.world.calls("curl") + self.world.calls("sudo"), [])
        self.assertEqual(list(root.glob("**/plan.json")), [])

        # Again, on a terminal: an existing installation is never asked and never changed.
        before = tree(root)
        code, text = self.install(root, answers=[])
        self.assertEqual(code, 0, text)
        self.assertIn("maa-webui is installed already, so nothing is asked; scripts/install.sh --setup asks the questions", text)
        self.assertNotIn("Language", text)
        self.assertEqual(tree(root), before)
        # --check asks nothing and changes nothing; the service is not really running here.
        code, text = self.install(root, "--check")
        self.assertEqual(code, 1, text)
        self.assertIn("! The web UI does not answer", text)
        self.assertEqual(tree(root), before)
        code, text = self.install(root, "--setup", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("--setup and --yes do not go together", text)

        # Without a terminal: today's installation, no question.
        fresh = copy_project(self.tmp / "fresh", package=True)
        code, text = self.install(fresh)
        self.assertEqual(code, 0, text)
        self.assertNotIn("Language", text)
        self.assertIn("Done. Open http://127.0.0.1:3001/", text)
        self.assertEqual(json.loads((fresh / "data" / "config.json").read_text()) if (fresh / "data" / "config.json").exists() else None, None)
        self.assertEqual((fresh / "local.env").read_text(), (fresh / "local.env.example").read_text() + f"\n# Added by scripts/install.sh: maa-cli found on PATH (the user service may have a shorter PATH).\nMAA_WEBUI_MAA_BIN={self.world.bin / 'maa'}\n")
        code, text = self.install(fresh, "--setup")
        self.assertEqual(code, 1)
        self.assertIn("--setup asks questions and needs a terminal", text)


class SetupHintTest(TempDirMixin, unittest.TestCase):
    """The first-visit hint of 一键长草 (DESIGN 11): kept per instance in state.json."""

    def client(self, **overrides: Any) -> TestClient:
        client = TestClient(create_app(self.make_settings(catalog_dir=PACKAGE_DIR / "catalog", **overrides)), base_url="http://127.0.0.1:3001")
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def state(self) -> dict[str, Any]:
        return json.loads((self.tmp / "data" / "state.json").read_text())

    def test_until_a_device_answers_or_it_is_dismissed(self) -> None:
        self.make_tmp()
        client = self.client()
        self.assertTrue(client.get("/api/state").json()["setup_hint"])
        self.assertTrue(self.state()["setup_hint"])
        for body in ({"show": True}, {"show": False, "x": 1}, {}):
            with self.subTest(body=body):
                self.assertEqual(client.post("/api/setup-hint", json=body, headers={"X-MAA-WebUI": "1"}).status_code, 400)
        self.assertEqual(client.post("/api/setup-hint", json={"show": False}).status_code, 403)  # the guard's header
        answer = client.post("/api/setup-hint", json={"show": False}, headers={"X-MAA-WebUI": "1"})
        self.assertEqual((answer.status_code, answer.json()["setup_hint"]), (200, False))
        self.assertFalse(self.state()["setup_hint"])

    def test_a_good_connection_test_ends_it(self) -> None:
        self.make_tmp()
        with mock.patch.dict(os.environ, {"FAKE_ADB_MODE": "offline"}):
            client = self.client()
            self.assertFalse(client.post("/api/connection/test", headers={"X-MAA-WebUI": "1"}).json()["ok"])
            self.assertTrue(client.get("/api/state").json()["setup_hint"])
        self.assertTrue(client.post("/api/connection/test", headers={"X-MAA-WebUI": "1"}).json()["ok"])
        self.assertFalse(client.get("/api/state").json()["setup_hint"])
        self.assertFalse(self.state()["setup_hint"])

    def test_a_good_run_ends_it_and_an_installation_that_has_run_never_sees_it(self) -> None:
        self.make_tmp()
        client = self.client()
        tasks = client.get("/api/queue").json()["tasks"]
        client.post("/api/run", json={"kind": "task", "id": tasks[0]["id"]}, headers={"X-MAA-WebUI": "1"})
        for _ in range(200):
            if not client.get("/api/state").json()["setup_hint"]:
                break
            time.sleep(0.05)
        self.assertFalse(client.get("/api/state").json()["setup_hint"])
        # An older installation: no word in state.json, but a run was started before (its maa-cli profile exists).
        self.make_tmp()
        (self.tmp / "data" / "maa" / "profiles").mkdir(parents=True)
        (self.tmp / "data" / "maa" / "profiles" / "default.json").write_text("{}")
        (self.tmp / "data" / "state.json").write_text(json.dumps({"version": 1, "fired": [], "timers_enabled": True}))
        self.assertFalse(self.client().get("/api/state").json()["setup_hint"])
        self.assertFalse(self.state()["setup_hint"])


if __name__ == "__main__":
    unittest.main()

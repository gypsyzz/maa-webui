"""scripts/run.sh NAME and scripts/add-instance.sh (DESIGN 12.1), scripts/run-gateway.sh and scripts/install-gateway.sh
(DESIGN 12.5), run in a temporary copy of the project with a fake .venv/bin/python that prints the environment it was
given, a fake systemctl and a temporary HOME."""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import unittest
from pathlib import Path

from support import REPO_DIR, TempDirMixin

FAKE_PYTHON = f"""#!/bin/sh
exec {sys.executable} -c 'import json, os, sys; print(json.dumps({{"args": sys.argv[1:], "env": {{k: v for k, v in os.environ.items() if k.startswith("MAA_WEBUI_")}}}}))' "$@"
"""
FAKE_SYSTEMCTL = """#!/bin/sh
printf '%s\\n' "$*" >>"$FAKE_SYSTEMCTL_LOG"
"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class InstanceScriptsTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "my project"  # a space, for the unit file escaping
        for name in ("run.sh", "common.sh", "add-instance.sh", "run-gateway.sh", "install-gateway.sh"):
            target = self.root / "scripts" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_DIR / "scripts" / name, target)
        (self.root / "systemd").mkdir()
        shutil.copy2(REPO_DIR / "systemd" / "maa-webui@.service.template", self.root / "systemd")
        shutil.copy2(REPO_DIR / "systemd" / "maa-webui-gateway.service.template", self.root / "systemd")
        shutil.copy2(REPO_DIR / "gateway.env.example", self.root)
        self.write_exe(self.root / ".venv" / "bin" / "python", FAKE_PYTHON)
        self.bin = self.tmp / "bin"
        self.write_exe(self.bin / "systemctl", FAKE_SYSTEMCTL)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.systemctl_log = self.tmp / "systemctl.log"

    @staticmethod
    def write_exe(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def env(self, **extra: str) -> dict[str, str]:
        env = {key: value for key, value in os.environ.items() if not key.startswith(("MAA_", "XDG_"))}
        env.update({"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"), "PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_SYSTEMCTL_LOG": str(self.systemctl_log)})
        env.update(extra)
        return env

    def script(self, name: str, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(self.root / "scripts" / name), *args], env=self.env(**env), capture_output=True, text=True, timeout=30)

    def run_env(self, *args: str, **env: str) -> dict[str, str]:
        result = self.script("run.sh", *args, **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(result.stdout)
        self.assertEqual(doc["args"], ["-m", "maa_webui"])
        return doc["env"]

    def gateway_env(self, **env: str) -> dict[str, str]:
        result = self.script("run-gateway.sh", **env)
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(result.stdout)
        self.assertEqual(doc["args"], ["-m", "maa_webui.gateway"])
        return doc["env"]

    def write(self, relative: str, text: str) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def main_env(self) -> None:
        self.write("local.env", "MAA_WEBUI_HOST=0.0.0.0\nMAA_WEBUI_PORT=3001\nMAA_WEBUI_ALLOWED_HOSTS=maa.example:3001\nMAA_WEBUI_DATA=/srv/main-data\nMAA_WEBUI_NAME=main\nMAA_WEBUI_MAA_BIN=/opt/maa/maa\nMAA_WEBUI_CONTAINER=main-device\nMAA_WEBUI_TOUCH=1\nMAA_WEBUI_SLUG=home\n")

    def systemctl_calls(self) -> list[str]:
        return self.systemctl_log.read_text().splitlines() if self.systemctl_log.exists() else []

    # run.sh ---------------------------------------------------------------------------------------------------------

    def test_main_instance_as_before(self) -> None:
        self.main_env()
        env = self.run_env()
        self.assertEqual(env, {"MAA_WEBUI_HOST": "0.0.0.0", "MAA_WEBUI_PORT": "3001", "MAA_WEBUI_ALLOWED_HOSTS": "maa.example:3001", "MAA_WEBUI_DATA": "/srv/main-data", "MAA_WEBUI_NAME": "main", "MAA_WEBUI_MAA_BIN": "/opt/maa/maa", "MAA_WEBUI_CONTAINER": "main-device", "MAA_WEBUI_TOUCH": "1", "MAA_WEBUI_SLUG": "home"})
        self.assertEqual(self.run_env(""), env)  # an empty name is the main instance too
        os.remove(self.root / "local.env")
        self.assertEqual(self.run_env(), {})

    def test_instance_takes_nothing_instance_only_from_the_main_file(self) -> None:
        self.main_env()
        self.write("instances/second/local.env", "MAA_WEBUI_PORT=3002\n")
        env = self.run_env("second", MAA_WEBUI_ALLOWED_HOSTS="from.caller:1", MAA_WEBUI_CONTAINER="from-caller", MAA_WEBUI_TOUCH="1", MAA_WEBUI_SLUG="from-caller")
        # The name defaults to the instance's; the main instance's slug is not this one's (its slug is its NAME).
        self.assertEqual(env, {"MAA_WEBUI_HOST": "0.0.0.0", "MAA_WEBUI_PORT": "3002", "MAA_WEBUI_DATA": f"{self.root}/instances/second/data", "MAA_WEBUI_MAA_BIN": "/opt/maa/maa", "MAA_WEBUI_NAME": "second"})
        self.write("instances/second/local.env", "MAA_WEBUI_PORT=3002\nMAA_WEBUI_ALLOWED_HOSTS=maa.example:3002\nMAA_WEBUI_DATA=/srv/second\nMAA_WEBUI_NAME='Second device'\nMAA_WEBUI_HOST=127.0.0.1\nMAA_WEBUI_CONTAINER=second-device\nMAA_WEBUI_TOUCH=1\n")
        env = self.run_env("second")
        self.assertEqual(env["MAA_WEBUI_NAME"], "Second device")
        self.assertEqual(env["MAA_WEBUI_TOUCH"], "1")
        self.assertEqual((env["MAA_WEBUI_ALLOWED_HOSTS"], env["MAA_WEBUI_DATA"], env["MAA_WEBUI_NAME"], env["MAA_WEBUI_HOST"], env["MAA_WEBUI_CONTAINER"]), ("maa.example:3002", "/srv/second", "Second device", "127.0.0.1", "second-device"))

    def test_bundled_maa_serves_the_instances(self) -> None:
        self.write_exe(self.root / "data" / "bin" / "maa", "#!/bin/sh\nexit 0\n")
        self.write("instances/second/local.env", "MAA_WEBUI_PORT=3002\n")
        self.assertEqual(self.run_env("second")["MAA_WEBUI_MAA_BIN"], f"{self.root}/data/bin/maa")

    def test_bad_names_missing_instance_and_missing_port(self) -> None:
        self.main_env()
        for name in ("../second", "a b", "-x", "x/y", "a" * 33, "zweité", "_x"):
            with self.subTest(name=name):
                result = self.script("run.sh", name)
                self.assertEqual((result.returncode, result.stdout), (1, ""))
                self.assertIn("invalid instance name", result.stderr)
        result = self.script("run.sh", "second")
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("instance 'second' does not exist", result.stderr)
        self.assertIn("scripts/add-instance.sh second PORT", result.stderr)
        # No port of its own: an error, never the main file's port or one from the caller's environment.
        self.write("instances/second/local.env", "MAA_WEBUI_NAME=second\n")
        result = self.script("run.sh", "second", MAA_WEBUI_PORT="3005")
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("instance 'second' has no MAA_WEBUI_PORT", result.stderr)

    # add-instance.sh ------------------------------------------------------------------------------------------------

    def test_add_instance_and_run_it_again(self) -> None:
        self.main_env()
        port = str(free_port())
        result = self.script("add-instance.sh", "second", port)
        self.assertEqual(result.returncode, 0, result.stderr)
        file = self.root / "instances" / "second" / "local.env"
        self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(file.parent.stat().st_mode), 0o700)
        self.assertIn(f"MAA_WEBUI_PORT={port}\nMAA_WEBUI_NAME=second\n", file.read_text())
        unit = (self.home / ".config" / "systemd" / "user" / "maa-webui@.service").read_text()
        self.assertIn(f'ExecStart="{self.root}/scripts/run.sh" "%i"', unit)
        self.assertIn(f"WorkingDirectory={self.root}\n", unit)
        self.assertEqual(self.systemctl_calls(), ["--user daemon-reload", "--user enable maa-webui@second.service", "--user start maa-webui@second.service"])
        env = self.run_env("second")
        self.assertEqual((env["MAA_WEBUI_PORT"], env["MAA_WEBUI_NAME"], env["MAA_WEBUI_DATA"]), (port, "second", f"{self.root}/instances/second/data"))
        # Again: settings untouched (even edited ones), the unit installed and started again.
        file.write_text(file.read_text() + "MAA_WEBUI_ADB_BIN=/opt/adb\n")
        before = file.read_text()
        result = self.script("add-instance.sh", "second", port)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("exists; leaving it as it is", result.stdout)
        self.assertEqual(file.read_text(), before)
        self.assertEqual(len(self.systemctl_calls()), 6)
        # Another port for an existing instance: refused, nothing changed.
        result = self.script("add-instance.sh", "second", str(free_port()))
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"instance 'second' already exists with port {port}", result.stderr)
        self.assertEqual(file.read_text(), before)

    def test_port_clashes_and_bad_arguments(self) -> None:
        cases = [(("x", "3001"), "is the main instance's")]  # no local.env: the default port 3001
        for args, message in cases:
            result = self.script("add-instance.sh", *args, "--no-service")
            self.assertEqual(result.returncode, 1)
            self.assertIn(message, result.stderr)
        self.main_env()
        result = self.script("add-instance.sh", "x", "3001", "--no-service")
        self.assertIn("is the main instance's", result.stderr)
        self.write("instances/second/local.env", "MAA_WEBUI_PORT=3002\n")
        result = self.script("add-instance.sh", "third", "3002", "--no-service")
        self.assertEqual(result.returncode, 1)
        self.assertIn("port 3002 is already used by instance 'second'", result.stderr)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            busy = str(listener.getsockname()[1])
            result = self.script("add-instance.sh", "third", busy, "--no-service")
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"port {busy} is in use by another program", result.stderr)
        for args, message in [(("third", "abc"), "PORT must be"), (("third", "0"), "PORT must be"), (("third", "70000"), "PORT must be"), (("../third", "3003"), "invalid instance name"), (("third",), "expected NAME and PORT"), (("third", "3003", "--bogus"), "unknown option")]:
            with self.subTest(args=args):
                result = self.script("add-instance.sh", *args, "--no-service")
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
        self.assertFalse((self.root / "instances" / "third").exists())
        self.assertEqual(self.systemctl_calls(), [])

    def test_container_option(self) -> None:
        port = str(free_port())
        result = self.script("add-instance.sh", "second", port, "--container", "second-device", "--no-service")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.run_env("second")["MAA_WEBUI_CONTAINER"], "second-device")
        result = self.script("add-instance.sh", "third", str(free_port()), "--no-service")
        self.assertIn("#MAA_WEBUI_CONTAINER=\n", (self.root / "instances" / "third" / "local.env").read_text())
        self.assertNotIn("MAA_WEBUI_CONTAINER", self.run_env("third"))
        # Touch input: a commented example only (the gateway's 添加用户 sets it after it, DESIGN 12.5), so it stays off.
        self.assertIn("\n#MAA_WEBUI_TOUCH=\n", (self.root / "instances" / "third" / "local.env").read_text())
        self.assertNotIn("MAA_WEBUI_TOUCH", self.run_env("third", MAA_WEBUI_TOUCH="1"))
        for bad in ("x", "-x", "a b", "a;b", "$(id)"):
            with self.subTest(bad=bad):
                result = self.script("add-instance.sh", "fourth", str(free_port()), "--container", bad, "--no-service")
                self.assertEqual(result.returncode, 1)
                self.assertIn("invalid container name", result.stderr)
        self.assertFalse((self.root / "instances" / "fourth").exists())
        before = (self.root / "instances" / "second" / "local.env").read_text()
        result = self.script("add-instance.sh", "second", port, "--container", "other-device", "--no-service")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--container is not applied to an existing instance", result.stdout)
        self.assertEqual((self.root / "instances" / "second" / "local.env").read_text(), before)

    def test_no_service(self) -> None:
        result = self.script("add-instance.sh", "second", str(free_port()), "--no-service")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Start it with: scripts/run.sh second", result.stdout)
        self.assertEqual(self.systemctl_calls(), [])
        self.assertFalse((self.home / ".config" / "systemd").exists())

    # The gateway ------------------------------------------------------------------------------------------------------

    def test_run_gateway_reads_gateway_env(self) -> None:
        self.main_env()
        self.assertEqual(self.gateway_env(), {})  # defaults are the app's; nothing of local.env
        self.write("gateway.env", "MAA_WEBUI_GATEWAY_HOST=192.0.2.10\nMAA_WEBUI_GATEWAY_PORT=3000\nMAA_WEBUI_GATEWAY_ALLOWED_HOSTS=maa.example:3000\n")
        self.assertEqual(self.gateway_env(MAA_WEBUI_GATEWAY_PORT="4000"), {"MAA_WEBUI_GATEWAY_HOST": "192.0.2.10", "MAA_WEBUI_GATEWAY_PORT": "3000", "MAA_WEBUI_GATEWAY_ALLOWED_HOSTS": "maa.example:3000"})
        os.remove(self.root / ".venv" / "bin" / "python")
        result = self.script("run-gateway.sh")
        self.assertEqual(result.returncode, 1)
        self.assertIn(".venv is missing", result.stderr)

    def test_install_gateway_and_run_it_again(self) -> None:
        result = self.script("install-gateway.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = self.root / "gateway.env"
        self.assertEqual(settings.read_text(), (REPO_DIR / "gateway.env.example").read_text())
        self.assertEqual(stat.S_IMODE(settings.stat().st_mode), 0o600)
        unit = (self.home / ".config" / "systemd" / "user" / "maa-webui-gateway.service").read_text()
        self.assertIn(f'ExecStart="{self.root}/scripts/run-gateway.sh"', unit)
        self.assertIn(f"WorkingDirectory={self.root}\n", unit)
        self.assertEqual(self.systemctl_calls(), ["--user daemon-reload", "--user enable maa-webui-gateway.service", "--user restart maa-webui-gateway.service"])
        self.assertIn("Open http://127.0.0.1:3000/", result.stdout)
        self.assertIn("no login", result.stdout)
        # Again: gateway.env untouched (even edited), the unit written and restarted again.
        settings.write_text("MAA_WEBUI_GATEWAY_HOST=192.0.2.10\nMAA_WEBUI_GATEWAY_PORT=3005\n")
        result = self.script("install-gateway.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("gateway.env exists; leaving it as it is", result.stdout)
        self.assertIn("Open http://192.0.2.10:3005/", result.stdout)
        self.assertEqual(settings.read_text(), "MAA_WEBUI_GATEWAY_HOST=192.0.2.10\nMAA_WEBUI_GATEWAY_PORT=3005\n")
        self.assertEqual(len(self.systemctl_calls()), 6)
        self.assertEqual(self.gateway_env(), {"MAA_WEBUI_GATEWAY_HOST": "192.0.2.10", "MAA_WEBUI_GATEWAY_PORT": "3005"})

    def test_install_gateway_without_service_and_errors(self) -> None:
        result = self.script("install-gateway.sh", "--no-service")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("scripts/run-gateway.sh", result.stdout)
        self.assertTrue((self.root / "gateway.env").is_file())
        self.assertEqual(self.systemctl_calls(), [])
        self.assertFalse((self.home / ".config" / "systemd").exists())
        result = self.script("install-gateway.sh", "--bogus")
        self.assertEqual(result.returncode, 1)
        self.assertIn("unknown option", result.stderr)
        os.remove(self.root / ".venv" / "bin" / "python")
        result = self.script("install-gateway.sh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("run scripts/install.sh first", result.stderr)
        self.assertEqual(self.systemctl_calls(), [])


if __name__ == "__main__":
    unittest.main()

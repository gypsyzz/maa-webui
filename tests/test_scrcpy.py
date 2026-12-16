"""scripts/scrcpy.sh (DESIGN 12.2) in a temporary copy of the project, with fake docker, adb and scrcpy and a
temporary HOME. No real window is opened."""

from __future__ import annotations

import json
import os
import pty
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path

from support import REPO_DIR, TESTS_DIR, TempDirMixin, write_json

SCRCPY_ARGS = ["--no-mouse-hover", "--no-audio", "--video-bit-rate=2M", "--max-fps=10"]
# The only programs the script finds on PATH besides the fakes: never a real scrcpy, adb or docker.
TOOLS = ("bash", "dirname", "ps", "setsid", "mktemp", "sleep", "tail", "rm", "mkdir", "mv", "cat")


def wrapper(path: Path, script: Path, env: dict[str, str]) -> Path:
    exports = "".join(f"export {key}={shlex.quote(value)}\n" for key, value in env.items())
    path.write_text(f'#!/bin/sh\n{exports}exec {shlex.quote(sys.executable)} {shlex.quote(str(script))} "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


def desktop_exec_argv(value: str) -> list[str]:
    """Undo a desktop entry's Exec escaping as a launcher does: %%, then the key file's string escape, then quoting."""
    value = value.replace("%%", "%")
    unescaped, index = "", 0
    while index < len(value):
        if value[index] == "\\" and index + 1 < len(value):
            unescaped += {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}.get(value[index + 1], "\\" + value[index + 1])
            index += 2
        else:
            unescaped += value[index]
            index += 1
    argv, current, quoted, index, started = [], "", False, 0, False
    while index < len(unescaped):
        char = unescaped[index]
        if quoted and char == "\\" and index + 1 < len(unescaped) and unescaped[index + 1] in '"`$\\':
            current += unescaped[index + 1]
            index += 2
            continue
        if char == '"':
            quoted, started = not quoted, True
        elif char == " " and not quoted:
            if started or current:
                argv.append(current)
            current, started = "", False
        else:
            current += char
        index += 1
    if started or current:
        argv.append(current)
    return argv


class ScrcpyScriptTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.make_root(self.tmp / "my project")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.tools = self.tmp / "tools"
        self.tools.mkdir()
        for tool in TOOLS:
            found = shutil.which(tool)
            assert found, tool
            (self.tools / tool).symlink_to(found)
        self.state_file = self.tmp / "container.json"
        self.docker_log = self.tmp / "docker.jsonl"
        self.adb_log = self.tmp / "adb.jsonl"
        self.scrcpy_log = self.tmp / "scrcpy.jsonl"
        self.docker = wrapper(self.bin / "docker", TESTS_DIR / "fake_docker.py", {"FAKE_DOCKER_STATE": str(self.state_file), "FAKE_DOCKER_LOG": str(self.docker_log)})
        self.adb = wrapper(self.bin / "adb", TESTS_DIR / "fake_adb.py", {"FAKE_DOCKER_STATE": str(self.state_file), "FAKE_ADB_LOG": str(self.adb_log)})
        wrapper(self.bin / "scrcpy", TESTS_DIR / "fake_scrcpy.py", {"FAKE_SCRCPY_LOG": str(self.scrcpy_log)})
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.write("local.env", "MAA_WEBUI_PORT=3001\nMAA_WEBUI_CONTAINER=main-device\n")
        self.config("data/config.json", "127.0.0.1:5555")
        self.write("instances/second/local.env", "MAA_WEBUI_PORT=3002\nMAA_WEBUI_NAME=second\nMAA_WEBUI_CONTAINER=second-device\n")
        self.config("instances/second/data/config.json", "127.0.0.1:5556")

    def make_root(self, root: Path) -> Path:
        for name in ("scrcpy.sh", "common.sh"):
            target = root / "scripts" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_DIR / "scripts" / name, target)
        shutil.copytree(REPO_DIR / "maa_webui", root / "maa_webui", ignore=shutil.ignore_patterns("__pycache__"))
        python = root / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
        python.chmod(0o755)
        return root

    def write(self, relative: str, text: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def config(self, relative: str, address: str) -> None:
        write_json(self.root / relative, {"connection": {"preset": "ADB", "adb_path": str(self.adb), "address": address, "config": ""}})

    def set_container(self, running: bool, booted: bool = True) -> None:
        write_json(self.state_file, {"running": running, "boot_at": (time.time() - 1) if running and booted else None})

    def env(self, **extra: str) -> dict[str, str]:
        env = {key: value for key, value in os.environ.items() if not key.startswith(("MAA_", "XDG_", "FAKE_")) and key not in ("DISPLAY", "WAYLAND_DISPLAY", "ADB")}
        env.update({"HOME": str(self.home), "PATH": f"{self.bin}:{self.tools}", "DISPLAY": ":99", "MAA_WEBUI_DOCKER_BIN": str(self.docker), "MAA_WEBUI_BOOT_SETTLE": "0.2", "MAA_WEBUI_BOOT_TIMEOUT": "5", "FAKE_DOCKER_NAME": "main-device", "TMPDIR": str(self.tmp)})
        env.update(extra)
        return {key: value for key, value in env.items() if value is not None}

    def script(self, *args: str, root: Path | None = None, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str((root or self.root) / "scripts" / "scrcpy.sh"), *args], env=self.env(**env), capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)

    @staticmethod
    def calls(path: Path) -> list[dict]:
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def docker_calls(self) -> list[str]:
        return [call["argv"][0] for call in self.calls(self.docker_log)]

    def test_main_instance_container_off(self) -> None:
        self.set_container(running=False)
        before = sorted(path.name for path in (self.root / "data").iterdir())
        result = self.script()
        self.assertEqual(result.returncode, 0, result.stderr)
        [call] = self.calls(self.scrcpy_log)
        self.assertEqual(call["argv"], ["-s", "127.0.0.1:5555", *SCRCPY_ARGS, "--window-title=127.0.0.1:5555"])
        self.assertEqual(call["adb"], str(self.adb))
        self.assertEqual(self.docker_calls(), ["inspect", "start"])
        self.assertEqual([call["argv"] for call in self.calls(self.docker_log)][1], ["start", "main-device"])
        for line in ("container: not running; starting it", "container: waiting for Android to boot (at most 5 s)", "container: booted; waiting another 0.2 s", "container: ready"):
            self.assertIn(line, result.stderr)
        self.assertEqual(sorted(path.name for path in (self.root / "data").iterdir()), before)  # nothing written

    def test_instance_already_running_with_extra_arguments(self) -> None:
        self.set_container(running=True)
        result = self.script("second", "--", "--turn-screen-off", "--stay-awake", FAKE_DOCKER_NAME="second-device")
        self.assertEqual(result.returncode, 0, result.stderr)
        [call] = self.calls(self.scrcpy_log)
        self.assertEqual(call["argv"], ["-s", "127.0.0.1:5556", *SCRCPY_ARGS, "--window-title=second", "--turn-screen-off", "--stay-awake"])
        self.assertEqual([call["argv"] for call in self.calls(self.docker_log)], [["inspect", "--format", "{{.State.Running}}", "second-device"]])
        self.assertIn("container: running and booted", result.stderr)

    def test_without_a_container_it_only_connects(self) -> None:
        self.write("local.env", "MAA_WEBUI_PORT=3001\n")
        self.write("instances/second/local.env", "MAA_WEBUI_PORT=3002\n")
        self.set_container(running=True)
        for args, address in (((), "127.0.0.1:5555"), (("second",), "127.0.0.1:5556")):
            result = self.script(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"adb connect: connected to {address}", result.stderr)
        self.assertEqual(self.docker_calls(), [])
        # Without a name: the address; an extra instance's name defaults to its NAME (load_settings).
        self.assertEqual([call["argv"][-1] for call in self.calls(self.scrcpy_log)], ["--window-title=127.0.0.1:5555", "--window-title=second"])
        # The main file's container never reaches an instance.
        self.write("local.env", "MAA_WEBUI_PORT=3001\nMAA_WEBUI_CONTAINER=main-device\n")
        result = self.script("second")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.docker_calls(), [])

    def test_errors(self) -> None:
        self.set_container(running=False)
        cases = [
            ((), {"PATH": str(self.tools)}, "error: scrcpy not found on PATH"),
            ((), {"DISPLAY": None}, "error: no display: neither DISPLAY nor WAYLAND_DISPLAY is set"),
            (("third",), {}, "error: instance 'third' does not exist"),
            (("../second",), {}, "error: invalid instance name"),
            (("--bogus",), {}, "error: unknown option: --bogus"),
            ((), {"FAKE_DOCKER_NAME": "someone-else"}, "error: container: docker inspect failed: Error response from daemon: No such container: (container)"),
            ((), {"FAKE_DOCKER_BOOT": "-1", "MAA_WEBUI_BOOT_TIMEOUT": "1"}, "error: container: Android did not finish booting within 1 s"),
            ((), {"MAA_WEBUI_DOCKER_BIN": str(self.tmp / "no-docker")}, "error: container: docker not found or not runnable"),
        ]
        for index, (args, env, message) in enumerate(cases):
            with self.subTest(message=message):
                self.set_container(running=False)
                for log in (self.docker_log, self.scrcpy_log):
                    log.unlink(missing_ok=True)
                result = self.script(*args, **env)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.calls(self.scrcpy_log), [])
                if index < 5:  # refused before anything touched the container
                    self.assertEqual(self.docker_calls(), [])

    def test_starts_again_after_a_stop_that_was_under_way(self) -> None:
        self.set_container(running=True)
        stop = subprocess.Popen([str(self.docker), "stop", "main-device"], env={**self.env(), "FAKE_DOCKER_STOP_SLEEP": "1.0"}, stdout=subprocess.DEVNULL)
        self.addCleanup(stop.wait)
        for _ in range(200):  # until Android is going down
            if json.loads(self.state_file.read_text())["boot_at"] is None:
                break
            time.sleep(0.01)
        result = self.script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("container: it was stopped meanwhile; starting it again", result.stderr)
        self.assertEqual(self.docker_calls()[-1], "start")
        self.assertEqual(len(self.calls(self.scrcpy_log)), 1)

    def test_detach(self) -> None:
        self.set_container(running=True)
        started = time.monotonic()
        result = self.script("--detach", FAKE_SCRCPY_SLEEP="30")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(time.monotonic() - started, 15)
        [call] = self.calls(self.scrcpy_log)
        self.addCleanup(lambda: os.kill(call["pid"], signal.SIGKILL))
        self.assertTrue(call["own_session"])
        self.assertIn(f"scrcpy started (process {call['pid']})", result.stdout)
        self.assertEqual(call["argv"], ["-s", "127.0.0.1:5555", *SCRCPY_ARGS, "--window-title=127.0.0.1:5555"])
        self.assertEqual(list(self.tmp.glob("maa-webui-scrcpy.*")), [])

    def test_detach_failure(self) -> None:
        self.set_container(running=True)
        result = self.script("--detach", FAKE_SCRCPY_EXIT="1", FAKE_SCRCPY_SAY="ERROR: Could not find any ADB device")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ERROR: Could not find any ADB device", result.stderr)
        self.assertIn("error: scrcpy ended at once (exit code 1)", result.stderr)
        self.assertNotIn("Press Enter", result.stdout + result.stderr)  # no terminal on stdin: no wait

    def test_detach_failure_waits_for_enter_on_a_terminal(self) -> None:
        master, slave = pty.openpty()
        proc = subprocess.Popen(["bash", str(self.root / "scripts" / "scrcpy.sh"), "--detach"], env=self.env(DISPLAY=None), stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        output = b""
        deadline = time.monotonic() + 20
        while b"Press Enter" not in output and time.monotonic() < deadline:
            output += os.read(master, 1024)
        self.assertIn(b"error: no display", output)
        time.sleep(0.2)
        self.assertIsNone(proc.poll())  # still waiting
        os.write(master, b"\n")
        self.assertEqual(proc.wait(10), 1)
        os.close(master)

    def test_install_launcher(self) -> None:
        odd = self.make_root(self.tmp / 'odd "dir" $HOME `x` 50% back\\slash')
        shutil.copytree(self.root / "instances", odd / "instances")
        result = self.script("second", "--install-launcher", root=odd)
        self.assertEqual(result.returncode, 0, result.stderr)
        file = self.home / ".local" / "share" / "applications" / "maa-webui-scrcpy-second.desktop"
        lines = dict(line.split("=", 1) for line in file.read_text().splitlines() if "=" in line)
        self.assertEqual(desktop_exec_argv(lines["Exec"]), [str(odd / "scripts" / "scrcpy.sh"), "second", "--detach"])
        self.assertEqual((lines["Terminal"], lines["Type"], lines["Name"]), ("true", "Application", "MAA WebUI scrcpy (second)"))
        data_home = self.tmp / "data-home"
        result = self.script("--install-launcher", XDG_DATA_HOME=str(data_home))
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = dict(line.split("=", 1) for line in (data_home / "applications" / "maa-webui-scrcpy.desktop").read_text().splitlines() if "=" in line)
        self.assertEqual(desktop_exec_argv(lines["Exec"]), [str(self.root / "scripts" / "scrcpy.sh"), "--detach"])
        self.assertEqual(lines["Exec"], f'"{self.root}/scripts/scrcpy.sh" --detach')
        self.assertEqual(self.calls(self.scrcpy_log), [])
        self.assertEqual(self.docker_calls(), [])

    def test_exec_parser_reads_the_spec_examples(self) -> None:
        self.assertEqual(desktop_exec_argv('"/a b/c" x'), ["/a b/c", "x"])
        self.assertEqual(desktop_exec_argv('"a\\\\\\\\b \\\\$c"'), ["a\\b $c"])


if __name__ == "__main__":
    unittest.main()

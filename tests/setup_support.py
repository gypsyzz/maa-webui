"""Fixtures for the setup's tests (DESIGN 12.6): a temporary copy of the project, and a folder of fakes that comes
first on PATH, for every program the setup and the scripts may call: docker, waydroid, adb (from tests/fake_*.py,
their state in JSON "world" files), and systemctl, loginctl, xdg-open, ip, sudo, curl, maa (shell scripts that log
their arguments). Nothing real is ever reached."""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import shlex
import shutil
import subprocess
import sys
import termios
import time
from pathlib import Path
from typing import Any

from support import REPO_DIR, TESTS_DIR

ARKNIGHTS = "com.hypergryph.arknights"
ARM = "x86_64,x86,arm64-v8a,armeabi-v7a,armeabi"


def write_exe(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def python_fake(directory: Path, name: str, script: str) -> Path:
    # -I -S: a fast start, and nothing from the current folder or the user's site-packages.
    return write_exe(directory / name, f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -S {shlex.quote(str(TESTS_DIR / script))} "$@"\n')


def logging_fake(directory: Path, name: str, log: Path, body: str = "") -> Path:
    """A shell fake that appends its arguments to `log`, one line per call, then runs `body`."""
    return write_exe(directory / name, f"#!/bin/sh\nprintf '%s\\n' \"$*\" >>{shlex.quote(str(log))}\n{body}")


class FakeWorld:
    """The fakes' state and logs in one folder: docker.json, adb.json, waydroid.json, ip.txt and *.log."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.bin = base / "bin"
        self.bin.mkdir(parents=True, exist_ok=True)
        self.docker = base / "docker.json"
        self.adb = base / "adb.json"
        self.waydroid = base / "waydroid.json"
        self.ip = base / "ip.txt"
        self.containers: list[dict[str, Any]] = []
        self.devices: dict[str, dict[str, Any]] = {}
        self.save_docker()
        self.save_adb()
        self.set_waydroid(False)
        self.set_ip([])
        python_fake(self.bin, "docker", "fake_docker.py")
        python_fake(self.bin, "adb", "fake_adb.py")
        python_fake(self.bin, "waydroid", "fake_waydroid.py")
        logging_fake(self.bin, "systemctl", self.log("systemctl"))
        logging_fake(self.bin, "loginctl", self.log("loginctl"), 'case "$1" in show-user) echo "Linger=${FAKE_LINGER:-no}" ;; esac\n')
        logging_fake(self.bin, "xdg-open", self.log("xdg-open"))
        logging_fake(self.bin, "sudo", self.log("sudo"), "exit 1\n")
        logging_fake(self.bin, "curl", self.log("curl"), "exit 7\n")
        logging_fake(self.bin, "ip", self.log("ip"), f"cat {shlex.quote(str(self.ip))}\n")

    def log(self, name: str) -> Path:
        return self.base / f"{name}.log"

    def calls(self, name: str) -> list[str]:
        path = self.log(name)
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def env(self) -> dict[str, str]:
        return {"FAKE_DOCKER_WORLD": str(self.docker), "FAKE_ADB_WORLD": str(self.adb), "FAKE_WAYDROID_WORLD": str(self.waydroid), "FAKE_DOCKER_LOG": str(self.log("docker")), "FAKE_ADB_LOG": str(self.log("adb")), "FAKE_WAYDROID_LOG": str(self.log("waydroid"))}

    def container(self, name: str, port: int | None, running: bool = True, image: str = "redroid/redroid:13.0.0-latest", **device: Any) -> None:
        """A Redroid container and the device behind its port (see device)."""
        self.containers.append({"id": f"{len(self.containers) + 1:x}".rjust(64, "a"), "name": name, "image": image, "running": running, "port": port, "host_ip": "127.0.0.1", "boot": 0})
        self.save_docker()
        if port:
            self.device(f"127.0.0.1:{port}", container=name, **device)

    def device(self, address: str, state: str = "device", size: str = "1280x720", abi: str = ARM, packages: tuple[str, ...] = (ARKNIGHTS,), **extra: Any) -> None:
        self.devices[address] = {"state": state, "booted": True, "size": size, "abi": abi, "packages": list(packages), **extra}
        self.save_adb()

    def docker_error(self, error: str | None) -> None:
        self.docker.write_text(json.dumps({"error": error, "containers": self.containers}))

    def save_docker(self) -> None:
        self.docker_error(None)

    def save_adb(self) -> None:
        connected = json.loads(self.adb.read_text())["connected"] if self.adb.exists() else []
        self.adb.write_text(json.dumps({"devices": self.devices, "connected": connected}))

    def set_waydroid(self, running: bool, ip: str = "192.168.240.112") -> None:
        self.waydroid.write_text(json.dumps({"running": running, "ip": ip}))

    def set_ip(self, addresses: list[tuple[str, str]]) -> None:
        """`ip -o -4 addr show scope global` lines: (interface, address/prefix)."""
        self.ip.write_text("".join(f"{index + 2}: {name}    inet {address} brd 0.0.0.0 scope global {name}\\       valid_lft forever preferred_lft forever\n" for index, (name, address) in enumerate(addresses)))

    def running(self, name: str) -> bool:
        return next(item["running"] for item in json.loads(self.docker.read_text())["containers"] if item["name"] == name)

    def set_state(self, address: str, state: str) -> None:
        doc = json.loads(self.adb.read_text())
        doc["devices"][address]["state"] = state
        self.devices = doc["devices"]
        self.adb.write_text(json.dumps(doc))

    def drop(self, *names: str) -> None:
        """Take programs off PATH (not installed)."""
        for name in names:
            (self.bin / name).unlink()


def copy_project(root: Path, package: bool = False) -> Path:
    """The scripts, unit templates and examples (and with `package` the app itself) in a folder of their own, with a
    .venv/bin/python that runs this interpreter but never pip."""
    root.mkdir(parents=True)
    for name in ("scripts", "systemd", "native"):
        shutil.copytree(REPO_DIR / name, root / name)
    for name in ("local.env.example", "gateway.env.example", "requirements.txt"):
        shutil.copy2(REPO_DIR / name, root / name)
    if package:
        shutil.copytree(REPO_DIR / "maa_webui", root / "maa_webui", ignore=shutil.ignore_patterns("__pycache__"))
    write_exe(root / ".venv" / "bin" / "python", f'#!/bin/sh\nif [ "$1" = "-m" ] && [ "$2" = "pip" ]; then exit 0; fi\nexec {shlex.quote(sys.executable)} "$@"\n')
    return root


# Harmless programs the scripts and the setup use. The sandbox's PATH has links to these and nothing else from the
# system, so that a program the test leaves out (no docker, no adb) is missing, never the machine's real one.
SYSTEM_TOOLS = (
    "bash", "sh", "env", "cat", "cp", "mv", "rm", "mkdir", "chmod", "ln", "sed", "grep", "awk", "find", "install", "tar", "gzip", "sha256sum", "uname", "mktemp",
    "dirname", "basename", "head", "tail", "tr", "sort", "cut", "wc", "touch", "stat", "readlink", "realpath", "sleep", "id", "date", "ls", "true", "false", "python3", "setsid", "nohup", "kill", "tee",
)  # fmt: skip


def system_bin(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for name in SYSTEM_TOOLS:
        found = shutil.which(name, path="/usr/bin:/bin")
        if found and not (directory / name).exists():
            (directory / name).symlink_to(found)
    return directory


def sandbox_env(world: FakeWorld, home: Path, **extra: str) -> dict[str, str]:
    """An environment with the fakes first on PATH, then only the harmless system tools of SYSTEM_TOOLS, a temporary
    HOME and XDG folders, and nothing of the caller's."""
    home.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": f"{world.bin}:{system_bin(world.base / 'system')}",
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_RUNTIME_DIR": str(home / "run"),
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        **world.env(),
    }
    env.update(extra)
    return env


def tree(root: Path) -> dict[str, bytes]:
    """Every file under root with its bytes (to show that nothing was written)."""
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


class Script:
    """Scripted answers for setup.Console: each a string, or a callable returning one (to change the world first).
    EOFError when they run out. `lines` is the session as a terminal would show it."""

    def __init__(self, answers: list[Any]) -> None:
        self.answers = list(answers)
        self.lines: list[str] = []
        self.asked = 0

    def read(self, prompt: str) -> str:
        self.asked += 1
        if not self.answers:
            self.lines.append(prompt)
            raise EOFError
        answer = self.answers.pop(0)
        answer = answer() if callable(answer) else answer
        self.lines.append(prompt + answer)
        return answer

    def write(self, text: str) -> None:
        self.lines.append(text)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def run_in_pty(argv: list[str], env: dict[str, str], cwd: Path, answers: list[str], timeout: float = 120.0) -> tuple[int, str]:
    """Run a program on a terminal of its own (a pty as its controlling terminal, stdin, stdout and stderr) and type
    each answer when it waits at a prompt (its output ends with ': ' or '：' and stays quiet). Returns the exit code
    and everything the terminal showed, answers included."""
    master, slave = pty.openpty()

    def controlling_terminal() -> None:
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=cwd, preexec_fn=controlling_terminal, close_fds=True)
    os.close(slave)
    output = b""
    sent_at = 0
    pending = list(answers)
    deadline = time.monotonic() + timeout
    try:
        while True:
            ready, _, _ = select.select([master], [], [], 0.15)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:  # the other side has closed
                    break
                if not chunk:
                    break
                output += chunk
                continue
            if proc.poll() is not None and not select.select([master], [], [], 0.05)[0]:
                break
            tail = output[sent_at:].decode("utf-8", "replace")
            if pending and re.search(r"(: |：)$", tail):
                os.write(master, (pending.pop(0) + "\n").encode())
                sent_at = len(output)
            if time.monotonic() > deadline:
                proc.kill()
                raise TimeoutError(output.decode("utf-8", "replace")[-2000:])
    finally:
        os.close(master)
    return proc.wait(timeout=30), output.decode("utf-8", "replace").replace("\r\n", "\n")

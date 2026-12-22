"""Adding a user from the gateway's page (DESIGN 12.5): a display name comes in, everything else is chosen here. The
folder, which is the slug too, is made from the name (its Chinese characters as pinyin, from a short-lived child), the
port follows the highest one in the list, and scripts/add-instance.sh creates the instance and its user service as it
does by hand (DESIGN 12.1). A step that fails is undone. The page learns the slug and the name; ports, paths and the
scripts' output go only to the gateway's log."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .instances import RESERVED_SLUGS, Instance
from .settings import PACKAGE_DIR
from .setup import MAIN_PORT, MAX_NAME, derive_slug, load_instance, port_free, printable_name, update_env_file
from .util import ApiError, ValidationError, exact_fields

log = logging.getLogger("maa_webui.adduser")

MAX_INSTANCES = 32
SCRIPT = "add-instance.sh"
SCRIPT_TIMEOUT = 60.0
PINYIN_COMMAND = (sys.executable, "-m", "maa_webui.pinyin")
PINYIN_TIMEOUT = 10.0
FAILED = "the user could not be added; the gateway's log says why"


class _StepFailed(Exception):
    pass


def name_from(body: dict[str, Any]) -> str:
    """The display name of a `POST /api/instances` body, exactly `{"name": string}`: without surrounding white space,
    1 to MAX_NAME characters, none of them a control character."""
    exact_fields(body, ("name",))
    if not isinstance(body["name"], str):
        raise ValidationError("name must be a string", "name")
    name = body["name"].strip()
    if not printable_name(name):
        raise ApiError(400, f"a name has 1 to {MAX_NAME} characters and no control characters", "name", "name_bad")
    return name


def check_room(name: str, instances: list[Instance]) -> None:
    """409 when an instance in the list is shown under this name (letter case aside), or when the list is full."""
    folded = name.casefold()
    if any((item.name or item.slug).casefold() == folded for item in instances):
        raise ApiError(409, "an instance has this name already", "name", "name_taken")
    if len(instances) >= MAX_INSTANCES:
        raise ApiError(409, f"there are {MAX_INSTANCES} instances, the most there can be", code="too_many")


def choose_slug(text: str, instances: list[Instance], root: Path) -> str:
    """The new folder's name, which is its slug too, from the name with its Chinese characters as pinyin: what
    `derive_slug` makes of it; when that is taken, with the smallest number from 2 that makes it free, the whole at most
    32; when nothing is left of the name, `user<N>`. Free: no instance in the list has it, no entry of `instances/` has
    it in any letter case (also one without local.env), and it is not reserved."""
    directory = root / "instances"
    entries = {entry.name.lower() for entry in directory.iterdir()} if directory.is_dir() else set()
    taken = {item.slug for item in instances} | entries | RESERVED_SLUGS
    base = derive_slug(text)[0]
    if not base:
        number = len(instances) + 1
        while f"user{number}" in taken:
            number += 1
        return f"user{number}"
    slug, number = base, 1
    while slug in taken:
        number += 1
        slug = base[: 32 - len(str(number))] + str(number)
    return slug


def choose_port(instances: list[Instance], gateway_port: int, free: Callable[[int], bool]) -> int | None:
    """The first port after the highest one in the list that is not the gateway's, not an instance's and not in use;
    None past 65535."""
    taken = {item.port for item in instances} | {gateway_port}
    port = max((item.port for item in instances), default=MAIN_PORT) + 1
    while port <= 65535 and (port in taken or not free(port)):
        port += 1
    return port if port <= 65535 else None


def run_bounded(argv: Sequence[str], env: Mapping[str, str], cwd: Path, timeout: float) -> tuple[int, str]:
    """Run a command with stdin from /dev/null: its exit code and its output (stdout and stderr together). After
    `timeout` its process group is killed and _StepFailed raised."""
    with subprocess.Popen(list(argv), env=dict(env), cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True) as proc:
        try:
            output, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            output, _ = proc.communicate()
            raise _StepFailed(f"{' '.join(argv)}: no end after {timeout:g} s\n{output.decode('utf-8', 'replace').strip()}") from None
    return proc.returncode, output.decode("utf-8", "replace").strip()


class AddUser:
    """The work behind `POST /api/instances`, one request at a time (`lock`): the folder and the port, the steps, and
    their undoing. `env`: the scripts' environment (None: the gateway's own); `free`: whether nothing listens on a port;
    `pinyin`: the child that turns Chinese characters into pinyin."""

    def __init__(self, root: Path, gateway_port: int, env: Mapping[str, str] | None = None, free: Callable[[int], bool] = port_free, pinyin: Sequence[str] = PINYIN_COMMAND) -> None:
        self.root = root
        self.gateway_port = gateway_port
        self.env = env
        self.free = free
        self.pinyin = tuple(pinyin)
        self.lock = asyncio.Lock()

    def script_env(self) -> dict[str, str]:
        """The environment a service starts with: the gateway's own (or the given one) without any MAA_WEBUI_* value."""
        source = os.environ if self.env is None else self.env
        return {key: value for key, value in source.items() if not key.startswith("MAA_WEBUI_")}

    def systemctl(self) -> str | None:
        return shutil.which("systemctl", path=self.script_env().get("PATH") or os.defpath)

    def available(self) -> bool:
        """systemctl on the scripts' PATH and scripts/add-instance.sh in the checkout; the page offers 添加用户 only then."""
        return (self.root / "scripts" / SCRIPT).is_file() and self.systemctl() is not None

    def transliterate(self, name: str) -> str:
        """The name with its Chinese characters as pinyin, from a short-lived child, so that the gateway never loads
        pypinyin's tables. When the child fails: one line in the log and the name as it is."""
        if name.isascii():
            return name
        package_root = str(PACKAGE_DIR.parent)
        try:
            done = subprocess.run(self.pinyin, input=name.encode("utf-8"), env={**self.script_env(), "PYTHONPATH": package_root}, cwd=package_root, capture_output=True, timeout=PINYIN_TIMEOUT, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("pinyin for a new user's name failed (%s); its folder is named from the name as it is", exc)
            return name
        try:
            text = done.stdout.decode("utf-8")
        except UnicodeDecodeError:
            text = ""
        if done.returncode != 0 or not 0 < len(text) <= 1000:
            reason = (done.stderr.decode("utf-8", "replace").strip().splitlines() or [f"exit code {done.returncode}"])[-1] if done.returncode else "no usable output"
            log.warning("pinyin for a new user's name failed (%s); its folder is named from the name as it is", reason)
            return name
        return text

    def main_touch(self) -> bool:
        """Whether the main instance allows touch input (MAA_WEBUI_TOUCH=1), read through `load_settings` as the list reads it."""
        main = load_instance(self.root, "")
        return main is not None and main.env.get("MAA_WEBUI_TOUCH", "").strip() == "1"

    def script(self, *args: str) -> None:
        code, output = run_bounded(["bash", str(self.root / "scripts" / SCRIPT), *args], self.script_env(), self.root, SCRIPT_TIMEOUT)
        if code != 0:
            raise _StepFailed(f"scripts/{SCRIPT} {' '.join(args)}: exit code {code}\n{output}")

    def create(self, name: str, instances: list[Instance]) -> str:
        """Steps a. to d. of DESIGN 12.5, in a worker thread: the folder and its local.env, the name and the touch value,
        the service. Returns the slug. A failure is logged with its details, undone, and raised as 500 `add_failed`."""
        try:
            slug = choose_slug(self.transliterate(name), instances, self.root)
            port = choose_port(instances, self.gateway_port, self.free)
        except OSError as exc:
            log.error("cannot add user %r: %s", name, exc)
            raise ApiError(500, FAILED, code="add_failed") from None
        folder = self.root / "instances" / slug
        if port is None or os.path.lexists(folder):
            log.error("cannot add user %r: %s", name, "no free port below 65536" if port is None else f"{folder} exists already")
            raise ApiError(500, FAILED, code="add_failed")
        service = False
        try:
            self.script(slug, str(port), "--no-service")
            values = {"MAA_WEBUI_NAME": name}
            if self.main_touch():
                values["MAA_WEBUI_TOUCH"] = "1"
            update_env_file(folder / "local.env", values)
            service = True
            self.script(slug, str(port))
        except Exception as exc:  # a step that failed or ran out of time, a file that could not be written: undone alike
            log.error("adding user %r as instances/%s on port %d failed: %s", name, slug, port, exc)
            self.undo(slug, folder, service)
            raise ApiError(500, FAILED, code="add_failed") from None
        log.info("user %r added as /%s on port %d", name, slug, port)
        return slug

    def undo(self, slug: str, folder: Path, service: bool) -> None:
        """Take back what this request made: the service when step d. was reached, then the folder, which did not exist
        before step a. (its path is built from the chosen slug; nothing else is removed)."""
        systemctl = self.systemctl() if service else None
        if systemctl is not None:
            unit = f"maa-webui@{slug}.service"
            try:
                code, output = run_bounded([systemctl, "--user", "disable", "--now", unit], self.script_env(), self.root, SCRIPT_TIMEOUT)
                if code != 0:
                    log.warning("undo: systemctl --user disable --now %s: exit code %d: %s", unit, code, output)
            except (_StepFailed, OSError) as exc:
                log.warning("undo: %s", exc)
        try:
            shutil.rmtree(folder)
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.error("undo: could not remove %s: %s", folder, exc)

"""Waydroid as the device (DESIGN 9.5). With the connection preset Waydroid the web UI starts Waydroid's session before a
run that uses the device and waits for Android, takes the adb address from `waydroid status` when the settings leave it
empty, and hands maa-cli a plain adb device, so that maa-cli neither starts nor stops Waydroid. The session runs as a user unit of its own
(systemd-run), so it outlives the run and a restart of the web service; without a user manager it is a process in a
session of its own. `waydroid session stop` runs for 任务完成后: 退出容器 (post_action exit_container) only. Every
program runs with an argument list, never a shell."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .container import Cancelled, pause, until
from .settings import Settings, resolve_executable
from .util import CommandResult, run_command

ADB_PORT = 5555
UNIT = "maa-webui-waydroid"
BOOT_TIMEOUT = 180.0  # seconds from the start of the wait to a booted Android, the wait for the address included
SETTLE = 10.0  # more seconds after the boot of a session started here, as for the container (DESIGN 9.2)
POLL = 1.5
STATUS_TTL = 30.0  # a running status is used this long: the screenshot panel asks every 3 s, `waydroid status` takes ~0.3 s
UNAUTHORIZED_NOTE = 5.0  # seconds of `unauthorized` before the line about Waydroid's USB debugging prompt
OUTPUT_FILE = "waydroid-session.log"  # the session process's output when it runs without a user unit
LIKELY_CAUSE = "likely cause: nobody is logged in to the desktop, and Waydroid needs a Wayland session"
UNAUTHORIZED_LINE = "waydroid: adb is not allowed to debug Android yet: accept the prompt Allow USB debugging? in the Waydroid window (tick Always allow); still waiting"
_ACTIVE = ("active", "activating", "deactivating", "reloading")

Log = Callable[[str, str], Any]


class WaydroidError(Exception):
    """Waydroid could not be started, reached or stopped; the message says why."""


@dataclass(frozen=True)
class Status:
    """What `waydroid status` says."""

    installed: bool = True  # the program could be run
    initialized: bool = True  # not `Waydroid is not initialized, run "waydroid init"`
    running: bool = False  # `Session: RUNNING`
    address: str = ""  # `<IP address>:5555` while the session runs and its IP is known (UNKNOWN for the first seconds)


def parse_status(text: str) -> Status:
    """`waydroid status` as Waydroid 1.6 prints it (`Session:\tRUNNING`, `IP address:\t192.168.240.112`, …). The one
    parser, the setup's included (devices.py)."""
    if "not initialized" in text.lower():
        return Status(initialized=False)
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        fields.setdefault(key.strip().lower(), value.strip())
    running = fields.get("session", "").upper() == "RUNNING"
    address = ""
    if running:
        with contextlib.suppress(ValueError):
            address = f"{ipaddress.IPv4Address(fields.get('ip address', ''))}:{ADB_PORT}"
    return Status(running=running, address=address)


def off_text(status: Status) -> str:
    """Why the device cannot answer while Waydroid is off; a run starts it, the screenshot and the connection test never do."""
    if not status.installed:
        return "waydroid not found or not runnable"
    if not status.initialized:
        return "Waydroid is not initialized (waydroid init)"
    return "Waydroid is not running; a run that uses the device starts it"


def _last_line(result: CommandResult) -> str:
    lines = (result.err_text() or result.text()).splitlines()
    return lines[-1].strip()[:200] if lines else ""


def _tail(path: Path) -> str:
    with contextlib.suppress(OSError):
        lines = [line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
        return lines[-1][:200] if lines else ""
    return ""


@dataclass
class _Start:
    """A session start under way: the user unit (its state through systemctl, its output through journalctl), or a
    process of this service whose output goes to OUTPUT_FILE."""

    systemctl: str = ""
    journalctl: str = ""
    process: subprocess.Popen[bytes] | None = None


class Waydroid:
    def __init__(self, settings: Settings, boot_timeout: float = BOOT_TIMEOUT, settle: float = SETTLE, poll: float = POLL, status_ttl: float = STATUS_TTL, unauthorized_note: float = UNAUTHORIZED_NOTE) -> None:
        self.program = settings.waydroid_bin
        self.systemd_run = settings.systemd_run_bin
        self.command_timeout = settings.command_timeout
        self.output_file = settings.paths.data / OUTPUT_FILE
        self.boot_timeout = boot_timeout
        self.settle = settle
        self.poll = poll
        self.status_ttl = status_ttl
        self.unauthorized_note = unauthorized_note
        # Starts and the stop never overlap, nor two starts: a run that begins during either waits for it.
        self.lock = asyncio.Lock()
        self._status: tuple[float, Status] | None = None
        self._process: subprocess.Popen[bytes] | None = None  # the session process without a user unit, reaped when it ends

    def _waydroid(self) -> str | None:
        found = resolve_executable(self.program)
        return str(found) if found else None

    # What it says --------------------------------------------------------------------------------------------------

    async def status(self, fresh: bool = False) -> Status:
        """`waydroid status`. A running session with an address is remembered for `status_ttl` seconds; `fresh` asks again."""
        if self._process is not None and self._process.poll() is not None:
            self._process = None
        if not fresh and self._status is not None and time.monotonic() - self._status[0] < self.status_ttl:
            return self._status[1]
        program = self._waydroid()
        result = await run_command([program, "status"], self.command_timeout) if program else None
        if result is None or (result.error and not result.timed_out):
            status = Status(installed=False)
        else:
            status = parse_status(f"{result.text()}\n{result.err_text()}")
        self._status = (time.monotonic(), status) if status.running and status.address else None
        return status

    def forget(self) -> None:
        """adb did not reach the remembered address: ask `waydroid status` again next time."""
        self._status = None

    async def address(self, stored: str) -> str:
        """The address the app talks to Waydroid on: the one in the settings as it is, `<IP address>:5555` from its status when that is empty."""
        return stored or (await self.status()).address

    async def not_running_note(self) -> str | None:
        """For the screenshot panel, the touch input and the connection test: a clear reason instead of adb's message
        while Waydroid is off (adb is not asked then). None while it runs."""
        status = await self.status()
        return None if status.running else off_text(status)

    async def _reach(self, adb: str, address: str) -> str:
        """`adb connect`, then the device's state: `booted`, `booting`, `unauthorized` (Waydroid's USB debugging prompt has
        not been accepted) or `absent`."""
        connect = await run_command([adb, "connect", address], self.command_timeout)
        state = await run_command([adb, "-s", address, "get-state"], self.command_timeout)
        if state.ok and state.text() == "device":
            boot = await run_command([adb, "-s", address, "shell", "getprop", "sys.boot_completed"], self.command_timeout)
            return "booted" if boot.ok and boot.text() == "1" else "booting"
        said = " ".join((connect.text(), state.text(), state.err_text())).lower()
        return "unauthorized" if "unauthorized" in said or "failed to authenticate" in said else "absent"

    # Start -----------------------------------------------------------------------------------------------------------

    async def prepare(self, adb: str | None, stored: str, log: Log, cancel: asyncio.Event | None = None) -> str:
        """Make Waydroid usable and return its adb address: start its session when it is not running, then wait for the
        address (unless the settings have one, `stored`, used as it is), `adb connect` and sys.boot_completed = 1 (at most `boot_timeout` in all, then `settle` more when it was
        started here). Raises WaydroidError or Cancelled; never waits once `cancel` is set."""
        if adb is None:
            raise WaydroidError("adb not found; set the connection's adb path or MAA_WEBUI_ADB_BIN")
        if self.lock.locked():
            log("waydroid: waiting for the Waydroid start or stop in progress", "info")
        async with self.lock:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            status = await until(self.status(fresh=True), cancel)
            if not status.installed:
                raise WaydroidError(f"waydroid not found or not runnable ({self.program})")
            if not status.initialized:
                raise WaydroidError('Waydroid is not initialized; run "waydroid init" first')
            address = stored or status.address
            if address and await until(self._reach(adb, address), cancel) == "booted":
                log(f"waydroid: running and booted ({address})", "info")
                return address
            start = None
            if not status.running:
                log("waydroid: not running; starting it", "info")
                start = await until(self._start(log), cancel)
            log(f"waydroid: waiting for Android to boot (at most {self.boot_timeout:g} s)", "info")
            deadline = time.monotonic() + self.boot_timeout
            unauthorized_since: float | None = None
            told = False
            seen = ""
            while True:
                if not address:
                    address = (await until(self.status(fresh=True), cancel)).address
                seen = address or seen
                state = await until(self._reach(adb, address), cancel) if address else "absent"
                if state == "booted":
                    break
                if state == "absent":
                    address = stored  # else asked again: its address changes when Waydroid restarts
                now = time.monotonic()
                if state == "unauthorized":
                    unauthorized_since = now if unauthorized_since is None else unauthorized_since
                    if not told and now - unauthorized_since >= self.unauthorized_note:
                        told = True
                        log(UNAUTHORIZED_LINE, "warn")
                else:
                    unauthorized_since = None
                if state == "absent" and start is not None and (ended := await until(self._ended(start), cancel)) is not None:
                    raise WaydroidError(f"its session ended before Android was up ({ended}); {LIKELY_CAUSE}")
                if now >= deadline:
                    if state == "unauthorized":
                        raise WaydroidError(f"adb was not allowed to debug Android within {self.boot_timeout:g} s: accept the prompt Allow USB debugging? in the Waydroid window")
                    if state == "booting":
                        raise WaydroidError(f"Android did not finish booting within {self.boot_timeout:g} s")
                    if stored:
                        raise WaydroidError(f"adb did not reach Android at {stored}, the address under Settings → Connection, within {self.boot_timeout:g} s; leave that empty to use Waydroid's own")
                    raise WaydroidError(f"adb did not reach Android at {seen} within {self.boot_timeout:g} s" if seen else f"Waydroid gave no IP address within {self.boot_timeout:g} s")
                await pause(self.poll, cancel)
            if not stored:
                self._status = (time.monotonic(), Status(running=True, address=address))
            if start is not None:
                log(f"waydroid: booted; waiting another {self.settle:g} s", "info")
                await pause(self.settle, cancel)
            log(f"waydroid: ready ({address})", "info")
            return address

    async def _unit_state(self, systemctl: str) -> str:
        """`systemctl --user is-active` of the session's unit; empty when that cannot be told."""
        result = await run_command([systemctl, "--user", "is-active", f"{UNIT}.service"], self.command_timeout)
        return "" if result.error else (result.text().splitlines() or [""])[0].strip()

    async def _start(self, log: Log) -> _Start:
        """`waydroid session start` stays in the foreground while the session lives, and the session must outlive the run
        and a restart of the web service: a user unit of its own (the user manager has the desktop's WAYLAND_DISPLAY).
        Without systemd-run, or when it fails (no user manager), a process in a session of its own whose output goes to
        a file in the data folder."""
        program = self._waydroid()
        if program is None:
            raise WaydroidError(f"waydroid not found or not runnable ({self.program})")
        systemd_run = resolve_executable(self.systemd_run)
        reason = f"{self.systemd_run} not found"
        if systemd_run is not None:
            systemctl, journalctl = str(systemd_run.parent / "systemctl"), str(systemd_run.parent / "journalctl")
            if await self._unit_state(systemctl) in _ACTIVE:
                log(f"waydroid: its session is being started already ({UNIT}); waiting for it", "info")
                return _Start(systemctl, journalctl)
            result = await run_command([str(systemd_run), "--user", "--collect", f"--unit={UNIT}", program, "session", "start"], self.command_timeout)
            if result.ok:
                return _Start(systemctl, journalctl)
            reason = f"systemd-run failed: {_last_line(result) or f'exit code {result.returncode}'}"
        log(f"waydroid: no user unit ({reason}); starting it as a process of this service, its output in {OUTPUT_FILE}", "warn")
        self.output_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.output_file, "wb") as output:
            try:
                self._process = subprocess.Popen([program, "session", "start"], stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
            except OSError as exc:
                raise WaydroidError(f"cannot run {program}: {exc.strerror or exc}") from exc
        return _Start(process=self._process)

    async def _ended(self, start: _Start) -> str | None:
        """None while the start is under way (or when that cannot be told), else its last line of output."""
        if start.process is not None:
            code = start.process.poll()
            return None if code is None else _tail(self.output_file) or f"exit code {code}"
        if await self._unit_state(start.systemctl) in (*_ACTIVE, ""):
            return None
        journal = await run_command([start.journalctl, "--user", "-u", UNIT, "-n", "5", "-o", "cat"], self.command_timeout)
        lines = [line.strip() for line in journal.text().splitlines() if line.strip()] if journal.ok else []
        return lines[-1][:200] if lines else f"the unit {UNIT} has ended"

    # Stop ------------------------------------------------------------------------------------------------------------

    async def stop(self, adb: str | None, stored: str, wanted: Callable[[], bool] = lambda: True) -> str | None:
        """For 任务完成后: 退出容器 only: `adb disconnect`, then `waydroid session stop`. Returns what was done, or None,
        doing nothing, when `wanted()` says no once the stop has its turn (a run has started meanwhile)."""
        async with self.lock:
            if not wanted():
                return None
            status = await self.status(fresh=True)
            program = self._waydroid()
            if not status.running or program is None:
                return "not running; nothing to stop"
            address = stored or status.address
            if adb is not None and address:
                await run_command([adb, "disconnect", address], self.command_timeout)
            result = await run_command([program, "session", "stop"], max(self.command_timeout, 60.0))
            self.forget()
            if not result.ok:
                raise WaydroidError(f"waydroid session stop failed: {_last_line(result) or f'exit code {result.returncode}'}")
            return "stopped (adb disconnect, waydroid session stop)"

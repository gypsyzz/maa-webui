"""The device's Docker container (DESIGN 9.2): `docker start` and a wait for Android to boot before a run that uses the
device, `adb disconnect` and `docker stop` some minutes after. The container name comes from MAA_WEBUI_CONTAINER
only; docker and adb are called with argument lists, never a shell. Messages never name the container, because the
log is readable through the API."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from .connection import is_network_address
from .settings import Settings, resolve_executable
from .util import CommandResult, run_command

BOOT_TIMEOUT = 180.0  # seconds to wait for sys.boot_completed
SETTLE = 10.0  # more seconds after a boot we started, before maa connects
POLL = 2.0

Log = Callable[[str, str], Any]
T = TypeVar("T")


class ContainerError(Exception):
    """The container could not be started, checked or stopped; the message says why, without its name."""


class Cancelled(Exception):
    """The run was stopped while it waited for the container."""


def adb_for(config: dict[str, Any], fallback: str) -> str | None:
    """The connection's adb (config.connection.adb_path, what maa-cli uses), else MAA_WEBUI_ADB_BIN."""
    found = resolve_executable(config["connection"]["adb_path"].strip() or fallback) or resolve_executable(fallback)
    return str(found) if found else None


class Container:
    def __init__(self, settings: Settings, boot_timeout: float = BOOT_TIMEOUT, settle: float = SETTLE, poll: float = POLL) -> None:
        self.name = settings.container
        self.docker = settings.docker_bin
        self.command_timeout = settings.command_timeout
        self.boot_timeout = boot_timeout
        self.settle = settle
        self.poll = poll
        # Start and stop never overlap: a run that begins during `docker stop` waits for it, then starts the container.
        self.lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.name)

    def _scrub(self, text: str) -> str:
        return text.replace(self.name, "(container)") if self.name else text

    async def _docker(self, *args: str, timeout: float | None = None) -> CommandResult:
        result = await run_command([self.docker, *args, self.name], timeout or self.command_timeout)
        if result.error and not result.timed_out:
            raise ContainerError(f"docker not found or not runnable ({self.docker}); set MAA_WEBUI_DOCKER_BIN")
        return result

    def _failure(self, what: str, result: CommandResult) -> ContainerError:
        if result.timed_out:
            return ContainerError(f"{what} timed out")
        text = (result.err_text() or result.text()).splitlines()
        return ContainerError(f"{what} failed: {self._scrub(text[-1]) if text else f'exit code {result.returncode}'}")

    async def running(self) -> bool:
        result = await self._docker("inspect", "--format", "{{.State.Running}}")
        if not result.ok:
            raise self._failure("docker inspect", result)
        return result.text() == "true"

    async def booted(self, adb: str, address: str) -> bool:
        """adb connect (network addresses) and sys.boot_completed = 1, as the connection test checks it."""
        if is_network_address(address):
            await run_command([adb, "connect", address], self.command_timeout)
        serial = ["-s", address] if address else []
        result = await run_command([adb, *serial, "shell", "getprop", "sys.boot_completed"], self.command_timeout)
        return result.ok and result.text() == "1"

    @staticmethod
    async def _until(work: Awaitable[T], cancel: asyncio.Event | None) -> T:
        """`work`, given up (its command killed) as soon as `cancel` is set."""
        if cancel is None:
            return await work
        task = asyncio.ensure_future(work)
        waiter = asyncio.ensure_future(cancel.wait())
        try:
            done, _ = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
        if task in done:
            return task.result()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        raise Cancelled()

    async def _sleep(self, seconds: float, cancel: asyncio.Event | None) -> None:
        await self._until(asyncio.sleep(seconds), cancel)

    async def prepare(self, adb: str | None, address: str, log: Log, cancel: asyncio.Event | None = None) -> bool:
        """Make the device usable: start the container if it is not running and wait until Android has booted (at most
        `boot_timeout`, then `settle` more when it was started here). Returns whether it was started. Raises
        ContainerError or Cancelled; never waits once `cancel` is set."""
        if adb is None:
            raise ContainerError("adb not found; set the connection's adb path or MAA_WEBUI_ADB_BIN")
        if self.lock.locked():
            log("container: waiting for the container stop in progress", "info")
        async with self.lock:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            running = await self._until(self.running(), cancel)
            if running and await self._until(self.booted(adb, address), cancel):
                log("container: running and booted", "info")
                return False
            started = not running
            if started:
                log("container: not running; starting it", "info")
                await self._start(cancel)
            log(f"container: waiting for Android to boot (at most {self.boot_timeout:g} s)", "info")
            deadline = time.monotonic() + self.boot_timeout
            while not await self._until(self.booted(adb, address), cancel):
                if time.monotonic() >= deadline:
                    raise ContainerError(f"Android did not finish booting within {self.boot_timeout:g} s")
                await self._sleep(self.poll, cancel)
                if not await self._until(self.running(), cancel):
                    # Stopped by someone else meanwhile (another process's `docker stop` that was under way): again.
                    log("container: it was stopped meanwhile; starting it again", "info")
                    await self._start(cancel)
                    started = True
            if started:
                log(f"container: booted; waiting another {self.settle:g} s", "info")
                await self._sleep(self.settle, cancel)
            log("container: ready", "info")
            return started

    async def _start(self, cancel: asyncio.Event | None) -> None:
        result = await self._until(self._docker("start", timeout=max(self.command_timeout, 60.0)), cancel)
        if not result.ok:
            raise self._failure("docker start", result)

    async def connect(self, adb: str, address: str, log: Log) -> None:
        """Without a container: `adb connect` for a network address, as the connection test does."""
        if not is_network_address(address):
            return
        result = await run_command([adb, "connect", address], self.command_timeout)
        output = result.text() or result.err_text() or (result.error or "")
        log(f"adb connect: {output}", "info")
        if not result.ok or "connected to" not in output or "failed" in output.lower() or "unable" in output.lower():
            raise ContainerError(f"adb connect {address} failed: {output or f'exit code {result.returncode}'}")

    async def stop(self, adb: str | None, address: str, wanted: Callable[[], bool] = lambda: True) -> bool:
        """`adb disconnect` first (an adb server keeps retrying a device that is gone), then `docker stop`. Returns
        False, doing nothing, when `wanted()` says no once the stop has its turn (a run has started meanwhile)."""
        async with self.lock:
            if not wanted():
                return False
            if adb is not None and is_network_address(address):
                await run_command([adb, "disconnect", address], self.command_timeout)
            result = await self._docker("stop", timeout=max(self.command_timeout, 60.0))
            if not result.ok:
                raise self._failure("docker stop", result)
            return True

    async def not_running_note(self) -> str | None:
        """For the screenshot panel and the connection test: a clear reason instead of adb's message when the
        container is off. None when it runs, or when that cannot be told."""
        if not self.configured or self.lock.locked():
            return None
        with contextlib.suppress(ContainerError):
            if not await self.running():
                return "the device's container is not running; it is started before a run when that option is on under Settings → Container"
        return None


def main() -> int:
    """`python -m maa_webui.container`, for scripts/scrcpy.sh: read this instance's connection from its config.json
    (never writing it), start the container and wait for Android whatever `container.start` says (or only `adb connect`
    without MAA_WEBUI_CONTAINER), with progress lines on stderr. Prints the address and the adb path on stdout. Never
    plans a stop. MAA_WEBUI_BOOT_TIMEOUT and MAA_WEBUI_BOOT_SETTLE (seconds) replace 180 and 10, for tests."""
    import os
    import sys

    from .store import default_config
    from .util import read_json

    def log(text: str, level: str = "info") -> None:
        print(text, file=sys.stderr, flush=True)

    settings = Settings.from_env(os.environ)
    try:
        doc = read_json(settings.paths.config_json)
    except FileNotFoundError:
        doc = {}
    except (OSError, ValueError) as exc:
        log(f"error: cannot read {settings.paths.config_json}: {exc}")
        return 1
    stored = doc.get("connection") if isinstance(doc, dict) else None
    connection = {**default_config()["connection"], **(stored if isinstance(stored, dict) else {})}
    address, adb = str(connection["address"]).strip(), adb_for({"connection": {"adb_path": str(connection["adb_path"])}}, settings.adb_bin)
    if adb is None:
        log(f"error: adb not found ({connection['adb_path']}, {settings.adb_bin}); set the adb path under Settings → Connection or MAA_WEBUI_ADB_BIN")
        return 1
    if "\n" in address or "\n" in adb:
        log("error: the address or the adb path contains a line break")
        return 1
    container = Container(settings, boot_timeout=float(os.environ.get("MAA_WEBUI_BOOT_TIMEOUT") or BOOT_TIMEOUT), settle=float(os.environ.get("MAA_WEBUI_BOOT_SETTLE") or SETTLE))
    try:
        if container.configured:
            asyncio.run(container.prepare(adb, address, log))
        else:
            asyncio.run(container.connect(adb, address, log))
    except ContainerError as exc:
        log(f"error: container: {exc}" if container.configured else f"error: {exc}")
        return 1
    print(address)
    print(adb)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Connection test through adb (MAA_WEBUI_ADB_BIN): adb connect, device state, sys.boot_completed."""

from __future__ import annotations

import re
from typing import Any

from .settings import Settings, resolve_executable
from .util import CommandResult, ValidationError, run_command

_NETWORK_ADDRESS_RE = re.compile(r"^(\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.-]+):\d+$")


# maa-cli hands the address and the adb path to MaaCore as they are, and on Linux and macOS MaaCore puts them into a
# command line for `sh`: each has to be one word of it.
_ADDRESS_WORD_RE = re.compile(r"[\w.:\[\]%-]*")
_ADB_PATH_WORD_RE = re.compile(r"~?[\w./+@%,=:-]*")


def check_command_words(connection: dict[str, Any]) -> None:
    """ValidationError for an address or adb path MaaCore would not read as one word; the adb path also has to name a
    file called adb, as it is run as a program. Spaces around either are harmless."""
    if not _ADDRESS_WORD_RE.fullmatch(connection["address"].strip(" ")):
        raise ValidationError("connection.address may hold only letters, digits and . _ - : [ ] %", "connection.address")
    adb = connection["adb_path"].strip(" ")
    if adb and not (_ADB_PATH_WORD_RE.fullmatch(adb) and adb.rsplit("/", 1)[-1] == "adb"):
        raise ValidationError("connection.adb_path must be adb, or the path of a file named adb, without spaces or shell characters", "connection.adb_path")


def is_network_address(address: str) -> bool:
    return bool(_NETWORK_ADDRESS_RE.match(address))


def serial_args(address: str) -> list[str]:
    return ["-s", address] if address else []


def detail(result: CommandResult) -> str:
    if result.error:
        return result.error
    text = result.text() or result.err_text()
    return text.splitlines()[-1] if text else f"exit code {result.returncode}"


class Adb:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def adb_path(self) -> str | None:
        found = resolve_executable(self.settings.adb_bin)
        return str(found) if found else None

    async def run(self, adb: str, *args: str) -> CommandResult:
        return await run_command([adb, *args], self.settings.command_timeout)

    async def test(self, config: dict[str, Any], address: str | None = None) -> dict[str, Any]:
        """adb found -> adb connect (network addresses) -> device state -> sys.boot_completed. Stops at the first failure.
        `address`: the one to test instead of the stored one (Waydroid's, DESIGN 9.5)."""
        steps: list[dict[str, Any]] = []

        def step(name: str, ok: bool, detail: str) -> bool:
            steps.append({"name": name, "ok": ok, "detail": detail})
            return ok

        address = config["connection"]["address"].strip() if address is None else address
        adb = self.adb_path()
        if not step("adb", adb is not None, adb or f"{self.settings.adb_bin} not found"):
            return {"ok": False, "steps": steps}
        assert adb is not None

        if is_network_address(address):
            result = await self.run(adb, "connect", address)
            output = result.text()
            ok = result.ok and ("connected to" in output) and "failed" not in output.lower() and "unable" not in output.lower()
            if not step("connect", ok, output or detail(result)):
                return {"ok": False, "steps": steps}
        else:
            step("connect", True, "not a network address; skipped adb connect")

        result = await self.run(adb, *serial_args(address), "get-state")
        state = result.text()
        if not step("device", result.ok and state == "device", state if result.ok else detail(result)):
            return {"ok": False, "steps": steps}

        result = await self.run(adb, *serial_args(address), "shell", "getprop", "sys.boot_completed")
        booted = result.text()
        if not step("boot_completed", result.ok and booted == "1", f"sys.boot_completed={booted or '(empty)'}" if result.ok else detail(result)):
            return {"ok": False, "steps": steps}
        return {"ok": True, "steps": steps}

"""Connection test through adb (MAA_WEBUI_ADB_BIN): adb connect, device state, sys.boot_completed."""

from __future__ import annotations

import re
from typing import Any

from .settings import Settings, resolve_executable
from .util import CommandResult, run_command

_NETWORK_ADDRESS_RE = re.compile(r"^(\[[0-9A-Fa-f:]+\]|[A-Za-z0-9.-]+):\d+$")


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

    async def test(self, config: dict[str, Any]) -> dict[str, Any]:
        """adb found -> adb connect (network addresses) -> device state -> sys.boot_completed. Stops at the first failure."""
        steps: list[dict[str, Any]] = []

        def step(name: str, ok: bool, detail: str) -> bool:
            steps.append({"name": name, "ok": ok, "detail": detail})
            return ok

        conn = config["connection"]
        address = conn["address"].strip()
        if conn["preset"] == "PlayCover":
            step("preset", False, "the connection test uses adb; PlayCover connects through MaaTools instead")
            return {"ok": False, "steps": steps}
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

"""Device screenshots through `adb exec-out screencap -p`."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from .connection import Adb, detail, is_network_address, serial_args
from .util import ApiError

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class Screenshots:
    def __init__(self, adb: Adb) -> None:
        self.adb = adb
        self._lock = asyncio.Lock()
        self._last_shot: tuple[float, str, bytes] | None = None

    async def capture(self, config: dict[str, Any]) -> bytes:
        """PNG of the device screen; raises ApiError(503) when it cannot be taken. Requests within one second share a capture."""
        conn = config["connection"]
        address = conn["address"].strip()
        if conn["preset"] == "PlayCover":
            raise ApiError(503, "screenshots use adb; not available for PlayCover")
        adb = self.adb.adb_path()
        if adb is None:
            raise ApiError(503, f"{self.adb.settings.adb_bin} not found")
        async with self._lock:
            if self._last_shot and self._last_shot[1] == address and time.monotonic() - self._last_shot[0] < 1.0:
                return self._last_shot[2]
            result = await self.adb.run(adb, *serial_args(address), "exec-out", "screencap", "-p")
            if not (result.ok and result.stdout.startswith(PNG_MAGIC)) and is_network_address(address):
                await self.adb.run(adb, "connect", address)
                result = await self.adb.run(adb, *serial_args(address), "exec-out", "screencap", "-p")
            if not result.ok:
                raise ApiError(503, f"screencap failed: {result.err_text().splitlines()[-1] if result.err_text() else detail(result)}")
            if not result.stdout.startswith(PNG_MAGIC):
                raise ApiError(503, "screencap did not return a PNG image")
            self._last_shot = (time.monotonic(), address, result.stdout)
            return result.stdout

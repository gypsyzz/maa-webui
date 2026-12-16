"""Device screenshots through `adb exec-out screencap -p`, and the input actions of the screenshot panel (DESIGN 9.3)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from .connection import Adb, detail, is_network_address, serial_args
from .util import ApiError

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def png_size(data: bytes) -> tuple[int, int] | None:
    """Width and height from a PNG's IHDR chunk."""
    if len(data) < 24 or not data.startswith(PNG_MAGIC) or data[12:16] != b"IHDR":
        return None
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


class Screenshots:
    def __init__(self, adb: Adb) -> None:
        self.adb = adb
        self._lock = asyncio.Lock()
        self._last_shot: tuple[float, str, bytes] | None = None  # (when the capture started, address, PNG)
        # Size of the last captured picture: touch positions are checked against it.
        self.size: tuple[int, int] | None = None
        self._input_lock = asyncio.Lock()
        self._input_at = 0.0  # when the last input action ended; no picture started before it is shared

    async def capture(self, config: dict[str, Any]) -> bytes:
        """PNG of the device screen; raises ApiError(503) when it cannot be taken. Requests within one second share a
        capture, unless an input action has ended since it started."""
        conn = config["connection"]
        address = conn["address"].strip()
        if conn["preset"] == "PlayCover":
            raise ApiError(503, "screenshots use adb; not available for PlayCover")
        adb = self.adb.adb_path()
        if adb is None:
            raise ApiError(503, f"{self.adb.settings.adb_bin} not found")
        async with self._lock:
            if self._last_shot and self._last_shot[1] == address and time.monotonic() - self._last_shot[0] < 1.0 and self._last_shot[0] > self._input_at:
                return self._last_shot[2]
            started = time.monotonic()
            result = await self.adb.run(adb, *serial_args(address), "exec-out", "screencap", "-p")
            if not (result.ok and result.stdout.startswith(PNG_MAGIC)) and is_network_address(address):
                await self.adb.run(adb, "connect", address)
                result = await self.adb.run(adb, *serial_args(address), "exec-out", "screencap", "-p")
            if not result.ok:
                raise ApiError(503, f"screencap failed: {result.err_text().splitlines()[-1] if result.err_text() else detail(result)}")
            if not result.stdout.startswith(PNG_MAGIC):
                raise ApiError(503, "screencap did not return a PNG image")
            self._last_shot = (started, address, result.stdout)
            self.size = png_size(result.stdout)
            return result.stdout

    async def input(self, config: dict[str, Any], words: list[str]) -> None:
        """`adb [-s address] shell <words>`, one action at a time; `words` come from touch.input_words only."""
        conn = config["connection"]
        address = conn["address"].strip()
        if conn["preset"] == "PlayCover":
            raise ApiError(503, "touch input uses adb; not available for PlayCover")
        adb = self.adb.adb_path()
        if adb is None:
            raise ApiError(503, f"{self.adb.settings.adb_bin} not found")
        async with self._input_lock:
            try:
                result = await self.adb.run(adb, *serial_args(address), "shell", *words)
            finally:
                self._input_at = time.monotonic()
        if not result.ok:
            raise ApiError(503, f"adb input failed: {result.err_text().splitlines()[-1] if result.err_text() else detail(result)}")

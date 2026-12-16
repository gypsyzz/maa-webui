"""A stand-in for adb: `connect`, `get-state`, `shell getprop sys.boot_completed`, `exec-out screencap -p`.

FAKE_ADB_MODE: `ok` (default), `offline` (device not found), `booting` (boot not completed). With FAKE_DOCKER_STATE
set the device follows the fake docker's container instead: offline while stopped, booting until its boot time.
FAKE_ADB_LOG: each call is appended there as a JSON line. FAKE_ADB_SIZE: the screenshot's size, WIDTHxHEIGHT.
"""

from __future__ import annotations

import json
import os
import struct
import sys
import time
import zlib


def tiny_png() -> bytes:
    """A valid PNG, 1x1 unless FAKE_ADB_SIZE is WIDTHxHEIGHT (a grey picture with a lighter left half)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    width, height = (int(part) for part in os.environ.get("FAKE_ADB_SIZE", "1x1").split("x"))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + b"\x90\x90\x90" * (width // 2) + b"\x40\x40\x40" * (width - width // 2)
    pixels = zlib.compress(b"\x00\x20\x40\x60" if (width, height) == (1, 1) else row * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def container_mode() -> str:
    try:
        with open(os.environ["FAKE_DOCKER_STATE"], encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return "offline"
    if not state.get("running"):
        return "offline"
    return "ok" if state.get("boot_at") is not None and time.time() >= state["boot_at"] else "booting"


def main() -> int:
    mode = container_mode() if os.environ.get("FAKE_DOCKER_STATE") else os.environ.get("FAKE_ADB_MODE", "ok")
    args = sys.argv[1:]
    if os.environ.get("FAKE_ADB_LOG"):
        with open(os.environ["FAKE_ADB_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": args, "at": time.time()}) + "\n")
    serial = ""
    if args[:1] == ["-s"]:
        serial, args = args[1], args[2:]
    if args[:1] == ["disconnect"]:
        print(f"disconnected {args[1]}")
        return 0
    if args[:1] == ["connect"]:
        if mode == "offline":
            print(f"failed to connect to '{args[1]}': Connection refused")
        else:
            print(f"connected to {args[1]}")
        return 0
    if mode == "offline":
        print(f"error: device '{serial}' not found", file=sys.stderr)
        return 1
    if args == ["get-state"]:
        print("device")
        return 0
    if args == ["shell", "getprop", "sys.boot_completed"]:
        print("" if mode == "booting" else "1")
        return 0
    if args[:2] == ["shell", "input"]:
        return 0
    if args == ["exec-out", "screencap", "-p"]:
        sys.stdout.buffer.write(tiny_png())
        return 0
    print(f"unexpected arguments {args}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

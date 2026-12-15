"""A stand-in for adb: `connect`, `get-state`, `shell getprop sys.boot_completed`, `exec-out screencap -p`.

FAKE_ADB_MODE: `ok` (default), `offline` (device not found), `booting` (boot not completed).
"""

from __future__ import annotations

import os
import struct
import sys
import zlib


def tiny_png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00\x20\x40\x60")
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def main() -> int:
    mode = os.environ.get("FAKE_ADB_MODE", "ok")
    args = sys.argv[1:]
    serial = ""
    if args[:1] == ["-s"]:
        serial, args = args[1], args[2:]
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
    if args == ["exec-out", "screencap", "-p"]:
        sys.stdout.buffer.write(tiny_png())
        return 0
    print(f"unexpected arguments {args}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

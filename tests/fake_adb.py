"""A stand-in for adb: `connect`, `get-state`, `shell getprop sys.boot_completed`, `exec-out screencap -p`.

FAKE_ADB_MODE: `ok` (default), `offline` (device not found), `booting` (boot not completed). With FAKE_DOCKER_STATE
set the device follows the fake docker's container instead: offline while stopped, booting until its boot time. With
FAKE_WAYDROID_WORLD set (and neither of the others) it follows the fake waydroid: the only device is `<ip>:5555` while
the session runs and its IP is known, `unauthorized` while the world says so, booting until its boot time.
FAKE_ADB_LOG: each call is appended there as a JSON line. FAKE_ADB_SIZE: the screenshot's size, WIDTHxHEIGHT.

With FAKE_ADB_WORLD instead (the setup's tests): a JSON file {"devices": {"<serial or host:port>": {"state":
"device|unauthorized|offline", "booted": bool, "size": "1280x720", "abi": "...", "packages": [...], "container":
"<name in FAKE_DOCKER_WORLD>"?, "waydroid": true?}}, "connected": [...]}. A device of a container answers while that
container runs (and has booted), one with "waydroid" while FAKE_WAYDROID_WORLD says it runs. Also `devices`,
`wm size`, `getprop ro.product.cpu.abilist` and `pm list packages`.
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


def read_world(variable: str) -> dict:
    try:
        with open(os.environ[variable], encoding="utf-8") as handle:
            return json.load(handle)
    except (KeyError, OSError, ValueError):
        return {}


def available(device: dict) -> bool:
    """A device of a container is there while the container runs; Waydroid's while its session runs."""
    if device.get("container"):
        found = [item for item in read_world("FAKE_DOCKER_WORLD").get("containers", []) if item["name"] == device["container"]]
        return bool(found and found[0]["running"])
    if device.get("waydroid"):
        return bool(read_world("FAKE_WAYDROID_WORLD").get("running"))
    return True


def booted(device: dict) -> bool:
    if device.get("container"):
        found = [item for item in read_world("FAKE_DOCKER_WORLD").get("containers", []) if item["name"] == device["container"]]
        if found and found[0].get("boot_at") and time.time() < found[0]["boot_at"]:
            return False
    return device.get("booted", True)


def world(args: list[str]) -> int:
    path = os.environ["FAKE_ADB_WORLD"]
    state = read_world("FAKE_ADB_WORLD")
    known = state.get("devices", {})
    connected = state.setdefault("connected", [])
    serial = ""
    if args[:1] == ["-s"]:
        serial, args = args[1], args[2:]
    if args == ["devices"]:
        print("List of devices attached")
        for name, device in known.items():
            if available(device) and (":" not in name or name in connected):
                print(f"{name}\t{device.get('state', 'device')}")
        print()
        return 0
    if args[:1] in (["connect"], ["disconnect"]):
        address = args[1]
        device = known.get(address)
        if args[0] == "disconnect":
            if address in connected:
                connected.remove(address)
            print(f"disconnected {address}")
        elif device is None or not available(device):
            print(f"failed to connect to '{address}': Connection refused")
        elif device.get("state") == "unauthorized":
            print(f"failed to authenticate to {address}")
            connected.append(address)
        else:
            print(f"already connected to {address}" if address in connected else f"connected to {address}")
            if address not in connected:
                connected.append(address)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
        return 0
    device = known.get(serial)
    if device is None or not available(device) or (":" in serial and serial not in connected):
        print(f"error: device '{serial}' not found", file=sys.stderr)
        return 1
    if device.get("state", "device") != "device":
        print(f"error: device {device['state']}.", file=sys.stderr)
        return 1
    if args == ["get-state"]:
        print("device")
    elif args == ["shell", "getprop", "sys.boot_completed"]:
        print("1" if booted(device) else "")
    elif args == ["shell", "wm", "size"]:
        print(f"Physical size: {device.get('size', '1280x720')}")
    elif args == ["shell", "getprop", "ro.product.cpu.abilist"]:
        print(device.get("abi", "x86_64,x86,arm64-v8a,armeabi-v7a,armeabi"))
    elif args == ["shell", "pm", "list", "packages"]:
        for package in device.get("packages", []):
            print(f"package:{package}")
    elif args == ["exec-out", "screencap", "-p"]:
        sys.stdout.buffer.write(tiny_png())
    elif args[:2] == ["shell", "input"]:
        pass
    else:
        print(f"unexpected arguments {args}", file=sys.stderr)
        return 1
    return 0


def waydroid(args: list[str]) -> int:
    state = read_world("FAKE_WAYDROID_WORLD")
    now = time.time()
    known = state.get("running") and (state.get("address_at") is None or now >= state["address_at"])
    address = f"{state.get('ip', '')}:5555" if known else None
    serial = ""
    if args[:1] == ["-s"]:
        serial, args = args[1], args[2:]
    if args[:1] == ["disconnect"]:
        print(f"disconnected {args[1]}")
        return 0
    if args[:1] == ["connect"]:
        if args[1] != address:
            print(f"failed to connect to '{args[1]}': Connection refused")
        elif state.get("unauthorized"):
            print(f"failed to authenticate to {args[1]}")
        else:
            print(f"connected to {args[1]}")
        return 0
    if serial != address:
        print(f"error: device '{serial}' not found", file=sys.stderr)
        return 1
    if state.get("unauthorized"):
        print("error: device unauthorized.", file=sys.stderr)
        return 1
    if args == ["get-state"]:
        print("device")
    elif args == ["shell", "getprop", "sys.boot_completed"]:
        print("1" if state.get("boot_at") is None or now >= state["boot_at"] else "")
    elif args == ["exec-out", "screencap", "-p"]:
        sys.stdout.buffer.write(tiny_png())
    elif args[:2] != ["shell", "input"]:
        print(f"unexpected arguments {args}", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    if os.environ.get("FAKE_ADB_LOG"):
        with open(os.environ["FAKE_ADB_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": sys.argv[1:], "at": time.time()}) + "\n")
    if os.environ.get("FAKE_ADB_WORLD"):
        return world(sys.argv[1:])
    if os.environ.get("FAKE_WAYDROID_WORLD") and not os.environ.get("FAKE_DOCKER_STATE"):
        return waydroid(sys.argv[1:])
    mode = container_mode() if os.environ.get("FAKE_DOCKER_STATE") else os.environ.get("FAKE_ADB_MODE", "ok")
    args = sys.argv[1:]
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

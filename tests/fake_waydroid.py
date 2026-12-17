"""A stand-in for waydroid: `status`, `session start` and `session stop`, from and into the JSON file FAKE_WAYDROID_WORLD.

The world: {"running": bool, "ip": "<its address>", "initialized": bool (default true), "address_at" and "boot_at":
epoch seconds from which `status` names the IP (UNKNOWN before) and Android has booted (absent: at once),
"unauthorized": bool (adb is refused until Waydroid's USB debugging prompt is accepted), "start": {"address_after",
"boot_after": seconds, "fail": "<last line>" or null}, "session_pid"}. The fake adb follows it (FAKE_WAYDROID_WORLD set
without FAKE_ADB_WORLD): the device is `<ip>:5555` while the session runs and its IP is known.

`session start` stays in the foreground while the session runs, as Waydroid's does (at most 60 s, so a test that fails
leaves nothing behind for long); with "fail" it prints that line and ends at once, as without a Wayland session.
`session stop` ends the session. FAKE_WAYDROID_LOG: each call is appended there as a JSON line."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

LIFETIME = 60.0


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(path: Path, state: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


def status(state: dict) -> int:
    if state.get("initialized") is False:
        print('Waydroid is not initialized, run "waydroid init"')
        return 0
    if state.get("running"):
        known = state.get("address_at") is None or time.time() >= state["address_at"]
        ip = state.get("ip", "") if known else "UNKNOWN"
        print(f"Session:\tRUNNING\nContainer:\tRUNNING\nVendor type:\tMAINLINE\nIP address:\t{ip}\nSession user:\tuser(1000)\nWayland display:\twayland-0")
    else:
        print("Session:\tSTOPPED\nVendor type:\tMAINLINE")
    return 0


def session_start(path: Path, state: dict) -> int:
    if state.get("initialized") is False:
        print('Waydroid is not initialized, run "waydroid init"', file=sys.stderr)
        return 1
    if state.get("running"):
        print("Waydroid session is already running")
        return 0
    start = state.get("start") or {}
    print("[gbinder] Service manager /dev/binder has appeared", flush=True)
    if start.get("fail"):
        time.sleep(0.05)
        print(start["fail"], file=sys.stderr, flush=True)
        return 1
    now = time.time()
    state.update(running=True, address_at=now + float(start.get("address_after", 0)), boot_at=now + float(start.get("boot_after", 0)), session_pid=os.getpid())
    save(path, state)
    print("Android with user 0 is ready", flush=True)
    while time.time() < now + LIFETIME:
        time.sleep(0.05)
        current = load(path)
        if not current.get("running") or current.get("session_pid") != os.getpid():
            return 0
    return 0


def main() -> int:
    args = sys.argv[1:]
    if os.environ.get("FAKE_WAYDROID_LOG"):
        with open(os.environ["FAKE_WAYDROID_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": args, "at": time.time(), "pid": os.getpid()}) + "\n")
    path = Path(os.environ.get("FAKE_WAYDROID_WORLD", "/nonexistent"))
    state = load(path)
    if args == ["status"]:
        return status(state)
    if args == ["session", "start"]:
        return session_start(path, state)
    if args == ["session", "stop"]:
        if state.get("running"):
            state.update(running=False, address_at=None, boot_at=None, session_pid=None)
            save(path, state)
        return 0
    print(f"unexpected arguments {args}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

"""A stand-in for docker: `inspect --format {{.State.Running}} NAME`, `start NAME`, `stop NAME`.

State in the JSON file FAKE_DOCKER_STATE: {"running": bool, "boot_at": epoch seconds when Android has booted}. The
fake adb reads the same file (FAKE_DOCKER_STATE set): no device while stopped, sys.boot_completed=1 from boot_at.
FAKE_DOCKER_NAME: the only container that exists. FAKE_DOCKER_BOOT: seconds from start to booted (default 0, -1:
never). FAKE_DOCKER_STOP_SLEEP: seconds `stop` takes (Android is already down meanwhile). FAKE_DOCKER_LOG: each call is appended there as a JSON line.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"running": False, "boot_at": None}


def save(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


def main() -> int:
    args = sys.argv[1:]
    if os.environ.get("FAKE_DOCKER_LOG"):
        with open(os.environ["FAKE_DOCKER_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": args, "at": time.time()}) + "\n")
    path = Path(os.environ["FAKE_DOCKER_STATE"])
    name = os.environ.get("FAKE_DOCKER_NAME", "")
    if not args or args[-1] != name:
        print(f"Error response from daemon: No such container: {args[-1] if args else ''}", file=sys.stderr)
        return 1
    state = load(path)
    if args[:3] == ["inspect", "--format", "{{.State.Running}}"]:
        print("true" if state["running"] else "false")
        return 0
    if args[0] == "start":
        if not state["running"]:
            boot = float(os.environ.get("FAKE_DOCKER_BOOT", "0"))
            state = {"running": True, "boot_at": None if boot < 0 else time.time() + boot}
            save(path, state)
        print(name)
        return 0
    if args[0] == "stop":
        # Android shuts down first (no boot_completed), the container is gone at the end.
        if state["running"]:
            save(path, {"running": True, "boot_at": None})
        time.sleep(float(os.environ.get("FAKE_DOCKER_STOP_SLEEP", "0")))
        save(path, {"running": False, "boot_at": None})
        print(name)
        return 0
    print(f"unexpected arguments {args}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

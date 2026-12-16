"""A stand-in for docker: `inspect --format {{.State.Running}} NAME`, `start NAME`, `stop NAME`.

State in the JSON file FAKE_DOCKER_STATE: {"running": bool, "boot_at": epoch seconds when Android has booted}. The
fake adb reads the same file (FAKE_DOCKER_STATE set): no device while stopped, sys.boot_completed=1 from boot_at.
FAKE_DOCKER_NAME: the only container that exists. FAKE_DOCKER_BOOT: seconds from start to booted (default 0, -1:
never). FAKE_DOCKER_STOP_SLEEP: seconds `stop` takes (Android is already down meanwhile). FAKE_DOCKER_LOG: each call is appended there as a JSON line.

With FAKE_DOCKER_WORLD instead (the setup's tests): a JSON file {"error": null|"denied"|"daemon", "containers": [{"id",
"name", "image", "running", "port" (published adb port or null), "host_ip", "boot" (seconds to boot)}]}, also
`ps -a -q --no-trunc` and `inspect ID...`; `start` and `stop` change it, and the fake adb (FAKE_ADB_WORLD) reads it.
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


def inspect_doc(item: dict) -> dict:
    bindings = {"5555/tcp": [{"HostIp": item.get("host_ip", "127.0.0.1"), "HostPort": str(item["port"])}]} if item.get("port") else {}
    return {"Id": item["id"], "Name": "/" + item["name"], "Config": {"Image": item["image"]}, "State": {"Running": item["running"]}, "HostConfig": {"NetworkMode": "bridge", "PortBindings": bindings}}


def world(args: list[str]) -> int:
    path = Path(os.environ["FAKE_DOCKER_WORLD"])
    state = load(path)
    error = state.get("error")
    if error == "denied":
        print("permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock", file=sys.stderr)
        return 1
    if error == "daemon":
        print("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?", file=sys.stderr)
        return 1
    containers = state.get("containers", [])
    if args == ["ps", "-a", "-q", "--no-trunc"]:
        for item in containers:
            print(item["id"])
        return 0
    if args[:1] == ["inspect"] and "--format" not in args:
        found = [item for item in containers if item["id"] in args[1:] or item["name"] in args[1:]]
        print(json.dumps([inspect_doc(item) for item in found], indent=2))
        return 0 if len(found) == len(args) - 1 else 1
    item = next((entry for entry in containers if args and entry["name"] == args[-1]), None)
    if item is None:
        print(f"Error response from daemon: No such container: {args[-1] if args else ''}", file=sys.stderr)
        return 1
    if args[:3] == ["inspect", "--format", "{{.State.Running}}"]:
        print("true" if item["running"] else "false")
        return 0
    if args[0] in ("start", "stop"):
        item["running"] = args[0] == "start"
        item["boot_at"] = time.time() + float(item.get("boot", 0)) if item["running"] else None
        save(path, state)
        print(item["name"])
        return 0
    print(f"unexpected arguments {args}", file=sys.stderr)
    return 1


def main() -> int:
    args = sys.argv[1:]
    if os.environ.get("FAKE_DOCKER_LOG"):
        with open(os.environ["FAKE_DOCKER_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": args, "at": time.time()}) + "\n")
    if os.environ.get("FAKE_DOCKER_WORLD"):
        return world(args)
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

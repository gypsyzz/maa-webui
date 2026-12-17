"""A stand-in for systemd-run, systemctl and journalctl, for the user unit that runs Waydroid's session (FAKE_SYSTEMD_ROLE
names which one; the wrappers set it).

  systemd-run --user --collect --unit=NAME COMMAND...   starts COMMAND detached (a session of its own), its output in a
                                                         file, and ends at once, as the real one does; with
                                                         FAKE_SYSTEMD_FAIL it prints that and fails (no user manager)
  systemctl --user is-active NAME.service               active while that command runs, else inactive (exit code 3)
  journalctl --user -u NAME -n N -o cat                 the last N lines of its output

State in the JSON file FAKE_SYSTEMD_STATE: {"units": {"NAME": {"pid", "output"}}}. FAKE_SYSTEMD_LOG: each call is
appended there as a JSON line."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"units": {}}


def alive(pid: int) -> bool:
    """Running and not a zombie (the unit's process is nobody's child once this fake has ended)."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return False
    return fields[0] not in ("Z", "X")


def systemd_run(path: Path, state: dict, args: list[str]) -> int:
    if os.environ.get("FAKE_SYSTEMD_FAIL"):
        print(os.environ["FAKE_SYSTEMD_FAIL"], file=sys.stderr)
        return 1
    options = []
    while args and args[0].startswith("--"):
        options.append(args.pop(0))
    unit = next((option.split("=", 1)[1] for option in options if option.startswith("--unit=")), "run-fake")
    if "--user" not in options or not args:
        print(f"unexpected arguments {options} {args}", file=sys.stderr)
        return 1
    known = state["units"].get(unit)
    if known and alive(known["pid"]):
        print(f"Failed to start transient service unit: Unit {unit}.service was already loaded or has a fragment file.", file=sys.stderr)
        return 1
    output = path.with_name(f"{unit}.output")
    with open(output, "wb") as handle:
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=handle, stderr=subprocess.STDOUT, start_new_session=True)
    state["units"][unit] = {"pid": process.pid, "output": str(output)}
    path.write_text(json.dumps(state), encoding="utf-8")
    print(f"Running as unit: {unit}.service; invocation ID: 0123456789abcdef", file=sys.stderr)
    return 0


def main() -> int:
    role = os.environ.get("FAKE_SYSTEMD_ROLE", "")
    args = sys.argv[1:]
    if os.environ.get("FAKE_SYSTEMD_LOG"):
        with open(os.environ["FAKE_SYSTEMD_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"role": role, "argv": args, "at": time.time()}) + "\n")
    path = Path(os.environ["FAKE_SYSTEMD_STATE"])
    state = load(path)
    if role == "systemd-run":
        return systemd_run(path, state, args)
    if role == "systemctl" and args[:2] == ["--user", "is-active"] and len(args) == 3:
        known = state["units"].get(args[2].removesuffix(".service"))
        active = bool(known and alive(known["pid"]))
        print("active" if active else "inactive")
        return 0 if active else 3
    if role == "journalctl" and args[:2] == ["--user", "-u"] and len(args) == 7 and args[3] == "-n" and args[5:] == ["-o", "cat"]:
        known = state["units"].get(args[2])
        lines = Path(known["output"]).read_text(errors="replace").splitlines() if known else []
        for line in lines[-int(args[4]) :]:
            print(line)
        return 0
    print(f"unexpected arguments {role} {args}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

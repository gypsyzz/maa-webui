"""A stand-in for the maa-cli binary, used by the tests and for trying the app without a device.

Prints maa-cli style lines (`[YYYY-MM-DD HH:MM:SS LEVEL] message`), sleeps between them and exits cleanly on SIGTERM.

Environment:
  FAKE_MAA_SLEEP   seconds between lines (default 0.05)
  FAKE_MAA_HOLD    seconds to keep running after the tasks (default 0)
  FAKE_MAA_MODE    `normal`, `ignore-term` (SIGTERM is ignored, so only SIGKILL ends it) or `fail` (exit code 1)
  FAKE_MAA_RECORD  file to append one JSON line per call to: argv, the MAA_* environment and the rendered files
  FAKE_MAA_CORE_VERSION  MaaCore version printed by `version` (default v0.0.0-fake)
  FAKE_MAA_NO_SELF_UPDATE  when set, `self update` fails with exit code 1, like a maa-cli built without the self-updater
  FAKE_MAA_LIBRARY_DIR  printed by `dir library`; unset, `dir library` fails like a maa-cli without MaaCore
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path


def line(level: str, text: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')} {level:<5}] {text}", flush=True)


def read(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def record(args: list[str]) -> None:
    target = os.environ.get("FAKE_MAA_RECORD")
    if not target:
        return
    config_dir = Path(os.environ.get("MAA_CONFIG_DIR", "."))
    entry = {
        "argv": args,
        "MAA_CONFIG_DIR": os.environ.get("MAA_CONFIG_DIR"),
        "MAA_STATE_DIR": os.environ.get("MAA_STATE_DIR"),
        "MAA_LOG": os.environ.get("MAA_LOG"),
        "LD_PRELOAD": os.environ.get("LD_PRELOAD"),
        "MAA_WEBUI_SYNTHESIS_COUNT": os.environ.get("MAA_WEBUI_SYNTHESIS_COUNT"),
        "pgid_is_own": os.getpgid(0) == os.getpid(),
    }
    if args[:1] == ["run"] and len(args) > 1:
        entry["run"] = read(config_dir / "tasks" / f"{args[1]}.json")
        entry["profile"] = read(config_dir / "profiles" / "default.json")
        user_resource = config_dir / "resource"
        entry["user_resource"] = sorted(str(path.relative_to(user_resource)) for path in user_resource.rglob("*") if path.is_file()) if user_resource.is_dir() else None
        entry["MAA_WEBUI_SYNTHESIS_READINGS"] = os.environ.get("MAA_WEBUI_SYNTHESIS_READINGS")
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def on_term(signum: int, frame: object) -> None:
    line("ERROR", "Interrupted by user!")
    sys.exit(1)


def main() -> int:
    args = sys.argv[1:]
    mode = os.environ.get("FAKE_MAA_MODE", "normal")
    pause = float(os.environ.get("FAKE_MAA_SLEEP", "0.05"))
    hold = float(os.environ.get("FAKE_MAA_HOLD", "0"))
    signal.signal(signal.SIGTERM, signal.SIG_IGN if mode == "ignore-term" else on_term)
    record(args)

    if args[:1] == ["version"]:
        print("maa-cli v0.0.0-fake")
        print(f"MaaCore {os.environ.get('FAKE_MAA_CORE_VERSION', 'v0.0.0-fake')}")
        return 0
    if args[:2] == ["dir", "library"]:
        if not os.environ.get("FAKE_MAA_LIBRARY_DIR"):
            print("Error: MaaCore not found", file=sys.stderr)
            return 1
        print(os.environ["FAKE_MAA_LIBRARY_DIR"])
        return 0
    if args[:2] == ["self", "update"] and os.environ.get("FAKE_MAA_NO_SELF_UPDATE"):
        print("Error: this maa-cli was built without the self-updater", file=sys.stderr, flush=True)
        return 1
    if args[:1] in (["hot-update"], ["update"]) or args[:2] == ["self", "update"]:
        line("INFO", f"fake {' '.join(args)}: checking")
        time.sleep(pause)
        line("INFO", f"fake {' '.join(args)}: up to date")
        return 0
    if args[:1] == ["run"] and len(args) > 1:
        doc = read(Path(os.environ.get("MAA_CONFIG_DIR", ".")) / "tasks" / f"{args[1]}.json")
        if not isinstance(doc, dict):
            print("Error: Failed to find task file!", file=sys.stderr, flush=True)
            return 1
        line("INFO", "Connected")
        for task in doc.get("tasks", []):
            name = task.get("name") or task.get("type")
            line("INFO", f"{name} Start")
            time.sleep(pause)
            line("INFO", f"{name} Completed")
        sys.stdout.write("\x1b[33m[" + time.strftime("%Y-%m-%d %H:%M:%S") + " \x1b[33mWARN \x1b[0m] colored warning\x1b[0m\n")
        sys.stdout.flush()
        print("Summary: all tasks done", file=sys.stderr, flush=True)
        deadline = time.monotonic() + hold
        while time.monotonic() < deadline:
            time.sleep(0.05)
        if mode == "fail":
            line("ERROR", "Some error occurred during running task!")
            return 1
        line("INFO", "AllTasksCompleted")
        return 0
    print(f"error: unexpected arguments {args}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

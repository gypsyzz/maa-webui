"""A stand-in for systemctl and systemd-run (FAKE_UNITS_ROLE names which one; the wrappers set it) and for the web
UI's own services, for the web UI's update (DESIGN 13).

State in the JSON file FAKE_UNITS_STATE: {"units": {"maa-webui.service": {"active": true, "workdir": "...", "port": 1234,
"kind": "instance" or "gateway", "pid": null}}}.

  systemctl --user list-units --type=service --state=active --plain --no-legend --no-pager PATTERN...
  systemctl --user show -p WorkingDirectory --value UNIT
  systemctl --user show -p ActiveState -p NRestarts UNIT   3 restarts for a service that does not start, else none
  systemctl --user restart UNIT...   ends the unit's fake service and starts another, which answers with the version
                                     its checkout has now (maa_webui/__init__.py); with maa_webui/NO_START in the
                                     checkout it ends at once, like a service that does not start; with
                                     maa_webui/NO_ANSWER it runs but answers every request with an error
  systemctl --user daemon-reload
  systemctl --user is-active UNIT
  systemd-run --user ... COMMAND...  records its arguments and ends; with FAKE_UNITS_FAIL it fails as without a user manager
  serve ROOT PORT KIND               the fake service: GET /api/state ({"version", "run"}) or, for the gateway, /api/version

Every call is appended to FAKE_UNITS_LOG as a JSON line."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"units": {}}


def save(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


def stop(pid: int | None) -> None:
    if not pid:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)


def serve(root: str, port: int, kind: str) -> int:
    package = Path(root) / "maa_webui"
    if (package / "NO_START").exists():
        return 1
    match = re.search(r"""__version__\s*=\s*["']([^"']+)""", (package / "__init__.py").read_text(encoding="utf-8"))
    version = match.group(1) if match else ""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if (package / "NO_ANSWER").exists():
                self.send_error(503)
                return
            if kind == "gateway" and self.path == "/api/version":
                body = {"version": version}
            elif kind == "instance" and self.path == "/api/state":
                body = {"version": version, "run": {"state": "idle"}, "next_timer": None, "enabled": True}
            else:
                self.send_error(404)
                return
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    server.serve_forever()
    return 0


def systemctl(path: Path, state: dict, args: list[str]) -> int:
    if args[:1] != ["--user"]:
        print(f"unexpected arguments {args}", file=sys.stderr)
        return 1
    args = args[1:]
    units = state["units"]
    if args[:1] == ["list-units"]:
        patterns = [arg for arg in args[1:] if not arg.startswith("--")]
        for name, unit in units.items():
            if unit.get("active") and any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns):
                print(f"{name} loaded active running fake unit")
        return 0
    if args[:4] == ["show", "-p", "WorkingDirectory", "--value"] and len(args) == 5:
        print(units.get(args[4], {}).get("workdir", ""))
        return 0
    if args[:5] == ["show", "-p", "ActiveState", "-p", "NRestarts"] and len(args) == 6:
        broken = (Path(units.get(args[5], {}).get("workdir", "/nonexistent")) / "maa_webui" / "NO_START").exists()
        print(f"ActiveState={'activating' if broken else 'active'}\nNRestarts={3 if broken else 0}")
        return 0
    if args[:1] == ["is-active"] and len(args) == 2:
        unit = units.get(args[1])
        print("active" if unit and unit.get("active") else "inactive")
        return 0 if unit and unit.get("active") else 3
    if args == ["daemon-reload"]:
        return 0
    if args[:1] == ["restart"] and len(args) > 1:
        for name in args[1:]:
            unit = units.get(name)
            if unit is None:
                print(f"Failed to restart {name}: Unit {name} not found.", file=sys.stderr)
                return 5
            stop(unit.get("pid"))
            process = subprocess.Popen([sys.executable, __file__, "serve", unit["workdir"], str(unit["port"]), unit["kind"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env={**os.environ, "FAKE_UNITS_ROLE": "serve"})
            unit["pid"] = process.pid
            unit["active"] = True
        save(path, state)
        return 0
    print(f"unexpected arguments {args}", file=sys.stderr)
    return 1


def main() -> int:
    role = os.environ.get("FAKE_UNITS_ROLE", "")
    args = sys.argv[1:]
    if role == "serve" or args[:1] == ["serve"]:
        return serve(args[1], int(args[2]), args[3])
    if os.environ.get("FAKE_UNITS_LOG"):
        with open(os.environ["FAKE_UNITS_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"role": role, "argv": args}) + "\n")
    path = Path(os.environ["FAKE_UNITS_STATE"])
    if role == "systemd-run":
        if os.environ.get("FAKE_UNITS_FAIL"):
            print(os.environ["FAKE_UNITS_FAIL"], file=sys.stderr)
            return 1
        print("Running as unit: maa-webui-update.service; invocation ID: 0123456789abcdef", file=sys.stderr)
        return 0
    if role == "systemctl":
        return systemctl(path, load(path), args)
    print(f"unexpected role {role}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

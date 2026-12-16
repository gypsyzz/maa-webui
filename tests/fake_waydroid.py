"""A stand-in for waydroid: `status`, as Waydroid prints it, from the JSON file FAKE_WAYDROID_WORLD {"running": bool,
"ip": "<its address>"}. FAKE_WAYDROID_LOG: each call is appended there as a JSON line."""

from __future__ import annotations

import json
import os
import sys


def main() -> int:
    args = sys.argv[1:]
    if os.environ.get("FAKE_WAYDROID_LOG"):
        with open(os.environ["FAKE_WAYDROID_LOG"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": args}) + "\n")
    try:
        with open(os.environ["FAKE_WAYDROID_WORLD"], encoding="utf-8") as handle:
            state = json.load(handle)
    except (KeyError, OSError, ValueError):
        state = {}
    if args != ["status"]:
        print(f"unexpected arguments {args}", file=sys.stderr)
        return 1
    if state.get("running"):
        print(f"Session:\tRUNNING\nContainer:\tRUNNING\nVendor type:\tMAINLINE\nIP address:\t{state.get('ip', '')}\nSession user:\tuser(1000)\nWayland display:\twayland-0")
    else:
        print("Session:\tSTOPPED\nVendor type:\tMAINLINE")
    return 0


if __name__ == "__main__":
    sys.exit(main())

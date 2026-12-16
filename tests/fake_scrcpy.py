"""A stand-in for scrcpy: appends {"argv", "adb", "own_session", "pid"} to FAKE_SCRCPY_LOG, then sleeps
FAKE_SCRCPY_SLEEP seconds (default 0) and exits with FAKE_SCRCPY_EXIT (default 0), printing FAKE_SCRCPY_SAY first."""

from __future__ import annotations

import json
import os
import sys
import time


def main() -> int:
    with open(os.environ["FAKE_SCRCPY_LOG"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": sys.argv[1:], "adb": os.environ.get("ADB"), "own_session": os.getsid(0) == os.getpid(), "pid": os.getpid()}) + "\n")
    if os.environ.get("FAKE_SCRCPY_SAY"):
        print(os.environ["FAKE_SCRCPY_SAY"], flush=True)
    time.sleep(float(os.environ.get("FAKE_SCRCPY_SLEEP", "0")))
    return int(os.environ.get("FAKE_SCRCPY_EXIT", "0"))


if __name__ == "__main__":
    sys.exit(main())

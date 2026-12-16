"""Runs one command while holding the MAA installation lock (DESIGN 9.1). Started by the runner as
`python lockhold.py FD COMMAND [ARGS...]` with FD inherited.

The lock belongs to the open descriptor: it stays taken while this process lives, also when the web service that
started it has died, and ends with the command. The command itself does not inherit the descriptor, because what it
starts may live on (adb daemonizes its server) and would keep the installation locked. A standalone script: it does
not import maa_webui."""

from __future__ import annotations

import os
import signal
import subprocess
import sys

# The runner moves the 合成数量 hook's LD_PRELOAD here, so it reaches the command and not this Python process.
CHILD_PRELOAD = "MAA_WEBUI_CHILD_LD_PRELOAD"


def main() -> int:
    fd = int(sys.argv[1])
    argv = sys.argv[2:]
    os.set_inheritable(fd, False)
    env = dict(os.environ)
    if CHILD_PRELOAD in env:
        env["LD_PRELOAD"] = env.pop(CHILD_PRELOAD)
    # SIGTERM and SIGINT reach the whole process group: the command decides what to do, this process waits for it.
    # A Python handler (not SIG_IGN) is reset to the default in the command, so the command sees them normally.
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, lambda *_: None)
    try:
        proc = subprocess.Popen(argv, env=env)
    except OSError as exc:
        print(f"Error: cannot start {argv[0] if argv else '(nothing)'}: {exc.strerror or exc}", flush=True)
        return 127
    returncode = proc.wait()
    if returncode < 0:
        # End the same way, so the runner reports the signal.
        signal.signal(-returncode, signal.SIG_DFL)
        os.kill(os.getpid(), -returncode)
    return returncode


if __name__ == "__main__":
    sys.exit(main())

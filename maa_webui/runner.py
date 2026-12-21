"""One maa-cli child at a time: process group, merged output, log ring, log files, subscribers, SIGTERM/SIGKILL, pause (DESIGN section 9)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import shlex
import signal
import sys
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, TextIO

from .installlock import HeldLock
from .lockhold import CHILD_PRELOAD
from .util import ApiError, iso, now_local

log = logging.getLogger("maa_webui.runner")

# Each command of a run that holds the installation lock runs under this script (DESIGN 9.1).
LOCK_HOLDER = Path(__file__).resolve().parent / "lockhold.py"

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_PREFIX_RE = re.compile(r"^\[\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?\s+(ERROR|WARN|INFO|DEBUG|TRACE)\s*\]\s?(.*)$", re.DOTALL)
_LEVELS = {"ERROR": "error", "WARN": "warn", "INFO": "info", "DEBUG": "debug", "TRACE": "debug"}
_LINE_SPLIT_RE = re.compile(rb"\r\n|\r|\n")
_MAX_LINE_BYTES = 1 << 20


def strip_ansi(text: str) -> str:
    return _CONTROL_RE.sub("", _ANSI_RE.sub("", text))


def parse_level(text: str) -> tuple[str, str]:
    """Split maa-cli's `[YYYY-MM-DD HH:MM:SS LEVEL] message` prefix into (level, message)."""
    match = _PREFIX_RE.match(text)
    if match:
        return _LEVELS[match.group(1)], match.group(2)
    if text.startswith("Error:"):
        return "error", text
    return "info", text


@dataclass(frozen=True)
class LogLine:
    seq: int
    ts: str
    level: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Busy(ApiError):
    def __init__(self) -> None:
        super().__init__(409, "a run is already active")


class Subscriber:
    def __init__(self, maxsize: int) -> None:
        self.queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize)
        self.overflowed = False


class Runner:
    def __init__(self, logs_dir: Path, ring_size: int = 5000, stop_timeout: float = 20.0, read_grace: float = 2.0, pause_limit: float = 300.0) -> None:
        self.logs_dir = logs_dir
        # Random id of this server process: `seq` restarts at 1 with every process, so clients compare `boot` first.
        self.boot = secrets.token_hex(8)
        self.stop_timeout = stop_timeout
        self.read_grace = read_grace
        # How long a pause lasts at most (DESIGN 9.8); then maa continues by itself.
        self.pause_limit = pause_limit
        self._ring: deque[LogLine] = deque(maxlen=ring_size)
        self._seq = 0
        self._subscribers: set[Subscriber] = set()
        self._log_handle: TextIO | None = None
        self._log_date = ""
        self.state = "idle"
        self.kind: str | None = None
        self.label = ""
        self.started_at: datetime | None = None
        self.ended_at: datetime | None = None
        self.exit_code: int | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._lock: HeldLock | None = None
        self._stop_requested = False
        # Set by stop(): what a run waits for before maa starts (the device's container, DESIGN 9.2) gives up on it.
        self.stop_event = asyncio.Event()
        self._kill_task: asyncio.Task[None] | None = None
        self._supervisor: asyncio.Task[None] | None = None
        # While paused: when the pause ends by itself, on the monotonic clock and as a local time, and the timer that ends it.
        self._paused_until: float | None = None
        self._resume_at: datetime | None = None
        self._resume_timer: asyncio.TimerHandle | None = None
        self._idle = asyncio.Event()
        self._idle.set()
        self.on_finished: list[Callable[[str | None, int | None], Awaitable[None] | None]] = []
        # Called with every output line of the child after it is logged: (text as printed, message without the prefix).
        self.on_child_line: list[Callable[[str, str], None]] = []

    # State -------------------------------------------------------------------

    def run_obj(self) -> dict[str, Any]:
        # `resume_in` is counted when the object is built, so a page counts down without comparing its clock with the server's.
        left = None if self._paused_until is None else round(max(0.0, self._paused_until - time.monotonic()), 1)
        return {
            "state": self.state,
            "kind": self.kind,
            "label": self.label,
            "started_at": iso(self.started_at),
            "ended_at": iso(self.ended_at),
            "exit_code": self.exit_code,
            "paused": left is not None,
            "resume_at": iso(self._resume_at),
            "resume_in": left,
        }

    @property
    def idle(self) -> bool:
        return self.state == "idle"

    @property
    def paused(self) -> bool:
        return self._paused_until is not None

    @property
    def stopped(self) -> bool:
        """Whether the current or last run was stopped (停止, a forced timer, the service's end) rather than ending by itself."""
        return self._stop_requested

    def _set_state(self, state: str) -> None:
        self.state = state
        self._publish("state", self.run_obj())

    async def wait_idle(self) -> None:
        await self._idle.wait()

    # Log ring ------------------------------------------------------------------

    @property
    def last_seq(self) -> int:
        return self._seq

    def log(self, text: str, level: str = "info") -> LogLine:
        self._seq += 1
        now = now_local()
        line = LogLine(self._seq, iso(now) or "", level, text)
        self._ring.append(line)
        self._write_file(now, line)
        self._publish("line", line)
        return line

    def effective_after(self, after: int, boot: str | None = None) -> int:
        """`after` as a client meant it: 0 when it names another process (other `boot`, or a seq this process never reached)."""
        if (boot and boot != self.boot) or after > self._seq:
            return 0
        return after

    def lines_after(self, after: int, boot: str | None = None) -> list[LogLine]:
        after = self.effective_after(after, boot)
        return [line for line in self._ring if line.seq > after]

    def _write_file(self, now: datetime, line: LogLine) -> None:
        date = now.strftime("%Y-%m-%d")
        try:
            if self._log_handle is None or date != self._log_date:
                if self._log_handle is not None:
                    self._log_handle.close()
                self.logs_dir.mkdir(parents=True, exist_ok=True)
                self._log_handle = open(self.logs_dir / f"{date}.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
                self._log_date = date
            self._log_handle.write(f"{line.ts} {line.level.upper():<5} {line.text}\n")
        except OSError as exc:
            print(f"maa-webui: cannot write log file: {exc}", file=sys.stderr)
            self._log_handle = None

    def close_log(self) -> None:
        if self._log_handle is not None:
            with contextlib.suppress(OSError):
                self._log_handle.close()
            self._log_handle = None

    # Subscribers -----------------------------------------------------------------

    def subscribe(self, maxsize: int = 10000) -> Subscriber:
        subscriber = Subscriber(maxsize)
        self._subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: Subscriber) -> None:
        self._subscribers.discard(subscriber)

    def notify(self, event: str, data: Any) -> None:
        """Send an event other than a line or the run state to the event streams (`enabled`, DESIGN 12.4; `depot`, 9.4;
        `stages`, 6.4; `queue`, 9.6; `permits`, 9.7; `webui`, the label of the top row, 13; `versions`, the installation
        changed, 10)."""
        self._publish(event, data)

    def _publish(self, event: str, data: Any) -> None:
        for subscriber in list(self._subscribers):
            try:
                subscriber.queue.put_nowait((event, data))
            except asyncio.QueueFull:
                # A stalled client: drop it. It reconnects with Last-Event-ID and catches up from the ring.
                subscriber.overflowed = True
                self._subscribers.discard(subscriber)

    def close_streams(self) -> None:
        for subscriber in list(self._subscribers):
            subscriber.overflowed = True
            with contextlib.suppress(asyncio.QueueFull):
                subscriber.queue.put_nowait(("close", None))
        self._subscribers.clear()

    # Child process -----------------------------------------------------------------

    def reserve(self, kind: str, label: str, lock: HeldLock | None = None) -> None:
        """Claim the runner (idle -> starting) before any await, so two requests cannot both start a run. `lock`: the
        installation lock taken for this run; the runner owns it from here and releases it when the run ends."""
        if self.state != "idle":
            raise Busy()
        self._lock = lock
        self.kind = kind
        self.label = label
        self.started_at = now_local()
        self.ended_at = None
        self.exit_code = None
        self._stop_requested = False
        self.stop_event.clear()
        self._idle.clear()
        self._set_state("starting")

    def release(self, message: str, level: str = "error") -> None:
        """Give up a reserved run that never started a process."""
        self.log(message, level)
        self._finish(None)

    def _finish(self, exit_code: int | None) -> None:
        self._proc = None
        if self._lock is not None:
            self._lock.release()
            self._lock = None
        self.exit_code = exit_code
        self.ended_at = now_local()
        self._set_state("idle")
        self._idle.set()
        for callback in list(self.on_finished):
            with contextlib.suppress(Exception):
                result = callback(self.kind, exit_code)
                if asyncio.iscoroutine(result):
                    asyncio.ensure_future(result)

    async def launch(self, argv: list[str], env: dict[str, str] | None = None, cwd: Path | None = None, then: Sequence[list[str]] = ()) -> None:
        """Start `argv`, then each command of `then` once the previous one has ended, whatever its exit code; a stop ends
        the sequence. The run's exit code is that of the last command that ran."""
        if self.state not in ("starting", "stopping") or self._proc is not None:
            raise RuntimeError("launch() needs a reserved runner")
        if self._stop_requested:
            self.release("run cancelled before it started", "warn")
            return
        proc = await self._spawn(argv, env, cwd)
        if proc is None:
            self._finish(None)
            return
        self._supervisor = asyncio.create_task(self._supervise(proc, [list(command) for command in then], env, cwd))
        if self._stop_requested:
            self._begin_stop(proc)
        else:
            self._set_state("running")

    async def _spawn(self, argv: list[str], env: dict[str, str] | None, cwd: Path | None) -> asyncio.subprocess.Process | None:
        self.log(f"$ {shlex.join(argv)}")
        command, pass_fds = argv, ()
        if self._lock is not None:
            # The holder keeps the lock while the command lives, even if this process dies first.
            command, pass_fds = [sys.executable, str(LOCK_HOLDER), str(self._lock.fd), *argv], (self._lock.fd,)
            if env is not None and "LD_PRELOAD" in env:
                env = {**env, CHILD_PRELOAD: env["LD_PRELOAD"]}
                del env["LD_PRELOAD"]
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                env=env,
                cwd=cwd,
                start_new_session=True,
                pass_fds=pass_fds,
            )
        except OSError as exc:
            self.log(f"cannot start {argv[0]}: {exc.strerror or exc}", "error")
            return None
        self._proc = proc
        return proc

    async def _supervise(self, proc: asyncio.subprocess.Process, rest: list[list[str]], env: dict[str, str] | None, cwd: Path | None) -> None:
        returncode: int | None = None
        try:
            while True:
                returncode = await self._wait(proc)
                if not rest or self._stop_requested:
                    break
                self._proc = None
                next_proc = await self._spawn(rest.pop(0), env, cwd)
                if next_proc is None:
                    returncode = None
                    break
                proc = next_proc
                if self._stop_requested:
                    self._begin_stop(proc)
        finally:
            self._finish(returncode)

    async def _wait(self, proc: asyncio.subprocess.Process) -> int | None:
        """Wait for one child and its output, then log how it ended."""
        assert proc.stdout is not None
        reader = asyncio.create_task(self._read(proc.stdout))
        returncode: int | None = None
        try:
            returncode = await proc.wait()
            try:
                # Grandchildren may keep the pipe open after maa exits; do not wait for them forever.
                await asyncio.wait_for(asyncio.shield(reader), self.read_grace)
            except TimeoutError:
                reader.cancel()
        finally:
            if self._kill_task is not None:
                self._kill_task.cancel()
                self._kill_task = None
            if self._end_pause():
                # Ended while paused (killed from outside): what may be left of its group does not stay frozen.
                self._signal_group(proc, signal.SIGCONT)
            if returncode is None:
                self.log("lost track of the maa process", "error")
            elif returncode == 0:
                self.log("maa exited with code 0")
            elif returncode < 0:
                try:
                    name = signal.Signals(-returncode).name
                except ValueError:
                    name = f"signal {-returncode}"
                self.log(f"maa was ended by {name}", "warn" if self._stop_requested else "error")
            else:
                self.log(f"maa exited with code {returncode}", "warn" if self._stop_requested else "error")
        return returncode

    async def _read(self, stream: asyncio.StreamReader) -> None:
        buffer = b""
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                break
            buffer += chunk
            parts = _LINE_SPLIT_RE.split(buffer)
            buffer = parts.pop()
            for part in parts:
                self._child_line(part)
            if len(buffer) > _MAX_LINE_BYTES:
                self._child_line(buffer)
                buffer = b""
        if buffer:
            self._child_line(buffer)

    def _child_line(self, raw: bytes) -> None:
        text = strip_ansi(raw.decode("utf-8", "replace")).rstrip()
        if not text.strip():
            return
        level, message = parse_level(text)
        self.log(message, level)
        for callback in self.on_child_line:
            try:
                callback(text, message)
            except Exception:
                log.exception("output line callback failed")

    def _signal_group(self, proc: asyncio.subprocess.Process, signum: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signum)

    def _begin_stop(self, proc: asyncio.subprocess.Process) -> None:
        paused = self._end_pause()
        self._set_state("stopping")
        self.log("stopping: SIGTERM to the maa process group" + (", then SIGCONT (it was paused)" if paused else ""), "warn")
        self._signal_group(proc, signal.SIGTERM)
        if paused:
            # A stopped process acts on SIGTERM only once it continues; sent first, the signal is waiting when it wakes up.
            self._signal_group(proc, signal.SIGCONT)
        self._kill_task = asyncio.create_task(self._escalate(proc))

    async def _escalate(self, proc: asyncio.subprocess.Process) -> None:
        try:
            await asyncio.wait_for(proc.wait(), self.stop_timeout)
        except TimeoutError:
            self.log(f"maa did not exit within {self.stop_timeout:g} s; sending SIGKILL", "warn")
            self._signal_group(proc, signal.SIGKILL)

    # Pause (DESIGN 9.8) -------------------------------------------------------------

    def _pause_refused(self) -> str | None:
        if self.state == "idle":
            return "no task is running"
        if self.kind == "update":
            return "an update cannot be paused"
        if self.state == "stopping":
            return "the task is being stopped"
        if self.state != "running" or self._proc is None:
            return "maa has not started yet"
        return None

    def pause(self) -> dict[str, Any]:
        """SIGSTOP to the group of a running maa: maa-cli, MaaCore and their adb children stand still until resume(),
        a stop or `pause_limit`. Pausing again changes nothing and keeps the deadline. 409 when nothing can be paused."""
        if self.paused:
            return self.run_obj()
        reason = self._pause_refused()
        if reason is not None:
            raise ApiError(409, f"cannot pause: {reason}")
        assert self._proc is not None
        self._signal_group(self._proc, signal.SIGSTOP)
        self._paused_until = time.monotonic() + self.pause_limit
        self._resume_at = now_local() + timedelta(seconds=self.pause_limit)
        self._resume_timer = asyncio.get_running_loop().call_later(self.pause_limit, self._continue, True)
        self.log(f"paused (SIGSTOP); maa continues by itself at {self._resume_at:%H:%M:%S} at the latest")
        self._publish("state", self.run_obj())
        return self.run_obj()

    def resume(self) -> dict[str, Any]:
        """SIGCONT to the paused group; a run that is not paused is left as it is."""
        if self.paused:
            self._continue(False)
        return self.run_obj()

    def _continue(self, by_itself: bool) -> None:
        if not self._end_pause():
            return
        if self._proc is not None:
            self._signal_group(self._proc, signal.SIGCONT)
        if by_itself:
            limit = f"{self.pause_limit / 60:g} min" if self.pause_limit >= 60 else f"{self.pause_limit:g} s"
            self.log(f"continued by itself: a pause lasts at most {limit}", "warn")
        else:
            self.log("continued (SIGCONT)")
        self._publish("state", self.run_obj())

    def _end_pause(self) -> bool:
        """Forget the pause and cancel its automatic end; whether there was one. Sends no signal."""
        if self._paused_until is None:
            return False
        if self._resume_timer is not None:
            self._resume_timer.cancel()
        self._paused_until = self._resume_at = self._resume_timer = None
        return True

    async def stop(self) -> dict[str, Any]:
        if self.state in ("idle", "stopping"):
            return self.run_obj()
        self._stop_requested = True
        self.stop_event.set()
        if self._proc is None:
            # Still preparing files; launch() sees the flag and gives up.
            self._set_state("stopping")
        else:
            self._begin_stop(self._proc)
        return self.run_obj()

    async def shutdown(self) -> None:
        """Stop a running child (SIGTERM, then SIGKILL) and wait for it; used on app shutdown."""
        if not self.idle:
            await self.stop()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._idle.wait(), self.stop_timeout + self.read_grace + 5)
        self.close_streams()
        self.close_log()


def _sse(event: str, data: Any, event_id: int | None = None) -> str:
    head = f"event: {event}\n"
    if event_id is not None:
        head += f"id: {event_id}\n"
    return head + f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


async def event_stream(runner: Runner, after: int, is_disconnected: Callable[[], Awaitable[bool]], keepalive: float = 15.0, boot: str | None = None) -> AsyncIterator[str]:
    """SSE: `hello` (boot id, last seq), the `state`, every ring line after `after`, then live lines and state changes, without gaps or repeats."""
    subscriber = runner.subscribe()  # subscribe before reading the backlog, so nothing falls in between
    try:
        after = runner.effective_after(after, boot)
        yield "retry: 3000\n\n"
        yield _sse("hello", {"boot": runner.boot, "last_seq": runner.last_seq})
        yield _sse("state", runner.run_obj())
        last = after
        for line in runner.lines_after(after):
            last = line.seq
            yield _sse("line", line.to_dict(), line.seq)
        while True:
            if subscriber.overflowed and subscriber.queue.empty():
                return
            try:
                event, data = await asyncio.wait_for(subscriber.queue.get(), keepalive)
            except TimeoutError:
                if await is_disconnected():
                    return
                yield ": keepalive\n\n"
                continue
            if event == "close":
                return
            if event == "line":
                if data.seq <= last:
                    continue
                last = data.seq
                yield _sse("line", data.to_dict(), data.seq)
            elif event in ("state", "enabled", "depot", "stages", "queue", "permits", "setup_hint", "webui", "versions"):
                yield _sse(event, data)
    finally:
        runner.unsubscribe(subscriber)

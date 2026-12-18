"""Recruitment permits (DESIGN 9.7): how many 招聘许可 the account has. The number stands in the top row of the game's
公开招募 page, which every Recruit task passes. MaaCore reads it there through a task file generated for every run with a
Recruit task, like the longer waits (DESIGN 5), without a tap of its own; the web UI takes the reading from MaaCore's own
log (maa-cli does not print it), less one permit for each recruitment the chain confirmed after it, and keeps it in
permits.json."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO

from . import waits
from .util import atomic_write_json, is_int, iso, read_json

log = logging.getLogger("maa_webui.permits")

TASK_TYPE = "Recruit"
# Runs whose Recruit tasks read the permits: a queue run and 单次运行 (牛杂 has no Recruit task).
RUN_KINDS = ("queue", "task")
# MaaCore v6.23.4: AutoRecruitTask::recruit_begin runs ProcessTask{"RecruitBegin"} once at the start of a Recruit task,
# and RecruitBegin's next ends with RecruitFlag (the page's title, action Stop) once the page shows. RecruitFlag itself
# is also run on its own later (check_recruit_home_page), so it is left as it is.
BEGIN = "RecruitBegin"
FLAG = "RecruitFlag"
# MaaCore's own base task for numbers (its RecruitPermitCount uses it); the reading inherits it, hot updates included.
NUMBER = "NumberOcrReplace"
# 开始招募 on a slot's tags (AutoRecruitTask::confirm): each tap starts a recruitment and uses one permit.
CONFIRM = "RecruitConfirm"
PAGE = "MaaWebuiPermitsPage"
COUNT = "MaaWebuiPermitsCount"
END = "MaaWebuiPermitsEnd"
NAMES = (PAGE, COUNT, END)
# The number in the page's top row at 1280x720 (Official client): read right in this region and in narrower ones, so
# it has room on both sides.
ROI = [760, 10, 140, 60]
# What decides what an OcrDetect task recognises (MaaCore's TaskData); the page step takes RecruitFlag's as they are.
RECOGNITION = ("algorithm", "text", "roi", "fullMatch", "isAscii", "withoutDet", "useRaw", "binThreshold", "ocrReplace", "replaceFull", "orderBy", "cache")
# Fields of the number's base task that would make the reading do more than read.
FLOW = ("sub", "subErrorIgnored", "onErrorNext", "exceededNext", "reduceOtherTimes", "maxTimes")

VERSION = 1
# A number as the page shows it: no sign, no leading zero, at most five digits.
_NUMBER_RE = re.compile(r"^(?:0|[1-9][0-9]{0,4})$")
MAX_COUNT = 99999
MIN_SCORE = 0.9
# maa-cli 0.7.8 prints the end of a task chain as `<chain> Completed`, `Stopped` or `Error` (as for the base shift, 9.6).
CHAIN_ENDS = (f"{TASK_TYPE} Completed", f"{TASK_TYPE} Stopped", f"{TASK_TYPE} Error")
# MaaCore's line for a callback: `[2026-12-18 04:17:06.063][INF][Px…][Tx…] Assistant::append_callback | SubTaskStart {…}`.
_CALLBACK_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)?\](?:\[[^\]]*\])*\s+Assistant::append_callback \| (\w+) (\{.*\})$")
_ENDS = ("TaskChainCompleted", "TaskChainError", "TaskChainStopped")
# At most this much of what one run appended is read (its end), and a line longer than MAX_LINE is skipped.
MAX_READ = 64 << 20
MAX_LINE = 64 << 10


# The task file -------------------------------------------------------------------------------------------------------


def _is_doc(key: str) -> bool:
    return key in ("doc", "Doc") or key.endswith(("_doc", "_Doc"))


def effective(tasks: dict[str, dict[str, Any]], name: str) -> dict[str, Any]:
    """A task's fields with those it inherits (`baseTask`, else `A@B`'s B), as MaaCore gives them to it, without
    `baseTask` and documentation. List fields are as they stand, without a base's prefix."""
    chain: list[dict[str, Any]] = []
    for _ in range(waits.MAX_DEPTH):
        chain.append(tasks.get(name, {}))
        base = waits.base_of(tasks, name)
        if base is None:
            break
        name = base[0]
    else:
        raise ValueError(f"{name}: its base tasks go round in a circle")
    fields: dict[str, Any] = {}
    for task in reversed(chain):
        fields.update(task)
    return {key: value for key, value in fields.items() if key != "baseTask" and not _is_doc(key)}


def problem(tasks: dict[str, dict[str, Any]], late: dict[str, set[str]]) -> str | None:
    """Why no reading is generated, None when it is. `late`: the fields of the tasks that maa-cli loads after the web
    UI's file (the client's own folders)."""
    if BEGIN not in tasks:
        return f"{BEGIN} is not in the resource"
    if late.get(BEGIN, set()) & {"next", "baseTask"}:
        return f"the client's own resource sets the next of {BEGIN}, and maa-cli loads that after the web UI's file"
    if waits.task_list(tasks, BEGIN, "next").count(FLAG) != 1:
        return f"{FLAG} is not once in the next of {BEGIN}"
    if FLAG not in tasks:
        return f"{FLAG} is not in the resource"
    flag = effective(tasks, FLAG)
    if flag.get("algorithm") != "OcrDetect" or flag.get("action") != "Stop":
        return f"{FLAG} is not an OcrDetect that stops"
    text = flag.get("text")
    if not isinstance(text, list) or not text or not all(isinstance(item, str) and item for item in text):
        return f"{FLAG} has no text to look for"
    if extra := sorted(set(flag) - set(RECOGNITION) - {"action"}):
        return f"{FLAG} has fields the page step would not take: {', '.join(extra)}"
    if NUMBER not in tasks:
        return f"{NUMBER} is not in the resource"
    number = effective(tasks, NUMBER)
    if number.get("algorithm") != "OcrDetect" or number.get("text", []) != []:
        return f"{NUMBER} does not read any number"
    if flow := sorted(set(number) & set(FLOW)):
        return f"{NUMBER} has {', '.join(flow)}"
    if taken := [name for name in NAMES if name in tasks]:
        return f"{taken[0]} is a task of the resource already"
    return None


def generate(tasks: dict[str, dict[str, Any]], late: dict[str, set[str]] | None = None) -> dict[str, dict[str, Any]]:
    """RecruitBegin's next with RecruitFlag replaced, at its place, by a page step that recognises the page exactly as
    RecruitFlag does for this client but does nothing; it leads to the reading, which does nothing either, then to
    RecruitFlag, so the chain goes on as before. The end step comes last, so a page that was recognised never turns into
    a failure the original would not have had: a reading that misses, or RecruitFlag missing on the next screen, ends
    the step the way RecruitFlag would. Nothing when the resource is not as expected."""
    try:
        reason = problem(tasks, late or {})
    except ValueError as exc:
        reason = str(exc)
    if reason is not None:
        log.debug("no reading of the recruitment permits: %s", reason)
        return {}
    flag = effective(tasks, FLAG)
    return {
        BEGIN: {"next": [PAGE if name == FLAG else name for name in waits.task_list(tasks, BEGIN, "next")]},
        PAGE: {**{key: flag[key] for key in RECOGNITION if key in flag}, "action": "DoNothing", "next": [COUNT, FLAG, END]},
        COUNT: {"baseTask": NUMBER, "roi": list(ROI), "action": "DoNothing", "next": [FLAG, END]},
        END: {"algorithm": "JustReturn", "action": "Stop"},
    }


def task_file(dirs: list[Path], client_type: str) -> bytes | None:
    """The task file for maa-cli's user resource; None when the resource is not as expected or a task file cannot be
    read, so the run starts without it."""
    try:
        tasks, late = waits.load(dirs, client_type)
    except (OSError, ValueError) as exc:
        log.warning("cannot read the resource's tasks, so Recruit tasks do not read the recruitment permits: %s", exc)
        return None
    return waits.encode(generate(tasks, late))


# MaaCore's log ----------------------------------------------------------------------------------------------------------


def reading_of(result: Any) -> int | None:
    """The number of a reading's `result` (`{"rect", "score", "text"}`); None for anything that is not one for sure."""
    if not isinstance(result, dict):
        return None
    text, score = result.get("text"), result.get("score")
    if not isinstance(text, str) or not _NUMBER_RE.match(text) or isinstance(score, bool) or not isinstance(score, (int, float)) or not score >= MIN_SCORE:
        return None
    return int(text)


@dataclass
class Chain:
    """A Recruit task chain as MaaCore's log shows it: its last reading, the recruitments confirmed after it."""

    reading: int | None = None
    taps: int = 0
    at: datetime | None = None
    ended: bool = False
    order: int = 0


def _skip_line(handle: BinaryIO) -> bool:
    """Read past the rest of a line; False when the file ends first."""
    while True:
        part = handle.readline(MAX_LINE)
        if not part:
            return False
        if part.endswith(b"\n"):
            return True


class LogWatch:
    """What one run appends to MaaCore's log, read in parts from where the last part ended, with the Recruit chains
    seen in it. A file that is another one (set aside by MaaCore) or shorter than before is read from its start."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            stat = os.stat(path)
            self.file: tuple[int, int] | None = (stat.st_dev, stat.st_ino)
            self.offset = stat.st_size
        except OSError:
            self.file, self.offset = None, 0
        self.chains: dict[int, Chain] = {}
        self._readings = 0

    def read(self) -> None:
        """Every whole line appended since the last call; a line still being written waits for the next."""
        try:
            handle = open(self.path, "rb")  # noqa: SIM115
        except OSError:
            return
        with handle:
            stat = os.fstat(handle.fileno())
            if (stat.st_dev, stat.st_ino) != self.file or stat.st_size < self.offset:
                self.file, self.offset = (stat.st_dev, stat.st_ino), 0
            start = max(self.offset, stat.st_size - MAX_READ)
            handle.seek(start)
            if start != self.offset and not _skip_line(handle):
                return
            self.offset = handle.tell()
            while self.offset < stat.st_size:
                raw = handle.readline(MAX_LINE)
                if not raw.endswith(b"\n"):
                    if len(raw) < MAX_LINE or not _skip_line(handle):
                        return
                else:
                    self.feed(raw)
                self.offset = handle.tell()

    def feed(self, raw: bytes) -> None:
        """One line of MaaCore's log."""
        if b"append_callback" not in raw or TASK_TYPE.encode() not in raw:
            return
        match = _CALLBACK_RE.match(raw.decode("utf-8", "replace").rstrip())
        if match is None:
            return
        stamp, what, payload = match.groups()
        try:
            doc = json.loads(payload)
            at = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").astimezone()  # the host's local time
        except ValueError:
            return
        if not isinstance(doc, dict) or doc.get("taskchain") != TASK_TYPE or not is_int(doc.get("taskid")):
            return
        if what == "TaskChainStart":
            self.chains[doc["taskid"]] = Chain()
            return
        chain = self.chains.setdefault(doc["taskid"], Chain())
        if what in _ENDS:
            chain.ended = True
            if chain.reading is not None:
                chain.at = at
            return
        details = doc.get("details")
        task = details.get("task") if what == "SubTaskStart" and isinstance(details, dict) else None
        if task == COUNT:
            # A retried Recruit task reads the page again; a reading that is not one for sure changes nothing.
            if (number := reading_of(details.get("result"))) is not None:
                self._readings += 1
                chain.reading, chain.taps, chain.at, chain.order = number, 0, at, self._readings
        elif task == CONFIRM and chain.reading is not None:
            chain.taps += 1
            chain.at = at

    def result(self, final: bool) -> tuple[int, str] | None:
        """The permits after the chain with the latest reading: the reading less the recruitments confirmed after it,
        never below 0, and the time of the chain's last line that counted. Before the end of the run (`final`) only
        chains that have ended count."""
        found = [(chain.order, chain.reading, chain.taps, chain.at) for chain in self.chains.values() if chain.reading is not None and chain.at is not None and (chain.ended or final)]
        if not found:
            return None
        _, reading, taps, at = max(found, key=lambda item: item[0])
        return max(0, reading - taps), iso(at) or ""

    def take(self, final: bool) -> tuple[int, str] | None:
        self.read()
        return self.result(final)


# permits.json and the runs ------------------------------------------------------------------------------------------


def _valid_doc(doc: Any) -> bool:
    if not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != VERSION:
        return False
    count, at = doc.get("count"), doc.get("at")
    return is_int(count) and 0 <= count <= MAX_COUNT and isinstance(at, str) and bool(at)


class Permits:
    """The number: read from permits.json at startup, replaced by the reading of a Recruit chain. `run_started` notes
    MaaCore's log, `line` gets every output line of maa from the runner (a Recruit chain's end reads what the log has
    gained), `run_ended` reads the rest; `on_change` gets the new number."""

    def __init__(self, path: Path, log_path: Path, on_change: Callable[[dict[str, Any]], None], warn: Callable[[str], Any]) -> None:
        self.path = path
        self.log_path = log_path
        self.on_change = on_change
        self.warn = warn
        self.count: int | None = None
        self.at: str | None = None
        self._watch: LogWatch | None = None
        # One read at a time, in the order of the triggers, each on from where the last one ended.
        self._lock = asyncio.Lock()
        self._reads: set[asyncio.Task[None]] = set()

    def load(self) -> str | None:
        """Read permits.json; a missing file is no number, an invalid one too, with a warning to log."""
        self.count, self.at = None, None
        try:
            doc = read_json(self.path)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            return f"permits.json cannot be read ({exc}); no recruitment permits until the next Recruit task reads them"
        if not _valid_doc(doc):
            return "permits.json is not valid; no recruitment permits until the next Recruit task reads them"
        self.count, self.at = doc["count"], doc["at"]
        return None

    def doc(self) -> dict[str, Any]:
        return {"count": self.count, "at": self.at}

    def run_started(self, reading: bool) -> None:
        """A run begins; `reading`: it has a Recruit task and loads the task file. What MaaCore's log holds now is not
        this run's."""
        self._watch = LogWatch(self.log_path) if reading else None

    def line(self, text: str, message: str) -> None:
        """One line of maa's output: `text` as printed, `message` without maa-cli's `[time LEVEL]` prefix."""
        if self._watch is not None and text != message and message in CHAIN_ENDS:
            self._read(self._watch, final=False)

    def run_ended(self) -> None:
        watch, self._watch = self._watch, None
        if watch is not None:
            self._read(watch, final=True)

    def _read(self, watch: LogWatch, final: bool) -> None:
        task = asyncio.ensure_future(self._take(watch, final))
        self._reads.add(task)
        task.add_done_callback(self._reads.discard)

    async def _take(self, watch: LogWatch, final: bool) -> None:
        async with self._lock:
            try:
                found = await asyncio.to_thread(watch.take, final)
            except Exception:
                log.exception("cannot read the recruitment permits from MaaCore's log")
                return
            if found is None or found == (self.count, self.at):
                return
            self.count, self.at = found
            log.info("recruitment permits: %d (%s)", self.count, self.at)
            try:
                await asyncio.to_thread(atomic_write_json, self.path, {"version": VERSION, **self.doc()})
            except OSError as exc:
                self.warn(f"cannot write permits.json: {exc}")
            self.on_change(self.doc())

    async def flush(self) -> None:
        while self._reads:
            await asyncio.gather(*list(self._reads), return_exceptions=True)

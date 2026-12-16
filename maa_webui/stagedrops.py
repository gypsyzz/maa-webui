"""Normal drops of stages from the game's stage table (DESIGN 6.4), for the stages MAA's data names no item for: a small
extract of `stage_table.json` in a folder that every instance of the user shares. The table (about 20 MB) is fetched and
read by a short-lived child process, `python -m maa_webui.stagedrops URL`, so it never lives in the web server; the
child prints the extract as JSON. At most one instance fetches at a time (`flock`), and an attempt that fails or does
not find the wanted stages holds off the next one for 6 hours, for every instance."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import fcntl
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .util import atomic_write_json, run_command

log = logging.getLogger("maa_webui.stagedrops")

# The table is the Chinese server's: only these client types use it.
CLIENT_TYPES = frozenset({"Official", "Bilibili"})
EXTRACT_NAME = "stage_drops.json"
ATTEMPT_NAME = "stage_drops_attempt.json"
LOCK_NAME = "stage_drops.lock"

RETRY_SECONDS = 6 * 3600.0
CHILD_TIMEOUT = 120.0
MAX_BYTES = 64 * 1024 * 1024
# The child's address space: the 20 MB table takes about 140 MB to read; a hostile 64 MB file ends with MemoryError.
CHILD_MEMORY = 1024 * 1024 * 1024
MAX_CODES = 20000
MAX_ITEMS = 16  # a stage's normal drops; the most in the table is 6

ITEM_ID_RE = re.compile(r"[A-Za-z0-9_]{1,64}")
CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")


def _is_normal(drop_type: Any) -> bool:
    """A NORMAL drop: one source writes the enum's name, the other its number (2: ONCE 1, NORMAL 2, ADDITIONAL 4, COMPLETE 8)."""
    return drop_type == "NORMAL" or (type(drop_type) is int and drop_type == 2)


def normal_items(stage: dict[str, Any]) -> list[str]:
    """The MATERIAL items among a stage's NORMAL drops (event tokens are ACTIVITY_ITEM, first-clear rewards COMPLETE), in
    the table's order, without repeats."""
    info = stage.get("stageDropInfo")
    rewards = info.get("displayDetailRewards") if isinstance(info, dict) else None
    items: list[str] = []
    for reward in rewards if isinstance(rewards, list) else []:
        if not isinstance(reward, dict) or reward.get("type") != "MATERIAL" or not _is_normal(reward.get("dropType")):
            continue
        item = reward.get("id")
        if isinstance(item, str) and ITEM_ID_RE.fullmatch(item) and item not in items:
            items.append(item)
    return items[:MAX_ITEMS]


def extract_drops(doc: Any) -> dict[str, list[str]]:
    """Stage code -> its normal material drops, `[]` for a code the table lists without one. Tough variants (`#f#` in the
    stage id) are skipped. A code of several stage ids: listings without a drop are left aside (the story-mode copies of
    main stages, a zero-sanity mini event that reuses a code); the others must name the same items, else the code gets
    `[]`, since no listing says which one is meant. Raises ValueError for a document that is not such a table."""
    stages = doc.get("stages") if isinstance(doc, dict) else None
    if not isinstance(stages, dict):
        raise ValueError("no `stages` object")
    listings: dict[str, list[list[str]]] = {}
    for stage_id, stage in stages.items():
        if not isinstance(stage_id, str) or "#f#" in stage_id or not isinstance(stage, dict):
            continue
        code = stage.get("code")
        if not isinstance(code, str) or not CODE_RE.fullmatch(code):
            continue
        if code not in listings and len(listings) >= MAX_CODES:
            raise ValueError(f"more than {MAX_CODES} stage codes")
        items = normal_items(stage)
        listings.setdefault(code, [])
        if items:
            listings[code].append(items)
    drops = {code: found[0] if len({frozenset(items) for items in found}) == 1 else [] for code, found in listings.items()}
    if not any(drops.values()):
        raise ValueError("no stage with a normal material drop")
    return drops


def valid_drops(value: Any) -> dict[str, list[str]] | None:
    """An extract's `drops` as written by this module, or None."""
    if not isinstance(value, dict) or len(value) > MAX_CODES:
        return None
    for code, items in value.items():
        if not CODE_RE.fullmatch(code) or not isinstance(items, list) or len(items) > MAX_ITEMS or not all(isinstance(item, str) and ITEM_ID_RE.fullmatch(item) for item in items):
            return None
    return value


def read_extract(path: Path) -> dict[str, list[str]] | None:
    """The `drops` of a stored extract; None when it is missing or not valid."""
    try:
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
    except (OSError, ValueError):
        return None
    return valid_drops(doc.get("drops")) if isinstance(doc, dict) and doc.get("version") == 1 else None


def utc_text(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _score(drops: dict[str, list[str]], wanted: list[str]) -> tuple[int, int]:
    """Which of two tables is better: more of the wanted codes, then more codes with a drop."""
    return sum(code in drops for code in wanted), sum(1 for items in drops.values() if items)


class StageDrops:
    """The shared extract and the attempts to fetch it. `table()` may be called from any thread; `want()` and `close()`
    belong to the event loop. Off without URLs or without a shared folder."""

    def __init__(self, urls: tuple[str, ...], folder: Path | None, on_new: Callable[[], None] | None = None, retry: float = RETRY_SECONDS, timeout: float = CHILD_TIMEOUT, max_bytes: int = MAX_BYTES, clock: Callable[[], float] | None = None) -> None:
        self.urls = tuple(urls)
        self.folder = folder
        self.enabled = bool(self.urls) and folder is not None
        self.on_new = on_new
        self.retry = retry
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.clock = clock or time.time
        # Another instance holds the lock for at most its two children (one per source).
        self.lock_wait = len(self.urls) * (timeout + 5) + 10
        self._signature: tuple[int, int] | None = None
        self._table: dict[str, list[str]] = {}
        self._cache_lock = threading.Lock()
        self._task: asyncio.Task[None] | None = None
        self._blocked_until = 0.0

    def _path(self, name: str) -> Path:
        assert self.folder is not None
        return self.folder / name

    def table(self) -> dict[str, list[str]]:
        """The extract's `drops` (shared, not to be changed), read again when the file's mtime or size changes; `{}`
        while off, missing or not valid."""
        if not self.enabled:
            return {}
        path = self._path(EXTRACT_NAME)
        with self._cache_lock:
            try:
                stat = path.stat()
                signature: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                signature = None
            if signature != self._signature:
                self._table = (read_extract(path) or {}) if signature else {}
                self._signature = signature
            return self._table

    def want(self, codes: Iterable[str]) -> None:
        """Stages that the extract does not list: fetch the table in the background, unless an attempt runs or the last
        one that failed is less than `retry` ago. Never waits."""
        wanted = sorted({code for code in codes if CODE_RE.fullmatch(code)})
        if not self.enabled or not wanted or (self._task is not None and not self._task.done()) or self.clock() < self._blocked_until:
            return
        self._task = asyncio.get_running_loop().create_task(self._attempt(wanted))

    async def wait(self) -> None:
        """Until the attempt under way has ended (for the tests)."""
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def close(self) -> None:
        """Ends an attempt under way; its child is killed (DESIGN 6.4)."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _lock(self) -> int | None:
        """The shared folder's lock, taken without blocking the event loop; None when another instance keeps it longer
        than its attempt can take."""
        assert self.folder is not None
        await asyncio.to_thread(self.folder.mkdir, parents=True, exist_ok=True)
        fd = os.open(self._path(LOCK_NAME), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        deadline = time.monotonic() + self.lock_wait
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return fd
                except OSError as exc:
                    if exc.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                        raise
                if time.monotonic() > deadline:
                    os.close(fd)
                    return None
                await asyncio.sleep(0.25)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise

    async def _attempt(self, wanted: list[str]) -> None:
        try:
            fd = await self._lock()
            if fd is None:
                return  # the next request tries again
            try:
                await self._locked_attempt(wanted)
            finally:
                os.close(fd)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # the shared folder cannot be used: try again after the back-off
            self._blocked_until = self.clock() + self.retry
            log.warning("stage drops: %s", exc)

    def _read_attempt(self) -> tuple[float, bool] | None:
        try:
            with open(self._path(ATTEMPT_NAME), encoding="utf-8") as handle:
                doc = json.load(handle)
            return datetime.fromisoformat(doc["at"]).timestamp(), doc["ok"] is True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def _write_attempt(self, at: float, ok: bool) -> None:
        atomic_write_json(self._path(ATTEMPT_NAME), {"version": 1, "at": utc_text(at), "ok": ok})

    async def _locked_attempt(self, wanted: list[str]) -> None:
        before = self._signature
        old = await asyncio.to_thread(self.table)  # another instance may have fetched it while this one waited
        if all(code in old for code in wanted):
            if self._signature != before and self.on_new:
                self.on_new()
            return
        now = self.clock()
        last = await asyncio.to_thread(self._read_attempt)
        if last is not None and not last[1] and 0 <= now - last[0] < self.retry:  # a time ahead of the clock does not hold off
            self._blocked_until = last[0] + self.retry
            return
        await asyncio.to_thread(self._write_attempt, now, False)  # an attempt cut short counts as failed
        best: tuple[tuple[int, int], str, dict[str, list[str]]] | None = None
        errors: list[str] = []
        for url in self.urls:
            drops, error = await self._fetch(url)
            if drops is None:
                errors.append(f"{url}: {error}")
                continue
            score = _score(drops, wanted)
            if best is None or score > best[0]:
                best = (score, url, drops)
            if score[0] == len(wanted):
                break
        ok = best is not None and best[0][0] == len(wanted)
        written = best is not None and best[0] >= _score(old, wanted)
        if written and best is not None:
            await asyncio.to_thread(atomic_write_json, self._path(EXTRACT_NAME), {"version": 1, "checked_at": utc_text(now), "url": best[1], "drops": best[2]})
        await asyncio.to_thread(self._write_attempt, now, ok)
        if written:
            await asyncio.to_thread(self.table)
            if self.on_new:
                self.on_new()
        if ok and best is not None:
            log.info("stage drops: %d stages (%d with a drop) from %s", len(best[2]), best[0][1], best[1])
            return
        self._blocked_until = now + self.retry
        if best is not None:
            errors.append(f"not in the stage table: {', '.join(code for code in wanted if code not in best[2])}" + (f" (stored the table of {best[1]} all the same)" if written else ""))
        log.warning("stage drops: %s; next attempt after %s", "; ".join(errors), datetime.fromtimestamp(self._blocked_until).strftime("%Y-%m-%d %H:%M"))

    async def _fetch(self, url: str) -> tuple[dict[str, list[str]] | None, str]:
        """One source, read by the child process: (drops, "") or (None, why)."""
        argv = [sys.executable, "-m", "maa_webui.stagedrops", url, "--max-bytes", str(self.max_bytes), "--deadline", str(self.timeout)]
        result = await run_command(argv, self.timeout, cwd=Path(__file__).resolve().parent.parent)
        if result.timed_out:
            return None, f"timed out after {self.timeout:g} s"
        if result.error:
            return None, result.error
        if result.returncode != 0:
            lines = result.err_text().splitlines()
            return None, (lines[-1] if lines else f"exit code {result.returncode}")[:300]
        try:
            doc = json.loads(result.stdout)
        except ValueError:
            return None, "the child's output is not JSON"
        drops = valid_drops(doc.get("drops")) if isinstance(doc, dict) else None
        return (drops, "") if drops else (None, "the child's output is not an extract")


# The child process --------------------------------------------------------------------------------------------------


def download(url: str, max_bytes: int, deadline: float) -> bytearray:
    """The body of `url`, decompressed, at most `max_bytes`, within `deadline` seconds. httpx with its default
    compression and User-Agent, following redirects."""
    import httpx  # only the child needs it here

    if not url.startswith(("https://", "http://")):
        raise ValueError("not an http(s) URL")
    started = time.monotonic()
    body = bytearray()
    with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0), follow_redirects=True) as client, client.stream("GET", url) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > max_bytes:
                raise ValueError(f"larger than {max_bytes} bytes")
            if time.monotonic() - started > deadline:
                raise TimeoutError(f"not done after {deadline:g} s")
    return body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m maa_webui.stagedrops", description="Print the normal stage drops of a stage_table.json as JSON.")
    parser.add_argument("url")
    parser.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    parser.add_argument("--deadline", type=float, default=CHILD_TIMEOUT)
    args = parser.parse_args(argv)
    with contextlib.suppress(ImportError, ValueError, OSError):
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (CHILD_MEMORY, resource.getrlimit(resource.RLIMIT_AS)[1]))
    try:
        body = download(args.url, args.max_bytes, args.deadline)
        drops = extract_drops(json.loads(body))
    except Exception as exc:  # anything the source sends: one line for the server log
        print(f"{type(exc).__name__}: {(str(exc).splitlines() or [''])[0]}"[:300], file=sys.stderr)
        return 1
    del body
    sys.stdout.write(json.dumps({"drops": drops}, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

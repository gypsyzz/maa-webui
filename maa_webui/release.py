"""The web UI's own releases (DESIGN 13): whether GitHub has a newer one, asked anonymously at
`.../repos/<owner>/<name>/releases/latest`. The answer is kept in a small file in the folder that every instance of the
user shares, so the instances together ask at most once per interval, and each of them shows the label from it, also
one without automatic updates. Only tags `vX.Y.Z` of releases that are neither drafts nor pre-releases are offered;
their notes are plain text for the page."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from . import __version__
from .util import atomic_write_json

log = logging.getLogger("maa_webui.release")

RESULT_NAME = "webui_release.json"
LOCK_NAME = "webui_release.lock"
# The update's own files (written by maa_webui/upgrade.py, read by every instance).
PROGRESS_NAME = "webui_update.json"
UPDATE_LOG_NAME = "webui_update.log"

VERSION_RE = re.compile(r"v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})")
MAX_BODY = 1024 * 1024
MAX_NOTES = 20000
TIMEOUT = httpx.Timeout(20.0, connect=10.0)
LOCK_WAIT = 45.0  # another instance's check takes at most TIMEOUT; then this one gives up for now


def parse_version(text: Any) -> tuple[int, int, int] | None:
    """`0.3.0` or `v0.3.0` as numbers; anything else is no version."""
    match = VERSION_RE.fullmatch(text) if isinstance(text, str) else None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))) if match else None


def is_newer(candidate: Any, installed: str = __version__) -> bool:
    new, old = parse_version(candidate), parse_version(installed)
    return new is not None and old is not None and new > old


def _iso(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(UTC).isoformat(timespec="seconds") if parsed.tzinfo else None


def release_from(doc: Any, repo: str) -> tuple[dict[str, Any] | None, str | None]:
    """The release GitHub named latest, as the page gets it, or (None, why it is not offered; None when a draft or a
    pre-release, which `latest` leaves out anyway)."""
    if not isinstance(doc, dict):
        return None, "the answer is not a release"
    if doc.get("draft") is not False or doc.get("prerelease") is not False:
        return None, None if doc.get("draft") is True or doc.get("prerelease") is True else "the answer is not a release"
    tag = doc.get("tag_name")
    version = parse_version(tag)
    if version is None:
        return None, f"the latest release's tag is not a version vX.Y.Z: {str(tag)[:40]!r}"
    notes = doc.get("body") if isinstance(doc.get("body"), str) else ""
    url = doc.get("html_url") if isinstance(doc.get("html_url"), str) else ""
    if not url.lower().startswith(f"https://github.com/{repo.lower()}/releases/") or any(char.isspace() for char in url):
        url = ""
    return {"version": "{}.{}.{}".format(*version), "tag": tag, "published_at": _iso(doc.get("published_at")), "notes": notes[:MAX_NOTES].replace("\r\n", "\n"), "url": url}, None


def valid_result(doc: Any) -> dict[str, Any] | None:
    """A result file as this module writes it, or None."""
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("ok"), bool) or _iso(doc.get("checked_at")) is None:
        return None
    release = doc.get("release")
    if release is not None:
        if not isinstance(release, dict) or parse_version(release.get("tag")) is None or parse_version(release.get("version")) is None:
            return None
        if not all(isinstance(release.get(key), str) for key in ("notes", "url")):
            return None
    if doc.get("error") is not None and not (isinstance(doc.get("error"), dict) and isinstance(doc["error"].get("code"), str) and isinstance(doc["error"].get("text"), str)):
        return None
    if doc.get("etag") is not None and not isinstance(doc.get("etag"), str):
        return None
    return doc


def read_result(path: Path) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as handle:
            return valid_result(json.load(handle))
    except (OSError, ValueError):
        return None


def _rate_limited(response: httpx.Response) -> bool:
    return response.status_code in (403, 429) and (response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers)


class ReleaseCheck:
    """The shared result and the checks. `result()` and `poll()` may run in a worker thread; `check()` belongs to the
    event loop. Off without a release URL or a shared folder."""

    def __init__(self, url: str, repo: str, folder: Path | None, installed: str = __version__, timeout: httpx.Timeout = TIMEOUT, lock_wait: float = LOCK_WAIT, clock: Callable[[], float] | None = None) -> None:
        self.url = url
        self.repo = repo
        self.folder = folder
        self.enabled = bool(url and repo) and folder is not None
        self.installed = installed
        self.timeout = timeout
        self.lock_wait = lock_wait
        self.clock = clock or time.time
        self._cache_lock = threading.Lock()
        self._signature: tuple[int, int] | None = None
        self._result: dict[str, Any] | None = None
        self._told: str | None = None  # the newer version the pages were last told of

    def path(self, name: str) -> Path:
        assert self.folder is not None
        return self.folder / name

    def result(self) -> dict[str, Any] | None:
        """The shared result, read again when the file's mtime or size changes; None while off, missing or not valid."""
        if not self.enabled:
            return None
        path = self.path(RESULT_NAME)
        with self._cache_lock:
            try:
                stat = path.stat()
                signature: tuple[int, int] | None = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                signature = None
            if signature != self._signature:
                self._result = read_result(path) if signature else None
                self._signature = signature
            return self._result

    def newer(self) -> str | None:
        """The version of the latest release when it is newer than this one: what the label in the top row says."""
        release = (self.result() or {}).get("release")
        return release["version"] if release and is_newer(release["version"], self.installed) else None

    def poll(self) -> bool:
        """Whether the label in the top row has changed since the last look: for the scheduler's tick, so a result written
        by another instance is noticed without a restart, and after a check of this instance's own."""
        newer = self.newer()
        if newer == self._told:
            return False
        self._told = newer
        return True

    def _age(self, result: dict[str, Any] | None) -> float | None:
        checked = _iso(result.get("checked_at")) if result else None
        if checked is None:
            return None
        age = self.clock() - datetime.fromisoformat(checked).timestamp()
        return age if age >= 0 else None  # a time ahead of the clock does not hold off

    async def _lock(self) -> int | None:
        """The shared folder's lock, polled so the event loop never blocks; None when another instance keeps it longer than a check takes."""
        assert self.folder is not None
        await asyncio.to_thread(self.folder.mkdir, parents=True, exist_ok=True)
        fd = os.open(self.path(LOCK_NAME), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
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

    async def check(self, max_age: float | None = None) -> dict[str, Any] | None:
        """Ask GitHub, unless an instance has asked less than `max_age` seconds ago (None: ask whatever the age, 检查更新).
        Returns the shared result. A failure is kept in the result and one line in the server log, nothing else."""
        if not self.enabled:
            return None
        try:
            fd = await self._lock()
        except OSError as exc:
            log.warning("web UI release check: the shared folder cannot be used: %s", exc)
            return self.result()
        if fd is None:
            return self.result()
        try:
            current = await asyncio.to_thread(read_result, self.path(RESULT_NAME))
            age = self._age(current)
            if max_age is not None and age is not None and age < max_age:
                return await asyncio.to_thread(self.result)
            doc = await self._ask(current)
            await asyncio.to_thread(atomic_write_json, self.path(RESULT_NAME), doc)
            return await asyncio.to_thread(self.result)
        finally:
            os.close(fd)

    async def _ask(self, current: dict[str, Any] | None) -> dict[str, Any]:
        now = datetime.fromtimestamp(self.clock(), UTC).isoformat(timespec="seconds")
        kept = current.get("release") if current else None
        etag = current.get("etag") if current and current.get("ok") else None
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": f"maa-webui/{self.installed}"}
        if etag:
            headers["If-None-Match"] = etag

        def failed(code: str, text: str) -> dict[str, Any]:
            log.warning("web UI release check failed: %s", text)
            return {"version": 1, "checked_at": now, "ok": False, "error": {"code": code, "text": text[:300]}, "etag": current.get("etag") if current else None, "release": kept}

        try:
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client, client.stream("GET", self.url, headers=headers) as response:
                body = bytearray()
                if response.status_code == 200:
                    async for chunk in response.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BODY:
                            return failed("invalid", f"the answer is larger than {MAX_BODY} bytes")
        except httpx.TimeoutException:
            return failed("network", "GitHub did not answer in time")
        except httpx.HTTPError as exc:
            return failed("network", f"cannot reach GitHub ({type(exc).__name__})")
        if response.status_code == 304 and etag:
            log.info("web UI release check: unchanged, latest %s", kept["version"] if kept else "none")
            return {"version": 1, "checked_at": now, "ok": True, "error": None, "etag": etag, "release": kept}
        if response.status_code == 404:
            log.info("web UI release check: %s has no release", self.repo)
            return {"version": 1, "checked_at": now, "ok": True, "error": None, "etag": None, "release": None}
        if _rate_limited(response):
            return failed("rate_limited", f"GitHub's limit for requests without login is used up (HTTP {response.status_code})")
        if response.status_code != 200:
            return failed("http", f"GitHub answered HTTP {response.status_code}")
        try:
            release, why = release_from(json.loads(body), self.repo)
        except (ValueError, UnicodeDecodeError):
            return failed("invalid", "GitHub's answer is not JSON")
        if why is not None:
            return failed("invalid", why)
        new_etag = response.headers.get("etag")
        log.info("web UI release check: latest %s", release["version"] if release else "none (a draft or a pre-release)")
        return {"version": 1, "checked_at": now, "ok": True, "error": None, "etag": new_etag if isinstance(new_etag, str) and len(new_etag) <= 200 else None, "release": release}

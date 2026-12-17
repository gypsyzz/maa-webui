"""Updating the web UI itself to a release (DESIGN 13), the server's part: whether this checkout can be updated from the
page, the refusals, and starting `python -m maa_webui.upgrade` as the transient user unit maa-webui-update, which
outlives the restart of the services it restarts. Shared with upgrade.py: git's environment, the origin rule and the
unit files as the install scripts write them."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from .installlock import InstallBusy, InstallLock
from .instances import InstanceList, StatusBoard
from .release import PROGRESS_NAME, UPDATE_LOG_NAME, ReleaseCheck, parse_version
from .settings import SERVICE_UNIT_RE, Settings, resolve_executable
from .util import ApiError, CommandResult, atomic_write_json, now_iso, read_json, run_command

log = logging.getLogger("maa_webui.selfupdate")

UNIT = "maa-webui-update"
STEPS = ("fetch", "verify", "merge", "requirements", "check", "units", "restart", "wait")
TIMER_MARGIN = timedelta(minutes=10)  # no update when a timer of any instance is due this soon
STALE_START = 120.0  # seconds a started update may take to write its process id
MAX_LOG = 256 * 1024
# The unit files the install scripts write, from these templates (scripts/install.sh, add-instance.sh, install-gateway.sh).
UNIT_TEMPLATES = {"maa-webui.service": "maa-webui.service.template", "maa-webui@.service": "maa-webui@.service.template", "maa-webui-gateway.service": "maa-webui-gateway.service.template"}
UNIT_PATTERNS = ("maa-webui.service", "maa-webui@*.service", "maa-webui-gateway.service")
_VERSION_LINE_RE = re.compile(r"""^__version__\s*=\s*["']([^"'\n]+)["']""", re.MULTILINE)
_NAME = r"([A-Za-z0-9_.-]+?)"
_ORIGIN_RES = (
    re.compile(rf"https://github\.com/{_NAME}/{_NAME}(?:\.git)?/?", re.IGNORECASE),
    re.compile(rf"git@github\.com:{_NAME}/{_NAME}(?:\.git)?/?", re.IGNORECASE),
    re.compile(rf"ssh://git@github\.com(?::22)?/{_NAME}/{_NAME}(?:\.git)?/?", re.IGNORECASE),
)


def origin_matches(url: str, repo: str) -> bool:
    """`origin` is the release repository on github.com, in its https or ssh form."""
    for pattern in _ORIGIN_RES:
        match = pattern.fullmatch(url.strip())
        if match:
            return f"{match.group(1)}/{match.group(2)}".lower() == repo.lower()
    return False


def version_in(source: str) -> str | None:
    """`__version__` of a `maa_webui/__init__.py`."""
    match = _VERSION_LINE_RE.search(source)
    return match.group(1) if match else None


def git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """git never asks on a terminal (there is none), answers in English, and works on the checkout it is pointed at."""
    env = {key: value for key, value in (os.environ if base is None else base).items() if key not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    env.update({"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    return env


def render_unit(template: str, root: Path) -> str:
    """A unit file as the install scripts write it: `@ROOT@` replaced (sed with common.sh's unit_escape, which leaves the
    path with `%` doubled for systemd)."""
    return template.replace("@ROOT@", str(root).replace("%", "%%"))


def unit_dir(env: Mapping[str, str] | None = None) -> Path:
    """Where the install scripts put the user units: `${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user`."""
    env = os.environ if env is None else env
    return Path(env.get("XDG_CONFIG_HOME") or Path(env.get("HOME") or Path.home()) / ".config") / "systemd" / "user"


def pid_alive(pid: Any) -> bool:
    """A process of upgrade.py that still runs."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        return b"maa_webui.upgrade" in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False


def read_progress(path: Path, clock: Callable[[], float] = time.time) -> dict[str, Any] | None:
    """The last update's progress or result, as upgrade.py writes it. One that says it runs but whose process is gone
    (or never wrote its id) counts as interrupted."""
    try:
        doc = read_json(path)
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("version") != 1 or doc.get("status") not in ("running", "done", "failed"):
        return None
    if doc["status"] == "running" and not pid_alive(doc.get("pid")):
        try:
            started = datetime.fromisoformat(doc.get("started_at") or "").timestamp()
        except (TypeError, ValueError):
            started = 0.0
        if doc.get("pid") is not None or clock() - started > STALE_START:
            doc = {**doc, "status": "failed", "reason": doc.get("reason") or "the update ended without a result (its process is gone)", "interrupted": True}
    return doc


async def run_git(settings: Settings, *args: str, timeout: float = 30.0) -> CommandResult:
    """The server only looks: no optional locks (`git status` would refresh the index), so it never gets in the way of
    an update's own git commands."""
    return await run_command([settings.git_bin, "-C", str(settings.repo_dir), *args], timeout, env={**git_env(), "GIT_OPTIONAL_LOCKS": "0"})


class SelfUpdate:
    def __init__(self, settings: Settings, release: ReleaseCheck, install_lock: InstallLock, log_line: Callable[..., Any]) -> None:
        self.settings = settings
        self.release = release
        self.install_lock = install_lock
        self.log_line = log_line
        self.instances = InstanceList(settings.repo_dir, settings.repo_dir / "scripts" / "common.sh")
        self.board = StatusBoard(timeout=1.5, ttl=0.0)
        self._starting = asyncio.Lock()

    # What the page shows ---------------------------------------------------------------------------------------------

    def progress(self) -> dict[str, Any] | None:
        return read_progress(self.release.path(PROGRESS_NAME)) if self.release.folder is not None else None

    def running(self) -> bool:
        progress = self.progress()
        return progress is not None and progress["status"] == "running"

    def log_text(self) -> str:
        if self.release.folder is None:
            return ""
        try:
            with open(self.release.path(UPDATE_LOG_NAME), "rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - MAX_LOG))
                return handle.read().decode("utf-8", "replace")
        except OSError:
            return ""

    async def info(self) -> dict[str, Any]:
        """GET /api/webui: this version, the shared check's result, whether the latest release can be installed from the
        page (and if not, why and what to do instead), and the last update."""
        result = await asyncio.to_thread(self.release.result) or {}
        release = result.get("release")
        newer = self.release.newer()
        update = await asyncio.to_thread(self.progress)
        # While an update runs the checkout is changing under it: nothing to decide then.
        running = update is not None and update["status"] == "running"
        info: dict[str, Any] = {
            "version": self.release.installed,
            "enabled": self.release.enabled,
            "release": release,
            "newer": newer,
            "checked_at": result.get("checked_at"),
            "error": None if result.get("ok", True) else result.get("error"),
            "eligible": await self.eligibility(release["tag"], release["version"]) if newer and release and not running else None,
            "update": update,
        }
        return info

    async def eligibility(self, tag: str, version: str) -> dict[str, Any]:
        """Whether the page may install this release: a Git checkout whose origin is the release repository on github.com,
        no changes to tracked files, the web UI running as its systemd user units, and, when the tag is known here
        already, HEAD an ancestor of it with the same __version__ (upgrade.py checks both again after fetching it)."""
        manual = [f"git fetch --no-tags origin tag {tag}", f"git merge --ff-only {tag}", ".venv/bin/python -m pip install -r requirements.txt"]

        def blocked(reason: str, commands: list[str] | None = None, **values: Any) -> dict[str, Any]:
            return {"ok": False, "reason": reason, "commands": commands or [], **values}

        if resolve_executable(self.settings.git_bin) is None:
            return blocked("no_git")
        top = await run_git(self.settings, "rev-parse", "--show-toplevel")
        if not top.ok or Path(top.text()).resolve() != self.settings.repo_dir.resolve():
            return blocked("not_git")
        origin = await run_git(self.settings, "config", "--get", "remote.origin.url")
        if not origin.ok or not origin_matches(origin.text(), self.settings.release_repo):
            return blocked("origin", repo=self.settings.release_repo)
        if not await self.service_ok():
            return blocked("not_service", manual)
        status = await run_git(self.settings, "status", "--porcelain", "--untracked-files=no")
        if not status.ok:
            return blocked("not_git")
        if status.text():
            return blocked("dirty", ["git status", "git stash"], count=len(status.text().splitlines()))
        known = await run_git(self.settings, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
        if known.ok and known.text():
            ancestor = await run_git(self.settings, "merge-base", "--is-ancestor", "HEAD", known.text())
            if ancestor.returncode == 1:
                return blocked("unreleased", [f"git log --oneline {tag}..HEAD"], tag=tag)
            shown = await run_git(self.settings, "show", f"{known.text()}:maa_webui/__init__.py")
            found = version_in(shown.text()) if shown.ok else None
            if found != version:
                return blocked("mismatch", tag=tag, found=found or "")
        return {"ok": True, "reason": "", "commands": [], "tag_known": known.ok and bool(known.text())}

    async def service_ok(self) -> bool:
        """This process runs as one of the web UI's user units of this checkout, and systemd-run is there."""
        unit = self.settings.service_unit
        systemd_run = resolve_executable(self.settings.systemd_run_bin)
        if not SERVICE_UNIT_RE.fullmatch(unit or "") or systemd_run is None:
            return False
        shown = await run_command([str(systemd_run.parent / "systemctl"), "--user", "show", "-p", "WorkingDirectory", "--value", unit], self.settings.command_timeout)
        return shown.ok and bool(shown.text()) and Path(shown.text()).resolve() == self.settings.repo_dir.resolve()

    # Starting it -----------------------------------------------------------------------------------------------------

    async def _timers_due(self, own_next: str | None, runner_idle: bool) -> None:
        """409 while any instance runs something, or when a timer of any instance is due within the next 10 minutes."""
        now = datetime.now().astimezone()
        if not runner_idle:
            raise ApiError(409, "a run is active in this instance; update the web UI when it has ended")
        due = [("", own_next)]
        others = [instance for instance in await asyncio.to_thread(self.instances.all) if instance.port != self.settings.port]
        if others:
            async with httpx.AsyncClient(follow_redirects=False) as client:
                states = await self.board.statuses(client, others)
            for instance, state in zip(others, states, strict=True):
                who = instance.name or instance.slug
                if state["state"] not in ("idle", "offline"):
                    raise ApiError(409, f"instance {who} is running a task; update the web UI when it has ended")
                due.append((who, state["next_timer"]))
        for who, when in due:
            if not when:
                continue
            at = datetime.fromisoformat(when)
            if now - timedelta(minutes=1) <= at <= now + TIMER_MARGIN:
                where = f" of instance {who}" if who else ""
                raise ApiError(409, f"the timer{where} at {at:%H:%M} is due within 10 minutes; update the web UI after its run has started and ended")

    async def start(self, version: Any, own_next_timer: str | None, runner_idle: bool) -> dict[str, Any]:
        """POST /api/webui/update: install the latest release, `version` being the one the page showed."""
        if not isinstance(version, str) or parse_version(version) is None:
            raise ApiError(400, "version must be the version to install, X.Y.Z", "version")
        if self._starting.locked():
            raise ApiError(409, "the web UI update is being started already")
        async with self._starting:
            result = await asyncio.to_thread(self.release.result) or {}
            release = result.get("release")
            if not release or self.release.newer() is None:
                raise ApiError(409, "there is no newer release of the web UI; check again")
            if release["version"] != version:
                raise ApiError(409, f"the latest release is {release['version']} now, not {version}; look at it and start again", "version")
            if self.running():
                raise ApiError(409, "the web UI is being updated already")
            eligible = await self.eligibility(release["tag"], release["version"])
            if not eligible["ok"]:
                raise ApiError(409, f"this checkout cannot be updated from the page ({eligible['reason']})", code=eligible["reason"])
            await self._timers_due(own_next_timer, runner_idle)
            try:
                self.install_lock.acquire(exclusive=True).release()
            except InstallBusy:
                raise ApiError(409, "another maa-webui instance is running maa or updating the MAA installation; update the web UI when it has ended") from None
            return await self._launch(release)

    async def _launch(self, release: dict[str, Any]) -> dict[str, Any]:
        systemd_run = resolve_executable(self.settings.systemd_run_bin)
        git = resolve_executable(self.settings.git_bin)
        assert systemd_run is not None and git is not None and self.release.folder is not None
        root = self.settings.repo_dir.resolve()
        progress = {"version": 1, "status": "running", "from": self.release.installed, "to": release["version"], "tag": release["tag"], "started_at": now_iso(), "finished_at": None, "pid": None, "step": "", "steps": [{"name": name, "state": "pending"} for name in STEPS], "reason": None, "rolled_back": False, "rollback_problems": []}
        await asyncio.to_thread(self._begin, progress)
        argv = [
            str(systemd_run), "--user", "--collect", f"--unit={UNIT}", f"--description=maa-webui update to {release['version']}", f"--working-directory={root}",
            sys.executable, "-m", "maa_webui.upgrade",
            "--root", str(root), "--tag", release["tag"], "--version", release["version"], "--from-version", self.release.installed,
            "--shared", str(self.release.folder), "--lock", str(self.install_lock.path()), "--git", str(git), "--systemctl", str(systemd_run.parent / "systemctl"), "--python", sys.executable,
        ]  # fmt: skip
        result = await run_command(argv, self.settings.command_timeout)
        if not result.ok:
            lines = (result.err_text() or result.text()).splitlines()
            reason = f"systemd-run failed: {(lines[-1] if lines else result.error or f'exit code {result.returncode}')[:200]}"
            await asyncio.to_thread(self._end_unstarted, progress, reason)
            raise ApiError(500, f"cannot start the web UI update: {reason}")
        self.log_line(f"web UI: updating to {release['version']} ({UNIT}); the web UI's services restart when it is in place")
        log.info("web UI update to %s started as %s", release["version"], UNIT)
        return await asyncio.to_thread(self.progress) or progress

    def _begin(self, progress: dict[str, Any]) -> None:
        atomic_write_json(self.release.path(PROGRESS_NAME), progress)
        with open(self.release.path(UPDATE_LOG_NAME), "w", encoding="utf-8") as handle:
            handle.write(f"{now_iso()} update from {progress['from']} to {progress['to']} ({progress['tag']}) asked for on the page\n")

    def _end_unstarted(self, progress: dict[str, Any], reason: str) -> None:
        atomic_write_json(self.release.path(PROGRESS_NAME), {**progress, "status": "failed", "finished_at": now_iso(), "reason": reason})
        with contextlib.suppress(OSError), open(self.release.path(UPDATE_LOG_NAME), "a", encoding="utf-8") as handle:
            handle.write(f"{now_iso()} {reason}\n")

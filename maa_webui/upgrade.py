"""Updates the web UI's checkout to one release (DESIGN 13). The server starts it as the transient user unit
maa-webui-update (`python -m maa_webui.upgrade ...`), so it outlives the restart of the services it restarts. It holds
the MAA installation lock exclusively the whole time, so that no instance starts a run meanwhile.

Steps: fetch exactly the release's tag from `origin`; check that it is a fast-forward of HEAD and that its __version__
is the release's; `git merge --ff-only`; install requirements.txt when it changed; start the new code in a separate
process; rewrite the installed unit files when their templates changed; restart the units of this checkout that were
active and wait until each answers with the new version. When a step fails, everything goes back: the old commit
(`git reset --keep`), the old requirements, the old unit files and the old code running again; the reason is kept.
Progress and result go to a file in the shared folder, the commands' output to the log beside it. Settings, task
lists, logs and the instances' folders are untracked and never touched.

Every module this uses is imported here, before the checkout changes; the new code only ever runs in other processes."""

from __future__ import annotations

import argparse
import errno
import fcntl
import fnmatch
import os
import subprocess
import sys
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from .instances import InstanceList, instance_url
from .release import PROGRESS_NAME, UPDATE_LOG_NAME
from .selfupdate import STEPS, UNIT_PATTERNS, UNIT_TEMPLATES, git_env, render_unit, unit_dir, version_in
from .util import atomic_write_bytes, atomic_write_json, read_json

# Imports the new code as the services would (the app, the gateway, this updater) and prints its version.
START_CHECK = "import sys; sys.path.insert(0, sys.argv[1]); import maa_webui, maa_webui.__main__, maa_webui.gateway, maa_webui.upgrade; print(maa_webui.__version__)"
GATEWAY_UNIT = "maa-webui-gateway.service"
# The gateway's own address, as scripts/run-gateway.sh loads it.
_GATEWAY_READ = 'if [ -f "$1/gateway.env" ]; then set -a; . "$1/gateway.env" >/dev/null; set +a; fi; printf "%s\\0%s\\0" "${MAA_WEBUI_GATEWAY_HOST:-127.0.0.1}" "${MAA_WEBUI_GATEWAY_PORT:-3000}"'
CRASHES = 2  # automatic restarts by systemd after which a unit counts as not starting, so nobody waits the whole time for it
PIP_INSTALL = ("-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", "requirements.txt")


class Failed(Exception):
    """A step failed; the message is the reason the page shows."""


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Upgrade:
    def __init__(self, args: argparse.Namespace) -> None:
        self.root = Path(args.root).resolve()
        self.tag = args.tag
        self.version = args.version
        self.from_version = args.from_version
        self.shared = Path(args.shared)
        self.lock_path = Path(args.lock)
        self.git = args.git
        self.systemctl = args.systemctl
        self.python = args.python
        self.unit_dir = Path(args.unit_dir) if args.unit_dir else unit_dir()
        self.wait_seconds = args.wait
        self.progress_path = self.shared / PROGRESS_NAME
        try:
            doc = read_json(self.progress_path)
        except (OSError, ValueError):
            doc = None
        fresh = {"version": 1, "status": "running", "from": self.from_version, "to": self.version, "tag": self.tag, "started_at": now_iso(), "finished_at": None, "pid": None, "step": "", "steps": [{"name": name, "state": "pending"} for name in STEPS], "reason": None, "rolled_back": False, "rollback_problems": []}
        # The server wrote the first progress before starting this; anything else is started afresh.
        self.doc = doc if isinstance(doc, dict) and doc.get("to") == self.version and doc.get("status") == "running" and isinstance(doc.get("steps"), list) else fresh
        self.log_handle = open(self.shared / UPDATE_LOG_NAME, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        self.old_head = ""
        self.merged = False
        self.requirements_installed = False
        self.rewritten: dict[Path, tuple[bytes, int]] = {}
        self.units: list[str] = []
        self.restarted = False

    # Progress and log ------------------------------------------------------------------------------------------------

    def log(self, text: str) -> None:
        for line in text.rstrip("\n").splitlines() or [""]:
            self.log_handle.write(f"{now_iso()} {line}\n")

    def save(self, **changes: Any) -> None:
        self.doc.update(changes)
        atomic_write_json(self.progress_path, self.doc)

    def step(self, name: str, state: str) -> None:
        for entry in self.doc["steps"]:
            if entry.get("name") == name:
                entry["state"] = state
        self.save(step=name if state == "running" else self.doc.get("step", ""))
        if state == "running":
            self.log(f"-- {name}")

    def run_command(self, argv: Sequence[str], timeout: float, env: dict[str, str] | None = None, quiet: bool = False) -> subprocess.CompletedProcess[str]:
        """A command in the checkout, its output in the log; never through a shell."""
        if not quiet:
            self.log("$ " + " ".join(argv))
        try:
            done = subprocess.run(list(argv), cwd=self.root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=timeout, check=False, start_new_session=True)
        except subprocess.TimeoutExpired:
            self.log(f"{Path(argv[0]).name} did not end within {timeout:g} s")
            return subprocess.CompletedProcess(list(argv), 124, f"timed out after {timeout:g} s")
        except OSError as exc:
            self.log(f"cannot run {argv[0]}: {exc.strerror or exc}")
            return subprocess.CompletedProcess(list(argv), 127, f"cannot run {argv[0]}")
        if done.stdout.strip() and not quiet:
            self.log(done.stdout)
        return done

    def git_run(self, *args: str, timeout: float = 60.0, quiet: bool = False) -> subprocess.CompletedProcess[str]:
        return self.run_command([self.git, *args], timeout, env=git_env(), quiet=quiet)

    @staticmethod
    def last_line(done: subprocess.CompletedProcess[str]) -> str:
        lines = [line.strip() for line in (done.stdout or "").splitlines() if line.strip()]
        return (lines[-1] if lines else f"exit code {done.returncode}")[:200]

    # Units -----------------------------------------------------------------------------------------------------------

    def systemctl_run(self, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
        return self.run_command([self.systemctl, "--user", *args], timeout)

    def active_units(self) -> list[str]:
        """The web UI's units of this checkout that run now: the main instance, the extra ones, the gateway."""
        listed = self.run_command([self.systemctl, "--user", "list-units", "--type=service", "--state=active", "--plain", "--no-legend", "--no-pager", *UNIT_PATTERNS], 30, quiet=True)
        units = []
        for line in listed.stdout.splitlines() if listed.returncode == 0 else []:
            name = line.split(maxsplit=1)[0] if line.strip() else ""
            if not any(fnmatch.fnmatchcase(name, pattern) for pattern in UNIT_PATTERNS):
                continue
            shown = self.run_command([self.systemctl, "--user", "show", "-p", "WorkingDirectory", "--value", name], 30, quiet=True)
            if shown.returncode == 0 and shown.stdout.strip() and Path(shown.stdout.strip()).resolve() == self.root:
                units.append(name)
        return units

    def address(self, unit: str) -> tuple[str, str, str] | None:
        """(URL, Host value, the key that holds the version) of a unit, from its settings as its run script loads them:
        an instance's /api/state, the gateway's /api/version."""
        if unit == GATEWAY_UNIT:
            try:
                done = subprocess.run(["bash", "-c", _GATEWAY_READ, "bash", str(self.root)], cwd=self.root, capture_output=True, timeout=10, check=False)
                host, port, _ = done.stdout.decode("utf-8", "replace").split("\0")
                url, value = instance_url(host, int(port), "/api/version")
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return None
            return url, value, "version"
        name = unit.removeprefix("maa-webui").removesuffix(".service").removeprefix("@")
        found = InstanceList(self.root, self.root / "scripts" / "common.sh").address(name)
        if found is None:
            return None
        url, value = instance_url(found[0], found[1], "/api/state")
        return url, value, "version"

    @staticmethod
    def answers(address: tuple[str, str, str], client: httpx.Client) -> str | None:
        url, host, key = address
        try:
            response = client.get(url, headers={"Host": host, "Accept": "application/json"}, timeout=2.0)
            doc = response.json() if response.status_code == 200 and len(response.content) < 65536 else None
        except (httpx.HTTPError, ValueError):
            return None
        return doc.get(key) if isinstance(doc, dict) and isinstance(doc.get(key), str) else None

    def crashing(self, unit: str) -> bool:
        """A unit that systemd has given up on, or has started again and again since the restart (which set NRestarts to 0)."""
        shown = self.run_command([self.systemctl, "--user", "show", "-p", "ActiveState", "-p", "NRestarts", unit], 10, quiet=True)
        values = dict(line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line) if shown.returncode == 0 else {}
        restarts = values.get("NRestarts", "")
        return values.get("ActiveState") == "failed" or (restarts.isdecimal() and int(restarts) >= CRASHES)

    def wait_for(self, version: str) -> list[str]:
        """Until every restarted unit answers with `version`; returns those that did not within the wait, or at once when
        one of them keeps crashing."""
        addresses = {unit: self.address(unit) for unit in self.units}
        pending = set(self.units)
        deadline = time.monotonic() + self.wait_seconds
        look = time.monotonic() + 2.0
        with httpx.Client(follow_redirects=False) as client:
            while pending and time.monotonic() < deadline:
                for unit in sorted(pending):
                    address = addresses[unit]
                    if address is None:
                        # Its address cannot be read: active is all that can be told.
                        if self.run_command([self.systemctl, "--user", "is-active", unit], 10, quiet=True).stdout.strip() == "active":
                            self.log(f"{unit}: active (its address cannot be read, so its version is not asked)")
                            pending.discard(unit)
                    elif self.answers(address, client) == version:
                        self.log(f"{unit}: answers with {version}")
                        pending.discard(unit)
                if pending and time.monotonic() >= look:
                    look = time.monotonic() + 2.0
                    crashed = [unit for unit in sorted(pending) if self.crashing(unit)]
                    if crashed:
                        self.log(f"{', '.join(crashed)}: keeps crashing")
                        return crashed
                if pending:
                    time.sleep(0.5)
        return sorted(pending)

    # The steps -------------------------------------------------------------------------------------------------------

    def take_lock(self) -> int | None:
        try:
            fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        except OSError:
            return None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                return None
            raise
        return fd

    def run(self) -> int:
        try:
            self.save(pid=os.getpid(), status="running")
            self.log(f"updating from {self.from_version} to {self.version} ({self.tag}), process {os.getpid()}")
            lock = self.take_lock()
            if lock is None:
                return self.finish_failed("a run or an update of another instance began in the meantime; nothing was changed")
            try:
                return self.locked()
            finally:
                os.close(lock)
        finally:
            self.log_handle.close()

    def locked(self) -> int:
        self.units = self.active_units()
        self.log(f"active units of this checkout: {', '.join(self.units) or 'none'}")
        if not self.units:
            # The page that asked runs in one of them: without any, the new code would never be started.
            return self.finish_failed("no unit of the web UI of this checkout is running; nothing was changed")
        head = self.git_run("rev-parse", "HEAD", quiet=True)
        if head.returncode != 0:
            return self.finish_failed(f"not a Git checkout: {self.last_line(head)}; nothing was changed")
        self.old_head = head.stdout.strip()
        try:
            self.steps()
        except Failed as exc:
            return self.go_back(str(exc))
        except Exception as exc:  # anything unforeseen goes back too
            return self.go_back(f"unexpected error: {type(exc).__name__}: {exc}")
        self.save(status="done", finished_at=now_iso(), step="", reason=None)
        self.log(f"updated to {self.version}")
        return 0

    def steps(self) -> None:
        self.step("fetch", "running")
        fetched = self.git_run("fetch", "--no-tags", "origin", f"+refs/tags/{self.tag}:refs/tags/{self.tag}", timeout=180)
        if fetched.returncode != 0:
            raise Failed(f"cannot fetch {self.tag} from origin: {self.last_line(fetched)}")
        self.step("fetch", "done")

        self.step("verify", "running")
        commit = self.git_run("rev-parse", "--verify", "--quiet", f"refs/tags/{self.tag}^{{commit}}", quiet=True)
        if commit.returncode != 0:
            raise Failed(f"{self.tag} is not a commit")
        sha = commit.stdout.strip()
        dirty = self.git_run("status", "--porcelain", "--untracked-files=no", quiet=True)
        if dirty.returncode != 0 or dirty.stdout.strip():
            raise Failed("tracked files have local changes; commit or undo them first")
        ancestor = self.git_run("merge-base", "--is-ancestor", "HEAD", sha, quiet=True)
        if ancestor.returncode == 1:
            raise Failed(f"HEAD has commits that are not in {self.tag}, so it is not a fast-forward")
        if ancestor.returncode != 0:
            raise Failed(f"cannot compare HEAD with {self.tag}: {self.last_line(ancestor)}")
        shown = self.git_run("show", f"{sha}:maa_webui/__init__.py", quiet=True)
        found = version_in(shown.stdout) if shown.returncode == 0 else None
        if found != self.version:
            raise Failed(f"{self.tag} says it is version {found or '(none)'}, not {self.version}")
        self.step("verify", "done")

        self.step("merge", "running")
        # The commit, not the tag: merging an annotated tag would always want a merge commit.
        merged = self.git_run("merge", "--ff-only", sha, timeout=120)
        if merged.returncode != 0:
            raise Failed(f"git merge --ff-only failed: {self.last_line(merged)}")
        self.merged = True
        self.step("merge", "done")

        self.step("requirements", "running")
        changed = self.git_run("diff", "--quiet", self.old_head, sha, "--", "requirements.txt", quiet=True)
        if changed.returncode == 1:
            self.requirements_installed = True
            installed = self.run_command([self.python, *PIP_INSTALL], 900)
            if installed.returncode != 0:
                raise Failed(f"installing requirements.txt failed: {self.last_line(installed)}")
            self.step("requirements", "done")
        else:
            self.log("requirements.txt has not changed")
            self.step("requirements", "skipped")

        self.step("check", "running")
        checked = self.run_command([self.python, "-I", "-c", START_CHECK, str(self.root)], 120)
        said = checked.stdout.strip().splitlines()[-1:] if checked.returncode == 0 else []
        if said != [self.version]:
            raise Failed(f"the new version does not start: {self.last_line(checked)}")
        self.step("check", "done")

        self.step("units", "running")
        if self.rewrite_units():
            reloaded = self.systemctl_run("daemon-reload")
            if reloaded.returncode != 0:
                raise Failed(f"systemctl --user daemon-reload failed: {self.last_line(reloaded)}")
            self.step("units", "done")
        else:
            self.step("units", "skipped")

        self.step("restart", "running")
        self.restarted = True
        restarted = self.systemctl_run("restart", *self.units, timeout=180)
        if restarted.returncode != 0:
            raise Failed(f"systemctl --user restart failed: {self.last_line(restarted)}")
        self.step("restart", "done")
        self.step("wait", "running")
        missing = self.wait_for(self.version)
        if missing:
            raise Failed(f"{', '.join(missing)} did not start with {self.version}")
        self.step("wait", "done")

    def rewrite_units(self) -> bool:
        """Installed unit files of this checkout whose templates changed are written again, as the install scripts would
        write them. Returns whether any was."""
        written = False
        mine = f"WorkingDirectory={render_unit('@ROOT@', self.root)}\n"
        for name, template in UNIT_TEMPLATES.items():
            installed = self.unit_dir / name
            try:
                old = installed.read_bytes()
                mode = installed.stat().st_mode & 0o7777
                wanted = render_unit((self.root / "systemd" / template).read_text(encoding="utf-8"), self.root)
            except OSError:
                continue
            text = old.decode("utf-8", "replace")
            # Only a unit of this checkout: one of the same name for another checkout stays as it is.
            if mine not in text or text == wanted:
                continue
            self.rewritten[installed] = (old, mode)
            self.log(f"rewriting {installed.name}: its template has changed")
            atomic_write_bytes(installed, wanted.encode("utf-8"))
            os.chmod(installed, mode)
            written = True
        return written

    # The end ---------------------------------------------------------------------------------------------------------

    def finish_failed(self, reason: str, rolled_back: bool = False, problems: list[str] | None = None) -> int:
        for entry in self.doc["steps"]:
            if entry.get("state") == "running":
                entry["state"] = "failed"
        self.save(status="failed", finished_at=now_iso(), reason=reason, rolled_back=rolled_back, rollback_problems=problems or [])
        self.log(f"failed: {reason}")
        return 1

    def go_back(self, reason: str) -> int:
        """Everything as it was: the old commit, the old requirements, the old unit files, the old code running."""
        self.log(f"going back to {self.from_version}: {reason}")
        problems: list[str] = []
        if self.merged:
            reset = self.git_run("reset", "--keep", self.old_head)
            if reset.returncode != 0:
                problems.append(f"git reset --keep {self.old_head[:12]} failed: {self.last_line(reset)}")
        if self.requirements_installed:
            installed = self.run_command([self.python, *PIP_INSTALL], 900)
            if installed.returncode != 0:
                problems.append(f"reinstalling the old requirements.txt failed: {self.last_line(installed)}")
        if self.rewritten:
            for path, (old, mode) in self.rewritten.items():
                try:
                    atomic_write_bytes(path, old)
                    os.chmod(path, mode)
                except OSError as exc:
                    problems.append(f"cannot restore {path.name}: {exc}")
            if self.systemctl_run("daemon-reload").returncode != 0:
                problems.append("systemctl --user daemon-reload failed")
        if self.restarted:
            again = self.systemctl_run("restart", *self.units, timeout=180)
            if again.returncode != 0:
                problems.append(f"restarting {', '.join(self.units)} failed: {self.last_line(again)}")
            else:
                missing = self.wait_for(self.from_version)
                if missing:
                    problems.append(f"{', '.join(missing)} did not answer with {self.from_version} again")
        for problem in problems:
            self.log(f"going back: {problem}")
        return self.finish_failed(reason, rolled_back=self.merged or self.restarted, problems=problems)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m maa_webui.upgrade", description="Update this checkout of maa-webui to a release; the web UI starts it as a user unit.")
    parser.add_argument("--root", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--from-version", required=True)
    parser.add_argument("--shared", required=True)
    parser.add_argument("--lock", required=True)
    parser.add_argument("--git", default="git")
    parser.add_argument("--systemctl", default="systemctl")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--unit-dir", default="")
    parser.add_argument("--wait", type=float, default=120.0, help="seconds to wait for the restarted units")
    return Upgrade(parser.parse_args(argv)).run()


if __name__ == "__main__":
    sys.exit(main())

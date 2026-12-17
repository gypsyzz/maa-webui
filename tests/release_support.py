"""Fixtures for the web UI's own updates (DESIGN 13): a fake GitHub release API on a local port, a small project in real
Git repositories (a bare origin with release tags and a checkout whose origin is the release repository on github.com,
rewritten to the local one), and wrappers for the fake systemctl and systemd-run."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from support import REPO_DIR, TESTS_DIR, make_wrapper

REPO = "gypsyzz/maa-webui"
GITHUB_URL = f"https://github.com/{REPO}.git"
UNITS = ("maa-webui.service", "maa-webui@.service", "maa-webui-gateway.service")


def release_doc(version: str, notes: str = "- one\n- two", **extra: Any) -> dict[str, Any]:
    """A release as GitHub's API answers it (the fields the web UI reads, and a few it does not)."""
    return {
        "url": f"https://api.github.com/repos/{REPO}/releases/1",
        "html_url": f"https://github.com/{REPO}/releases/tag/v{version}",
        "id": 1,
        "tag_name": f"v{version}",
        "target_commitish": "main",
        "name": f"v{version}",
        "draft": False,
        "prerelease": False,
        "created_at": "2026-12-17T10:00:00Z",
        "published_at": "2026-12-17T10:05:00Z",
        "assets": [],
        "body": notes,
        **extra,
    }


class FakeGitHub:
    """`/repos/<owner>/<name>/releases/latest` on 127.0.0.1. `answer` is (status, body, headers); an ETag in the headers
    is honoured with 304 when the request names it. Every request's path and headers are kept."""

    def __init__(self) -> None:
        self.answer: tuple[int, Any, dict[str, str]] = (404, {"message": "Not Found"}, {})
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.delay = 0.0
        self.drop = False  # close the connection without an answer
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                fake.requests.append((self.path, {key.lower(): value for key, value in self.headers.items()}))
                if fake.delay:
                    time.sleep(fake.delay)
                if fake.drop:
                    self.close_connection = True
                    with contextlib.suppress(OSError):
                        self.connection.shutdown(2)
                    return
                status, body, headers = fake.answer
                etag = headers.get("ETag")
                if etag and self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                for key, value in {"Content-Type": "application/json", "Content-Length": str(len(data)), **headers}.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/repos/{REPO}/releases/latest"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def release(self, version: str, etag: str | None = '"r1"', **extra: Any) -> None:
        self.answer = (200, release_doc(version, **extra), {"ETag": etag} if etag else {})

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def git_environment(tmp: Path) -> dict[str, str]:
    """Git without the user's own configuration, for the tests and for the code they run."""
    config = tmp / "gitconfig"
    config.write_text("[user]\n\tname = Test\n\temail = test@example.invalid\n[init]\n\tdefaultBranch = main\n[commit]\n\tgpgsign = false\n[tag]\n\tgpgsign = false\n[protocol \"file\"]\n\tallow = always\n", encoding="utf-8")
    return {"GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_DATE": "2026-12-17T10:00:00Z", "GIT_COMMITTER_DATE": "2026-12-17T10:00:00Z"}


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {done.stderr}")
    return done.stdout.strip()


class Project:
    """A small maa-webui: `origin` (bare, the stand-in for GitHub), `work` (where its releases are made) and `checkout`
    (the installation to update; its origin reads as the release repository on github.com)."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.origin = tmp / "origin.git"
        self.work = tmp / "work"
        self.checkout = tmp / "checkout"

    def files(self, version: str) -> dict[str, str]:
        return {
            "maa_webui/__init__.py": f'"""toy"""\n\n__version__ = "{version}"\n',
            "maa_webui/__main__.py": '"""toy"""\n',
            "maa_webui/gateway.py": '"""toy"""\n',
            "maa_webui/upgrade.py": '"""toy"""\n',
            "requirements.txt": "starlette>=1.10\n",
            ".gitignore": "/local.env\n/gateway.env\n/data/\n/instances/\n",
            "scripts/common.sh": (REPO_DIR / "scripts" / "common.sh").read_text(encoding="utf-8"),
            **{f"systemd/{unit}.template": (REPO_DIR / "systemd" / f"{unit}.template").read_text(encoding="utf-8") for unit in UNITS},
        }

    def write(self, root: Path, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    def create(self, version: str = "0.2.0") -> Project:
        git(self.tmp, "init", "--bare", "--quiet", str(self.origin))
        self.work.mkdir()
        git(self.work, "init", "--quiet")
        self.write(self.work, self.files(version))
        git(self.work, "add", "-A")
        git(self.work, "commit", "--quiet", "-m", f"Version {version}")
        git(self.work, "tag", "-a", f"v{version}", "-m", f"v{version}")
        git(self.work, "remote", "add", "origin", str(self.origin))
        git(self.work, "push", "--quiet", "origin", "main", "--tags")
        git(self.tmp, "clone", "--quiet", "--no-tags", str(self.origin), str(self.checkout))
        git(self.checkout, "remote", "set-url", "origin", GITHUB_URL)
        git(self.checkout, "config", f"url.{self.origin.as_uri()}.insteadOf", GITHUB_URL)
        return self

    def release(self, version: str, says: str | None = None, push_tag: bool = True, files: dict[str, str] | None = None) -> str:
        """A new release in origin, tagged v<version>: its __version__ is `says` (default `version`), plus `files`."""
        changed = {"maa_webui/__init__.py": self.files(says or version)["maa_webui/__init__.py"], **(files or {})}
        self.write(self.work, changed)
        git(self.work, "add", "-A")
        git(self.work, "commit", "--quiet", "-m", f"Version {version}")
        git(self.work, "tag", "-a", f"v{version}", "-m", f"v{version}")
        git(self.work, "push", "--quiet", "origin", "main")
        if push_tag:
            git(self.work, "push", "--quiet", "origin", f"v{version}")
        return git(self.work, "rev-parse", "HEAD")

    def head(self) -> str:
        return git(self.checkout, "rev-parse", "HEAD")

    def version(self) -> str:
        text = (self.checkout / "maa_webui" / "__init__.py").read_text(encoding="utf-8")
        return text.split('__version__ = "', 1)[1].split('"', 1)[0]


def unit_fakes(directory: Path, state: Path, log: Path, extra: dict[str, str] | None = None) -> tuple[str, str]:
    """Wrappers `systemd-run` and `systemctl` (side by side, as the server looks for systemctl beside systemd-run)."""
    directory.mkdir(parents=True, exist_ok=True)
    values = {"FAKE_UNITS_STATE": str(state), "FAKE_UNITS_LOG": str(log), **(extra or {})}

    def wrapper(name: str) -> str:
        exports = "".join(f"export {key}={shlex.quote(value)}\n" for key, value in {**values, "FAKE_UNITS_ROLE": name}.items())
        return str(make_wrapper(directory, name, TESTS_DIR / "fake_units.py", exports))

    return wrapper("systemd-run"), wrapper("systemctl")


def stop_fake_services(state: Path) -> None:
    """No fake service outlives its test."""
    try:
        units = json.loads(state.read_text(encoding="utf-8"))["units"]
    except (OSError, ValueError, KeyError):
        return
    for unit in units.values():
        with contextlib.suppress(ProcessLookupError, TypeError):
            os.kill(unit.get("pid"), signal.SIGTERM)


def calls(log: Path) -> list[dict[str, Any]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


"""The server's part of the web UI's own update (maa_webui/selfupdate.py, DESIGN 13): when a checkout can be updated from
the page and what it says otherwise, every refusal, starting the transient unit, the API and the shape of the unit
files, with a real Git checkout, a fake GitHub and fake systemd-run and systemctl."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import warnings
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from release_support import GITHUB_URL, REPO, FakeGitHub, Project, calls, git, git_environment, unit_fakes
from support import REPO_DIR, TempDirMixin, write_json

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui import __version__
from maa_webui.app import create_app
from maa_webui.controller import Controller
from maa_webui.gateway import GatewaySettings, create_gateway
from maa_webui.installlock import InstallLock
from maa_webui.release import PROGRESS_NAME, UPDATE_LOG_NAME
from maa_webui.selfupdate import STEPS, origin_matches, read_progress, render_unit
from maa_webui.util import ApiError

WRITE = {"X-MAA-WebUI": "1"}


class RulesTest(unittest.TestCase):
    def test_origin_is_the_release_repository_on_github(self) -> None:
        for url in (GITHUB_URL, f"https://github.com/{REPO}", f"https://github.com/{REPO}/", "git@github.com:gypsyzz/maa-webui.git", "ssh://git@github.com/gypsyzz/maa-webui.git", "https://github.com/GypsyZZ/MAA-WebUI.git"):
            with self.subTest(url=url):
                self.assertTrue(origin_matches(url, REPO))
        for url in ("https://github.com/someone/maa-webui.git", "https://gitlab.com/gypsyzz/maa-webui.git", "https://github.com/gypsyzz/maa-webui-fork.git", "http://github.com/gypsyzz/maa-webui.git", "https://github.com.evil.example/gypsyzz/maa-webui.git", "/srv/maa-webui.git", ""):
            with self.subTest(url=url):
                self.assertFalse(origin_matches(url, REPO))

    def test_unit_files_are_written_as_the_install_scripts_write_them(self) -> None:
        root = "/srv/odd % name & more | here"
        for unit in ("maa-webui.service", "maa-webui@.service", "maa-webui-gateway.service"):
            template = REPO_DIR / "systemd" / f"{unit}.template"
            script = '. "$1/scripts/common.sh"; sed -e "s|@ROOT@|$(unit_escape "$2")|g" "$3"'
            done = subprocess.run(["bash", "-c", script, "bash", str(REPO_DIR), root, str(template)], capture_output=True, text=True, check=True)
            with self.subTest(unit=unit):
                self.assertEqual(render_unit(template.read_text(encoding="utf-8"), Path(root)), done.stdout)

    def test_a_progress_without_its_process_counts_as_interrupted(self) -> None:
        handle = tempfile.TemporaryDirectory(prefix="maa-webui-test-")
        self.addCleanup(handle.cleanup)
        path = Path(handle.name) / PROGRESS_NAME
        now = datetime.now().astimezone()
        write_json(path, {"version": 1, "status": "running", "pid": None, "started_at": now.isoformat(), "steps": []})
        self.assertEqual(read_progress(path)["status"], "running")  # just started: the unit has not written its id yet
        write_json(path, {"version": 1, "status": "running", "pid": None, "started_at": (now - timedelta(minutes=5)).isoformat(), "steps": []})
        self.assertEqual((read_progress(path)["status"], read_progress(path)["interrupted"]), ("failed", True))
        write_json(path, {"version": 1, "status": "running", "pid": os.getpid(), "started_at": now.isoformat(), "steps": []})
        self.assertEqual(read_progress(path)["status"], "failed")  # that process is not an update
        path.write_text("{", encoding="utf-8")
        self.assertIsNone(read_progress(path))


class StateServer:
    """Another instance's /api/state on a local port."""

    def __init__(self, doc: dict[str, Any]) -> None:
        self.doc = doc
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                data = json.dumps(server.doc).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: object) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.http.server_address[1]
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


class SelfUpdateTestBase(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        patcher = mock.patch.dict(os.environ, git_environment(self.tmp))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.project = Project(self.tmp).create("0.2.0")
        self.root = self.project.checkout.resolve()
        self.github = FakeGitHub()
        self.addCleanup(self.github.close)
        self.units_state = self.tmp / "units-state.json"
        self.units_log = self.tmp / "units.jsonl"
        write_json(self.units_state, {"units": {"maa-webui.service": {"active": True, "workdir": str(self.root), "port": 9, "kind": "instance", "pid": None}}})
        self.systemd_run, _ = unit_fakes(self.tmp / "unitbin", self.units_state, self.units_log)
        self.controller = await self.make_controller()

    async def make_controller(self, **overrides: Any) -> Controller:
        values = {"release_url": self.github.url, "repo_dir": self.root, "service_unit": "maa-webui.service", "systemd_run_bin": self.systemd_run, **overrides}
        controller = Controller(self.make_settings(**values))
        await controller.startup()
        self.addAsyncCleanup(controller.shutdown)
        return controller

    async def offer(self, version: str = "99.3.0", **kwargs: Any) -> None:
        self.project.release(version, **kwargs)
        self.github.release(version)
        await self.controller.check_release(None)

    async def eligible(self) -> dict[str, Any]:
        info = await self.controller.webui_info()
        return info["eligible"]


class EligibilityTest(SelfUpdateTestBase):
    async def test_a_clean_release_checkout_run_by_its_unit(self) -> None:
        self.assertIsNone(await self.eligible())  # nothing newer: nothing to say
        await self.offer()
        info = await self.controller.webui_info()
        self.assertEqual((info["version"], info["newer"], info["release"]["tag"], info["eligible"]), (__version__, "99.3.0", "v99.3.0", {"ok": True, "reason": "", "commands": [], "tag_known": False}))
        self.assertEqual(info["release"]["notes"], "- one\n- two")

    async def test_why_not(self) -> None:
        await self.offer()
        # Not run by its unit (scripts/run.sh in a terminal): the commands to run by hand.
        plain = await self.make_controller(service_unit="")
        blocked = (await plain.webui_info())["eligible"]
        self.assertEqual(blocked["reason"], "not_service")
        self.assertEqual(blocked["commands"], ["git fetch --no-tags origin tag v99.3.0", "git merge --ff-only v99.3.0", ".venv/bin/python -m pip install -r requirements.txt"])
        # A unit of the web UI, but of another checkout.
        write_json(self.units_state, {"units": {"maa-webui.service": {"active": True, "workdir": str(self.tmp / "elsewhere"), "port": 9, "kind": "instance", "pid": None}}})
        self.assertEqual((await self.eligible())["reason"], "not_service")
        write_json(self.units_state, {"units": {"maa-webui.service": {"active": True, "workdir": str(self.root), "port": 9, "kind": "instance", "pid": None}}})
        self.assertTrue((await self.eligible())["ok"])
        # Changes to tracked files.
        (self.root / "requirements.txt").write_text("mine\n", encoding="utf-8")
        self.assertEqual(((await self.eligible())["reason"], (await self.eligible())["count"]), ("dirty", 1))
        git(self.root, "checkout", "--", "requirements.txt")
        # Untracked files are not changes.
        (self.root / "local.env").write_text("MAA_WEBUI_PORT=9\n", encoding="utf-8")
        self.assertTrue((await self.eligible())["ok"])
        # Another origin.
        git(self.root, "remote", "set-url", "origin", "https://github.com/someone/maa-webui.git")
        self.assertEqual(await self.eligible(), {"ok": False, "reason": "origin", "commands": [], "repo": REPO})
        git(self.root, "remote", "set-url", "origin", GITHUB_URL)
        # Commits of its own, once the tag is known here.
        (self.root / "mine.txt").write_text("mine\n", encoding="utf-8")
        git(self.root, "add", "mine.txt")
        git(self.root, "commit", "--quiet", "-m", "mine")
        self.assertTrue((await self.eligible())["ok"])  # the tag is not here yet: the update itself checks
        git(self.root, "fetch", "--quiet", "--no-tags", "origin", "+refs/tags/v99.3.0:refs/tags/v99.3.0")
        self.assertEqual(await self.eligible(), {"ok": False, "reason": "unreleased", "commands": ["git log --oneline v99.3.0..HEAD"], "tag": "v99.3.0"})
        git(self.root, "reset", "--quiet", "--hard", "HEAD~1")
        self.assertEqual(await self.eligible(), {"ok": True, "reason": "", "commands": [], "tag_known": True})

    async def test_a_tag_of_another_version_and_folders_that_are_no_checkout(self) -> None:
        await self.offer(says="0.2.9")
        git(self.root, "fetch", "--quiet", "--no-tags", "origin", "+refs/tags/v99.3.0:refs/tags/v99.3.0")
        self.assertEqual(await self.eligible(), {"ok": False, "reason": "mismatch", "commands": [], "tag": "v99.3.0", "found": "0.2.9"})
        plain = self.tmp / "plain"
        plain.mkdir()
        other = await self.make_controller(repo_dir=plain)
        self.assertEqual((await other.webui_info())["eligible"]["reason"], "not_git")
        no_git = await self.make_controller(git_bin=str(self.tmp / "no-git"))
        self.assertEqual((await no_git.webui_info())["eligible"]["reason"], "no_git")


class StartTest(SelfUpdateTestBase):
    async def start(self, version: str = "99.3.0") -> dict[str, Any]:
        return await self.controller.webui_update(version)

    def started(self) -> int:
        return len([call for call in calls(self.units_log) if call["role"] == "systemd-run"])

    async def assert_refused(self, text: str, version: str = "99.3.0", status: int = 409) -> None:
        before = self.started()
        with self.assertRaises(ApiError) as caught:
            await self.start(version)
        self.assertEqual(caught.exception.status, status)
        self.assertIn(text, caught.exception.message)
        self.assertEqual(self.started(), before)

    async def test_starts_the_transient_unit(self) -> None:
        await self.offer()
        info = await self.start()
        self.assertEqual(info["update"]["status"], "running")
        self.assertEqual([step["name"] for step in info["update"]["steps"]], list(STEPS))
        (run,) = [call["argv"] for call in calls(self.units_log) if call["role"] == "systemd-run"]
        lock = str(InstallLock(self.controller.settings.resource_dir).path())
        # An argument list (no shell), the program of this service's own environment, nothing but these options.
        self.assertEqual(run[:5], ["--user", "--collect", "--unit=maa-webui-update", "--description=maa-webui update to 99.3.0", f"--working-directory={self.root}"])
        self.assertEqual(run[5:8], [sys.executable, "-m", "maa_webui.upgrade"])
        options = dict(zip(run[8::2], run[9::2], strict=True))
        self.assertEqual(sorted(options), ["--from-version", "--git", "--lock", "--python", "--root", "--shared", "--systemctl", "--tag", "--version"])
        self.assertEqual(
            {key: options[key] for key in ("--root", "--tag", "--version", "--from-version", "--shared", "--lock")},
            {"--root": str(self.root), "--tag": "v99.3.0", "--version": "99.3.0", "--from-version": __version__, "--shared": str(self.tmp / "shared"), "--lock": lock},
        )
        self.assertTrue(options["--systemctl"].endswith("/unitbin/systemctl"))
        self.assertIn("web UI: updating to 99.3.0 (maa-webui-update)", [line.text.split(";")[0] for line in self.controller.runner.lines_after(0)])
        self.assertIn("asked for on the page", (self.tmp / "shared" / UPDATE_LOG_NAME).read_text(encoding="utf-8"))
        await self.assert_refused("the web UI is being updated already")
        # While it runs (and holds the lock), a run is refused with the reason.
        held = InstallLock(self.controller.settings.resource_dir).acquire(exclusive=True)
        try:
            with self.assertRaises(ApiError) as caught:
                await self.controller.start_queue()
            self.assertEqual((caught.exception.status, caught.exception.message), (409, "the web UI is being updated; start again when it has finished"))
        finally:
            held.release()

    async def test_refusals(self) -> None:
        await self.assert_refused("version must be", version="latest", status=400)
        await self.assert_refused("there is no newer release")
        await self.offer()
        await self.assert_refused("the latest release is 99.3.0 now, not 99.4.0", version="99.4.0")
        # A run here.
        self.controller.runner.reserve("task", "x")
        await self.assert_refused("a run is active in this instance")
        self.controller.runner.release("done", "info")
        # Another instance runs maa (it holds the installation lock).
        held = InstallLock(self.controller.settings.resource_dir).acquire(exclusive=False)
        await self.assert_refused("another maa-webui instance is running maa")
        held.release()
        # A timer of this instance is due within 10 minutes.
        soon = (datetime.now() + timedelta(minutes=5)).strftime("%H:%M")
        items = [{"enabled": True, "time": soon}] + [{"enabled": False, "time": "00:00"}] * 7
        await self.controller.store.update_config({"timers": {"force": False, "items": items}}, check_rev=False)
        await self.assert_refused(f"the timer at {soon} is due within 10 minutes")
        items[0]["enabled"] = False
        await self.controller.store.update_config({"timers": {"force": False, "items": items}}, check_rev=False)
        # Another instance of this checkout: its timer, then its run.
        other = StateServer({"run": {"state": "idle", "label": ""}, "next_timer": (datetime.now().astimezone() + timedelta(minutes=8)).isoformat(timespec="seconds"), "enabled": True})
        self.addCleanup(other.close)
        (self.root / "instances" / "second").mkdir(parents=True)
        (self.root / "instances" / "second" / "local.env").write_text(f"MAA_WEBUI_PORT={other.port}\n", encoding="utf-8")
        await self.assert_refused("the timer of instance second at")
        other.doc = {"run": {"state": "running", "label": "Fight"}, "next_timer": None, "enabled": True}
        await self.assert_refused("instance second is running a task")
        other.doc = {"run": {"state": "idle", "label": ""}, "next_timer": None, "enabled": True}
        # Not eligible: the reason travels as the code.
        (self.root / "requirements.txt").write_text("mine\n", encoding="utf-8")
        with self.assertRaises(ApiError) as caught:
            await self.start()
        self.assertEqual((caught.exception.status, caught.exception.code), (409, "dirty"))
        git(self.root, "checkout", "--", "requirements.txt")
        await self.start()  # now it goes

    async def test_systemd_run_that_fails(self) -> None:
        self.systemd_run, _ = unit_fakes(self.tmp / "failbin", self.units_state, self.units_log, {"FAKE_UNITS_FAIL": "Failed to connect to bus: No medium found"})
        self.controller = await self.make_controller()
        await self.offer()
        with self.assertRaises(ApiError) as caught:
            await self.start()
        self.assertEqual(caught.exception.status, 500)
        self.assertIn("No medium found", caught.exception.message)
        update = (await self.controller.webui_info())["update"]
        self.assertEqual((update["status"], update["rolled_back"]), ("failed", False))
        self.assertIn("systemd-run failed", update["reason"])


class ApiTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.github = FakeGitHub()
        self.addCleanup(self.github.close)
        self.github.release("99.3.0", notes="## New\n- a label")
        self.client = TestClient(create_app(self.make_settings(release_url=self.github.url)), base_url="http://127.0.0.1:3001")
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def test_routes(self) -> None:
        state = self.client.get("/api/state").json()
        self.assertEqual((state["version"], state["webui_latest"], state["maa_update_failed"], state["last_auto_update"]), (__version__, None, False, None))
        info = self.client.get("/api/webui").json()
        self.assertEqual((info["version"], info["release"], info["checked_at"], info["update"]), (__version__, None, None, None))
        self.assertEqual(self.client.post("/api/webui/check").status_code, 403)  # the guards as for every change
        info = self.client.post("/api/webui/check", headers=WRITE).json()
        self.assertEqual((info["newer"], info["release"]["notes"], info["error"]), ("99.3.0", "## New\n- a label", None))
        self.assertEqual(info["eligible"]["reason"], "not_service")  # the tests run in no unit
        self.assertEqual(self.client.get("/api/state").json()["webui_latest"], "99.3.0")
        response = self.client.post("/api/webui/update", json={"version": "99.3.0", "force": True}, headers=WRITE)
        self.assertEqual((response.status_code, response.json()["field"]), (400, "force"))
        response = self.client.post("/api/webui/update", json={"version": "99.3.0"}, headers=WRITE)
        self.assertEqual((response.status_code, response.json()["code"]), (409, "not_service"))
        self.assertEqual(self.client.get("/api/webui/log").json(), {"text": ""})
        page = self.client.get("/settings")
        self.assertEqual(page.context["version"], __version__)
        self.assertIn(f'data-version="{__version__}"', page.text)

    def test_the_gateway_says_its_version(self) -> None:
        gateway = create_gateway(GatewaySettings(host="127.0.0.1", port=3000, root=self.tmp))
        with TestClient(gateway, base_url="http://127.0.0.1:3000") as client:
            self.assertEqual(client.get("/api/version").json(), {"version": __version__})
            self.assertEqual(client.post("/api/version", headers=WRITE).status_code, 405)


if __name__ == "__main__":
    unittest.main()


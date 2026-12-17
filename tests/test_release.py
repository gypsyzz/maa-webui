"""The web UI's release check (maa_webui/release.py, DESIGN 13) against a fake GitHub on a local port: version numbers,
what is offered, ETag, failures that stay quiet, one answer shared by every instance and asked at most once per
interval; its binding to the automatic update's schedule; the last automatic update and the label it gives; the
versions that follow a changed installation."""

from __future__ import annotations

import asyncio
import json
import unittest
from datetime import UTC, datetime
from typing import Any

from release_support import REPO, FakeGitHub, release_doc
from support import TempDirMixin, make_catalog

from maa_webui import __version__
from maa_webui.catalog import load_catalog
from maa_webui.controller import Controller
from maa_webui.release import RESULT_NAME, ReleaseCheck, is_newer, parse_version, release_from
from maa_webui.runner import Runner, event_stream
from maa_webui.scheduler import Scheduler
from maa_webui.settings import DEFAULT_RELEASE_URL, Paths, Settings, service_unit_from
from maa_webui.store import Store


def local(hour: int, minute: int = 0, day: int = 15) -> datetime:
    return datetime(2026, 12, day, hour, minute, 5).astimezone()


class VersionTest(unittest.TestCase):
    def test_versions_compare_as_numbers(self) -> None:
        self.assertEqual(parse_version("v0.10.2"), (0, 10, 2))
        self.assertEqual(parse_version("0.3.0"), (0, 3, 0))
        for bad in ("0.3", "v0.3.0-rc1", "release-1", "", None, 3, "v1.2.3.4", " 0.3.0"):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_version(bad))
        self.assertTrue(is_newer("0.10.0", "0.9.9"))
        self.assertTrue(is_newer("v1.0.0", "0.99.99"))
        self.assertFalse(is_newer("0.2.0", "0.2.0"))
        self.assertFalse(is_newer("0.1.9", "0.2.0"))
        self.assertFalse(is_newer("0.3.0-beta", "0.2.0"))

    def test_what_is_offered(self) -> None:
        release, why = release_from(release_doc("0.3.0", notes="a\r\nb"), REPO)
        self.assertIsNone(why)
        self.assertEqual(release, {"version": "0.3.0", "tag": "v0.3.0", "published_at": "2026-12-17T10:05:00+00:00", "notes": "a\nb", "url": f"https://github.com/{REPO}/releases/tag/v0.3.0"})
        self.assertEqual(release_from(release_doc("0.3.0", draft=True), REPO), (None, None))
        self.assertEqual(release_from(release_doc("0.3.0", prerelease=True), REPO), (None, None))
        self.assertIn("not a version", release_from(release_doc("0.3.0", tag_name="nightly"), REPO)[1])
        self.assertEqual(release_from(release_doc("0.3.0", html_url="https://evil.example/x"), REPO)[0]["url"], "")
        self.assertEqual(release_from(release_doc("0.3.0", body=None), REPO)[0]["notes"], "")
        self.assertIsNone(release_from([], REPO)[0])

    def test_the_release_url_from_the_environment(self) -> None:
        self.assertEqual(Settings.from_env({}).release_url, DEFAULT_RELEASE_URL)
        self.assertEqual(Settings.from_env({}).release_repo, REPO)
        self.assertEqual(Settings.from_env({"MAA_WEBUI_RELEASE_URL": "https://api.github.com/repos/someone/fork/releases/latest"}).release_repo, "someone/fork")
        for bad in ("ftp://api.github.com/repos/a/b/releases/latest", "https://api.github.com/repos/a/releases/latest", "https://api.github.com/repos/a/b/releases"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                Settings.from_env({"MAA_WEBUI_RELEASE_URL": bad})
        self.assertEqual(Settings().release_url, "")  # built in code (the tests): nothing is asked

    def test_the_unit_this_process_runs_in(self) -> None:
        self.assertEqual(service_unit_from("0::/user.slice/user-1000.slice/user@1000.service/app.slice/maa-webui.service\n"), "maa-webui.service")
        self.assertEqual(service_unit_from("0::/user.slice/user-1000.slice/user@1000.service/app.slice/maa-webui@second.service\n"), "maa-webui@second.service")
        self.assertEqual(service_unit_from("0::/user.slice/user-1000.slice/session-2.scope\n"), "")
        self.assertEqual(service_unit_from("0::/user.slice/user-1000.slice/user@1000.service/app.slice/maa-webui-gateway.service\n"), "")


class CheckTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.github = FakeGitHub()
        self.addCleanup(self.github.close)
        self.now = 1_800_000_000.0
        self.shared = self.tmp / "shared"

    def check(self, installed: str = "0.2.0") -> ReleaseCheck:
        return ReleaseCheck(self.github.url, REPO, self.shared, installed=installed, clock=lambda: self.now)

    def stored(self) -> dict[str, Any]:
        return json.loads((self.shared / RESULT_NAME).read_text(encoding="utf-8"))

    async def test_a_newer_release_and_the_etag(self) -> None:
        check = self.check()
        self.assertIsNone(check.newer())
        self.github.release("0.3.0")
        result = await check.check()
        self.assertEqual((result["ok"], result["release"]["version"], result["etag"]), (True, "0.3.0", '"r1"'))
        self.assertEqual(check.newer(), "0.3.0")
        self.assertTrue(check.poll())
        self.assertFalse(check.poll())  # told once
        path, headers = self.github.requests[0]
        self.assertEqual(path, f"/repos/{REPO}/releases/latest")
        self.assertEqual((headers["accept"], headers["user-agent"]), ("application/vnd.github+json", "maa-webui/0.2.0"))
        self.assertNotIn("authorization", headers)
        self.assertNotIn("if-none-match", headers)
        self.now += 60
        result = await check.check()
        self.assertEqual(self.github.requests[1][1]["if-none-match"], '"r1"')  # answered 304: the release stays
        self.assertEqual((result["ok"], result["release"]["version"]), (True, "0.3.0"))
        self.assertEqual(self.stored()["checked_at"], datetime.fromtimestamp(self.now, UTC).isoformat(timespec="seconds"))
        self.assertIsNone(self.check(installed="0.3.0").newer())  # this version itself is not newer

    async def test_no_release_drafts_and_odd_tags_are_not_offered(self) -> None:
        check = self.check()
        self.assertIsNone((await check.check())["release"])  # 404: nothing published yet
        self.github.answer = (200, release_doc("0.3.0", prerelease=True), {})
        self.assertEqual(((await check.check())["ok"], check.newer()), (True, None))
        self.github.answer = (200, release_doc("0.3.0", tag_name="latest"), {})
        result = await check.check()
        self.assertEqual((result["ok"], result["error"]["code"], check.newer()), (False, "invalid", None))

    async def test_failures_are_quiet_and_keep_the_release(self) -> None:
        check = self.check()
        self.github.release("0.3.0")
        await check.check()
        cases = {
            "rate_limited": (403, {"message": "API rate limit exceeded"}, {"X-RateLimit-Remaining": "0"}),
            "http": (500, {"message": "oops"}, {}),
        }
        for code, answer in cases.items():
            with self.subTest(code=code):
                self.github.answer = answer
                result = await check.check()
                self.assertEqual((result["ok"], result["error"]["code"]), (False, code))
                self.assertEqual(check.newer(), "0.3.0")
        self.github.answer = (429, {"message": "slow down"}, {"Retry-After": "60"})
        self.assertEqual((await check.check())["error"]["code"], "rate_limited")
        self.github.answer = (200, b"not json", {})
        self.assertEqual((await check.check())["error"]["code"], "invalid")
        self.github.answer = (200, b"x" * (1024 * 1024 + 10), {})
        self.assertEqual((await check.check())["error"]["code"], "invalid")
        self.github.answer = (301, b"", {"Location": "https://api.github.com/repositories/1/releases/latest"})
        self.assertEqual((await check.check())["error"]["code"], "http")  # redirects are not followed
        self.github.drop = True
        result = await check.check()
        self.assertEqual((result["ok"], result["error"]["code"], check.newer()), (False, "network", "0.3.0"))
        self.github.drop = False
        nobody = ReleaseCheck(f"http://127.0.0.1:9/repos/{REPO}/releases/latest", REPO, self.shared, clock=lambda: self.now)
        self.assertEqual((await nobody.check())["error"]["code"], "network")

    async def test_one_answer_for_every_instance_at_most_once_per_interval(self) -> None:
        self.github.release("0.3.0")
        self.github.delay = 0.3
        first, second = self.check(), self.check()
        # Both due at once: the lock lets one ask, the other takes its answer.
        await asyncio.gather(first.check(4 * 3600), second.check(4 * 3600))
        self.assertEqual(len(self.github.requests), 1)
        self.assertEqual(second.newer(), "0.3.0")
        self.now += 3 * 3600
        await second.check(4 * 3600)
        self.assertEqual(len(self.github.requests), 1)
        await second.check(2 * 3600)  # an instance with a shorter interval asks
        self.assertEqual(len(self.github.requests), 2)
        await first.check(None)  # 检查更新 asks whatever the age
        self.assertEqual(len(self.github.requests), 3)

    async def test_a_result_of_another_instance_is_noticed(self) -> None:
        mine, other = self.check(), self.check()
        self.assertFalse(mine.poll())
        self.github.release("0.3.0")
        await other.check()
        self.assertTrue(mine.poll())
        self.assertEqual(mine.newer(), "0.3.0")
        (self.shared / RESULT_NAME).write_text("{broken", encoding="utf-8")
        self.assertTrue(mine.poll())
        self.assertIsNone(mine.newer())

    async def test_off_without_a_url_or_a_folder(self) -> None:
        for check in (ReleaseCheck("", "", self.shared), ReleaseCheck(self.github.url, REPO, None)):
            self.assertIsNone(await check.check())
            self.assertIsNone(check.newer())
        self.assertEqual(self.github.requests, [])


class ScheduleTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    """One schedule for both: when the automatic update is due, the release check runs beside it, once."""

    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.paths = Paths(self.tmp / "data")
        self.store = Store(self.paths, load_catalog(make_catalog(self.tmp / "catalog")).task_defaults)
        self.store.load()
        self.runner = Runner(self.paths.logs_dir)
        self.addCleanup(self.runner.close_log)
        self.now = local(10)
        self.checks: list[float | None] = []
        self.updates = 0
        self.exit_code = 0
        self.scheduler = self.make_scheduler()

    def make_scheduler(self) -> Scheduler:
        scheduler = Scheduler(self.store, self.runner, self.fake_queue, self.paths.state_json, clock=lambda: self.now, start_update=self.fake_update, check_release=self.fake_check)
        self.store.on_config_change[:] = [scheduler.config_changed]
        return scheduler

    async def fake_queue(self, trigger: str) -> dict[str, Any]:
        return {}

    async def fake_update(self) -> dict[str, Any]:
        self.runner.reserve("update", "auto")
        self.runner.log("automatic update: maa self update then maa update")
        self.updates += 1
        return {}

    async def fake_check(self, max_age: float | None) -> None:
        self.checks.append(max_age)

    async def at(self, hour: int, minute: int = 0, day: int = 15) -> None:
        self.now = local(hour, minute, day)
        await self.scheduler.tick(self.now)
        await asyncio.sleep(0)  # the check runs beside the tick

    def finish(self, exit_code: int) -> None:
        self.runner.exit_code = exit_code
        self.runner._finish(exit_code)

    async def test_the_check_comes_with_the_due_update_only(self) -> None:
        await self.at(9)
        self.assertEqual(self.checks, [])  # automatic updates off: no scheduled check
        self.now = local(10)
        await self.store.update_config({"updates": {"auto": True}}, check_rev=False)  # at 10:00, every 24 h
        await self.at(23)
        self.assertEqual((self.checks, self.updates), ([], 0))
        self.runner.reserve("task", "x")  # busy when it comes due: the update waits, the check does not
        await self.at(10, 0, day=16)
        self.assertEqual((self.checks, self.updates), ([24 * 3600.0], 0))
        await self.at(10, 1, day=16)
        self.assertEqual(self.checks, [24 * 3600.0])  # once per due update, not on every tick of the wait
        self.runner.release("done", "info")
        await self.at(10, 2, day=16)
        self.assertEqual((self.checks, self.updates), ([24 * 3600.0], 1))
        self.finish(0)
        await asyncio.sleep(0.05)
        await self.at(10, 2, day=17)
        self.assertEqual((len(self.checks), self.updates), (2, 2))

    async def test_last_automatic_update_and_the_label(self) -> None:
        await self.store.update_config({"updates": {"auto": True, "interval_hours": 1}}, check_rev=False)
        self.assertIsNone(self.scheduler.last_auto_update)
        await self.at(11)
        self.finish(1)
        last = self.scheduler.last_auto_update
        self.assertEqual((last["at"], last["ok"], last["boot"]), (local(11).replace(microsecond=0).isoformat(), False, self.runner.boot))
        self.assertTrue(self.scheduler.maa_update_failed)
        lines = [line for line in self.runner.lines_after(last["seq"])]
        self.assertEqual(lines[0].text, "automatic update: maa self update then maa update")  # its log begins there
        await asyncio.sleep(0.05)
        restarted = self.make_scheduler()  # kept over a restart
        restarted.load_state()
        self.assertEqual(restarted.last_auto_update, last)
        self.assertTrue(restarted.maa_update_failed)
        # A later update by hand that succeeds ends the label; the line about the automatic one stays.
        self.now = local(11, 30)
        self.runner.reserve("update", "core")
        self.finish(0)
        self.assertFalse(self.scheduler.maa_update_failed)
        self.assertEqual(self.scheduler.last_auto_update, last)
        # One that fails by hand does not bring it back; the next automatic one that fails does.
        self.now = local(11, 40)
        self.runner.reserve("update", "core")
        self.finish(1)
        self.assertFalse(self.scheduler.maa_update_failed)
        await self.at(12, 1)
        self.finish(2)
        self.assertTrue(self.scheduler.maa_update_failed)

    async def test_an_update_that_cannot_start_counts_as_failed(self) -> None:
        async def no_maa() -> dict[str, Any]:
            from maa_webui.util import ApiError

            raise ApiError(503, "maa-cli not found")

        self.scheduler.start_update = no_maa
        await self.store.update_config({"updates": {"auto": True, "interval_hours": 1}}, check_rev=False)
        await self.at(11)
        self.assertEqual(self.scheduler.last_auto_update["ok"], False)
        self.assertTrue(self.scheduler.maa_update_failed)


class ControllerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    """The pages hear of a new label and of a changed installation, whichever instance caused it."""

    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.github = FakeGitHub()
        self.addCleanup(self.github.close)

    async def events(self, controller: Controller, action: Any, wanted: str) -> list[str]:
        seen: list[str] = []

        async def connected() -> bool:
            return False

        async def read() -> None:
            async for chunk in event_stream(controller.runner, controller.runner.last_seq, connected, keepalive=0.2):
                if chunk.startswith("event: "):
                    seen.append(chunk.split("\n", 1)[0][7:])
                    if seen[-1] == wanted:
                        return

        reader = asyncio.ensure_future(read())
        await asyncio.sleep(0.05)
        await action()
        await asyncio.wait_for(reader, 5)
        return seen

    async def test_label_state_and_events(self) -> None:
        settings = self.make_settings(release_url=self.github.url)
        controller = Controller(settings)
        other = Controller(self.make_settings(release_url=self.github.url, data_dir=self.tmp / "data2"))
        await controller.startup()
        await other.startup()
        try:
            state = controller.state()
            self.assertEqual((state["version"], state["webui_latest"], state["maa_update_failed"], state["last_auto_update"]), (__version__, None, False, None))
            self.github.release("9.9.9")
            # Another instance checks; this one notices at its next tick and tells its pages.
            seen = await self.events(controller, lambda: self.both(other.check_release(None), controller.scheduler.tick()), "webui")
            self.assertIn("webui", seen)
            self.assertEqual(controller.state()["webui_latest"], "9.9.9")
            # The MAA installation changes (an update in another instance): the versions are loaded again.
            await controller.maa.versions()
            (settings.resource_dir / "version.json").write_text(json.dumps({"last_updated": "2026-12-18 00:00:00.000", "activity": {"name": "New"}}), encoding="utf-8")
            seen = await self.events(controller, controller.scheduler.tick, "versions")
            self.assertEqual(seen[-1], "versions")
            self.assertEqual((await controller.maa.versions())["resource"]["last_updated"], "2026-12-18 00:00:00.000")
        finally:
            await controller.shutdown()
            await other.shutdown()

    async def both(self, *steps: Any) -> None:
        for step in steps:
            await step

    async def test_a_finished_update_here_tells_the_pages_at_once(self) -> None:
        controller = Controller(self.make_settings())
        await controller.startup()
        try:
            async def update() -> None:
                await controller.start_update("hot-update")

            seen = await self.events(controller, update, "versions")
            self.assertEqual(seen[-1], "versions")
            self.assertEqual(controller.runner.kind, "update")
        finally:
            await controller.shutdown()


if __name__ == "__main__":
    unittest.main()

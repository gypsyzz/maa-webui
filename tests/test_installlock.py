"""The lock on the shared MAA installation (DESIGN 9.1): the lock, its holder process, and two instances (controllers
with their own data folders and the same installation) through the fake maa."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import unittest
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any

from support import TempDirMixin

from maa_webui.controller import Controller
from maa_webui.installlock import LOCK_NAME, RUNNING_ELSEWHERE, UPDATING_ELSEWHERE, InstallBusy, InstallLock
from maa_webui.runner import LOCK_HOLDER, Runner
from maa_webui.util import ApiError

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui.app import create_app


def local(hour: int, minute: int, second: int = 5) -> datetime:
    return datetime(2026, 12, 15, hour, minute, second).astimezone()


class LockTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.resource = self.tmp / "maa" / "resource"
        self.resource.mkdir(parents=True)

    def test_shared_and_exclusive(self) -> None:
        one, two = InstallLock(self.resource), InstallLock(self.resource)
        self.assertEqual(one.candidates()[0], self.tmp.resolve() / "maa" / LOCK_NAME)  # beside resource/, not inside it
        run_a, run_b = one.acquire(False), two.acquire(False)  # runs share it
        with self.assertRaises(InstallBusy) as ctx:
            two.acquire(True)
        self.assertEqual((ctx.exception.status, ctx.exception.updating, ctx.exception.message), (409, False, RUNNING_ELSEWHERE))
        self.assertFalse(two.updating_elsewhere())
        run_a.release()
        run_b.release()
        run_b.release()  # twice is fine
        update = one.acquire(True)
        self.assertTrue(two.updating_elsewhere())
        with self.assertRaises(InstallBusy) as ctx:
            two.acquire(False)
        self.assertEqual((ctx.exception.updating, ctx.exception.message), (True, UPDATING_ELSEWHERE))
        with self.assertRaises(InstallBusy) as ctx:
            two.acquire(True)
        self.assertTrue(ctx.exception.updating)
        update.release()
        two.acquire(True).release()
        self.assertEqual(sorted(path.name for path in self.resource.iterdir()), [])  # nothing inside the resource

    def test_fallback_when_the_installation_folder_is_not_writable(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can write anywhere")
        fallback = self.tmp / "runtime"
        fallback.mkdir()
        (self.tmp / "maa").chmod(0o555)
        self.addCleanup((self.tmp / "maa").chmod, 0o755)
        one, two = InstallLock(self.resource, fallback), InstallLock(self.resource, fallback)
        held = one.acquire(True)
        self.assertEqual(len(list(fallback.glob("maa-webui-*.lock"))), 1)
        self.assertTrue(two.updating_elsewhere())
        held.release()

    def test_holder_keeps_the_lock_after_the_service_dies_and_does_not_pass_it_on(self) -> None:
        # A "service" process takes the lock and starts a command under the holder, then is killed.
        out = self.tmp / "command.json"
        probe = "import json, os, time; fds = {fd: os.readlink(f'/proc/self/fd/{fd}') for fd in os.listdir('/proc/self/fd') if os.path.exists(f'/proc/self/fd/{fd}')}"
        command = [sys.executable, "-c", f"{probe}; json.dump({{'targets': list(fds.values()), 'preload': os.environ.get('LD_PRELOAD')}}, open({str(out)!r}, 'w')); time.sleep(1.5)"]
        service = f"""
import os, subprocess, sys, time
sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})
from pathlib import Path
from maa_webui.installlock import InstallLock
from maa_webui.lockhold import CHILD_PRELOAD
held = InstallLock(Path({str(self.resource)!r})).acquire(True)
env = dict(os.environ, **{{CHILD_PRELOAD: "libc.so.6"}})
subprocess.Popen([sys.executable, {str(LOCK_HOLDER)!r}, str(held.fd), *{command!r}], pass_fds=(held.fd,), env=env, start_new_session=True)
print(held.fd, flush=True)
time.sleep(60)
"""
        proc = subprocess.Popen([sys.executable, "-c", service], stdout=subprocess.PIPE, text=True)
        proc.stdout.readline()
        for _ in range(100):
            if out.exists() and out.read_text():
                break
            time.sleep(0.02)
        proc.kill()
        proc.wait()
        proc.stdout.close()
        other = InstallLock(self.resource)
        self.assertTrue(other.updating_elsewhere())  # the holder still has it while the command runs
        seen = json.loads(out.read_text())
        self.assertFalse([target for target in seen["targets"] if target.endswith(LOCK_NAME)], seen["targets"])  # the command did not inherit it
        self.assertEqual(seen["preload"], "libc.so.6")
        deadline = time.monotonic() + 10
        while other.updating_elsewhere():
            self.assertLess(time.monotonic(), deadline, "the lock was not released when the command ended")
            time.sleep(0.05)


class TwoInstancesTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    """Two controllers, each with its own data folder, on the same maa-cli and resource."""

    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.a = await self.controller("a", FAKE_MAA_SLEEP="0.4", FAKE_MAA_HOLD="30")
        self.b = await self.controller("b", FAKE_MAA_SLEEP="0.01", FAKE_MAA_HOLD="30")

    async def controller(self, name: str, **env: str) -> Controller:
        settings = self.make_settings(data_dir=self.tmp / name / "data", extra_env={"FAKE_MAA_RECORD": str(self.tmp / f"{name}.jsonl"), **env})
        controller = Controller(settings)
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 30)
        return controller

    async def idle(self, controller: Controller) -> None:
        await asyncio.wait_for(controller.runner.wait_idle(), 15)

    async def running(self, controller: Controller) -> None:
        for _ in range(250):  # until the fake has installed its SIGTERM handler
            if any(line.text == "Connected" for line in controller.runner.lines_after(0)):
                return
            await asyncio.sleep(0.02)
        self.fail("the run did not start")

    def task_id(self, controller: Controller) -> str:
        return controller.store.tasks[1]["id"]

    async def test_runs_wait_for_an_update_elsewhere(self) -> None:
        await self.a.start_update("core")
        for start in (lambda: self.b.start_queue(), lambda: self.b.start_task(self.task_id(self.b), False), lambda: self.b.start_niuza("GreenTicket@Store@Begin", {}, False)):
            with self.assertRaises(InstallBusy) as ctx:
                await start()
            self.assertEqual((ctx.exception.status, ctx.exception.message), (409, UPDATING_ELSEWHERE))
        self.assertTrue(self.b.runner.idle)
        await self.idle(self.a)
        await self.b.start_task(self.task_id(self.b), False)
        self.assertEqual(self.b.runner.kind, "task")
        await self.b.runner.stop()

    async def test_update_waits_for_runs_elsewhere_and_two_runs_share(self) -> None:
        await self.a.start_task(self.task_id(self.a), False)
        await self.b.start_task(self.task_id(self.b), False)  # two runs at once are fine
        with self.assertRaises(InstallBusy) as ctx:
            await self.b.runner.stop()
            await self.idle(self.b)
            await self.b.start_update("all")
        self.assertEqual((ctx.exception.status, ctx.exception.message), (409, RUNNING_ELSEWHERE))
        await self.running(self.a)
        await self.a.runner.stop()  # released after a stop
        await self.idle(self.a)
        await self.b.start_update("core")
        await self.idle(self.b)
        self.assertEqual(self.b.runner.exit_code, 0)
        self.assertFalse(self.a.install_lock.updating_elsewhere())  # released after a normal end

    async def test_timer_deferred_while_another_instance_updates(self) -> None:
        items = [{"enabled": True, "time": "07:00"}] + [{"enabled": False, "time": "00:00"}] * 7
        await self.b.store.update_config({"timers": {"force": False, "items": items}}, check_rev=False)
        await self.a.start_update("core")
        await self.b.scheduler.tick(local(7, 0))
        texts = [line.text for line in self.b.runner.lines_after(0)]
        self.assertIn("timer 07:00: another instance is updating the MAA installation; the task queue starts when it ends (waiting at most 30 min)", texts)
        await self.b.scheduler.tick(local(7, 0, 30))
        self.assertTrue(self.b.runner.idle)
        await self.idle(self.a)
        await self.b.scheduler.tick(local(7, 1))
        self.assertEqual(self.b.runner.kind, "queue")
        self.assertIn("timer 07:00: the update has ended; starting the task queue", [line.text for line in self.b.runner.lines_after(0)])
        await self.b.runner.stop()

    async def test_automatic_update_waits_for_runs_elsewhere(self) -> None:
        await self.b.store.update_config({"updates": {"auto": True, "interval_hours": 1}}, check_rev=False)
        due = datetime.fromisoformat(self.b.state()["next_update"])
        await self.a.start_task(self.task_id(self.a), False)
        await self.b.scheduler.tick(due)
        await self.b.scheduler.tick(due)
        waiting = [line.text for line in self.b.runner.lines_after(0) if line.text.startswith("automatic update: waiting")]
        self.assertEqual(waiting, ["automatic update: waiting, another maa-webui instance is running maa on the same MAA installation"])
        self.assertTrue(self.b.runner.idle)
        await self.running(self.a)
        os.killpg(self.a.runner._proc.pid, signal.SIGKILL)  # released when the process is killed
        await self.idle(self.a)
        await self.b.scheduler.tick(due)
        self.assertEqual((self.b.runner.kind, self.b.runner.label), ("update", "auto"))
        await self.idle(self.b)

    async def test_released_after_a_failed_start(self) -> None:
        self.a.settings.paths.maa_config_dir.mkdir(parents=True, exist_ok=True)
        blocker = self.a.settings.paths.maa_config_dir / "profiles"
        blocker.write_text("not a folder")  # the run files cannot be written
        with self.assertRaises(ApiError) as ctx:
            await self.a.start_task(self.task_id(self.a), False)
        self.assertEqual(ctx.exception.status, 500)
        self.assertTrue(self.a.runner.idle)
        await self.b.start_update("core")  # the exclusive lock is free again
        await self.idle(self.b)


class RunnerHolderTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def test_signal_and_exec_failure_are_reported_through_the_holder(self) -> None:
        self.make_tmp()
        lock = InstallLock(self.tmp / "resource")
        runner = Runner(self.tmp / "logs", stop_timeout=5.0)
        self.addCleanup(runner.close_log)
        runner.reserve("task", "x", lock=lock.acquire(False))
        await runner.launch([sys.executable, "-c", "import time; print('up', flush=True); time.sleep(30)"])
        while not any(line.text == "up" for line in runner.lines_after(0)):
            await asyncio.sleep(0.02)
        await runner.stop()
        await asyncio.wait_for(runner.wait_idle(), 10)
        self.assertEqual(runner.exit_code, -signal.SIGTERM)  # the command's own end, not the holder's
        runner.reserve("task", "x", lock=lock.acquire(False))
        await runner.launch([str(self.tmp / "missing-maa")])
        await asyncio.wait_for(runner.wait_idle(), 10)
        self.assertEqual(runner.exit_code, 127)
        self.assertIn(f"Error: cannot start {self.tmp / 'missing-maa'}: No such file or directory", [line.text for line in runner.lines_after(0)])
        lock.acquire(True).release()  # nothing left holding it


class ApiConflictTest(TempDirMixin, unittest.TestCase):
    def test_run_and_update_answer_409_in_the_usual_format(self) -> None:
        self.make_tmp()
        settings = self.make_settings()
        other = InstallLock(settings.resource_dir)  # another instance on the same installation
        headers = {"X-MAA-WebUI": "1"}
        with TestClient(create_app(settings), base_url="http://127.0.0.1:3001") as client:
            update = other.acquire(True)
            response = client.post("/api/run", json={"kind": "queue"}, headers=headers)
            self.assertEqual((response.status_code, response.json()), (409, {"error": UPDATING_ELSEWHERE}))
            update.release()
            run = other.acquire(False)
            response = client.post("/api/update", json={"target": "core"}, headers=headers)
            self.assertEqual((response.status_code, response.json()), (409, {"error": RUNNING_ELSEWHERE}))
            run.release()
            self.assertEqual(client.get("/api/state").json()["run"]["state"], "idle")


class PageNameTest(TempDirMixin, unittest.TestCase):
    def page(self, **overrides: Any) -> str:
        self.make_tmp()
        with TestClient(create_app(self.make_settings(**overrides)), base_url="http://127.0.0.1:3001") as client:
            return client.get("/").text

    def test_name_escaped_in_title_and_top_bar(self) -> None:
        html = self.page(name='<b>second</b> & "x"')
        escaped = "&lt;b&gt;second&lt;/b&gt; &amp; &#34;x&#34;"
        self.assertIn(f"<title>{escaped} · MAA WebUI</title>", html)
        self.assertIn(f'<span class="instance-name" title="{escaped}">{escaped}</span>', html)
        self.assertIn(f'data-instance-name="{escaped}"', html)
        self.assertNotIn("<b>second</b>", html)

    def test_unset_name_is_the_page_as_before(self) -> None:
        html = self.page()
        self.assertIn("<title>MAA WebUI</title>", html)
        self.assertNotIn('instance-name"', html.replace('data-instance-name=""', ""))


class SettingsNameTest(unittest.TestCase):
    def test_from_env(self) -> None:
        from maa_webui.settings import Settings

        self.assertEqual(Settings.from_env({"MAA_WEBUI_NAME": "  second  "}).name, "second")
        self.assertEqual(Settings.from_env({}).name, "")


if __name__ == "__main__":
    unittest.main()

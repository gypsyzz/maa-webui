"""The device's Docker container (DESIGN 9.2) with a fake docker and a fake adb that follows it: started and waited
for before a run, stopped some minutes after, never named in the log. Choosing it on the page: tests/test_container_setting.py."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
import time
import unittest
import warnings
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from support import TESTS_DIR, TempDirMixin, write_json

from maa_webui.controller import Controller
from maa_webui.settings import Settings
from maa_webui.util import ApiError

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui.app import create_app

NAME = "device-1"  # the container's name (MAA_WEBUI_CONTAINER): it must never show up in the log
ADDRESS = "127.0.0.1:5555"


def wrapper(path: Path, script: Path, env: dict[str, str]) -> str:
    exports = "".join(f"export {key}={shlex.quote(value)}\n" for key, value in env.items())
    path.write_text(f'#!/bin/sh\n{exports}exec {shlex.quote(sys.executable)} {shlex.quote(str(script))} "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return str(path)


class ContainerTestBase(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.state_file = self.tmp / "container.json"
        self.docker_log = self.tmp / "docker.jsonl"
        self.adb_log = self.tmp / "adb.jsonl"

    def set_container(self, running: bool, booted: bool = True) -> None:
        write_json(self.state_file, {"running": running, "boot_at": (time.time() - 1) if running and booted else None})

    async def controller(self, container: str = NAME, boot: str = "0", stop_sleep: str = "0", exists: str = NAME, docker: str | None = None, start: bool = True, stop: bool = True) -> Controller:
        bin_dir = self.tmp / "cbin"
        bin_dir.mkdir(exist_ok=True)
        docker_env = {"FAKE_DOCKER_STATE": str(self.state_file), "FAKE_DOCKER_NAME": exists, "FAKE_DOCKER_LOG": str(self.docker_log), "FAKE_DOCKER_BOOT": boot, "FAKE_DOCKER_STOP_SLEEP": stop_sleep}
        docker_bin = docker or wrapper(bin_dir / "docker", TESTS_DIR / "fake_docker.py", docker_env)
        adb = wrapper(bin_dir / "adb", TESTS_DIR / "fake_adb.py", {"FAKE_DOCKER_STATE": str(self.state_file), "FAKE_ADB_LOG": str(self.adb_log)})
        settings = self.make_settings(container=container, docker_bin=docker_bin, adb_bin=adb)
        controller = Controller(settings)
        controller.container.boot_timeout = 1.5
        controller.container.settle = 0.2
        controller.container.poll = 0.05
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 30)
        await controller.store.update_config({"connection": {"adb_path": adb, "address": ADDRESS}, "container": {"start": start, "stop": stop, "stop_delay_minutes": 6}}, check_rev=False)
        return controller

    @staticmethod
    def calls(path: Path) -> list[list[str]]:
        if not path.exists():
            return []
        return [json.loads(line)["argv"] for line in path.read_text().splitlines()]

    def docker_calls(self) -> list[str]:
        return [call[0] for call in self.calls(self.docker_log)]

    @staticmethod
    def texts(controller: Controller) -> list[str]:
        return [line.text for line in controller.runner.lines_after(0)]

    def assert_no_name(self, controller: Controller) -> None:
        self.assertFalse([text for text in self.texts(controller) if NAME in text])

    async def run_task(self, controller: Controller) -> dict[str, Any]:
        run = await controller.start_task(controller.store.tasks[1]["id"])
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        return run

    async def wait_for_line(self, controller: Controller, prefix: str) -> None:
        for _ in range(300):
            if any(text.startswith(prefix) for text in self.texts(controller)):
                return
            await asyncio.sleep(0.02)
        self.fail(f"no line {prefix!r} in {self.texts(controller)}")


class StartTest(ContainerTestBase):
    async def test_off_started_booted_then_maa(self) -> None:
        self.set_container(running=False)
        controller = await self.controller(boot="0.3")
        run = await self.run_task(controller)
        self.assertEqual(run["state"], "starting")  # the request returned while the container started
        self.assertEqual(controller.runner.exit_code, 0)
        calls = self.docker_calls()
        self.assertEqual((calls[:2], calls.count("start"), set(calls[2:])), (["inspect", "start"], 1, {"inspect"} if calls[2:] else set()))  # then a check per poll
        self.assertIn(["connect", ADDRESS], self.calls(self.adb_log))
        self.assertIn(["-s", ADDRESS, "shell", "getprop", "sys.boot_completed"], self.calls(self.adb_log))
        texts = self.texts(controller)
        lines = ["container: not running; starting it", "container: waiting for Android to boot (at most 1.5 s)", "container: booted; waiting another 0.2 s", "container: ready"]
        self.assertEqual([text for text in texts if text in lines], lines)
        self.assertLess(texts.index("container: ready"), next(index for index, text in enumerate(texts) if text.startswith("$ ")))
        self.assertEqual([record["argv"][:2] for record in self.records()], [["run", "run"]])
        self.assert_no_name(controller)

    async def test_already_running(self) -> None:
        self.set_container(running=True)
        controller = await self.controller()
        await self.run_task(controller)
        self.assertEqual(self.docker_calls(), ["inspect"])
        self.assertIn("container: running and booted", self.texts(controller))
        self.assertNotIn("container: ready", self.texts(controller))
        self.assertEqual(len(self.records()), 1)

    async def test_boot_timeout(self) -> None:
        self.set_container(running=False)
        controller = await self.controller(boot="-1")
        await self.run_task(controller)
        self.assertIsNone(controller.runner.exit_code)
        self.assertIn("container: Android did not finish booting within 1.5 s; maa was not started", self.texts(controller))
        self.assertEqual(self.records(), [])

    async def test_starts_again_after_a_stop_that_was_under_way(self) -> None:
        """`docker stop` by someone else: Android is already down, the container still counts as running for a moment."""
        self.set_container(running=True)
        controller = await self.controller(stop_sleep="0.6")
        stop = await asyncio.create_subprocess_exec(controller.settings.docker_bin, "stop", NAME, stdout=asyncio.subprocess.DEVNULL)
        self.addAsyncCleanup(stop.wait)
        for _ in range(300):  # until Android is going down
            if json.loads(self.state_file.read_text())["boot_at"] is None:
                break
            await asyncio.sleep(0.01)
        await self.run_task(controller)
        self.assertIn("container: it was stopped meanwhile; starting it again", self.texts(controller))
        self.assertIn("container: ready", self.texts(controller))
        self.assertEqual(len(self.records()), 1)

    async def test_docker_missing_and_unknown_container(self) -> None:
        self.set_container(running=False)
        controller = await self.controller(docker=str(self.tmp / "no-docker"))
        await self.run_task(controller)
        self.assertIn(f"container: docker not found or not runnable ({self.tmp / 'no-docker'}); set MAA_WEBUI_DOCKER_BIN; maa was not started", self.texts(controller))
        self.assertEqual(self.records(), [])
        other = await self.controller(exists="another-one")
        await self.run_task(other)
        self.assertIn("container: docker inspect failed: Error response from daemon: No such container: (container); maa was not started", self.texts(other))
        self.assertEqual(self.records(), [])
        self.assert_no_name(other)

    async def test_cancel_during_the_wait(self) -> None:
        self.set_container(running=False)
        controller = await self.controller(boot="-1")
        controller.container.boot_timeout = 60
        await controller.start_task(controller.store.tasks[1]["id"])
        await self.wait_for_line(controller, "container: waiting for Android")
        self.assertEqual(controller.state()["run"]["state"], "starting")
        started = time.monotonic()
        await controller.runner.stop()
        await asyncio.wait_for(controller.runner.wait_idle(), 5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertIn("run stopped while waiting for the device's container; maa was not started", self.texts(controller))
        self.assertEqual(self.records(), [])

    async def test_forced_timer_cancels_the_wait(self) -> None:
        self.set_container(running=False)
        controller = await self.controller(boot="-1")
        controller.container.boot_timeout = 60
        items = [{"enabled": True, "time": "07:00"}] + [{"enabled": False, "time": "00:00"}] * 7
        await controller.store.update_config({"timers": {"force": True, "items": items}}, check_rev=False)
        await controller.start_task(controller.store.tasks[1]["id"])
        await self.wait_for_line(controller, "container: waiting for Android")
        await asyncio.wait_for(controller.scheduler.tick(datetime(2026, 12, 15, 7, 0, 5).astimezone()), 10)
        self.assertEqual(controller.runner.kind, "queue")  # the timer's run now waits for the container in turn
        self.assertIn("run stopped while waiting for the device's container; maa was not started", self.texts(controller))
        await controller.runner.stop()
        await asyncio.wait_for(controller.runner.wait_idle(), 5)

    async def test_updates_never_touch_the_container(self) -> None:
        self.set_container(running=False)
        controller = await self.controller()
        await controller.start_update("all")
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        self.assertEqual(self.docker_calls(), [])
        self.assertIsNone(controller.scheduler.container_stop_at)
        self.assertFalse([text for text in self.texts(controller) if text.startswith("container:")])

    async def test_without_the_variable_as_before(self) -> None:
        self.set_container(running=False)
        controller = await self.controller(container="")
        await self.run_task(controller)
        self.assertEqual(controller.runner.exit_code, 0)
        self.assertEqual(self.docker_calls(), [])
        self.assertIsNone(controller.scheduler.container_stop_at)
        self.assertEqual(controller.state()["container"], {"configured": False, "available": True, "stop_at": None})
        self.assertFalse([text for text in self.texts(controller) if text.startswith("container:")])

    async def test_screenshot_and_connection_test_name_the_stopped_container(self) -> None:
        self.set_container(running=False)
        controller = await self.controller()
        result = await controller.test_connection()
        self.assertFalse(result["ok"])
        self.assertEqual(result["steps"][-1]["name"], "container")
        self.assertIn("container is not running", result["steps"][-1]["detail"])
        with self.assertRaises(ApiError) as ctx:
            await controller.screenshot()
        self.assertEqual(ctx.exception.status, 503)
        self.assertIn("container is not running", ctx.exception.message)
        self.assertEqual(ctx.exception.body()["code"], "container_off")
        self.set_container(running=True)
        self.assertTrue((await controller.test_connection())["ok"])
        self.assertTrue((await controller.screenshot()).startswith(b"\x89PNG"))


class StopTest(ContainerTestBase):
    async def test_stop_after_the_delay_disconnect_first(self) -> None:
        self.set_container(running=True)
        controller = await self.controller()
        before = datetime.now().astimezone()
        await self.run_task(controller)
        stop_at = controller.scheduler.container_stop_at
        self.assertIsNotNone(stop_at)
        self.assertTrue(before + timedelta(minutes=6) <= stop_at + timedelta(seconds=1))
        self.assertIn(f"container: stopping it at {stop_at:%H:%M} (6 min after this run) unless a run starts before", self.texts(controller))
        await asyncio.sleep(0.05)  # the state file is written in the background
        self.assertEqual(json.loads(controller.paths.state_json.read_text())["container_stop_at"], stop_at.isoformat())
        await controller.scheduler.tick(stop_at - timedelta(seconds=30))
        self.assertNotIn("stop", self.docker_calls())
        await controller.scheduler.tick(stop_at + timedelta(seconds=1))
        await asyncio.wait_for(controller.scheduler._container_task, 10)
        self.assertIn("container: stopped (adb disconnect, docker stop)", self.texts(controller))
        disconnect = next(json.loads(line)["at"] for line in self.adb_log.read_text().splitlines() if json.loads(line)["argv"] == ["disconnect", ADDRESS])
        docker_stop = next(json.loads(line)["at"] for line in self.docker_log.read_text().splitlines() if json.loads(line)["argv"][0] == "stop")
        self.assertLess(disconnect, docker_stop)
        self.assertIsNone(controller.scheduler.container_stop_at)
        self.assertIsNone(json.loads(controller.paths.state_json.read_text())["container_stop_at"])
        self.assertFalse(json.loads(self.state_file.read_text())["running"])
        self.assert_no_name(controller)

    async def test_new_run_cancels_and_restarts_the_delay(self) -> None:
        self.set_container(running=True)
        controller = await self.controller()
        await self.run_task(controller)
        first = controller.scheduler.container_stop_at
        await controller.start_task(controller.store.tasks[1]["id"])
        self.assertIsNone(controller.scheduler.container_stop_at)
        self.assertIn("container: planned stop cancelled, a run has started", self.texts(controller))
        await controller.scheduler.tick(first + timedelta(seconds=1))  # the old time passes during the run: nothing
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        self.assertGreaterEqual(controller.scheduler.container_stop_at, first)
        self.assertNotIn("stop", self.docker_calls())

    async def test_stopped_by_hand_also_plans_a_stop(self) -> None:
        self.set_container(running=True)
        controller = await self.controller()
        controller.settings.extra_env["FAKE_MAA_HOLD"] = "30"
        await controller.start_task(controller.store.tasks[1]["id"])
        await self.wait_for_line(controller, "Connected")
        await controller.runner.stop()
        await asyncio.wait_for(controller.runner.wait_idle(), 10)
        self.assertIsNotNone(controller.scheduler.container_stop_at)

    async def test_no_stop_planned_when_switched_off(self) -> None:
        self.set_container(running=True)
        controller = await self.controller(stop=False)
        await self.run_task(controller)
        self.assertIsNone(controller.scheduler.container_stop_at)

    async def test_timer_close_to_the_planned_stop(self) -> None:
        self.set_container(running=True)
        controller = await self.controller()
        await self.run_task(controller)
        stop_at = controller.scheduler.container_stop_at
        timer = (stop_at + timedelta(minutes=5)).replace(second=0, microsecond=0)
        items = [{"enabled": True, "time": f"{timer:%H:%M}"}] + [{"enabled": False, "time": "00:00"}] * 7
        await controller.store.update_config({"timers": {"force": False, "items": items}}, check_rev=False)
        await controller.scheduler.tick(stop_at + timedelta(seconds=1))
        self.assertNotIn("stop", self.docker_calls())
        self.assertEqual(controller.scheduler.container_stop_at, timer + timedelta(minutes=10))
        self.assertIn(f"container: stop postponed to {timer + timedelta(minutes=10):%H:%M}, the timer at {timer:%H:%M} is due; its run plans its own stop", self.texts(controller))

    async def test_restart_keeps_the_planned_stop(self) -> None:
        self.set_container(running=True)
        controller = await self.controller()
        await self.run_task(controller)
        stop_at = controller.scheduler.container_stop_at
        await controller.shutdown()  # at once: it waits until the planned stop is in state.json
        self.assertTrue(json.loads(self.state_file.read_text())["running"])  # never stopped at shutdown
        again = await self.controller()
        self.assertEqual(again.scheduler.container_stop_at, stop_at)

    async def test_shutdown_during_a_run_keeps_the_stop_it_plans(self) -> None:
        self.set_container(running=True)
        controller = await self.controller()
        controller.settings.extra_env["FAKE_MAA_HOLD"] = "30"
        await controller.start_task(controller.store.tasks[1]["id"])
        await self.wait_for_line(controller, "$ ")
        await controller.shutdown()
        stop_at = controller.scheduler.container_stop_at
        self.assertIsNotNone(stop_at)
        self.assertEqual(json.loads((self.tmp / "data" / "state.json").read_text())["container_stop_at"], stop_at.isoformat())

    async def test_restart_with_an_overdue_stop(self) -> None:
        self.set_container(running=True)
        overdue = (datetime.now().astimezone() - timedelta(minutes=30)).replace(microsecond=0)
        write_json(self.tmp / "data" / "state.json", {"version": 1, "fired": [], "update_anchor": None, "container_stop_at": overdue.isoformat()})
        controller = await self.controller()
        stop_at = controller.scheduler.container_stop_at
        self.assertGreater(stop_at, datetime.now().astimezone() + timedelta(minutes=5))
        self.assertIn(f"container: the planned stop was due while the service was not running; stopping it at {stop_at:%H:%M}", self.texts(controller))
        await controller.scheduler.tick(datetime.now().astimezone())
        self.assertNotIn("stop", self.docker_calls())

    async def test_run_waits_for_a_stop_in_progress(self) -> None:
        self.set_container(running=True)
        controller = await self.controller(stop_sleep="0.6")
        await self.run_task(controller)
        await controller.scheduler.tick(controller.scheduler.container_stop_at + timedelta(seconds=1))
        for _ in range(100):  # until docker stop is running
            if "stop" in self.docker_calls():
                break
            await asyncio.sleep(0.02)
        await controller.start_task(controller.store.tasks[1]["id"])
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        texts = self.texts(controller)
        order = ["container: waiting for the container stop in progress", "container: stopped (adb disconnect, docker stop)", "container: not running; starting it", "container: ready"]
        self.assertEqual([text for text in texts if text in order], order)
        self.assertEqual(controller.runner.exit_code, 0)
        self.assertEqual(self.docker_calls()[-3:], ["stop", "inspect", "start"])

    async def test_a_stop_after_a_run_started_does_nothing(self) -> None:
        self.set_container(running=True)
        controller = await self.controller()
        controller.runner.reserve("task", "x")
        self.assertFalse(await controller._stop_container())
        controller.runner.release("test", "info")
        self.assertEqual(self.docker_calls(), [])


class ExitContainerTest(ContainerTestBase):
    """任务完成后: 退出容器 (post_action exit_container, DESIGN 9.5) with a container: no CloseDown, the container stopped as
    soon as the list has ended by itself, instead of the delayed stop of container.stop."""

    async def test_stopped_at_once_and_only_once(self) -> None:
        self.set_container(running=True)
        controller = await self.controller(start=False, stop=True)
        await controller.store.update_config({"post_action": "exit_container"}, check_rev=False)
        await controller.start_queue()
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        self.assertNotIn("CloseDown", [task["type"] for task in self.records()[0]["run"]["tasks"]])
        self.assertIn("container: stopping it now (任务完成后: 退出容器)", self.texts(controller))
        self.assertFalse([text for text in self.texts(controller) if text.startswith("container: stopping it at")])
        await controller.scheduler.tick()
        await asyncio.wait_for(controller.scheduler._container_task, 10)
        texts = self.texts(controller)
        self.assertIn("container: stopped (adb disconnect, docker stop)", texts)
        self.assertIn("container: 运行前启动容器 is off, so a run does not start it again; start it by hand or switch that on under Settings → Container", texts)
        self.assertEqual(self.docker_calls().count("stop"), 1)
        self.assertIsNone(controller.scheduler.container_stop_at)
        self.assertFalse(json.loads(self.state_file.read_text())["running"])
        await controller.scheduler.tick(datetime.now().astimezone() + timedelta(minutes=10))
        self.assertEqual(self.docker_calls().count("stop"), 1)
        self.assert_no_name(controller)

    async def test_a_timer_due_soon_postpones_it_and_a_stop_by_hand_plans_the_usual_one(self) -> None:
        self.set_container(running=True)
        controller = await self.controller()
        timer = (datetime.now().astimezone() + timedelta(minutes=5)).replace(second=0, microsecond=0)
        items = [{"enabled": True, "time": f"{timer:%H:%M}"}] + [{"enabled": False, "time": "00:00"}] * 7
        await controller.store.update_config({"post_action": "exit_container", "timers": {"force": False, "items": items}}, check_rev=False)
        await controller.start_queue()
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        await controller.scheduler.tick()
        self.assertIn(f"container: stop postponed to {timer + timedelta(minutes=10):%H:%M}, the timer at {timer:%H:%M} is due; its run plans its own stop", self.texts(controller))
        self.assertEqual(json.loads(controller.paths.state_json.read_text())["container_stop_exit"], "container")
        self.assertNotIn("stop", self.docker_calls())
        controller.settings.extra_env["FAKE_MAA_HOLD"] = "30"
        await controller.start_queue()
        await self.wait_for_line(controller, "Connected")
        await controller.runner.stop()
        await asyncio.wait_for(controller.runner.wait_idle(), 10)
        self.assertIsNone(controller.scheduler.container_stop_exit)
        self.assertIn("container: stopping it at", self.texts(controller)[-1])


class NameTest(TempDirMixin, unittest.TestCase):
    def test_name_validation(self) -> None:
        for good in ("device-1", "a_b.c", "0x"):
            self.assertEqual(Settings.from_env({"MAA_WEBUI_CONTAINER": good}).container, good)
        for bad in ("x", "-x", ".x", "a b", "a/b", "a;b", "$(x)", "名字"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                Settings.from_env({"MAA_WEBUI_CONTAINER": bad})
        self.assertEqual(Settings.from_env({}).container, "")
        self.assertEqual(Settings.from_env({"MAA_WEBUI_DOCKER_BIN": "/opt/docker"}).docker_bin, "/opt/docker")

    def test_the_environments_name_stays_out_of_the_config_state_and_log(self) -> None:
        """MAA_WEBUI_CONTAINER is the default (config container.name null): it is named only by GET /api/containers
        (tests/test_container_setting.py). The other keys of the section keep their checks."""
        self.make_tmp()
        settings = self.make_settings(container=NAME)  # docker: missing (support.make_settings)
        with TestClient(create_app(settings), base_url="http://127.0.0.1:3001") as client:
            headers = {"X-MAA-WebUI": "1"}
            rev = client.get("/api/config").json()["rev"]
            bad = [
                ({"container": {"name": "other"}}, "container.name"),  # docker cannot be asked: not taken
                ({"container": {"name": "a b"}}, "container.name"),
                ({"container": {"start": "yes"}}, "container.start"),
                ({"container": {"stop_delay_minutes": 0}}, "container.stop_delay_minutes"),
                ({"container": {"stop_delay_minutes": 121}}, "container.stop_delay_minutes"),
                ({"connection": {"container": "other"}}, "connection.container"),
            ]
            for config, field in bad:
                with self.subTest(config=config):
                    response = client.put("/api/config", json={"config": config, "rev": rev}, headers=headers)
                    self.assertEqual((response.status_code, response.json().get("field")), (400, field), response.text)
            response = client.put("/api/config", json={"config": {"container": {"start": True, "stop": True, "stop_delay_minutes": 120}}, "rev": rev}, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["config"]["container"], {"name": None, "start": True, "stop": True, "stop_delay_minutes": 120})
            state = client.get("/api/state").json()
            self.assertEqual(state["container"], {"configured": True, "available": False, "stop_at": None})
            for path in ("/api/state", "/api/config", "/api/catalog", "/api/log", "/", "/settings"):
                with self.subTest(path=path):
                    self.assertNotIn(NAME, client.get(path).text)
            self.assertEqual(client.get("/api/containers").json(), {"current": NAME, "containers": [], "problem": "missing"})

if __name__ == "__main__":
    unittest.main()

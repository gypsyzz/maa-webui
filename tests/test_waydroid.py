"""Waydroid as the device (DESIGN 9.5) with a fake waydroid, a fake adb that follows it and fakes for systemd-run,
systemctl and journalctl: started and waited for before a run, its own address everywhere, a plain adb device for
maa-cli, and `waydroid session stop` only for 任务完成后: 退出容器."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shlex
import signal
import time
import unittest
from datetime import datetime
from pathlib import Path
from typing import Any

from support import TESTS_DIR, TempDirMixin, make_wrapper, write_json

from maa_webui.controller import Controller
from maa_webui.util import ApiError
from maa_webui.waydroid import UNAUTHORIZED_LINE, Status, parse_status

IP = "192.168.240.112"
ADDRESS = f"{IP}:5555"
OTHER = "127.0.0.1:5555"  # an address in the settings that is not Waydroid's own
LIKELY = "likely cause: nobody is logged in to the desktop, and Waydroid needs a Wayland session"


def fake(directory: Path, name: str, script: str, env: dict[str, str]) -> str:
    exports = "".join(f"export {key}={shlex.quote(value)}\n" for key, value in env.items())
    return str(make_wrapper(directory, name, TESTS_DIR / script, exports))


def alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except (OSError, IndexError):
        return False


class StatusTest(unittest.TestCase):
    def test_parse_status(self) -> None:
        stopped = "Session:\tSTOPPED\nVendor type:\tMAINLINE\n"
        running = f"Session:\tRUNNING\nContainer:\tRUNNING\nVendor type:\tMAINLINE\nIP address:\t{IP}\nSession user:\tuser(1000)\nWayland display:\twayland-0\n"
        self.assertEqual(parse_status(stopped), Status(running=False))
        self.assertEqual(parse_status(running), Status(running=True, address=ADDRESS))
        self.assertEqual(parse_status(running.replace(IP, "UNKNOWN")), Status(running=True, address=""))
        self.assertEqual(parse_status('Waydroid is not initialized, run "waydroid init"\n'), Status(initialized=False))
        self.assertEqual(parse_status(running.replace(IP, "1.2.3.4; x")), Status(running=True, address=""))


class WaydroidTestBase(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.world = self.tmp / "waydroid.json"
        self.waydroid_log = self.tmp / "waydroid.jsonl"
        self.adb_log = self.tmp / "adb.jsonl"
        self.systemd_state = self.tmp / "systemd" / "state.json"
        self.systemd_log = self.tmp / "systemd.jsonl"
        self.set_world(False)
        self.addCleanup(self.end_sessions)

    def set_world(self, running: bool, **extra: Any) -> None:
        write_json(self.world, {"running": running, "ip": IP, "start": {"address_after": 0.3, "boot_after": 0.5, "fail": None}, **extra})

    def change_world(self, **changes: Any) -> None:
        state = json.loads(self.world.read_text())
        state.update(changes)
        tmp = self.world.with_suffix(".tmp")
        tmp.write_text(json.dumps(state))
        os.replace(tmp, self.world)

    def end_sessions(self) -> None:
        """No fake session outlives its test."""
        pids = [json.loads(self.world.read_text()).get("session_pid")]
        if self.systemd_state.exists():
            pids += [unit["pid"] for unit in json.loads(self.systemd_state.read_text())["units"].values()]
        self.change_world(running=False)
        for pid in pids:
            if pid:
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)

    async def controller(self, systemd: bool = True, systemd_fail: str = "", address: str = "", **overrides: Any) -> Controller:
        bin_dir = self.tmp / "wbin"
        bin_dir.mkdir(exist_ok=True)
        waydroid = fake(bin_dir, "waydroid", "fake_waydroid.py", {"FAKE_WAYDROID_WORLD": str(self.world), "FAKE_WAYDROID_LOG": str(self.waydroid_log)})
        adb = fake(bin_dir, "adb", "fake_adb.py", {"FAKE_WAYDROID_WORLD": str(self.world), "FAKE_ADB_LOG": str(self.adb_log)})
        systemd_dir = self.systemd_state.parent
        systemd_dir.mkdir(exist_ok=True)
        for role in ("systemd-run", "systemctl", "journalctl"):
            env = {"FAKE_SYSTEMD_ROLE": role, "FAKE_SYSTEMD_STATE": str(self.systemd_state), "FAKE_SYSTEMD_LOG": str(self.systemd_log)}
            fake(systemd_dir, role, "fake_systemd.py", {**env, "FAKE_SYSTEMD_FAIL": systemd_fail} if systemd_fail else env)
        settings = self.make_settings(waydroid_bin=waydroid, adb_bin=adb, systemd_run_bin=str(systemd_dir / "systemd-run") if systemd else str(self.tmp / "no-systemd-run"), **overrides)
        controller = Controller(settings)
        controller.waydroid.boot_timeout = 3
        controller.waydroid.settle = 0.1
        controller.waydroid.poll = 0.05
        controller.waydroid.unauthorized_note = 0.2
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 30)
        await controller.store.update_config({"connection": {"preset": "Waydroid", "adb_path": adb, "address": address}}, check_rev=False)
        return controller

    @staticmethod
    def calls(path: Path) -> list[list[str]]:
        return [json.loads(line)["argv"] for line in path.read_text().splitlines()] if path.exists() else []

    def waydroid_calls(self) -> list[list[str]]:
        return self.calls(self.waydroid_log)

    def assert_never_stopped(self) -> None:
        self.assertNotIn(["session", "stop"], self.waydroid_calls())

    @staticmethod
    def texts(controller: Controller) -> list[str]:
        return [line.text for line in controller.runner.lines_after(0)]

    async def run_task(self, controller: Controller) -> dict[str, Any]:
        run = await controller.start_task(controller.store.tasks[1]["id"])
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        return run

    async def run_queue(self, controller: Controller) -> dict[str, Any]:
        run = await controller.start_queue()
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        return run

    async def wait_for_line(self, controller: Controller, prefix: str) -> None:
        for _ in range(300):
            if any(text.startswith(prefix) for text in self.texts(controller)):
                return
            await asyncio.sleep(0.02)
        self.fail(f"no line {prefix!r} in {self.texts(controller)}")

    async def stop_now(self, controller: Controller) -> None:
        """The scheduler's tick right after a run (its loop is not running in the tests), and the stop it starts."""
        await controller.scheduler.tick()
        if controller.scheduler._container_task is not None:
            await asyncio.wait_for(controller.scheduler._container_task, 10)


class StartTest(WaydroidTestBase):
    async def test_running_and_booted_one_line_and_a_plain_adb_device(self) -> None:
        self.set_world(True)
        controller = await self.controller()
        await controller.store.update_config({"post_action": "exit_game"}, check_rev=False)
        await self.run_queue(controller)
        self.assertEqual(controller.runner.exit_code, 0)
        texts = self.texts(controller)
        self.assertEqual([text for text in texts if text.startswith("waydroid:")], [f"waydroid: running and booted ({ADDRESS})"])
        record = self.records()[0]
        # maa-cli gets an adb device: it neither starts nor stops Waydroid, and the CloseDown closes the game only.
        self.assertEqual(record["profile"]["connection"], {"preset": "ADB", "adb_path": controller.store.config["connection"]["adb_path"], "address": ADDRESS, "config": "Waydroid"})
        self.assertEqual(record["run"]["tasks"][-1], {"type": "CloseDown", "params": {}})
        self.assertEqual(controller.store.config["connection"]["preset"], "Waydroid")
        self.assertEqual(self.waydroid_calls(), [["status"]])
        self.assertFalse(any(OTHER in " ".join(call) for call in self.calls(self.adb_log)))
        self.assertIsNone(controller.scheduler.container_stop_at)
        await controller.store.update_config({"connection": {"config": "General"}}, check_rev=False)
        await self.run_task(controller)
        self.assertEqual(self.records()[1]["profile"]["connection"]["config"], "General")

    async def test_off_started_as_a_user_unit_and_left_running(self) -> None:
        controller = await self.controller()
        run = await controller.start_task(controller.store.tasks[1]["id"])
        self.assertEqual(run["state"], "starting")  # the request returned while Waydroid started
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        self.assertEqual(controller.runner.exit_code, 0)
        texts = self.texts(controller)
        lines = ["waydroid: not running; starting it", "waydroid: waiting for Android to boot (at most 3 s)", "waydroid: booted; waiting another 0.1 s", f"waydroid: ready ({ADDRESS})"]
        self.assertEqual([text for text in texts if text.startswith("waydroid:")], lines)
        self.assertLess(texts.index(lines[-1]), next(index for index, text in enumerate(texts) if text.startswith("$ ")))
        started = [json.loads(line) for line in self.systemd_log.read_text().splitlines() if json.loads(line)["role"] == "systemd-run"]
        self.assertEqual([entry["argv"] for entry in started], [["--user", "--collect", "--unit=maa-webui-waydroid", controller.settings.waydroid_bin, "session", "start"]])
        self.assertEqual(self.records()[0]["profile"]["connection"]["address"], ADDRESS)
        # The session outlives the run and the web service.
        await controller.shutdown()
        state = json.loads(self.world.read_text())
        self.assertTrue(state["running"] and alive(state["session_pid"]))
        self.assert_never_stopped()

    async def test_a_session_that_ends_before_its_address(self) -> None:
        self.set_world(False, start={"fail": "ERROR: Wayland socket 'wayland-0' does not exist"})
        controller = await self.controller()
        controller.waydroid.boot_timeout = 30
        started = time.monotonic()
        await self.run_task(controller)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNone(controller.runner.exit_code)
        self.assertIn(f"waydroid: its session ended before Android was up (ERROR: Wayland socket 'wayland-0' does not exist); {LIKELY}; maa was not started", self.texts(controller))
        self.assertEqual(self.records(), [])

    async def test_without_systemd_run_a_process_that_survives(self) -> None:
        controller = await self.controller(systemd=False)
        await self.run_task(controller)
        self.assertEqual(controller.runner.exit_code, 0)
        self.assertIn(f"waydroid: no user unit ({self.tmp / 'no-systemd-run'} not found); starting it as a process of this service, its output in waydroid-session.log", self.texts(controller))
        process = controller.waydroid._process
        assert process is not None
        await controller.shutdown()
        self.assertIsNone(process.poll())  # still running after the run and the service
        self.assertEqual(json.loads(self.world.read_text())["session_pid"], process.pid)
        self.assertIn("Android with user 0 is ready", (self.tmp / "data" / "waydroid-session.log").read_text())
        self.change_world(running=False)
        self.assertEqual(await asyncio.to_thread(process.wait, 10), 0)
        self.assert_never_stopped()

    async def test_without_a_user_manager_and_a_process_that_ends(self) -> None:
        self.set_world(False, start={"fail": "ERROR: WAYLAND_DISPLAY is not set"})
        controller = await self.controller(systemd_fail="Failed to connect to bus: No medium found")
        controller.waydroid.boot_timeout = 30
        await self.run_task(controller)
        texts = self.texts(controller)
        self.assertIn("waydroid: no user unit (systemd-run failed: Failed to connect to bus: No medium found); starting it as a process of this service, its output in waydroid-session.log", texts)
        self.assertIn(f"waydroid: its session ended before Android was up (ERROR: WAYLAND_DISPLAY is not set); {LIKELY}; maa was not started", texts)

    async def test_cancel_during_the_wait(self) -> None:
        self.set_world(False, start={"address_after": 60, "boot_after": 60})
        controller = await self.controller()
        controller.waydroid.boot_timeout = 60
        await controller.start_task(controller.store.tasks[1]["id"])
        await self.wait_for_line(controller, "waydroid: waiting for Android")
        self.assertEqual(controller.state()["run"]["state"], "starting")
        with self.assertRaises(ApiError) as ctx:  # no address yet: adb is not asked
            await controller.screenshot()
        self.assertEqual((ctx.exception.status, ctx.exception.message, ctx.exception.code), (503, "Waydroid is being started or stopped", None))
        self.assertFalse([call for call in self.calls(self.adb_log) if OTHER in call])
        started = time.monotonic()
        await controller.runner.stop()
        await asyncio.wait_for(controller.runner.wait_idle(), 5)
        self.assertLess(time.monotonic() - started, 2)
        self.assertIn("run stopped while waiting for Waydroid; maa was not started", self.texts(controller))
        self.assertEqual(self.records(), [])
        self.assert_never_stopped()

    async def test_forced_timer_cancels_the_wait(self) -> None:
        self.set_world(False, start={"address_after": 60, "boot_after": 60})
        controller = await self.controller()
        controller.waydroid.boot_timeout = 60
        items = [{"enabled": True, "time": "07:00"}] + [{"enabled": False, "time": "00:00"}] * 7
        await controller.store.update_config({"timers": {"force": True, "items": items}}, check_rev=False)
        await controller.start_task(controller.store.tasks[1]["id"])
        await self.wait_for_line(controller, "waydroid: waiting for Android")
        await asyncio.wait_for(controller.scheduler.tick(datetime(2026, 12, 15, 7, 0, 5).astimezone()), 10)
        self.assertEqual(controller.runner.kind, "queue")  # the timer's run now waits for Waydroid in turn
        self.assertIn("run stopped while waiting for Waydroid; maa was not started", self.texts(controller))
        await controller.runner.stop()
        await asyncio.wait_for(controller.runner.wait_idle(), 5)
        self.assertEqual(len([call for call in self.calls(self.systemd_log) if call[:1] == ["--user"] and "--collect" in call]), 1)  # one start

    async def test_unauthorized_once_then_its_reason(self) -> None:
        self.set_world(True, unauthorized=True)
        controller = await self.controller()
        controller.waydroid.boot_timeout = 1
        await self.run_task(controller)
        texts = self.texts(controller)
        self.assertEqual(texts.count(UNAUTHORIZED_LINE), 1)
        self.assertIn("waydroid: adb was not allowed to debug Android within 1 s: accept the prompt Allow USB debugging? in the Waydroid window; maa was not started", texts)
        # Accepted while it waits: ready.
        controller.waydroid.boot_timeout = 10
        await controller.start_task(controller.store.tasks[1]["id"])
        for _ in range(300):
            if self.texts(controller).count(UNAUTHORIZED_LINE) == 2:
                break
            await asyncio.sleep(0.02)
        self.change_world(unauthorized=False)
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        self.assertEqual(controller.runner.exit_code, 0)
        self.assertEqual(self.texts(controller).count(UNAUTHORIZED_LINE), 2)  # once per run
        self.assertIn(f"waydroid: ready ({ADDRESS})", self.texts(controller))

    async def test_updates_never_touch_it(self) -> None:
        controller = await self.controller()
        await controller.store.update_config({"post_action": "exit_container"}, check_rev=False)
        await controller.start_update("all")
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        await self.stop_now(controller)
        self.assertEqual(self.waydroid_calls(), [])
        self.assertFalse(self.systemd_log.exists())
        self.assertFalse([text for text in self.texts(controller) if text.startswith("waydroid:")])


class AddressTest(WaydroidTestBase):
    async def test_an_address_in_the_settings_is_used_as_it_is(self) -> None:
        """Never corrected, also when it is not Waydroid's: the test names Waydroid's own, the run says how to use that."""
        self.set_world(True)
        controller = await self.controller(touch=True, address=OTHER)
        result = await controller.test_connection()
        self.assertFalse(result["ok"])
        self.assertEqual(result["steps"][0], {"name": "waydroid", "ok": True, "detail": f"running, its own address is {ADDRESS}"})
        self.assertEqual([(step["name"], step["ok"]) for step in result["steps"]][-1], ("connect", False))
        with self.assertRaises(ApiError):
            await controller.screenshot()
        controller.waydroid.boot_timeout = 0.5
        await self.run_task(controller)
        self.assertIn(f"waydroid: adb did not reach Android at {OTHER}, the address under Settings → Connection, within 0.5 s; leave that empty to use Waydroid's own; maa was not started", self.texts(controller))
        self.assertEqual(self.records(), [])
        self.assertEqual(controller.store.config["connection"]["address"], OTHER)
        self.assertFalse([call for call in self.calls(self.adb_log) if ADDRESS in call])
        # The right one typed in works like an empty one, and is what maa-cli gets.
        await controller.store.update_config({"connection": {"address": ADDRESS}}, check_rev=False)
        controller.waydroid.boot_timeout = 3
        self.assertTrue((await controller.test_connection())["ok"])
        await self.run_task(controller)
        self.assertEqual(self.records()[-1]["profile"]["connection"]["address"], ADDRESS)
        self.assert_never_stopped()

    async def test_its_own_address_for_the_test_the_screenshot_and_touch(self) -> None:
        self.set_world(True)
        controller = await self.controller(touch=True)
        result = await controller.test_connection()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["steps"][0], {"name": "waydroid", "ok": True, "detail": f"running, its own address is {ADDRESS}"})
        self.assertEqual([step["name"] for step in result["steps"]], ["waydroid", "adb", "connect", "device", "boot_completed"])
        self.assertTrue((await controller.screenshot()).startswith(b"\x89PNG"))
        self.assertEqual(await controller.touch({"action": "key", "key": "back"}), {"ok": True})
        calls = self.calls(self.adb_log)
        self.assertIn(["-s", ADDRESS, "exec-out", "screencap", "-p"], calls)
        self.assertIn(["-s", ADDRESS, "shell", "input", "keyevent", "4"], calls)
        self.assertFalse([call for call in calls if OTHER in call])
        self.assertFalse(controller.state()["setup_hint"])
        self.assert_never_stopped()

    async def test_a_running_status_is_kept_until_adb_fails(self) -> None:
        self.set_world(True)
        controller = await self.controller()
        for _ in range(3):
            await controller.screenshot()
            await asyncio.sleep(0.02)
        self.assertEqual(self.waydroid_calls().count(["status"]), 1)
        # Its address changes (a restart of Waydroid): adb fails at the old one, which is then dropped.
        self.change_world(ip="192.168.240.113")
        await asyncio.sleep(1.1)  # past the one-second sharing of screenshots
        with self.assertRaises(ApiError) as ctx:
            await controller.screenshot()
        self.assertEqual(ctx.exception.status, 503)
        self.assertNotEqual(ctx.exception.code, "container_off")
        await controller.screenshot()
        self.assertIn(["-s", "192.168.240.113:5555", "exec-out", "screencap", "-p"], self.calls(self.adb_log))

    async def test_off_says_so_and_starts_nothing(self) -> None:
        controller = await self.controller(touch=True)
        with self.assertRaises(ApiError) as ctx:
            await controller.screenshot()
        self.assertEqual((ctx.exception.status, ctx.exception.message, ctx.exception.code), (503, "Waydroid is not running; a run that uses the device starts it", "container_off"))
        result = await controller.test_connection()
        self.assertEqual(result, {"ok": False, "steps": [{"name": "waydroid", "ok": False, "detail": "Waydroid is not running; a run that uses the device starts it"}]})
        with self.assertRaises(ApiError) as ctx:
            await controller.touch({"action": "key", "key": "back"})
        self.assertEqual((ctx.exception.status, ctx.exception.message), (503, "Waydroid is not running; a run that uses the device starts it"))
        self.assertEqual({tuple(call) for call in self.waydroid_calls()}, {("status",)})
        self.assertFalse(self.systemd_log.exists())


class ExitContainerTest(WaydroidTestBase):
    """任务完成后: 退出容器 (post_action exit_container): no CloseDown, Waydroid stopped when the list has ended by itself."""

    async def exiting(self) -> Controller:
        self.set_world(True)
        controller = await self.controller()
        await controller.store.update_config({"post_action": "exit_container"}, check_rev=False)
        return controller

    async def test_the_list_ends_then_waydroid_stops(self) -> None:
        controller = await self.exiting()
        await self.run_queue(controller)
        self.assertNotIn("CloseDown", [task["type"] for task in self.records()[0]["run"]["tasks"]])
        self.assertIn("waydroid: stopping it now (任务完成后: 退出容器)", self.texts(controller))
        await self.stop_now(controller)
        self.assertIn("waydroid: stopped (adb disconnect, waydroid session stop)", self.texts(controller))
        self.assertFalse(json.loads(self.world.read_text())["running"])
        disconnect = next(json.loads(line)["at"] for line in self.adb_log.read_text().splitlines() if json.loads(line)["argv"] == ["disconnect", ADDRESS])
        stop = next(json.loads(line)["at"] for line in self.waydroid_log.read_text().splitlines() if json.loads(line)["argv"] == ["session", "stop"])
        self.assertLess(disconnect, stop)
        self.assertIsNone(controller.scheduler.container_stop_at)
        with self.assertRaises(ApiError) as ctx:
            await controller.screenshot()
        self.assertEqual(ctx.exception.code, "container_off")

    async def test_also_after_a_failed_task(self) -> None:
        controller = await self.exiting()
        controller.settings.extra_env["FAKE_MAA_MODE"] = "fail"
        await self.run_queue(controller)
        self.assertEqual(controller.runner.exit_code, 1)
        await self.stop_now(controller)
        self.assertIn(["session", "stop"], self.waydroid_calls())

    async def test_not_after_a_stop_nor_a_single_task(self) -> None:
        controller = await self.exiting()
        controller.settings.extra_env["FAKE_MAA_HOLD"] = "30"
        await controller.start_queue()
        await self.wait_for_line(controller, "Connected")
        await controller.runner.stop()
        await asyncio.wait_for(controller.runner.wait_idle(), 10)
        del controller.settings.extra_env["FAKE_MAA_HOLD"]
        await self.run_task(controller)
        await self.stop_now(controller)
        self.assertIsNone(controller.scheduler.container_stop_at)
        self.assertFalse([text for text in self.texts(controller) if "stopping it now" in text])
        self.assert_never_stopped()

    async def test_a_run_started_right_after_cancels_it(self) -> None:
        controller = await self.exiting()
        await self.run_queue(controller)
        await controller.start_task(controller.store.tasks[1]["id"])
        self.assertIn("waydroid: planned stop cancelled, a run has started", self.texts(controller))
        await self.stop_now(controller)
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        self.assert_never_stopped()
        self.assertTrue(json.loads(self.world.read_text())["running"])

    async def test_nothing_to_stop_closes_the_game(self) -> None:
        controller = await self.exiting()
        await controller.store.update_config({"connection": {"preset": "ADB", "address": ADDRESS}}, check_rev=False)
        await self.run_queue(controller)
        self.assertEqual(self.records()[0]["run"]["tasks"][-1], {"type": "CloseDown", "params": {}})
        self.assertIn("任务完成后: 退出容器: there is no container to stop (none is chosen under Settings → Container, and the preset is not Waydroid); the game is closed instead", self.texts(controller))
        await self.stop_now(controller)
        self.assertIsNone(controller.scheduler.container_stop_at)
        self.assertEqual(self.waydroid_calls(), [])


if __name__ == "__main__":
    unittest.main()

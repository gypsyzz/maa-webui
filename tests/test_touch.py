"""Touch input from the screenshot panel (DESIGN 9.3): validation, off by default, refused during a run, the exact adb
argument lists, and no shared picture from before an action."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
import unittest
import warnings
from pathlib import Path

from support import TESTS_DIR, TempDirMixin, write_json

from maa_webui.controller import Controller
from maa_webui.settings import Settings
from maa_webui.touch import NO_PICTURE, input_words
from maa_webui.util import ApiError, ValidationError

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui.app import create_app

ADDRESS = "127.0.0.1:5555"
SIZE = (1280, 720)
WRITE = {"X-MAA-WebUI": "1"}


def adb_wrapper(path: Path, env: dict[str, str]) -> str:
    exports = "".join(f"export {key}={shlex.quote(value)}\n" for key, value in env.items())
    path.write_text(f'#!/bin/sh\n{exports}exec {shlex.quote(sys.executable)} {shlex.quote(str(TESTS_DIR / "fake_adb.py"))} "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return str(path)


class ValidationTest(unittest.TestCase):
    def test_words(self) -> None:
        self.assertEqual(input_words({"action": "tap", "x": 0, "y": 719}, SIZE), ["input", "tap", "0", "719"])
        self.assertEqual(input_words({"action": "swipe", "x1": 1279, "y1": 0, "x2": 5, "y2": 6, "duration_ms": 50}, SIZE), ["input", "swipe", "1279", "0", "5", "6", "50"])
        self.assertEqual(input_words({"action": "swipe", "x1": 9, "y1": 9, "x2": 9, "y2": 9, "duration_ms": 3000}, SIZE), ["input", "swipe", "9", "9", "9", "9", "3000"])  # a long press
        self.assertEqual(input_words({"action": "key", "key": "back"}, None), ["input", "keyevent", "4"])  # no picture needed

    def test_rejected(self) -> None:
        tap = {"action": "tap", "x": 10, "y": 10}
        swipe = {"action": "swipe", "x1": 1, "y1": 2, "x2": 3, "y2": 4, "duration_ms": 300}
        cases = [
            ({}, "action"),
            ({"action": "text", "text": "x"}, "action"),
            ({"action": ["tap"]}, "action"),
            ({**tap, "x": True}, "x"),
            ({**tap, "y": 1.0}, "y"),
            ({**tap, "x": "10"}, "x"),
            ({**tap, "x": None}, "x"),
            ({**tap, "x": -1}, "x"),
            ({**tap, "x": 1280}, "x"),
            ({**tap, "y": 720}, "y"),
            ({"action": "tap", "x": 1}, "y"),
            ({**tap, "z": 1}, "z"),
            ({**tap, "duration_ms": 100}, "duration_ms"),
            ({**swipe, "duration_ms": 49}, "duration_ms"),
            ({**swipe, "duration_ms": 3001}, "duration_ms"),
            ({**swipe, "duration_ms": False}, "duration_ms"),
            ({**swipe, "y2": 10**9}, "y2"),
            ({"action": "key", "key": "home"}, "key"),
            ({"action": "key", "key": "back; reboot"}, "key"),
            ({"action": "key", "key": 4}, "key"),
            ({"action": "key", "key": "back", "x": 1}, "x"),
        ]
        for body, field in cases:
            with self.subTest(body=body), self.assertRaises(ValidationError) as ctx:
                input_words(body, SIZE)
            self.assertEqual((ctx.exception.status, ctx.exception.field), (400, field))
        with self.assertRaises(ApiError) as ctx:
            input_words(tap, None)
        self.assertEqual((ctx.exception.status, ctx.exception.message), (409, NO_PICTURE))

    def test_setting(self) -> None:
        self.assertFalse(Settings.from_env({}).touch)
        self.assertFalse(Settings.from_env({"MAA_WEBUI_TOUCH": "yes"}).touch)
        self.assertTrue(Settings.from_env({"MAA_WEBUI_TOUCH": "1"}).touch)


class ControllerTouchTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.adb_log = self.tmp / "adb.jsonl"
        self.device = self.tmp / "device.json"
        write_json(self.device, {"running": True, "boot_at": 0})
        adb = adb_wrapper(self.tmp / "adb", {"FAKE_ADB_LOG": str(self.adb_log), "FAKE_ADB_SIZE": "1280x720", "FAKE_DOCKER_STATE": str(self.device)})
        self.controller = Controller(self.make_settings(adb_bin=adb, touch=True, extra_env={"FAKE_MAA_SLEEP": "0.02", "FAKE_MAA_HOLD": "30"}))
        await self.controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, self.controller.shutdown(), 30)

    def adb_calls(self) -> list[list[str]]:
        return [json.loads(line)["argv"] for line in self.adb_log.read_text().splitlines()] if self.adb_log.exists() else []

    async def test_actions_and_exact_adb_arguments(self) -> None:
        with self.assertRaises(ApiError) as ctx:
            await self.controller.touch({"action": "tap", "x": 1, "y": 1})
        self.assertEqual((ctx.exception.status, ctx.exception.message), (409, NO_PICTURE))
        await self.controller.screenshot()
        self.assertEqual(self.controller.screenshots.size, (1280, 720))
        await self.controller.touch({"action": "tap", "x": 100, "y": 200})
        await self.controller.touch({"action": "swipe", "x1": 1, "y1": 2, "x2": 1000, "y2": 700, "duration_ms": 450})
        await self.controller.touch({"action": "key", "key": "back"})
        inputs = [call for call in self.adb_calls() if "input" in call]
        self.assertEqual(
            inputs,
            [
                ["-s", ADDRESS, "shell", "input", "tap", "100", "200"],
                ["-s", ADDRESS, "shell", "input", "swipe", "1", "2", "1000", "700", "450"],
                ["-s", ADDRESS, "shell", "input", "keyevent", "4"],
            ],
        )

    async def test_no_picture_from_before_an_action(self) -> None:
        def screencaps() -> int:
            return sum(1 for call in self.adb_calls() if call[-3:] == ["exec-out", "screencap", "-p"])

        await self.controller.screenshot()
        await self.controller.screenshot()
        self.assertEqual(screencaps(), 1)  # shared within one second
        await self.controller.touch({"action": "tap", "x": 1, "y": 1})
        await self.controller.screenshot()
        self.assertEqual(screencaps(), 2)  # not the picture from before the tap
        await self.controller.screenshot()
        self.assertEqual(screencaps(), 2)

    async def test_refused_during_a_run_and_a_container_start_or_stop(self) -> None:
        await self.controller.screenshot()
        await self.controller.start_task(self.controller.store.tasks[1]["id"])
        with self.assertRaises(ApiError) as ctx:
            await self.controller.touch({"action": "key", "key": "back"})
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("a task is running", ctx.exception.message)
        await self.controller.runner.stop()
        await asyncio.wait_for(self.controller.runner.wait_idle(), 10)
        self.controller.runner.reserve("update", "core")  # an update does not block it
        await self.controller.touch({"action": "key", "key": "back"})
        self.controller.runner.release("test", "info")
        async with self.controller.container.lock:
            with self.assertRaises(ApiError) as ctx:
                await self.controller.touch({"action": "key", "key": "back"})
        self.assertEqual((ctx.exception.status, ctx.exception.message), (409, "the device's container is being started or stopped"))
        self.assertEqual(sum(1 for call in self.adb_calls() if "input" in call), 1)

    async def test_allowed_while_the_run_is_paused(self) -> None:
        await self.controller.screenshot()
        await self.controller.start_task(self.controller.store.tasks[1]["id"])
        runner = self.controller.runner
        while not any(line.text == "Connected" for line in runner.lines_after(0)):
            await asyncio.sleep(0.02)
        with self.assertRaises(ApiError) as ctx:
            await self.controller.touch({"action": "tap", "x": 10, "y": 20})
        self.assertEqual((ctx.exception.status, ctx.exception.message), (409, "a task is running; touch input is possible again when it has ended or is paused"))
        runner.pause()
        await self.controller.touch({"action": "tap", "x": 10, "y": 20})
        await self.controller.touch({"action": "key", "key": "back"})
        async with self.controller.container.lock:  # the other rules stay
            with self.assertRaises(ApiError) as ctx:
                await self.controller.touch({"action": "key", "key": "back"})
        self.assertEqual(ctx.exception.status, 409)
        runner.resume()
        with self.assertRaises(ApiError) as ctx:
            await self.controller.touch({"action": "tap", "x": 10, "y": 20})
        self.assertEqual(ctx.exception.status, 409)
        runner.pause()
        await runner.stop()  # stopping: not paused any more
        with self.assertRaises(ApiError) as ctx:
            await self.controller.touch({"action": "tap", "x": 10, "y": 20})
        self.assertEqual(ctx.exception.status, 409)
        await asyncio.wait_for(runner.wait_idle(), 10)
        inputs = [call for call in self.adb_calls() if "input" in call]
        self.assertEqual(inputs, [["-s", ADDRESS, "shell", "input", "tap", "10", "20"], ["-s", ADDRESS, "shell", "input", "keyevent", "4"]])

    async def test_device_gone(self) -> None:
        await self.controller.screenshot()
        write_json(self.device, {"running": False, "boot_at": None})
        with self.assertRaises(ApiError) as ctx:
            await self.controller.touch({"action": "tap", "x": 5, "y": 5})
        self.assertEqual((ctx.exception.status, ctx.exception.message), (503, f"adb input failed: error: device '{ADDRESS}' not found"))


class ApiTouchTest(TempDirMixin, unittest.TestCase):
    def test_off_by_default(self) -> None:
        self.make_tmp()
        with TestClient(create_app(self.make_settings()), base_url="http://127.0.0.1:3001") as client:
            self.assertFalse(client.get("/api/state").json()["touch"])
            client.get("/api/screenshot.png")
            response = client.post("/api/touch", json={"action": "tap", "x": 0, "y": 0}, headers=WRITE)
            self.assertEqual(response.status_code, 403)
            self.assertIn("MAA_WEBUI_TOUCH=1", response.json()["error"])

    def test_on(self) -> None:
        self.make_tmp()
        with TestClient(create_app(self.make_settings(touch=True)), base_url="http://127.0.0.1:3001") as client:
            self.assertTrue(client.get("/api/state").json()["touch"])
            self.assertEqual(client.post("/api/touch", json={"action": "key", "key": "back"}).status_code, 403)  # the usual guard for changing requests
            response = client.post("/api/touch", json={"action": "tap", "x": 0, "y": 0}, headers=WRITE)
            self.assertEqual((response.status_code, response.json()["error"]), (409, NO_PICTURE))
            self.assertEqual(client.get("/api/screenshot.png").status_code, 200)
            self.assertEqual(client.post("/api/touch", json={"action": "tap", "x": 0, "y": 0}, headers=WRITE).json(), {"ok": True})
            response = client.post("/api/touch", json={"action": "tap", "x": 1, "y": 0}, headers=WRITE)  # the fake picture is 1x1
            self.assertEqual((response.status_code, response.json()["field"]), (400, "x"))
            self.assertEqual(client.post("/api/touch", content=b"[1]", headers={**WRITE, "Content-Type": "application/json"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()

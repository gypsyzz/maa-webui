"""The timer switch (DESIGN 12.4): off, no timer starts a run (normal, forced, deferred), every start by hand works,
a run that is active goes on; kept in state.json; the API, and the main instance passing it on to the others."""

from __future__ import annotations

import asyncio
import json
import threading
import unittest
import warnings
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from support import TempDirMixin, free_port, write_json
from test_container import ContainerTestBase

from maa_webui.controller import Controller
from maa_webui.settings import PACKAGE_DIR

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui.app import create_app
from maa_webui.gateway import GatewaySettings, create_gateway

WRITE = {"X-MAA-WebUI": "1"}
SWITCHED_OFF = "timers switched off: timed runs do not start; starting by hand works as before"


def local(hour: int, minute: int, second: int = 5) -> datetime:
    return datetime(2026, 12, 15, hour, minute, second).astimezone()


def timer_items(hhmm: str) -> list[dict[str, Any]]:
    return [{"enabled": True, "time": hhmm}] + [{"enabled": False, "time": "00:00"}] * 7


class SwitchTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.controller = await self.make_controller()

    async def make_controller(self, **env: str) -> Controller:
        settings = self.make_settings(extra_env={"FAKE_MAA_SLEEP": env.get("sleep", "0.02"), "FAKE_MAA_HOLD": env.get("hold", "30"), "FAKE_MAA_RECORD": str(self.tmp / "record.jsonl")})
        controller = Controller(settings)
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 30)
        return controller

    def texts(self, controller: Controller | None = None) -> list[str]:
        return [line.text for line in (controller or self.controller).runner.lines_after(0)]

    async def until(self, text: str) -> None:
        for _ in range(300):
            if text in self.texts():
                return
            await asyncio.sleep(0.02)
        self.fail(f"no line {text!r}")

    async def stop_run(self) -> None:
        await self.controller.runner.stop()
        await asyncio.wait_for(self.controller.runner.wait_idle(), 10)

    def task_id(self) -> str:
        return self.controller.store.tasks[1]["id"]

    async def test_every_start_by_hand_works_while_off(self) -> None:
        await self.controller.set_enabled(False)
        self.assertIn(SWITCHED_OFF, self.texts())
        for start, kind in (
            (lambda: self.controller.start_queue(), "queue"),
            (lambda: self.controller.start_task(self.task_id(), False), "task"),
            (lambda: self.controller.start_niuza("GreenTicket@Store@Begin", {}, False), "niuza"),
            (lambda: self.controller.start_update("core"), "update"),
        ):
            with self.subTest(kind=kind):
                run = await start()
                self.assertEqual(run["kind"], kind)
                if kind == "update":
                    await asyncio.wait_for(self.controller.runner.wait_idle(), 10)
                    self.assertEqual(self.controller.runner.exit_code, 0)
                else:
                    await self.until("Connected")
                    await self.stop_run()

    async def test_switching_off_never_stops_a_run(self) -> None:
        await self.controller.start_task(self.task_id(), False)
        await self.until("Connected")
        state = await self.controller.set_enabled(False)
        self.assertFalse(state["enabled"])
        await asyncio.sleep(0.3)
        self.assertEqual((self.controller.runner.state, self.controller.runner.kind), ("running", "task"))
        await self.stop_run()

    async def test_switching_off_during_an_update(self) -> None:
        controller = await self.make_controller(sleep="0.4")
        await controller.start_update("all")
        await controller.set_enabled(False)
        self.assertEqual((controller.runner.state, controller.runner.kind), ("running", "update"))
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        self.assertEqual(controller.runner.exit_code, 0)

    async def test_a_timer_due_while_off_does_nothing_and_counts_as_fired(self) -> None:
        await self.controller.store.update_config({"timers": {"force": False, "items": timer_items("07:00")}}, check_rev=False)
        await self.controller.set_enabled(False)
        self.assertTrue(await self.controller.scheduler.tick(local(7, 0)))
        self.assertIn("timer 07:00: skipped, timers are switched off", self.texts())
        self.assertTrue(self.controller.runner.idle)
        self.assertIn("2026-12-15T07:00", self.controller.scheduler.fired)
        # Switched on a moment later: the slot has fired, nothing starts.
        await self.controller.set_enabled(True)
        self.assertIn("timers switched on", self.texts())
        self.assertFalse(await self.controller.scheduler.tick(local(7, 0, 40)))
        self.assertTrue(self.controller.runner.idle)
        self.assertFalse([text for text in self.texts() if "starting the task queue" in text])

    async def test_a_forced_timer_while_off_leaves_a_run_alone(self) -> None:
        await self.controller.store.update_config({"timers": {"force": True, "items": timer_items("07:00")}}, check_rev=False)
        await self.controller.start_task(self.task_id(), False)
        await self.until("Connected")
        await self.controller.set_enabled(False)
        await asyncio.wait_for(self.controller.scheduler.tick(local(7, 0)), 5)
        self.assertEqual((self.controller.runner.state, self.controller.runner.kind), ("running", "task"))
        self.assertIn("timer 07:00: skipped, timers are switched off", self.texts())
        self.assertFalse([text for text in self.texts() if "stopping the current run" in text or "restarting the game" in text])
        await self.stop_run()

    async def test_a_deferred_timer_is_dropped_when_switching_off(self) -> None:
        controller = await self.make_controller(sleep="0.4")
        await controller.store.update_config({"timers": {"force": False, "items": timer_items("07:00")}}, check_rev=False)
        await controller.start_update("all")
        await controller.scheduler.tick(local(7, 0))
        self.assertIsNotNone(controller.scheduler.deferred)
        await controller.set_enabled(False)
        self.assertIsNone(controller.scheduler.deferred)
        self.assertIn("timer 07:00: dropped, timers are switched off", self.texts(controller))
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        await controller.set_enabled(True)
        await controller.scheduler.tick(local(7, 1))
        self.assertTrue(controller.runner.idle)
        self.assertFalse([text for text in self.texts(controller) if "starting the task queue" in text])

    async def test_a_deferred_timer_still_starts_when_on(self) -> None:
        # The deferred path now goes through the same timed start: unchanged while the timers are on.
        controller = await self.make_controller(sleep="0.4")
        await controller.store.update_config({"timers": {"force": False, "items": timer_items("07:00")}}, check_rev=False)
        await controller.start_update("all")
        await controller.scheduler.tick(local(7, 0))
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        await controller.scheduler.tick(local(7, 1))
        self.assertEqual(controller.runner.kind, "queue")
        self.assertIn("timer 07:00: the update has ended; starting the task queue", self.texts(controller))
        await controller.runner.stop()
        await asyncio.wait_for(controller.runner.wait_idle(), 10)

    async def test_next_timer_and_state(self) -> None:
        await self.controller.store.update_config({"timers": {"force": False, "items": timer_items("07:00")}}, check_rev=False)
        self.assertIsNotNone(self.controller.state()["next_timer"])
        self.assertTrue(self.controller.state()["enabled"])
        state = await self.controller.set_enabled(False)
        self.assertEqual((state["enabled"], state["next_timer"]), (False, None))
        self.assertEqual(self.controller.store.config["timers"]["items"][0], {"enabled": True, "time": "07:00"})  # settings unchanged
        self.assertIsNotNone((await self.controller.set_enabled(True))["next_timer"])

    async def test_switching_off_twice_is_harmless(self) -> None:
        await self.controller.set_enabled(False)
        state = await self.controller.set_enabled(False)
        self.assertFalse(state["enabled"])
        self.assertEqual(self.texts().count(SWITCHED_OFF), 1)
        with self.assertRaises(Exception) as ctx:
            await self.controller.set_enabled("false")
        self.assertEqual(getattr(ctx.exception, "status", None), 400)

    async def test_kept_over_a_restart_and_an_older_file_means_on(self) -> None:
        await self.controller.set_enabled(False)
        await self.controller.shutdown()
        self.assertIs(json.loads(self.controller.paths.state_json.read_text())["timers_enabled"], False)
        again = await self.make_controller()
        self.assertFalse(again.state()["enabled"])
        await again.shutdown()
        write_json(again.paths.state_json, {"version": 1, "fired": [], "update_anchor": None})
        older = await self.make_controller()
        self.assertTrue(older.state()["enabled"])


class ContainerWaitTest(ContainerTestBase):
    async def test_a_timed_run_waiting_for_its_container_goes_on(self) -> None:
        self.set_container(running=False)
        controller = await self.controller(boot="0.6")
        await controller.store.update_config({"timers": {"force": False, "items": timer_items("07:00")}}, check_rev=False)
        await controller.scheduler.tick(local(7, 0))
        await self.wait_for_line(controller, "container: waiting for Android")
        await controller.set_enabled(False)
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        self.assertEqual(controller.runner.exit_code, 0)
        self.assertIn("container: ready", self.texts(controller))
        self.assertEqual([record["argv"][:2] for record in self.records()], [["run", "run"]])


class FakeInstance:
    """An instance on loopback that answers /api/state and POST /api/enabled, or refuses with `refuse` (status, error)."""

    def __init__(self, enabled: bool = True, refuse: tuple[int, str] | None = None) -> None:
        self.enabled = enabled
        self.refuse = refuse
        self.requests: list[dict[str, Any]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status: int, doc: Any) -> None:
                payload = json.dumps(doc).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def state(self) -> dict[str, Any]:
                return {"run": {"state": "idle", "label": ""}, "next_timer": None if not fake.enabled else "2026-12-16T07:00:00+08:00", "enabled": fake.enabled}

            def do_GET(self) -> None:  # noqa: N802
                self.reply(200, self.state())

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"null")
                fake.requests.append({"path": self.path, "host": self.headers.get("Host"), "header": self.headers.get("X-MAA-WebUI"), "type": self.headers.get("Content-Type"), "body": body})
                if fake.refuse:
                    self.reply(fake.refuse[0], {"error": fake.refuse[1]})
                    return
                fake.enabled = body["enabled"]
                self.reply(200, self.state())

            def log_message(self, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class ApiTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.root = self.tmp / "project"
        self.root.mkdir()

    def client(self, **overrides: Any) -> TestClient:
        client = TestClient(create_app(self.make_settings(**overrides)), base_url="http://127.0.0.1:3001")
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def gateway(self) -> TestClient:
        client = TestClient(create_gateway(GatewaySettings(port=3000, root=self.root, list_ttl=0, status_ttl=0)), base_url="http://127.0.0.1:3000")
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def add_instance(self, name: str, port: int) -> None:
        path = self.root / "instances" / name / "local.env"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"MAA_WEBUI_PORT={port}\nMAA_WEBUI_NAME={name}\nMAA_WEBUI_HOST=0.0.0.0\n", encoding="utf-8")

    def fake(self, **kwargs: Any) -> FakeInstance:
        fake = FakeInstance(**kwargs)
        self.addCleanup(fake.close)
        return fake

    def test_own_switch(self) -> None:
        client = self.client()
        self.assertEqual(client.post("/api/enabled", json={"enabled": False}).status_code, 403)  # the usual guard
        for body, field in (({}, "enabled"), ({"enabled": "false"}, "enabled"), ({"enabled": 0}, "enabled"), ({"enabled": None}, "enabled"), ({"enabled": False, "port": 3001}, "port"), ({"enabled": False, "slug": "main"}, "slug")):
            with self.subTest(body=body):
                response = client.post("/api/enabled", json=body, headers=WRITE)
                self.assertEqual((response.status_code, response.json().get("field")), (400, field))
        response = client.post("/api/enabled", json={"enabled": False}, headers=WRITE)
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.json()["enabled"], response.json()["next_timer"]), (False, None))
        self.assertFalse(client.get("/api/state").json()["enabled"])
        self.assertTrue(client.post("/api/enabled", json={"enabled": True}, headers=WRITE).json()["enabled"])

    def test_passed_on_by_the_gateway(self) -> None:
        main = self.fake()
        other = self.fake()
        refusing = self.fake(refuse=(421, "Host not accepted; add it to MAA_WEBUI_ALLOWED_HOSTS"))
        dead = free_port()
        (self.root / "local.env").write_text(f"MAA_WEBUI_PORT={main.port}\n", encoding="utf-8")
        self.add_instance("second", other.port)
        self.add_instance("third", refusing.port)
        self.add_instance("fourth", dead)
        client = self.gateway()
        before = {entry["slug"]: entry for entry in client.get("/api/instances").json()}
        self.assertEqual((before["main"]["enabled"], before["second"]["enabled"], before["fourth"]["enabled"]), (True, True, None))
        # The main instance and another one: the same address and Host as their state is asked on, with the guard's
        # header; the next poll shows it at once.
        self.assertEqual(client.post("/api/instances/enabled", json={"slug": "main", "enabled": False}, headers=WRITE).json(), {"slug": "main", "enabled": False})
        self.assertEqual(client.post("/api/instances/enabled", json={"slug": "second", "enabled": False}, headers=WRITE).json(), {"slug": "second", "enabled": False})
        self.assertEqual(main.requests, [{"path": "/api/enabled", "host": f"127.0.0.1:{main.port}", "header": "1", "type": "application/json", "body": {"enabled": False}}])
        self.assertEqual(other.requests, [{"path": "/api/enabled", "host": f"127.0.0.1:{other.port}", "header": "1", "type": "application/json", "body": {"enabled": False}}])
        after = {entry["slug"]: entry for entry in client.get("/api/instances").json()}
        self.assertEqual((after["main"]["enabled"], after["second"]["enabled"], after["second"]["next_timer"]), (False, False, None))
        # Refused by the other side, offline, not in the list.
        response = client.post("/api/instances/enabled", json={"slug": "third", "enabled": False}, headers=WRITE)
        self.assertEqual((response.status_code, response.json()["error"]), (502, "instance third (/third) refused: Host not accepted; add it to MAA_WEBUI_ALLOWED_HOSTS"))
        response = client.post("/api/instances/enabled", json={"slug": "fourth", "enabled": False}, headers=WRITE)
        self.assertEqual(response.status_code, 502)
        self.assertIn("instance fourth (/fourth) is offline", response.json()["error"])
        response = client.post("/api/instances/enabled", json={"slug": "nope", "enabled": False}, headers=WRITE)
        self.assertEqual((response.status_code, response.json()["field"]), (404, "slug"))
        for body, field in (({"slug": True, "enabled": False}, "slug"), ({"port": 3001, "enabled": False}, "port"), ({"slug": "main"}, "enabled"), ({"slug": "main", "enabled": False, "x": 1}, "x")):
            with self.subTest(body=body):
                response = client.post("/api/instances/enabled", json=body, headers=WRITE)
                self.assertEqual((response.status_code, response.json()["field"]), (400, field))
        self.assertEqual(client.post("/api/instances/enabled", json={"slug": "main", "enabled": True}).status_code, 403)  # the usual guard

    def test_instances_have_no_selector_api(self) -> None:
        client = self.client(name="second")
        response = client.post("/api/instances/enabled", json={"slug": "second", "enabled": False}, headers=WRITE)
        self.assertEqual(response.status_code, 404)
        self.assertTrue(client.get("/api/state").json()["enabled"])

    def test_the_page_has_the_switch_slot_and_the_selector_its_strings(self) -> None:
        client = self.client(catalog_dir=PACKAGE_DIR / "catalog")  # the shipped UI strings
        self.assertIn('<span id="timer-switch"></span>', client.get("/farm").text)
        page = self.gateway().get("/").text
        strings = json.loads(page.split("data-strings='", 1)[1].split("'", 1)[0].replace("&#34;", '"'))
        self.assertEqual((strings["timers.on"], strings["timers.off"]), ("定时已启用", "定时已停用"))


if __name__ == "__main__":
    unittest.main()

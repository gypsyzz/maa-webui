"""The container chosen under 设置 → 容器 (DESIGN 9.2): config `container.name` (null: MAA_WEBUI_CONTAINER, "": none)
and its shape in the store, the container in effect, GET /api/containers with a fake docker, the rules of a change
through PUT /api/config (only an Android container docker lists, not during a run or a start or stop, a planned stop
dropped, docker never asked for a config that keeps the name), a run that starts the chosen one without a restart, and
/api/state. The fakes' docker and adb share one world file (tests/fake_docker.py, tests/fake_adb.py)."""

from __future__ import annotations

import asyncio
import json
import unittest
import warnings
from typing import Any
from unittest import mock

from support import TESTS_DIR, TempDirMixin, write_json
from test_container import wrapper

from maa_webui import controller as controller_module
from maa_webui.container import effective_name
from maa_webui.controller import Controller
from maa_webui.store import Store, default_config, validate_config
from maa_webui.util import ApiError, ValidationError

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

from maa_webui.app import create_app

WRITE = {"X-MAA-WebUI": "1"}
ADDRESS_B = "127.0.0.1:5556"
# An Android container by its image, one by its published adb port, and one that is neither (never offered or taken).
CONTAINERS = [
    {"id": "a" * 64, "name": "redroid-a", "image": "redroid/redroid:13.0.0-latest", "running": False, "port": 5555, "host_ip": "127.0.0.1", "boot": 0},
    {"id": "b" * 64, "name": "phone-b", "image": "example/android-x86", "running": False, "port": 5556, "host_ip": "127.0.0.1", "boot": 0},
    {"id": "c" * 64, "name": "web-c", "image": "nginx:latest", "running": True, "port": None},
]


class ShapeTest(TempDirMixin, unittest.TestCase):
    def test_default_and_an_older_file(self) -> None:
        self.assertIsNone(default_config()["container"]["name"])
        self.make_tmp()
        settings = self.make_settings()
        old = default_config()
        del old["container"]["name"]
        write_json(settings.paths.config_json, old)
        store = Store(settings.paths, lambda task_type: {})
        self.assertEqual(store.load(), [])
        self.assertIsNone(store.config["container"]["name"])
        self.assertIsNone(json.loads(settings.paths.config_json.read_text())["container"]["name"])  # written back

    def test_the_store_checks_only_the_shape(self) -> None:
        for good in (None, "", "redroid-a", "a_b.c", "x" * 128):
            with self.subTest(good=good):
                config = default_config()
                config["container"]["name"] = good
                validate_config(config)
        for bad in ("x", "-x", ".x", "a b", "a;b", "$(id)", "名字", "a\n", "x" * 129, 5, True, [], {}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError) as ctx:
                config = default_config()
                config["container"]["name"] = bad
                validate_config(config)
            self.assertEqual(ctx.exception.field, "container.name")

    def test_the_container_in_effect(self) -> None:
        config = default_config()
        self.assertEqual(effective_name(config, "from-env"), "from-env")  # null: the environment's
        self.assertEqual(effective_name(config, ""), "")
        config["container"]["name"] = ""
        self.assertEqual(effective_name(config, "from-env"), "")  # empty: none, whatever the environment says
        config["container"]["name"] = "chosen"
        self.assertEqual(effective_name(config, "from-env"), "chosen")


class World(TempDirMixin):
    """The fakes' docker and adb with CONTAINERS, all stopped but web-c, and one data folder per instance made."""

    def make_world(self) -> None:
        self.make_tmp()
        self.instances = 0
        self.world = self.tmp / "docker.json"
        self.adb_world = self.tmp / "adb.json"
        self.docker_log = self.tmp / "docker.jsonl"
        self.containers = json.loads(json.dumps(CONTAINERS))
        self.save_world()
        devices = {"127.0.0.1:5555": {"container": "redroid-a", "booted": True}, ADDRESS_B: {"container": "phone-b", "booted": True}}
        self.adb_world.write_text(json.dumps({"devices": devices, "connected": []}), encoding="utf-8")
        bin_dir = self.tmp / "cbin"
        bin_dir.mkdir()
        self.docker = wrapper(bin_dir / "docker", TESTS_DIR / "fake_docker.py", {"FAKE_DOCKER_WORLD": str(self.world), "FAKE_DOCKER_LOG": str(self.docker_log)})
        self.adb = wrapper(bin_dir / "adb", TESTS_DIR / "fake_adb.py", {"FAKE_ADB_WORLD": str(self.adb_world), "FAKE_DOCKER_WORLD": str(self.world)})

    def settings(self, env: str = "", stored: Any = None, **overrides: Any) -> Any:
        """An instance's settings, its config.json written before it starts: the address, start and stop, the stored name."""
        self.instances += 1
        settings = self.make_settings(**{"container": env, "docker_bin": self.docker, "adb_bin": self.adb, "data_dir": self.tmp / f"data{self.instances}", **overrides})
        config = default_config()
        config["connection"].update(adb_path=self.adb, address=ADDRESS_B)
        config["container"].update(name=stored, start=True, stop=True)
        write_json(settings.paths.config_json, config)
        return settings

    def save_world(self, error: str | None = None) -> None:
        self.world.write_text(json.dumps({"error": error, "containers": self.containers}), encoding="utf-8")

    def running(self, name: str) -> bool:
        return next(item["running"] for item in json.loads(self.world.read_text())["containers"] if item["name"] == name)

    def docker_calls(self) -> list[list[str]]:
        if not self.docker_log.exists():
            return []
        return [json.loads(line)["argv"] for line in self.docker_log.read_text().splitlines()]


class SettingTestBase(World, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_world()

    async def controller(self, env: str = "", docker: str | None = None, stored: Any = None) -> Controller:
        controller = Controller(self.settings(env, stored, **({"docker_bin": docker} if docker else {})))
        controller.container.boot_timeout = 1.5
        controller.container.settle = 0.05
        controller.container.poll = 0.05
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 30)
        return controller

    @staticmethod
    async def change(controller: Controller, partial: dict[str, Any]) -> dict[str, Any]:
        return await controller.update_config(partial, controller.store.config_rev)

    @staticmethod
    def texts(controller: Controller) -> list[str]:
        return [line.text for line in controller.runner.lines_after(0)]

    def assert_never_named(self, controller: Controller) -> None:
        for item in CONTAINERS:
            self.assertFalse([text for text in self.texts(controller) if item["name"] in text], item["name"])


class ListTest(SettingTestBase):
    async def test_the_android_containers_and_the_one_in_effect(self) -> None:
        controller = await self.controller(env="redroid-a")
        answer = await controller.containers()
        self.assertEqual(answer, {"current": "redroid-a", "containers": [{"name": "phone-b", "running": False, "address": ADDRESS_B}, {"name": "redroid-a", "running": False, "address": "127.0.0.1:5555"}], "problem": None})
        self.assertEqual(await controller.containers(), answer)
        self.assertEqual([call[0] for call in self.docker_calls()].count("ps"), 1)  # one answer shared for a few seconds
        # One that is not found (gone, or not an Android container) is still the current one; the list stays as found.
        gone = await self.controller(env="gone-one")
        self.assertEqual((await gone.containers())["current"], "gone-one")
        none = await self.controller(env="redroid-a", stored="")
        self.assertEqual((await none.containers())["current"], "")

    async def test_why_docker_could_not_be_asked(self) -> None:
        with mock.patch.object(controller_module, "CONTAINERS_TTL", 0):
            missing = await self.controller(docker=str(self.tmp / "no-docker"))
            self.assertEqual(await missing.containers(), {"current": "", "containers": [], "problem": "missing"})
            controller = await self.controller()
            for error in ("denied", "daemon"):
                with self.subTest(error=error):
                    self.save_world(error)
                    self.assertEqual((await controller.containers())["problem"], error)
            failing = self.tmp / "cbin" / "broken-docker"
            failing.write_text("#!/bin/sh\necho 'unexpected trouble' >&2\nexit 3\n", encoding="utf-8")
            failing.chmod(0o755)
            broken = await self.controller(docker=str(failing))
            self.assertEqual((await broken.containers())["problem"], "failed")


class ChangeTest(SettingTestBase):
    async def test_a_chosen_container_is_started_by_the_next_run(self) -> None:
        controller = await self.controller()
        self.assertFalse(controller.state()["container"]["configured"])
        doc = await self.change(controller, {"container": {"name": "phone-b"}})
        self.assertEqual(doc["config"]["container"]["name"], "phone-b")
        self.assertEqual(controller.state()["container"], {"configured": True, "available": True, "stop_at": None})
        self.assertIn("container: the container setting was changed; now a container from the list", self.texts(controller))
        await controller.start_task(controller.store.tasks[1]["id"])
        await asyncio.wait_for(controller.runner.wait_idle(), 15)
        self.assertEqual(controller.runner.exit_code, 0)
        self.assertIn(["start", "phone-b"], self.docker_calls())
        self.assertTrue(self.running("phone-b"))
        self.assertFalse(self.running("redroid-a"))
        self.assertIn("container: ready", self.texts(controller))
        self.assertIsNotNone(controller.scheduler.container_stop_at)  # its stop is planned as usual
        self.assert_never_named(controller)
        # Back to none: no container from now on, even with one in the environment.
        other = await self.controller(env="redroid-a")
        await self.change(other, {"container": {"name": ""}})
        self.assertFalse(other.state()["container"]["configured"])
        await self.change(other, {"container": {"name": None}})
        self.assertTrue(other.state()["container"]["configured"])

    async def test_only_an_android_container_that_docker_lists(self) -> None:
        controller = await self.controller()
        for name in ("web-c", "not-there"):
            with self.subTest(name=name), self.assertRaises(ApiError) as ctx:
                await self.change(controller, {"container": {"name": name}})
            self.assertEqual((ctx.exception.status, ctx.exception.field), (400, "container.name"))
        self.save_world("daemon")
        with self.assertRaises(ApiError) as ctx:
            await self.change(controller, {"container": {"name": "phone-b"}})
        self.assertEqual((ctx.exception.status, ctx.exception.field), (400, "container.name"))
        self.assertIn("docker is not running", ctx.exception.message)
        self.assertIsNone(controller.store.config["container"]["name"])
        missing = await self.controller(docker=str(self.tmp / "no-docker"))
        with self.assertRaises(ApiError) as ctx:
            await self.change(missing, {"container": {"name": "phone-b"}})
        self.assertIn("docker not found", ctx.exception.message)
        # None and the default need no docker.
        await self.change(missing, {"container": {"name": ""}})
        await self.change(missing, {"container": {"name": None}})
        # A stale rev is the store's answer, as before, also for a name.
        with self.assertRaises(ApiError) as ctx:
            await controller.update_config({"container": {"name": "phone-b"}}, "stale")
        self.assertEqual((ctx.exception.status, ctx.exception.field), (409, "rev"))

    async def test_a_config_that_keeps_the_name_never_asks_docker(self) -> None:
        controller = await self.controller(stored="phone-b")
        self.save_world("daemon")
        before = len(self.docker_calls())
        await self.change(controller, {"container": {"name": "phone-b", "start": False}})
        await self.change(controller, {"ui": {"theme": "dark"}, "container": {"stop_delay_minutes": 9}})
        self.assertEqual(len(self.docker_calls()), before)
        self.assertEqual(controller.store.config["container"], {"name": "phone-b", "start": False, "stop": True, "stop_delay_minutes": 9})
        self.assertFalse([text for text in self.texts(controller) if "container setting was changed" in text])

    async def test_not_during_a_run_or_a_start_or_stop(self) -> None:
        controller = await self.controller(stored="")
        controller.settings.extra_env["FAKE_MAA_HOLD"] = "30"
        await controller.start_task(controller.store.tasks[1]["id"])
        with self.assertRaises(ApiError) as ctx:
            await self.change(controller, {"container": {"name": "phone-b"}})
        self.assertEqual((ctx.exception.status, ctx.exception.field), (409, "container.name"))
        await self.change(controller, {"container": {"start": False}})  # anything else may change meanwhile
        await controller.runner.stop()
        await asyncio.wait_for(controller.runner.wait_idle(), 10)
        async with controller.container.lock:  # a start or stop under way
            with self.assertRaises(ApiError) as ctx:
                await self.change(controller, {"container": {"name": "phone-b"}})
            self.assertEqual(ctx.exception.status, 409)
        await self.change(controller, {"container": {"name": "phone-b"}})
        self.assertEqual(controller.container.name, "phone-b")

    async def test_a_planned_stop_is_dropped(self) -> None:
        controller = await self.controller(stored="phone-b")
        controller.scheduler.plan_container_stop()
        self.assertIsNotNone(controller.scheduler.container_stop_at)
        await self.change(controller, {"container": {"name": ""}})
        self.assertIsNone(controller.scheduler.container_stop_at)
        texts = self.texts(controller)
        self.assertIn("container: planned stop cancelled, the container setting was changed", texts)
        self.assertIn("container: the container setting was changed; now no container", texts)
        self.assert_never_named(controller)


class HttpTest(World, unittest.TestCase):
    def setUp(self) -> None:
        self.make_world()

    def client(self, env: str = "", **overrides: Any) -> TestClient:
        client = TestClient(create_app(self.settings(env, **overrides)), base_url="http://127.0.0.1:3001")
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        return client

    def put(self, client: TestClient, config: dict[str, Any]) -> Any:
        return client.put("/api/config", json={"config": config, "rev": client.get("/api/config").json()["rev"]}, headers=WRITE)

    def test_the_api(self) -> None:
        client = self.client("redroid-a")
        self.assertEqual(client.get("/api/state").json()["container"], {"configured": True, "available": True, "stop_at": None})
        self.assertIsNone(client.get("/api/config").json()["config"]["container"]["name"])
        listed = client.get("/api/containers").json()
        self.assertEqual((listed["current"], [item["name"] for item in listed["containers"]], listed["problem"]), ("redroid-a", ["phone-b", "redroid-a"], None))
        response = self.put(client, {"container": {"name": "web-c"}})
        self.assertEqual((response.status_code, response.json()["field"]), (400, "container.name"))
        response = self.put(client, {"container": {"name": "phone-b"}})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["config"]["container"]["name"], "phone-b")
        self.assertEqual(client.get("/api/containers").json()["current"], "phone-b")
        self.assertNotIn("phone-b", client.get("/api/log").text)
        self.assertEqual(self.put(client, {"container": {"name": ""}}).status_code, 200)
        self.assertFalse(client.get("/api/state").json()["container"]["configured"])
        self.assertEqual(client.post("/api/containers", headers=WRITE).status_code, 405)
        # Without docker: nothing to choose from, and nothing configured.
        bare = self.client(docker_bin=str(self.tmp / "no-docker"))
        self.assertEqual(bare.get("/api/state").json()["container"], {"configured": False, "available": False, "stop_at": None})


if __name__ == "__main__":
    unittest.main()

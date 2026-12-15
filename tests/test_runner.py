from __future__ import annotations

import asyncio
import json
import os
import time
import unittest
from pathlib import Path

from support import TempDirMixin, make_fake_maa

from maa_webui import render
from maa_webui.runner import Busy, Runner, event_stream, parse_level, strip_ansi
from maa_webui.settings import Paths


class ParsingTest(unittest.TestCase):
    def test_levels_and_ansi(self) -> None:
        self.assertEqual(parse_level("[2026-12-15 07:00:00 INFO ] Fight Start"), ("info", "Fight Start"))
        self.assertEqual(parse_level("[2026-12-15 07:00:00 WARN ] Disconnected"), ("warn", "Disconnected"))
        self.assertEqual(parse_level("[2026-12-15 07:00:00 ERROR] boom"), ("error", "boom"))
        self.assertEqual(parse_level("[2026-12-15 07:00:00 TRACE] x"), ("debug", "x"))
        self.assertEqual(parse_level("Error: Failed to load MaaCore!"), ("error", "Error: Failed to load MaaCore!"))
        self.assertEqual(parse_level("plain line"), ("info", "plain line"))
        self.assertEqual(strip_ansi("\x1b[31m[2026-12-15 07:00:00 \x1b[33mWARN \x1b[0m] hi\x1b[0m\x07"), "[2026-12-15 07:00:00 WARN ] hi")


class RunnerTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.paths = Paths(self.tmp / "data")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        self.maa = str(make_fake_maa(bin_dir))
        self.runner = Runner(self.paths.logs_dir, stop_timeout=5.0)
        self.addCleanup(self.runner.close_log)

    def env(self, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env.update({"MAA_CONFIG_DIR": str(self.paths.maa_config_dir), "MAA_STATE_DIR": str(self.paths.maa_state_dir), "FAKE_MAA_SLEEP": "0.01", "FAKE_MAA_RECORD": str(self.tmp / "record.jsonl")})
        env.update(extra)
        return env

    async def start(self, tasks: list[str], **extra: str) -> None:
        run = {"client_type": "Official", "tasks": [{"type": task, "params": {}} for task in tasks]}
        render.write_run_files(self.paths, {}, run)
        self.runner.reserve("queue", "test")
        await self.runner.launch(render.run_argv(self.maa), env=self.env(**extra))

    async def wait_for_text(self, text: str, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while not any(text in line.text for line in self.runner.lines_after(0)):
            if time.monotonic() > deadline:
                self.fail(f"no line containing {text!r}: {[line.text for line in self.runner.lines_after(0)]}")
            await asyncio.sleep(0.02)

    async def test_run_to_completion(self) -> None:
        await self.start(["StartUp", "Fight"])
        self.assertEqual(self.runner.state, "running")
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        run = self.runner.run_obj()
        self.assertEqual((run["state"], run["kind"], run["exit_code"]), ("idle", "queue", 0))
        self.assertIsNotNone(run["ended_at"])
        lines = self.runner.lines_after(0)
        texts = [line.text for line in lines]
        self.assertTrue(texts[0].startswith("$ ") and texts[0].endswith("run run -p default --batch"))
        self.assertIn("Fight Completed", texts)
        warning = next(line for line in lines if "colored warning" in line.text)
        self.assertEqual((warning.level, warning.text), ("warn", "colored warning"))
        summary = next(line for line in lines if line.text.startswith("Summary"))
        self.assertEqual(summary.level, "info")
        self.assertEqual(texts[-1], "maa exited with code 0")
        self.assertEqual([line.seq for line in lines], list(range(1, len(lines) + 1)))
        log_files = list(self.paths.logs_dir.glob("*.log"))
        self.assertEqual(len(log_files), 1)
        self.assertIn("INFO  Fight Completed", log_files[0].read_text())
        record = json.loads((self.tmp / "record.jsonl").read_text().splitlines()[0])
        self.assertTrue(record["pgid_is_own"])
        self.assertEqual(record["argv"], ["run", "run", "-p", "default", "--batch"])

    async def test_sequence_runs_the_next_command_after_a_failure(self) -> None:
        self.runner.reserve("update", "all")
        await self.runner.launch([self.maa, "self", "update"], env=self.env(FAKE_MAA_NO_SELF_UPDATE="1"), then=[[self.maa, "update"]])
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        texts = [line.text for line in self.runner.lines_after(0)]
        steps = [text for text in texts if text.startswith("$ ") or text.startswith("maa exited")]
        self.assertEqual(steps, [f"$ {self.maa} self update", "maa exited with code 1", f"$ {self.maa} update", "maa exited with code 0"])
        self.assertEqual((self.runner.state, self.runner.exit_code), ("idle", 0))  # the last command's exit code
        self.assertEqual([record["argv"] for record in self.records()], [["self", "update"], ["update"]])

    async def test_stop_ends_the_sequence(self) -> None:
        render.write_run_files(self.paths, {}, {"client_type": "Official", "tasks": [{"type": "Fight", "params": {}}]})
        self.runner.reserve("update", "all")
        await self.runner.launch(render.run_argv(self.maa), env=self.env(FAKE_MAA_HOLD="30"), then=[[self.maa, "update"]])
        await self.wait_for_text("Connected")
        await self.runner.stop()
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        self.assertNotIn(f"$ {self.maa} update", [line.text for line in self.runner.lines_after(0)])
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(self.runner.exit_code, 1)  # the fake's SIGTERM handler exits with 1

    async def test_next_command_that_cannot_start(self) -> None:
        self.runner.reserve("update", "all")
        await self.runner.launch([self.maa, "update"], env=self.env(), then=[[str(self.tmp / "missing-maa"), "update"]])
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        self.assertIn(f"cannot start {self.tmp / 'missing-maa'}: No such file or directory", [line.text for line in self.runner.lines_after(0)])
        self.assertIsNone(self.runner.exit_code)

    async def test_busy(self) -> None:
        self.runner.reserve("queue", "a")
        with self.assertRaises(Busy) as ctx:
            self.runner.reserve("task", "b")
        self.assertEqual(ctx.exception.status, 409)
        self.runner.release("gave up", "warn")
        self.assertTrue(self.runner.idle)

    async def test_stop_sends_sigterm(self) -> None:
        await self.start(["Fight"], FAKE_MAA_HOLD="30")
        await self.wait_for_text("colored warning")
        started = time.monotonic()
        run = await self.runner.stop()
        self.assertEqual(run["state"], "stopping")
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(self.runner.exit_code, 1)
        texts = [line.text for line in self.runner.lines_after(0)]
        self.assertIn("Interrupted by user!", texts)
        self.assertNotIn("sending SIGKILL", " ".join(texts))

    async def test_sigkill_after_timeout(self) -> None:
        self.runner.stop_timeout = 0.5
        await self.start(["Fight"], FAKE_MAA_HOLD="30", FAKE_MAA_MODE="ignore-term")
        await self.wait_for_text("colored warning")
        await self.runner.stop()
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        self.assertEqual(self.runner.exit_code, -9)
        texts = [line.text for line in self.runner.lines_after(0)]
        self.assertIn("maa did not exit within 0.5 s; sending SIGKILL", texts)
        self.assertEqual(texts[-1], "maa was ended by SIGKILL")

    async def test_stop_before_launch(self) -> None:
        self.runner.reserve("queue", "x")
        run = await self.runner.stop()
        self.assertEqual(run["state"], "stopping")
        await self.runner.launch([self.maa, "version"], env=self.env())
        self.assertTrue(self.runner.idle)
        self.assertFalse((self.tmp / "record.jsonl").exists())

    async def test_missing_binary(self) -> None:
        self.runner.reserve("queue", "x")
        await self.runner.launch([str(self.tmp / "missing")], env=self.env())
        self.assertTrue(self.runner.idle)
        self.assertIsNone(self.runner.exit_code)
        self.assertEqual(self.runner.lines_after(0)[-1].level, "error")

    async def test_shutdown_stops_child(self) -> None:
        await self.start(["Fight"], FAKE_MAA_HOLD="30")
        await self.wait_for_text("Fight Start")
        await asyncio.wait_for(self.runner.shutdown(), 10)
        self.assertTrue(self.runner.idle)
        self.assertEqual(self.runner.exit_code, 1)

    async def test_ring_is_bounded(self) -> None:
        runner = Runner(self.tmp / "logs", ring_size=10)
        for index in range(25):
            runner.log(f"line {index}")
        lines = runner.lines_after(0)
        self.assertEqual([line.seq for line in lines], list(range(16, 26)))
        self.assertEqual([line.seq for line in runner.lines_after(20)], [21, 22, 23, 24, 25])
        self.assertEqual(len(runner.lines_after(99)), 10)  # a client from an earlier process starts over
        runner.close_log()


class EventStreamTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def test_backlog_then_live_without_gaps(self) -> None:
        self.make_tmp()
        runner = Runner(Path(self.tmp) / "logs")
        for index in range(1, 6):
            runner.log(f"line {index}")

        async def connected() -> bool:
            return False

        stream = event_stream(runner, 2, connected, keepalive=0.2)
        events: list[str] = []

        async def take(count: int) -> None:
            while count:
                chunk = await asyncio.wait_for(anext(stream), 2)
                if chunk.startswith(":") or chunk.startswith("retry"):
                    continue
                events.append(chunk)
                count -= 1

        await take(5)  # hello + state + lines 3, 4, 5
        self.assertTrue(events[0].startswith("event: hello\n"))
        self.assertEqual(json.loads(events[0].split("data: ", 1)[1]), {"boot": runner.boot, "last_seq": 5})
        self.assertTrue(events[1].startswith("event: state\n"))
        self.assertEqual([json.loads(chunk.split("data: ", 1)[1])["seq"] for chunk in events[2:]], [3, 4, 5])
        self.assertIn("id: 3\n", events[2])
        runner.log("line 6")
        runner.reserve("queue", "x")  # emits a state event
        runner.log("line 7")
        await take(3)
        kinds = [chunk.split("\n", 1)[0] for chunk in events[5:]]
        self.assertEqual(kinds, ["event: line", "event: state", "event: line"])
        self.assertEqual(json.loads(events[-1].split("data: ", 1)[1])["text"], "line 7")
        runner.release("done", "info")
        runner.close_streams()
        rest = [chunk async for chunk in stream]
        self.assertTrue(all("line 3" not in chunk for chunk in rest))
        runner.close_log()

    async def test_other_boot_starts_over(self) -> None:
        self.make_tmp()
        runner = Runner(Path(self.tmp) / "logs")
        self.addCleanup(runner.close_log)
        other = Runner(Path(self.tmp) / "logs2")
        self.addCleanup(other.close_log)
        self.assertNotEqual(runner.boot, other.boot)
        self.assertRegex(runner.boot, r"^[0-9a-f]{16}$")
        for index in range(1, 5):
            runner.log(f"line {index}")
        self.assertEqual([line.seq for line in runner.lines_after(3, runner.boot)], [4])
        self.assertEqual([line.seq for line in runner.lines_after(3, other.boot)], [1, 2, 3, 4])
        self.assertEqual([line.seq for line in runner.lines_after(3)], [4])

        async def connected() -> bool:
            return False

        stream = event_stream(runner, 3, connected, keepalive=0.2, boot=other.boot)
        chunks = [await asyncio.wait_for(anext(stream), 2) for _ in range(4)]
        self.assertTrue(chunks[1].startswith("event: hello\n"))
        self.assertIn("id: 1\n", chunks[3])
        await stream.aclose()


if __name__ == "__main__":
    unittest.main()

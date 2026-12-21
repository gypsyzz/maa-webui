from __future__ import annotations

import asyncio
import json
import os
import signal
import time
import unittest
from pathlib import Path

from support import TempDirMixin, make_fake_maa

from maa_webui import render
from maa_webui.runner import Busy, Runner, event_stream, parse_level, strip_ansi
from maa_webui.settings import Paths
from maa_webui.util import ApiError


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

    # Pause (DESIGN 9.8) ----------------------------------------------------------------------------------------------

    async def wait_for_process(self, pid: int, stopped: bool, timeout: float = 5.0) -> None:
        """Until the kernel shows the process stopped (`T`) or not; signals are delivered asynchronously."""
        deadline = time.monotonic() + timeout
        while (Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "T") != stopped:
            if time.monotonic() > deadline:
                self.fail(f"process {pid} is {'not ' if stopped else ''}stopped")
            await asyncio.sleep(0.01)

    def ticks(self) -> list[int]:
        return [int(line.text.split()[1]) for line in self.runner.lines_after(0) if line.text.startswith("tick ")]

    def state_events(self, subscriber: object) -> list[dict[str, object]]:
        queue = subscriber.queue  # type: ignore[attr-defined]
        events = []
        while not queue.empty():
            event, data = queue.get_nowait()
            if event == "state":
                events.append(data)
        return events

    async def test_pause_freezes_maa_until_continue(self) -> None:
        await self.start(["Fight"], FAKE_MAA_HOLD="30", FAKE_MAA_TICK="0.02")
        await self.wait_for_text("tick 2")
        subscriber = self.runner.subscribe()
        pid = self.runner._proc.pid  # type: ignore[union-attr]
        run = self.runner.pause()
        self.assertEqual((run["state"], run["kind"], run["paused"]), ("running", "queue", True))
        self.assertTrue(299 <= run["resume_in"] <= 300)
        self.assertIsNotNone(run["resume_at"])
        await self.wait_for_process(pid, stopped=True)
        await asyncio.sleep(0.2)  # what it printed before it stood still is read
        before = self.ticks()
        await asyncio.sleep(0.5)  # 25 ticks if it were not paused
        self.assertEqual(self.ticks(), before)
        again = self.runner.pause()  # changes nothing, and the deadline stays
        self.assertEqual((again["paused"], again["resume_at"]), (True, run["resume_at"]))
        self.assertLess(again["resume_in"], run["resume_in"])
        self.assertTrue(self.runner.idle is False and self.runner.state == "running")
        run = self.runner.resume()
        self.assertEqual((run["state"], run["paused"], run["resume_at"], run["resume_in"]), ("running", False, None, None))
        await self.wait_for_text(f"tick {before[-1] + 1}")  # goes on where it stood
        self.assertEqual(self.runner.resume(), self.runner.run_obj())  # not paused: nothing happens
        texts = [line.text for line in self.runner.lines_after(0)]
        paused = [text for text in texts if text.startswith("paused")]
        self.assertEqual(len(paused), 1)
        self.assertRegex(paused[0], r"^paused \(SIGSTOP\); maa continues by itself at \d\d:\d\d:\d\d at the latest$")
        self.assertEqual(texts.count("continued (SIGCONT)"), 1)
        self.assertEqual([event["paused"] for event in self.state_events(subscriber)], [True, False])
        await self.runner.stop()
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        self.assertEqual(self.runner.exit_code, 1)

    async def test_pause_ends_by_itself_after_the_limit(self) -> None:
        self.runner.pause_limit = 0.3
        await self.start(["Fight"], FAKE_MAA_HOLD="30", FAKE_MAA_TICK="0.02")
        await self.wait_for_text("tick 1")
        subscriber = self.runner.subscribe()
        run = self.runner.pause()
        self.assertTrue(0 < run["resume_in"] <= 0.3)
        await self.wait_for_text("continued by itself")
        line = next(line for line in self.runner.lines_after(0) if line.text.startswith("continued by itself"))
        self.assertEqual((line.level, line.text), ("warn", "continued by itself: a pause lasts at most 0.3 s"))
        self.assertFalse(self.runner.run_obj()["paused"])
        await self.wait_for_text(f"tick {self.ticks()[-1] + 1}")
        self.assertEqual([event["paused"] for event in self.state_events(subscriber)], [True, False])
        await self.runner.stop()
        await asyncio.wait_for(self.runner.wait_idle(), 10)

    async def test_stop_while_paused_ends_maa_by_sigterm(self) -> None:
        await self.start(["Fight"], FAKE_MAA_HOLD="30", FAKE_MAA_TICK="0.02")
        await self.wait_for_text("tick 1")  # its SIGTERM handler is in place
        pid = self.runner._proc.pid  # type: ignore[union-attr]
        self.runner.pause()
        timer = self.runner._resume_timer
        await self.wait_for_process(pid, stopped=True)
        started = time.monotonic()
        run = await self.runner.stop()
        self.assertEqual((run["state"], run["paused"], run["resume_in"]), ("stopping", False, None))
        self.assertTrue(timer is not None and timer.cancelled())
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        self.assertLess(time.monotonic() - started, self.runner.stop_timeout)
        self.assertEqual(self.runner.exit_code, 1)  # the fake's SIGTERM handler, not SIGKILL
        texts = [line.text for line in self.runner.lines_after(0)]
        self.assertIn("stopping: SIGTERM to the maa process group, then SIGCONT (it was paused)", texts)
        self.assertIn("Interrupted by user!", texts)
        self.assertNotIn("sending SIGKILL", " ".join(texts))

    async def test_run_that_ends_while_paused_leaves_a_clean_idle_state(self) -> None:
        await self.start(["Fight"], FAKE_MAA_HOLD="30", FAKE_MAA_TICK="0.02")
        await self.wait_for_text("tick 1")
        pid = self.runner._proc.pid  # type: ignore[union-attr]
        self.runner.pause()
        timer = self.runner._resume_timer
        await self.wait_for_process(pid, stopped=True)
        os.killpg(pid, signal.SIGKILL)  # from outside; this test's own child
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        run = self.runner.run_obj()
        self.assertEqual((run["state"], run["exit_code"], run["paused"], run["resume_at"], run["resume_in"]), ("idle", -9, False, None, None))
        self.assertTrue(timer is not None and timer.cancelled())
        self.assertNotIn("continued", " ".join(line.text for line in self.runner.lines_after(0)))
        with self.assertRaises(ApiError) as ctx:
            self.runner.pause()
        self.assertEqual((ctx.exception.status, ctx.exception.message), (409, "cannot pause: no task is running"))

    async def test_pause_refused_unless_maa_runs(self) -> None:
        def refused(reason: str) -> None:
            with self.assertRaises(ApiError) as ctx:
                self.runner.pause()
            self.assertEqual((ctx.exception.status, ctx.exception.message), (409, f"cannot pause: {reason}"))
            self.assertFalse(self.runner.paused)

        refused("no task is running")
        self.runner.reserve("queue", "x")  # starting: maa has not started (the device may still be booting)
        refused("maa has not started yet")
        await self.runner.stop()
        self.assertEqual(self.runner.state, "stopping")
        refused("the task is being stopped")
        await self.runner.launch([self.maa, "version"], env=self.env())  # gives up: it was stopped
        self.assertTrue(self.runner.idle)
        render.write_run_files(self.paths, {}, {"client_type": "Official", "tasks": [{"type": "Fight", "params": {}}]})
        self.runner.reserve("update", "all")
        await self.runner.launch(render.run_argv(self.maa), env=self.env(FAKE_MAA_HOLD="30"))
        self.assertEqual(self.runner.state, "running")
        refused("an update cannot be paused")
        self.assertEqual(self.runner.resume()["paused"], False)
        await self.wait_for_text("Connected")
        await self.runner.stop()
        await asyncio.wait_for(self.runner.wait_idle(), 10)
        self.assertNotIn("paused", " ".join(line.text for line in self.runner.lines_after(0)))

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

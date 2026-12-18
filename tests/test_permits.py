"""Recruitment permits (DESIGN 9.7): the task file generated from the resource's layers, the reading taken from
MaaCore's own log, permits.json, the `permits` event and GET /api/info/permits, and the runs that read them."""

from __future__ import annotations

import asyncio
import json
import os
import unittest
import warnings
from datetime import datetime
from typing import Any
from unittest import mock

from support import TempDirMixin, write_json

with warnings.catch_warnings():
    warnings.simplefilter("ignore")  # starlette suggests httpx2 for the test client; httpx works
    from starlette.testclient import TestClient

from maa_webui import permits, waits
from maa_webui.app import create_app
from maa_webui.controller import Controller
from maa_webui.runner import event_stream

TITLE = {"algorithm": "OcrDetect", "text": ["公开招募"], "roi": [50, 100, 230, 100]}
BEGIN_NEXT = ["RecruitFlag", "Recruit@FromRecruitTagsPage", "Recruit", "RecruitBegin@QuickSwitch@ToRecruit#next", "Recruit@OfflineConfirm"]


def recruit_tasks() -> dict[str, dict[str, Any]]:
    """MaaCore v6.23.4's tasks around the 公开招募 page (resource/tasks/tasks.json, tasks/hotfix/ocr_replace.json)."""
    return {
        "RecruitBegin": {"algorithm": "JustReturn", "next": list(BEGIN_NEXT)},
        "RecruitFlag": {**TITLE, "action": "Stop"},
        "Recruit": {"action": "DoNothing", "roi": [227, 327, 159, 152], "next": ["RecruitBegin@LoadingText", "RecruitBegin"]},
        "NumberOcrReplace": {"Doc": "数字识别纠错", "baseTask": "NumberOcrReplaceHotfix"},
        "NumberOcrReplaceHotfix": {"Doc": "数据体", "algorithm": "OcrDetect", "isAscii": True, "text": [], "ocrReplace": [["[Oo]", "0"], ["[Ii]", "1"]]},
        "RecruitConfirm": {"action": "ClickSelf", "roi": [860, 540, 230, 80], "next": ["RecruitConfirm@LoadingText", "RecruitFlag"]},
    }


def expected(title: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    return {
        "RecruitBegin": {"next": [permits.PAGE, *BEGIN_NEXT[1:]]},
        permits.PAGE: {**(title or TITLE), "action": "DoNothing", "next": [permits.COUNT, "RecruitFlag", permits.END]},
        permits.COUNT: {"baseTask": "NumberOcrReplace", "roi": permits.ROI, "action": "DoNothing", "next": ["RecruitFlag", permits.END]},
        permits.END: {"algorithm": "JustReturn", "action": "Stop"},
    }


class GenerateTest(unittest.TestCase):
    def test_generated_tasks(self) -> None:
        self.assertEqual(permits.generate(recruit_tasks()), expected())

    def test_as_maacore_loads_it(self) -> None:
        tasks = recruit_tasks()
        loaded = {name: dict(task) for name, task in tasks.items()}
        waits.merge(loaded, permits.generate(tasks))
        self.assertEqual(waits.task_list(loaded, "RecruitBegin", "next"), [permits.PAGE, *BEGIN_NEXT[1:]], "the page step at RecruitFlag's place, the rest as it was")
        self.assertEqual(loaded["RecruitBegin"]["algorithm"], "JustReturn")
        page = permits.effective(loaded, permits.PAGE)
        self.assertEqual({key: page[key] for key in permits.RECOGNITION if key in page}, {key: value for key, value in tasks["RecruitFlag"].items() if key != "action"}, "the page is recognised as RecruitFlag recognises it")
        self.assertEqual(page["action"], "DoNothing")
        self.assertEqual(waits.task_list(loaded, permits.PAGE, "next")[-1], permits.END, "a recognised page never fails")
        count = permits.effective(loaded, permits.COUNT)
        self.assertEqual((count["algorithm"], count["text"], count["isAscii"], count["action"], count["roi"]), ("OcrDetect", [], True, "DoNothing", permits.ROI), "any number, read as MaaCore reads numbers")
        self.assertEqual(waits.task_list(loaded, permits.COUNT, "next"), ["RecruitFlag", permits.END])
        self.assertEqual((waits.field(loaded, permits.END, "algorithm", None), waits.field(loaded, permits.END, "action", None)), ("JustReturn", "Stop"))
        for name in ("RecruitFlag", "Recruit", "RecruitConfirm", "NumberOcrReplace"):
            with self.subTest(unchanged=name):
                self.assertEqual(loaded[name], tasks[name])
        self.assertEqual(set(loaded) - set(tasks), set(permits.NAMES))

    def test_names_of_their_own(self) -> None:
        generated = permits.generate(recruit_tasks())
        self.assertFalse(any("@" in name for name in permits.NAMES), "no template inheritance from a task of MaaCore's")
        self.assertTrue(all(waits.PLAIN_NAME.match(name) for name in generated))

    def test_nothing_when_the_resource_is_not_as_expected(self) -> None:
        cases: dict[str, Any] = {
            "no RecruitBegin": lambda tasks: tasks.pop("RecruitBegin"),
            "no RecruitFlag": lambda tasks: tasks.pop("RecruitFlag"),
            "no NumberOcrReplace": lambda tasks: tasks.pop("NumberOcrReplace"),
            "a RecruitBegin without RecruitFlag": lambda tasks: tasks["RecruitBegin"].update(next=BEGIN_NEXT[1:]),
            "RecruitFlag twice": lambda tasks: tasks["RecruitBegin"].update(next=[*BEGIN_NEXT, "RecruitFlag"]),
            "RecruitFlag as an expression": lambda tasks: tasks["RecruitBegin"].update(next=["RecruitFlag#self", *BEGIN_NEXT[1:]]),
            "a next that is no list": lambda tasks: tasks["RecruitBegin"].update(next="RecruitFlag"),
            "RecruitFlag a template": lambda tasks: tasks["RecruitFlag"].update(algorithm="MatchTemplate"),
            "RecruitFlag without an algorithm": lambda tasks: tasks["RecruitFlag"].pop("algorithm"),
            "RecruitFlag that does not stop": lambda tasks: tasks["RecruitFlag"].update(action="DoNothing"),
            "RecruitFlag without text": lambda tasks: tasks["RecruitFlag"].update(text=[]),
            "RecruitFlag with a field the page step would not take": lambda tasks: tasks["RecruitFlag"].update(sub=["Other"]),
            "a number task with a text": lambda tasks: tasks["NumberOcrReplaceHotfix"].update(text=["1"]),
            "a number task that is a template": lambda tasks: tasks["NumberOcrReplaceHotfix"].update(algorithm="MatchTemplate"),
            "a number task with sub tasks": lambda tasks: tasks["NumberOcrReplaceHotfix"].update(sub=["Other"]),
            "a name of the web UI's taken": lambda tasks: tasks.update({permits.END: {}}),
            "base tasks in a circle": lambda tasks: tasks.update({"RecruitFlag": {"baseTask": "Loop1"}, "Loop1": {"baseTask": "Loop2"}, "Loop2": {"baseTask": "Loop1"}}),
        }
        for what, change in cases.items():
            with self.subTest(what), self.assertLogs("maa_webui.permits", "DEBUG") as logged:
                tasks = recruit_tasks()
                change(tasks)
                self.assertEqual(permits.generate(tasks), {})
                self.assertIn("no reading of the recruitment permits", "\n".join(logged.output))

    def test_the_title_as_the_merged_resource_has_it(self) -> None:
        tasks = recruit_tasks()
        tasks["RecruitFlag"] = {"baseTask": "Title", "action": "Stop", "Doc": "the title"}
        tasks["Title"] = {**TITLE, "fullMatch": True, "postDelay_Doc": "x"}
        self.assertEqual(permits.generate(tasks)[permits.PAGE], {**TITLE, "fullMatch": True, "action": "DoNothing", "next": [permits.COUNT, "RecruitFlag", permits.END]})

    def test_the_client_sets_the_next_of_recruit_begin(self) -> None:
        self.assertEqual(permits.generate(recruit_tasks(), {"RecruitBegin": {"next"}}), {}, "maa-cli loads the client's folder after the web UI's file")
        self.assertEqual(permits.generate(recruit_tasks(), {"RecruitFlag": {"text"}, "NumberOcrReplace": {"binThreshold"}}), expected())


class LayersTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.installed = self.tmp / "resource"
        self.hot = self.tmp / "MaaResource" / "resource"
        self.dirs = [self.installed, self.hot]
        tasks = recruit_tasks()
        hotfix = tasks.pop("NumberOcrReplaceHotfix")
        write_json(self.installed / "tasks" / "tasks.json", tasks)
        write_json(self.installed / "tasks" / "hotfix" / "ocr_replace.json", {"NumberOcrReplaceHotfix": hotfix})

    def generated(self, client_type: str = "Official") -> dict[str, Any]:
        data = permits.task_file(self.dirs, client_type)
        return json.loads(data) if data is not None else {}

    def test_layers(self) -> None:
        self.assertEqual(self.generated(), expected())
        self.assertEqual(self.generated("Bilibili"), expected())
        # The hot update moves the title: the page step follows.
        write_json(self.hot / "tasks" / "tasks.json", {"RecruitFlag": {"roi": [40, 90, 250, 110]}})
        self.assertEqual(self.generated()[permits.PAGE]["roi"], [40, 90, 250, 110])
        # A client with a title of its own: the page step looks for that one, for that client only.
        write_json(self.installed / "global" / "YoStarJP" / "resource" / "tasks" / "tasks.json", {"RecruitFlag": {"text": ["公開求人"]}, "NumberOcrReplace": {"binThreshold": [160, 255]}})
        write_json(self.installed / "global" / "YoStarEN" / "resource" / "tasks" / "tasks.json", {"RecruitFlag": {"fullMatch": True, "text": ["Recruit"]}})
        self.assertEqual(self.generated("YoStarJP")[permits.PAGE], {**TITLE, "roi": [40, 90, 250, 110], "text": ["公開求人"], "action": "DoNothing", "next": [permits.COUNT, "RecruitFlag", permits.END]})
        self.assertEqual(self.generated("YoStarEN")[permits.PAGE]["text"], ["Recruit"])
        self.assertTrue(self.generated("YoStarEN")[permits.PAGE]["fullMatch"])
        self.assertEqual(self.generated()[permits.PAGE]["text"], ["公开招募"])
        # A client whose own folder breaks the conditions, or sets RecruitBegin's next after the web UI's file.
        write_json(self.hot / "global" / "txwy" / "resource" / "tasks" / "tasks.json", {"RecruitFlag": {"action": "ClickSelf"}})
        self.assertEqual(self.generated("txwy"), {})
        write_json(self.hot / "global" / "YoStarKR" / "resource" / "tasks" / "tasks.json", {"RecruitBegin": {"next": BEGIN_NEXT}})
        self.assertEqual(self.generated("YoStarKR"), {})
        self.assertIn(permits.PAGE, self.generated())

    def test_broken_resource_file(self) -> None:
        (self.hot / "tasks").mkdir(parents=True)
        (self.hot / "tasks" / "broken.json").write_text("{", encoding="utf-8")
        with self.assertLogs("maa_webui.permits", "WARNING"):
            self.assertIsNone(permits.task_file(self.dirs, "Official"))

    def test_nothing_to_read(self) -> None:
        write_json(self.installed / "tasks" / "tasks.json", {"Other": {}})
        self.assertIsNone(permits.task_file(self.dirs, "Official"))
        self.assertIsNone(permits.task_file([self.tmp / "missing"], "Official"))


# MaaCore's log ----------------------------------------------------------------------------------------------------------

STAMP = "2026-12-18 04:16:41.042"


def callback(what: str, message: dict[str, Any], stamp: str = STAMP) -> str:
    """A line of MaaCore's asst.log for one callback, as v6.23.4 writes it."""
    return f"[{stamp}][INF][Px628763][Tx59072] Assistant::append_callback | {what} {json.dumps(message, ensure_ascii=False, separators=(',', ':'))}\n"


def chain_start(taskid: int, stamp: str = STAMP, chain: str = "Recruit") -> str:
    return callback("TaskChainStart", {"taskchain": chain, "taskid": taskid, "uuid": "27ab8e0628abf88d"}, stamp)


def chain_end(taskid: int, stamp: str = STAMP, what: str = "TaskChainCompleted", chain: str = "Recruit") -> str:
    return callback(what, {"taskchain": chain, "taskid": taskid, "uuid": "27ab8e0628abf88d"}, stamp)


def sub_task(taskid: int, task: str, result: dict[str, Any], stamp: str = STAMP, chain: str = "Recruit") -> str:
    details = {"action": "DoNothing", "algorithm": "OcrDetect", "exec_times": 1, "max_times": 2147483647, "result": result, "task": task}
    return callback("SubTaskStart", {"class": "asst::ProcessTask", "details": details, "first": ["RecruitBegin"], "pre_task": "", "subtask": "ProcessTask", "taskchain": chain, "taskid": taskid, "uuid": "27ab8e0628abf88d"}, stamp)


def reading(taskid: int, text: Any, score: Any = 0.999993, stamp: str = STAMP, chain: str = "Recruit") -> str:
    return sub_task(taskid, permits.COUNT, {"rect": [790, 24, 87, 30], "score": score, "text": text}, stamp, chain)


def confirm(taskid: int, stamp: str = STAMP) -> str:
    return sub_task(taskid, permits.CONFIRM, {"rect": [888, 556, 182, 51], "score": 0.980917, "template": "RecruitConfirm.png"}, stamp)


def local(stamp: str) -> str:
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").astimezone().isoformat(timespec="seconds")


class LogTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.log = self.tmp / "state" / "debug" / "asst.log"
        self.log.parent.mkdir(parents=True)

    def append(self, *lines: str) -> None:
        with open(self.log, "a", encoding="utf-8") as handle:
            handle.write("".join(lines))

    def take(self, *lines: str, final: bool = True) -> tuple[int, str] | None:
        watch = permits.LogWatch(self.log)
        self.append(*lines)
        return watch.take(final)

    def test_the_last_chain_with_a_reading_less_its_confirmed_recruitments(self) -> None:
        found = self.take(
            "[2026-12-18 04:16:40.900][TRC][Px628763][Tx59072] ProcessTask::run | enter\n",
            chain_start(7),
            confirm(7, "2026-12-18 04:16:42.000"),  # before the reading: already in the number
            reading(7, "1626", stamp="2026-12-18 04:16:45.000"),
            confirm(7, "2026-12-18 04:17:06.063"),
            confirm(7, "2026-12-18 04:17:20.000"),
            chain_end(7, "2026-12-18 04:17:30.348"),
        )
        self.assertEqual(found, (1624, local("2026-12-18 04:17:30")))
        found = self.take(
            chain_start(9, "2026-12-18 12:00:00.000"),
            reading(9, "1624", stamp="2026-12-18 12:00:05.000"),
            confirm(9, "2026-12-18 12:00:30.000"),
            chain_end(9, "2026-12-18 12:00:40.000"),
            chain_start(10, "2026-12-18 12:01:00.000", chain="Infrast"),
            chain_end(10, "2026-12-18 12:05:00.000", chain="Infrast"),
        )
        self.assertEqual(found, (1623, local("2026-12-18 12:00:40")))

    def test_several_chains_each_with_its_own_recruitments(self) -> None:
        found = self.take(
            chain_start(3),
            reading(3, "40", stamp="2026-12-18 04:16:41.000"),
            confirm(3),
            chain_end(3, "2026-12-18 04:17:00.000"),
            chain_start(5),
            confirm(5),  # a chain without a reading changes nothing
            chain_end(5, "2026-12-18 04:18:00.000"),
        )
        self.assertEqual(found, (39, local("2026-12-18 04:17:00")))
        found = self.take(chain_start(3), reading(3, "40"), chain_end(3), chain_start(5), reading(5, "38", stamp="2026-12-18 05:00:00.000"), confirm(5), confirm(5), chain_end(5, "2026-12-18 05:01:00.000"))
        self.assertEqual(found, (36, local("2026-12-18 05:01:00")))

    def test_a_chain_read_again_and_never_below_zero(self) -> None:
        self.assertEqual(self.take(chain_start(1), reading(1, "1626"), confirm(1), reading(1, "1625"), confirm(1), chain_end(1))[0], 1624, "a retried Recruit task reads the page again")
        self.assertEqual(self.take(chain_start(1), reading(1, "1626"), confirm(1), reading(1, "16a6"), confirm(1), chain_end(1))[0], 1624, "a later reading that is not one for sure changes nothing")
        self.assertEqual(self.take(chain_start(1), reading(1, "2"), confirm(1), confirm(1), confirm(1), chain_end(1))[0], 0)

    def test_no_reading(self) -> None:
        cases = {
            "none at all": [chain_start(1), confirm(1), chain_end(1)],
            "a low score": [chain_start(1), reading(1, "1626", score=0.5), chain_end(1)],
            "a score that is no number": [chain_start(1), reading(1, "1626", score=True), chain_end(1)],
            "no score": [chain_start(1), sub_task(1, permits.COUNT, {"text": "1626"}), chain_end(1)],
            "letters": [chain_start(1), reading(1, "16a6"), chain_end(1)],
            "nothing read": [chain_start(1), reading(1, ""), chain_end(1)],
            "six digits": [chain_start(1), reading(1, "123456"), chain_end(1)],
            "a leading zero": [chain_start(1), reading(1, "0123"), chain_end(1)],
            "a sign": [chain_start(1), reading(1, "-5"), chain_end(1)],
            "a separator": [chain_start(1), reading(1, "1,626"), chain_end(1)],
            "not a text": [chain_start(1), reading(1, 1626), chain_end(1)],
            "another chain's reading": [chain_start(1, chain="Custom"), reading(1, "1626", chain="Custom"), chain_end(1, chain="Custom")],
            "a broken line": [chain_start(1), reading(1, "1626")[:-40] + "\n", chain_end(1)],
            "another task": [chain_start(1), sub_task(1, "RecruitPermitCount", {"rect": [0, 0, 1, 1], "score": 0.99, "text": "1626"}), chain_end(1)],
        }
        for what, lines in cases.items():
            with self.subTest(what):
                self.assertIsNone(self.take(*lines))
        self.assertEqual(self.take(chain_start(1), reading(1, "0"), chain_end(1))[0], 0, "no permits is a reading")

    def test_a_chain_that_has_not_ended_counts_at_the_end_of_the_run(self) -> None:
        watch = permits.LogWatch(self.log)
        self.append(chain_start(1), reading(1, "1626", stamp="2026-12-18 04:16:45.000"), confirm(1, "2026-12-18 04:17:06.000"))
        self.assertIsNone(watch.take(final=False))
        self.assertEqual(watch.take(final=True), (1625, local("2026-12-18 04:17:06")))
        self.append(chain_end(1, "2026-12-18 04:17:07.000", what="TaskChainStopped"))
        self.assertEqual(watch.take(final=False), (1625, local("2026-12-18 04:17:07")))

    def test_only_what_the_run_appends(self) -> None:
        self.append(chain_start(1), reading(1, "1626"), chain_end(1))
        self.assertIsNone(self.take(chain_start(2), chain_end(2)), "the earlier run's reading is not this run's")

    def test_read_in_parts(self) -> None:
        watch = permits.LogWatch(self.log)
        line = reading(1, "1626")
        self.append(chain_start(1), line[:50])
        self.assertIsNone(watch.take(final=True), "a line still being written waits")
        self.append(line[50:], chain_end(1))
        self.assertEqual(watch.take(final=True)[0], 1626)
        self.append(chain_start(2), reading(2, "1500"), chain_end(2))
        self.assertEqual(watch.take(final=False)[0], 1500)

    def test_a_log_set_aside_or_shorter(self) -> None:
        self.append("x" * 4000 + "\n", chain_start(1), reading(1, "1626"), chain_end(1))
        watch = permits.LogWatch(self.log)
        # MaaCore sets a large log aside when it starts: the new file is all this run's.
        self.log.rename(self.log.with_name("asst.bak.log"))
        self.append(chain_start(2), reading(2, "1500"), chain_end(2))
        self.assertEqual(watch.take(final=True)[0], 1500)
        self.append(chain_start(3), reading(3, "1400"), chain_end(3))
        self.assertEqual(watch.take(final=True)[0], 1400, "then on from where it was")
        # Emptied in place: shorter than before, so read from its start.
        self.log.write_text(chain_start(4) + reading(4, "1300") + chain_end(4), encoding="utf-8")
        self.assertEqual(watch.take(final=True)[0], 1300)
        # Missing when the run starts, then written.
        self.log.unlink()
        watch = permits.LogWatch(self.log)
        self.assertIsNone(watch.take(final=True))
        self.append(chain_start(5), reading(5, "1200"), chain_end(5))
        self.assertEqual(watch.take(final=True)[0], 1200)

    def test_a_bounded_amount(self) -> None:
        with mock.patch.object(permits, "MAX_READ", 2000), mock.patch.object(permits, "MAX_LINE", 1000):
            watch = permits.LogWatch(self.log)
            self.append(chain_start(1), reading(1, "1626"), chain_end(1), "y" * 5000 + "\n", "z" * 3000 + "\n", chain_start(2), reading(2, "1500"), chain_end(2))
            self.assertEqual(watch.take(final=True)[0], 1500, "only the end of a long log is read")
            self.append("w" * 1500 + "\n", chain_start(3), reading(3, "1400"), chain_end(3))
            self.assertEqual(watch.take(final=True)[0], 1400, "a line longer than a line may be is passed over")


# permits.json and the event ---------------------------------------------------------------------------------------


class StoreTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.make_tmp()
        self.path = self.tmp / "data" / "permits.json"
        self.path.parent.mkdir()
        self.log = self.tmp / "data" / "state" / "debug" / "asst.log"
        self.log.parent.mkdir(parents=True)
        self.changes: list[dict[str, Any]] = []
        self.warnings: list[str] = []

    def store(self) -> permits.Permits:
        store = permits.Permits(self.path, self.log, self.changes.append, self.warnings.append)
        self.assertIsNone(store.load())
        return store

    def append(self, *lines: str) -> None:
        with open(self.log, "a", encoding="utf-8") as handle:
            handle.write("".join(lines))

    async def test_a_chain_end_reads_the_log_and_the_run_end_the_rest(self) -> None:
        store = self.store()
        self.assertEqual(store.doc(), {"count": None, "at": None})
        self.append(chain_start(1), reading(1, "1500"), chain_end(1))
        store.run_started(True)
        store.line("[2026-12-18 04:16:41 INFO ] Recruit Completed", "Recruit Completed")
        await store.flush()
        self.assertEqual(self.changes, [], "nothing of this run yet: the earlier run's lines do not count")
        self.append(chain_start(7), reading(7, "1626", stamp="2026-12-18 04:16:45.000"), confirm(7), chain_end(7, "2026-12-18 04:17:07.348"))
        store.line("Recruit Completed", "Recruit Completed")
        store.line("[2026-12-18 04:17:07 INFO ] Fight Completed", "Fight Completed")
        await store.flush()
        self.assertEqual(self.changes, [], "only maa-cli's line of a Recruit chain's end")
        store.line("[2026-12-18 04:17:07 INFO ] Recruit Completed", "Recruit Completed")
        await store.flush()
        doc = {"count": 1625, "at": local("2026-12-18 04:17:07")}
        self.assertEqual((store.doc(), self.changes), (doc, [doc]))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"version": 1, **doc})
        store.run_ended()
        await store.flush()
        self.assertEqual(self.changes, [doc], "the same reading again is no change")
        # The next run without a reading keeps the number; one without the task file reads nothing.
        store.run_started(True)
        self.append(chain_start(8), confirm(8), chain_end(8))
        store.line("[2026-12-18 05:00:00 ERROR] Recruit Error", "Recruit Error")
        store.run_ended()
        await store.flush()
        store.run_started(False)
        self.append(chain_start(9), reading(9, "1000"), chain_end(9))
        store.line("[2026-12-18 05:00:00 INFO ] Recruit Completed", "Recruit Completed")
        store.run_ended()
        await store.flush()
        self.assertEqual((store.doc(), self.changes), (doc, [doc]))
        # Kept over a restart.
        again = self.store()
        self.assertEqual(again.doc(), doc)

    async def test_an_invalid_file(self) -> None:
        for broken in ("{", json.dumps({"version": 2, "count": 1, "at": "x"}), json.dumps({"version": 1, "count": -1, "at": "x"}), json.dumps({"version": 1, "count": True, "at": "x"}), json.dumps({"version": 1, "count": 1, "at": ""}), json.dumps({"version": 1, "count": 100000, "at": "x"}), "[]"):
            with self.subTest(broken=broken):
                self.path.write_text(broken, encoding="utf-8")
                store = permits.Permits(self.path, self.log, self.changes.append, self.warnings.append)
                self.assertIn("permits.json", store.load() or "")
                self.assertEqual(store.doc(), {"count": None, "at": None})

    async def test_a_failing_read_leaves_the_number(self) -> None:
        store = self.store()
        store.run_started(True)
        with mock.patch.object(permits.LogWatch, "take", side_effect=RuntimeError("boom")):
            store.run_ended()
            await store.flush()
        self.assertEqual((store.doc(), self.changes), ({"count": None, "at": None}, []))


# Runs ------------------------------------------------------------------------------------------------------------------------


class RunTest(TempDirMixin, unittest.IsolatedAsyncioTestCase):
    """A queue run and 单次运行 of a Recruit task load the task file and read the number; other runs do not."""

    async def asyncSetUp(self) -> None:
        self.make_tmp()

    async def controller(self) -> Controller:
        settings = self.make_settings()
        write_json(settings.resource_dir / "tasks" / "Recruit.json", recruit_tasks())
        controller = Controller(settings)
        await controller.startup()
        self.addAsyncCleanup(asyncio.wait_for, controller.shutdown(), 30)
        return controller

    async def run_maa(self, controller: Controller, start: Any, **env: str) -> dict[str, Any]:
        with mock.patch.dict(os.environ, {"FAKE_MAA_SLEEP": "0", **{f"FAKE_MAA_{key.upper()}": value for key, value in env.items()}}):
            await start
            await asyncio.wait_for(controller.runner.wait_idle(), 20)
        await controller.permits.flush()
        return [entry for entry in self.records() if entry["argv"][:1] == ["run"]][-1]

    async def test_queue_run_and_single_run(self) -> None:
        controller = await self.controller()
        await controller.store.set_tasks([{"type": "Award", "params": {}}, {"type": "Recruit", "params": {}}, {"type": "Mall", "params": {}}], controller.store.queue_rev)
        recruit_id = controller.store.tasks[1]["id"]

        async def connected() -> bool:
            return False

        events: list[str] = []
        stream = event_stream(controller.runner, controller.runner.last_seq, connected, keepalive=0.2)

        async def read() -> None:
            async for chunk in stream:
                if chunk.startswith("event: permits"):
                    events.append(chunk)

        reader = asyncio.create_task(read())
        await asyncio.sleep(0.05)
        record = await self.run_maa(controller, controller.start_queue(), permits=json.dumps([{"text": "1626", "taps": 3}]))
        self.assertEqual(record["user_resource"], ["tasks/maa_webui_permits.json"], "this resource has no step of the longer waits")
        self.assertEqual(record["profile"]["resource"], {"user_resource": True})
        self.assertEqual(json.loads(controller.paths.permits_task_file.read_bytes()), expected())
        doc = controller.info("permits")
        self.assertEqual(doc["count"], 1623)
        self.assertEqual(json.loads(controller.paths.permits_json.read_text(encoding="utf-8")), {"version": 1, **doc})
        # 单次运行 of the Recruit task.
        await self.run_maa(controller, controller.start_task(recruit_id), permits=json.dumps([{"text": "1623", "taps": 1}]))
        self.assertEqual(controller.info("permits")["count"], 1622)
        # A reading that is not one for sure, and a chain without a reading: the number stays.
        await self.run_maa(controller, controller.start_task(recruit_id), permits=json.dumps([{"text": "16Z2", "taps": 1}]))
        await self.run_maa(controller, controller.start_queue(), permits=json.dumps([None]))
        self.assertEqual(controller.info("permits")["count"], 1622)
        await asyncio.sleep(0.1)
        controller.runner.close_streams()
        await asyncio.wait_for(reader, 5)
        self.assertEqual(len(events), 2)
        self.assertEqual(json.loads(events[-1].split("data: ", 1)[1]), controller.info("permits"))

    async def test_other_runs_do_not_load_it(self) -> None:
        controller = await self.controller()
        await controller.store.set_tasks([{"type": "Award", "params": {}}, {"type": "Recruit", "params": {}, "enabled": False}], controller.store.queue_rev)
        record = await self.run_maa(controller, controller.start_queue(), permits=json.dumps([{"text": "1626"}]))
        self.assertIsNone(record["user_resource"], "a queue run without a Recruit task")
        self.assertEqual(record["profile"].get("resource"), None)
        record = await self.run_maa(controller, controller.start_niuza("GreenTicket@Store@Begin", {}))
        self.assertIsNone(record["user_resource"], "牛杂")
        self.assertFalse(controller.paths.permits_task_file.exists())
        self.assertEqual(controller.info("permits"), {"count": None, "at": None})

    async def test_a_resource_without_the_page_runs_as_before(self) -> None:
        controller = await self.controller()
        write_json(controller.settings.resource_dir / "tasks" / "Recruit.json", {**recruit_tasks(), "RecruitBegin": {"algorithm": "JustReturn", "next": ["Recruit"]}})
        await controller.store.set_tasks([{"type": "Recruit", "params": {}}], controller.store.queue_rev)
        record = await self.run_maa(controller, controller.start_queue(), permits=json.dumps([{"text": "1626"}]))
        self.assertIsNone(record["user_resource"], "no file, and no step of the longer waits in this resource")
        self.assertEqual([task["type"] for task in record["run"]["tasks"]], ["Recruit"])
        self.assertEqual(controller.info("permits"), {"count": None, "at": None}, "without the file, a line in the log is not ours to read")


class ApiTest(TempDirMixin, unittest.TestCase):
    def test_info(self) -> None:
        self.make_tmp()
        settings = self.make_settings()
        write_json(settings.data_dir / "permits.json", {"version": 1, "count": 1626, "at": "2026-12-18T04:17:07+08:00"})
        with TestClient(create_app(settings), base_url="http://127.0.0.1:3001") as client:
            self.assertEqual(client.get("/api/info/permits").json(), {"count": 1626, "at": "2026-12-18T04:17:07+08:00"})
            response = client.get("/api/info/nope")
            self.assertEqual(response.status_code, 404)
            self.assertIn("nope", response.json()["error"])
            schema = client.get("/api/catalog").json()["tasks"]
            self.assertNotIn("info", schema.get("Fight", {}))


if __name__ == "__main__":
    unittest.main()

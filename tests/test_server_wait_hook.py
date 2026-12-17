"""The wait for the game's server, native/server_wait.c, against a fake libMaaCore.so and OpenCV (tests/fake_controller.c), loaded the way maa-cli loads MaaCore (DESIGN 7.3).

Pictures are drawn by the fake: a light page, and for the screenshots it is told the game's band with its diamond.
Needs a C compiler (`$CC`, else `cc`) and an x86-64 machine (the only one the hook has the wait for); skipped otherwise.
"""

from __future__ import annotations

import os
import platform
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from support import TESTS_DIR
from test_synthesis_hook import CC, HAVE_CC, HOOK_SOURCES, STRICT, USER_PAGE, compile_c

FAKE = TESTS_DIR / "fake_controller.c"
X86_64 = platform.machine().lower() in ("x86_64", "amd64")
PREFIX = "server wait: "
OFF = "off: {}; MaaCore gets every screenshot as it is"


class Run:
    """What one run printed: the fake's summary (stdout) and the hook's lines (stderr), and how long it took."""

    def __init__(self, stdout: str, stderr: str, seconds: float) -> None:
        self.values = dict(line.partition("=")[::2] for line in stdout.splitlines() if "=" in line)
        self.lines = [line.split("] ", 1)[1] for line in stderr.splitlines() if line.startswith("[")]
        self.stderr = stderr
        self.seconds = seconds

    @property
    def got(self) -> list[int]:
        return [int(shot) for shot in self.values["got"].split(",") if shot]

    def number(self, key: str) -> int:
        return int(self.values[key])


@unittest.skipUnless(HAVE_CC and X86_64, f"no C compiler ({CC[0]}) or not x86-64")
class ServerWaitHookTest(unittest.TestCase):
    tmp: Path

    @classmethod
    def setUpClass(cls) -> None:
        handle = tempfile.TemporaryDirectory(prefix="maa-webui-wait-")
        cls.addClassCleanup(handle.cleanup)
        cls.tmp = Path(handle.name)
        compile_c("-shared", "-fPIC", "-O2", *STRICT, "-o", str(cls.tmp / "hook.so"), *(str(source) for source in HOOK_SOURCES), "-ldl")
        fake = ["-shared", "-fPIC", "-O0", *STRICT, "-fsemantic-interposition"]
        # One folder per MaaCore: libMaaCore.so and the OpenCV it loads ($ORIGIN). The OpenCV variants and the core without
        # need_exit stand for an OpenCV or a MaaCore that changed.
        for name, cv_flags, core_flags in (("core", [], []), ("noexit", [], ["-DFAKE_NO_NEED_EXIT"]), ("cv5", ["-DFAKE_CV_MAJOR=5"], []), ("nodestroy", ["-DFAKE_NO_MAT_DESTROY"], [])):
            folder = cls.tmp / name
            folder.mkdir()
            compile_c(*fake, "-DFAKE_OPENCV", *cv_flags, "-Wl,-soname,libfake_opencv.so", "-o", str(folder / "libfake_opencv.so"), str(FAKE))
            compile_c(*fake, *core_flags, "-Wl,-soname,libMaaCore.so", "-o", str(folder / "libMaaCore.so"), str(FAKE), f"-L{folder}", "-lfake_opencv", "-Wl,-rpath,$ORIGIN")
        # The material synthesis fake, as MaaCore v6.23.4 and as a MaaCore whose report_result changed.
        for name, flags in (("synthesis", []), ("changed", ["-DFAKE_CHANGED_REPORT_RESULT"])):
            (cls.tmp / name).mkdir()
            compile_c(*fake, *flags, "-Wl,-soname,libMaaCore.so", "-o", str(cls.tmp / name / "libMaaCore.so"), str(TESTS_DIR / "fake_maacore.c"))
        compile_c(*STRICT, "-o", str(cls.tmp / "driver"), str(TESTS_DIR / "fake_maacore_driver.c"), "-ldl")

    def play(self, *args: str, wait: str | None = "1", times: str | None = "5,3000,60000", library: str = "core", hook: bool = True, extra: dict[str, str] | None = None) -> Run:
        env = {key: value for key, value in os.environ.items() if not key.startswith("MAA_WEBUI_") and key != "LD_PRELOAD"}
        if hook:
            env["LD_PRELOAD"] = str(self.tmp / "hook.so")
        if wait is not None:
            env["MAA_WEBUI_SERVER_WAIT"] = wait
        if times is not None:
            env["MAA_WEBUI_SERVER_WAIT_TIMES"] = times
        env.update(extra or {})
        started = time.monotonic()
        result = subprocess.run([str(self.tmp / "driver"), str(self.tmp / library / "libMaaCore.so"), *args], env=env, capture_output=True, text=True, timeout=60)
        run = Run(result.stdout, result.stderr, time.monotonic() - started)
        self.assertEqual(result.returncode, 0, result.stderr)
        if library != "synthesis" and library != "changed":
            # Every picture constructed in a slot is destroyed once: none leaked, none twice, none copied bitwise.
            self.assertEqual((run.values["errors"], run.number("wrong_this")), ("", 0))
            self.assertEqual(run.number("constructed"), run.number("shots"))
            self.assertEqual(run.number("destroyed"), run.number("shots"))
            self.assertEqual(len(run.got), int(dict(arg.split("=", 1) for arg in args).get("looks", "3")))
        return run

    def hook_lines(self, run: Run) -> list[str]:
        return [line.removeprefix(PREFIX) for line in run.lines]

    # The wait -------------------------------------------------------------------------------------------------------

    def test_band_for_some_pictures_then_gone(self) -> None:
        run = self.play("bands=2-4")
        self.assertEqual((run.got, run.number("band_seen"), run.number("shots")), ([1, 5, 6], 0, 6), "MaaCore's second look gets the first picture without the band")
        self.assertEqual(run.lines, [], "a short wait says nothing")
        # Without the hook, or without the variable, MaaCore sees the band.
        for plain in (self.play("bands=2-4", hook=False), self.play("bands=2-4", wait=None), self.play("bands=2-4", wait="yes")):
            self.assertEqual((plain.got, plain.number("band_seen"), plain.number("need_exit"), plain.stderr), ([1, 2, 3], 2, 0, ""))

    def test_a_long_wait_gets_a_line(self) -> None:
        run = self.play("bands=1-6", times="5,3000,0")
        self.assertEqual(run.got, [7, 8, 9])
        self.assertEqual(self.hook_lines(run), ["waited 0 s for the game's server"])
        self.assertIn("INFO ] server wait: waited", run.stderr)

    def test_every_look_waits_for_its_own_band(self) -> None:
        run = self.play("bands=1-2,4,6-8", "looks=4")
        self.assertEqual(run.got, [3, 5, 9, 10])

    def test_band_that_never_ends(self) -> None:
        run = self.play("bands=1-1000", "size=640x360", times="2,150,0")
        first = run.got[0]
        self.assertGreater(first, 1)
        self.assertEqual(run.got, [first, first + 1, first + 2], "after the limit the band passes as it is, at once")
        self.assertEqual(run.number("band_seen"), 3)
        self.assertEqual(len(run.lines), 1)
        self.assertRegex(run.lines[0], r"^server wait: the game has waited for its server for \d+ s; MaaCore gets the screenshots as they are until that ends$")
        self.assertIn("WARN ]", run.stderr)

    def test_limit_ends_with_the_band(self) -> None:
        # The limit holds for one band; a picture without it and the next band is waited for again.
        run = self.play("bands=1-60,62-64", "looks=60", "size=640x360", times="2,40,60000")
        got = run.got
        self.assertIn(61, got)
        after = got.index(61)
        self.assertEqual(got[: after + 1], list(range(got[0], 62)))
        self.assertEqual(got[after + 1 : after + 3], [65, 66])
        self.assertEqual(len(run.lines), 1)

    def test_stop_during_the_wait(self) -> None:
        run = self.play("bands=1-1000", "stop_at=4", "looks=2", times="5,20000,0")
        self.assertEqual(run.got, [4, 5], "the picture of the moment Stop came, then MaaCore's next look at once")
        self.assertGreater(run.number("need_exit"), 0)
        self.assertEqual(run.lines, [])
        self.assertLess(run.seconds, 5)

    def test_stop_before_the_first_look(self) -> None:
        run = self.play("bands=1-1000", "stop_at=1", times="5,20000,0")
        self.assertEqual((run.got, run.lines), ([1, 2, 3], []))

    # Pictures ---------------------------------------------------------------------------------------------------------

    def test_other_sizes_are_scaled(self) -> None:
        for size in ("1920x1080", "1600x900", "640x360", "1280x720"):
            with self.subTest(size=size):
                self.assertEqual(self.play("bands=2-4", f"size={size}").got, [1, 5, 6])
        with self.subTest(case="a sub-matrix of a wider picture"):
            self.assertEqual(self.play("bands=2-4", "roi=1").got, [1, 5, 6])

    def test_pictures_it_does_not_read(self) -> None:
        for args in (["type=8UC1"], ["type=8UC4"], ["type=32FC3"], ["dims=3"], ["size=320x180"], ["size=600x360"], ["size=1280x300"]):
            with self.subTest(args=args):
                run = self.play("bands=1-3", *args)
                self.assertEqual((run.got, run.lines), ([1, 2, 3], []), "not the band: passed as it is")

    def test_a_picture_not_laid_out_as_opencv_4(self) -> None:
        run = self.play("bands=1-3", "magic=bad")
        self.assertEqual(run.got, [1, 2, 3])
        self.assertEqual(self.hook_lines(run), [OFF.format("a screenshot is not laid out as OpenCV 4's cv::Mat")])

    def test_the_fade(self) -> None:
        self.assertEqual(self.play("bands=2-4", "look=fade").got, [1, 5, 6])
        self.assertEqual(self.play("bands=2-4", "look=dim").got, [1, 5, 6], "an outline still brighter than mid grey")
        self.assertEqual(self.play("bands=2-4", "look=faint").got, [1, 2, 3], "the faintest frames of the fade are left out")
        self.assertEqual(self.play("bands=2-4", "look=dark").got, [1, 2, 3], "and an outline that has faded below mid grey")

    def test_not_the_band(self) -> None:
        # A white diamond on a light page, a white ring, a yellow diamond and a filled one on a darkened bottom.
        for page in ("light", "white-diamond", "ring", "yellow", "filled"):
            with self.subTest(page=page):
                run = self.play(f"page={page}")
                self.assertEqual((run.got, run.lines), ([1, 2, 3], []))

    # Off --------------------------------------------------------------------------------------------------------------

    def test_maacore_or_opencv_changed(self) -> None:
        for library, why in (
            ("noexit", "libMaaCore.so has no InstHelper::need_exit (MaaCore changed)"),
            ("cv5", "the OpenCV MaaCore loads is not version 4, whose cv::Mat this reads"),
            ("nodestroy", "the OpenCV MaaCore loads has no cv::Mat::~Mat or cv::getVersionMajor"),
        ):
            with self.subTest(library=library):
                run = self.play("bands=1-3", "looks=4", library=library)
                self.assertEqual(run.got, [1, 2, 3, 4])
                self.assertEqual(self.hook_lines(run), [OFF.format(why)], "one line in the process")

    def test_times_that_make_no_sense(self) -> None:
        for times in ("5,100", "5,100,1,2", "0,100,1", "a,100,1", "5,,1", ""):
            with self.subTest(times=times):
                run = self.play("bands=1-3", times=times)
                self.assertEqual(run.got, [1, 2, 3])
                self.assertEqual(self.hook_lines(run), [OFF.format("MAA_WEBUI_SERVER_WAIT_TIMES is not <ms>,<ms>,<ms>")])

    # Beside the crafting parts ----------------------------------------------------------------------------------------

    def test_no_crafting_hook_is_active(self) -> None:
        # MaaCore's own material synthesis (OperProgress, a user's Custom task) in a run with the wait alone: as without
        # the hook, also when MaaCore changed one of the names the crafting parts replace.
        for library in ("synthesis", "changed"):
            with self.subTest(library=library):
                plain = self.play(*USER_PAGE, library=library, hook=False, wait=None, times=None)
                waited = self.play(*USER_PAGE, library=library, times=None)
                self.assertEqual((waited.values, waited.stderr), (plain.values, ""))
                self.assertEqual(plain.values["report_result"], "0")
        # Crafting asked for with a MaaCore that changed: refused as before.
        refused = self.play(*USER_PAGE, library="changed", times=None, extra={"MAA_WEBUI_SYNTHESIS_COUNT": "7"})
        self.assertEqual(refused.lines, ["synthesis count: libMaaCore.so lacks a function this hook replaces (MaaCore changed); the hook stops the synthesis without crafting"])


if __name__ == "__main__":
    unittest.main()

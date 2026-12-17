"""native/synthesis_count.c against a fake libMaaCore.so (tests/fake_maacore.c), loaded the way maa-cli loads MaaCore (DESIGN 7.1).

Without page readings the hook crafts one unit per press of 加工; with them (MAA_WEBUI_SYNTHESIS_READINGS=1 and the
web UI's tasks known to the fake) it crafts batches it reads back from the page.

Needs a C compiler (`$CC`, else `cc`); skipped without one. Nothing here touches a device or the installed MaaCore.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import REPO_DIR, TESTS_DIR

HOOK_SOURCES = (REPO_DIR / "native" / "synthesis_count.c", REPO_DIR / "native" / "stock_craft.c", REPO_DIR / "native" / "dual_chip.c", REPO_DIR / "native" / "server_wait.c")
CC = shlex.split(os.environ.get("CC") or "cc")
HAVE_CC = shutil.which(CC[0]) is not None
STRICT = ["-Wall", "-Wextra", "-Werror"]
PROBES = "Begin|MiniGame@Synthesis@Cut|MiniGame@Synthesis@Long|MiniGame@MaterialSynthesis@Material|"
# The user's page: 7 wanted, the game asks for 2, the top ingredient at 5/1, the other two ample (the lower right needs 2 a unit).
USER_PAGE = ("required=2", "A=5", "B=29", "C=27", "need_C=2", "sub=badge", "A1=100", "A2=100")
# The same page with the device's morale: 24 an operator, 8 a unit of the opened material, 4 a unit of the top ingredient.
DEVICE_PAGE = (*USER_PAGE, "per=24", "cost_T=8", "cost_A=4", "money_T=400", "money_A=200")
READINGS = ("MaaWebuiSynthesisCount", "MaaWebuiSynthesisMoraleCost", "MaaWebuiSynthesisMoneyCost", "MaaWebuiSynthesisMorale")
# The rooms of the base as their labels read (DESIGN 7.1), and what MaaCore's OCR of an operator card's empty label area
# gave on the device after its filter to [BF0-9].
ROOMS = ("1F01", "1F02", *(f"B{floor}0{room}" for floor, rooms in ((1, 7), (2, 7), (3, 7), (4, 4)) for room in range(1, rooms + 1)))
NOISE = ("1", "0", "4", "7", "74", "2", "9", "14", "27", "73", "60", "04", "8", "3", "200", "100", "1000", "2000", "8000")
LABEL_ALPHABET = "BF0123456789"


def one_character_away(room: str) -> set[str]:
    """`room` and every text one replaced, missing or extra character away from it."""
    near = {room}
    for place in range(len(room) + 1):
        near |= {room[:place] + character + room[place:] for character in LABEL_ALPHABET}
        if place < len(room):
            near.add(room[:place] + room[place + 1 :])
            near |= {room[:place] + character + room[place + 1 :] for character in LABEL_ALPHABET}
    return near


def compile_c(*args: str) -> None:
    result = subprocess.run([*CC, *args], capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise AssertionError(f"{shlex.join([*CC, *args])} failed:\n{result.stderr}")


class Outcome:
    """What one run printed: the fake's summary (stdout) and the hook's lines (stderr)."""

    def __init__(self, stdout: str, stderr: str) -> None:
        self.values: dict[str, str] = {}
        self.calls: dict[str, tuple[int, int, int]] = {}
        self.reads: dict[str, int] = {}
        for line in stdout.splitlines():
            if line.startswith("call "):
                _, name, calls, looks, hits = line.split()
                self.calls[name.removeprefix("MiniGame@MaterialSynthesis@")] = (int(calls), int(looks), int(hits))
                continue
            if line.startswith("read "):
                _, name, reads = line.split()
                self.reads[name.removeprefix("MaaWebuiSynthesis")] = int(reads)
                continue
            key, _, value = line.partition("=")
            self.values[key] = value
        self.stdout = stdout
        self.lines = [line.split("] ", 1)[1] for line in stderr.splitlines() if line.startswith("[")]
        self.stderr = stderr

    @property
    def result(self) -> int:
        return int(self.values["result"])

    @property
    def reported(self) -> int | None:
        return int(self.values["report_result"]) if "report_result" in self.values else None

    def material(self, name: str) -> tuple[int, int, int]:
        """(stock at the end, units consumed, units produced)."""
        stock, consumed, produced = self.values[name].split(",")
        return int(stock), -int(consumed), int(produced.lstrip("+"))

    @property
    def units(self) -> list[str]:
        return [unit for unit in self.values["units"].split(",") if unit]

    def number(self, key: str) -> int:
        return int(self.values[key])

    def presses(self, task: str) -> int:
        """Matches of a task that reached MaaCore (a press, for + / - / 加工 / 最少)."""
        return self.calls.get(task, (0, 0, 0))[2]

    def looks(self, task: str) -> int:
        return self.calls.get(task, (0, 0, 0))[1]


@unittest.skipUnless(HAVE_CC, f"no C compiler ({CC[0]})")
class SynthesisHookTest(unittest.TestCase):
    tmp: Path

    @classmethod
    def setUpClass(cls) -> None:
        handle = tempfile.TemporaryDirectory(prefix="maa-webui-hook-")
        cls.addClassCleanup(handle.cleanup)
        cls.tmp = Path(handle.name)
        compile_c("-shared", "-fPIC", "-O2", *STRICT, "-o", str(cls.tmp / "synthesis_count.so"), *(str(source) for source in HOOK_SOURCES), "-ldl")
        fake = ["-shared", "-fPIC", "-O0", *STRICT, "-fsemantic-interposition"]
        (cls.tmp / "core").mkdir()
        (cls.tmp / "other").mkdir()
        compile_c(*fake, "-Wl,-soname,libMaaCore.so", "-o", str(cls.tmp / "core" / "libMaaCore.so"), str(TESTS_DIR / "fake_maacore.c"))
        # The same library under another soname: the hook cannot find its originals.
        compile_c(*fake, "-Wl,-soname,libOther.so", "-o", str(cls.tmp / "other" / "libMaaCore.so"), str(TESTS_DIR / "fake_maacore.c"))
        # A MaaCore without read_facility_number.
        (cls.tmp / "nofacility").mkdir()
        compile_c(*fake, "-DFAKE_NO_FACILITY_NUMBER", "-Wl,-soname,libMaaCore.so", "-o", str(cls.tmp / "nofacility" / "libMaaCore.so"), str(TESTS_DIR / "fake_maacore.c"))
        compile_c(*STRICT, "-o", str(cls.tmp / "driver"), str(TESTS_DIR / "fake_maacore_driver.c"), "-ldl")

    def play(self, *page: str, count: str | None = None, hook: bool = True, library: str = "core", readings: bool = False) -> Outcome:
        env = {key: value for key, value in os.environ.items() if key not in ("LD_PRELOAD", "MAA_WEBUI_SYNTHESIS_COUNT", "MAA_WEBUI_SYNTHESIS_READINGS")}
        if hook:
            env["LD_PRELOAD"] = str(self.tmp / "synthesis_count.so")
        if count is not None:
            env["MAA_WEBUI_SYNTHESIS_COUNT"] = count
        if readings:
            env["MAA_WEBUI_SYNTHESIS_READINGS"] = "1"
        result = subprocess.run([str(self.tmp / "driver"), str(self.tmp / library / "libMaaCore.so"), *page], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        outcome = Outcome(result.stdout, result.stderr)
        if library == "core":
            self.assertEqual(outcome.values["probe"], PROBES, "names of both std::string forms reach the original unchanged")
        self.assertEqual(outcome.values["unknown"], "", "the loop only used the plugin's own task names")
        if not readings:
            self.assertEqual(sum(outcome.reads.values()), 0, "no page reading without MAA_WEBUI_SYNTHESIS_READINGS")
            self.assertNotIn("MaaWebuiSynthesisLoaded", outcome.calls)
        # The hard rule: never a unit with an empty operator slot or with 超负荷加工 showing, at any depth.
        self.assertEqual(outcome.number("overloaded"), 0, "a unit was crafted with 超负荷加工 showing")
        if hook or "miss_slot" not in " ".join(page):
            self.assertEqual(outcome.number("no_operator"), 0, "a unit was crafted without an operator")
        return outcome

    def assert_progress(self, outcome: Outcome, crafted: int, target: int) -> None:
        self.assertEqual(outcome.lines[0], f"synthesis count: crafting {target} of the opened material, one unit at a time")
        self.assertEqual([line for line in outcome.lines if "/" in line and line.startswith("synthesis count: crafted ")], [f"synthesis count: crafted 1 [90001] ({index}/{target})" for index in range(1, crafted + 1)])

    def progress(self, outcome: Outcome) -> list[str]:
        return [line.removeprefix("synthesis count: ") for line in outcome.lines if line.startswith("synthesis count: crafted ")]

    # The user's case and the game's own markers ------------------------------------------------------------------

    def test_the_operator_stays_in_count_mode(self) -> None:
        # Only 库存合成 takes the workshop's operator out at its end (DESIGN 7.2).
        outcome = self.play(*USER_PAGE, count="7", readings=True)
        self.assertEqual((outcome.values["stationed"], [name for name in outcome.calls if name.startswith("MaaWebuiStock")]), ("1", []))

    def test_user_page_crafts_seven_with_two_units_of_the_top_ingredient(self) -> None:
        outcome = self.play(*USER_PAGE, count="7")
        self.assertEqual(outcome.reported, 0)
        self.assertEqual(outcome.material("T"), (7, 0, 7))
        self.assertEqual(outcome.material("A"), (0, 7, 2))
        self.assertEqual(outcome.material("B"), (22, 7, 0))
        self.assertEqual(outcome.material("C"), (13, 14, 0))
        self.assertEqual(outcome.material("A1"), (98, 2, 0))
        self.assertEqual(outcome.material("A2"), (98, 2, 0))
        self.assertEqual(outcome.units, ["0:T"] * 5 + ["1:A", "0:T", "1:A", "0:T"])
        self.assert_progress(outcome, 7, 7)
        self.assertEqual(outcome.lines.count("synthesis count: crafted 1 [90002] of the top ingredient (depth 1)"), 2)
        self.assertEqual(outcome.presses("Start"), 9)
        self.assertEqual(outcome.lines[-1], "synthesis count: done: crafted 7/7")
        # Without the hook the same page makes the game's 2, in one batch.
        plain = self.play(*USER_PAGE, hook=False)
        self.assertEqual((plain.material("T"), plain.units, plain.stderr), ((2, 0, 2), ["0:Tx2"], ""))

    def test_badge_from_the_start_and_no_number(self) -> None:
        for required, plain_result in (("0", 0), ("-1", 3)):
            with self.subTest(required=required):
                outcome = self.play(f"required={required}", count="4")
                self.assertEqual((outcome.reported, outcome.material("T")), (0, (4, 0, 4)))
                plain = self.play(f"required={required}", hook=False)
                self.assertEqual((plain.result, plain.material("T")), (plain_result, (0, 0, 0)))

    def test_more_than_64_units(self) -> None:
        outcome = self.play("required=1", count="100")
        self.assertEqual((outcome.reported, outcome.material("T")), (0, (100, 0, 100)))
        self.assert_progress(outcome, 100, 100)
        self.assertEqual(outcome.number("budget"), 64, "every unit of the opened material refills the operation budget")

    # Ingredients ---------------------------------------------------------------------------------------------

    def test_recipe_needing_four_with_two_in_stock(self) -> None:
        outcome = self.play("need_A=4", "A=2", count="2")
        self.assertEqual(outcome.reported, 0)
        self.assertEqual(outcome.units, ["1:A", "1:A", "0:T", "1:A", "1:A", "1:A", "1:A", "0:T"])
        self.assertEqual(outcome.material("A"), (0, 8, 6))
        self.assertEqual(outcome.material("A1"), (994, 6, 0))

    def test_two_levels_of_nesting(self) -> None:
        outcome = self.play("A=0", "A1=0", "craft_A1=1", "need_A1=2", "X=100", count="2")
        self.assertEqual(outcome.reported, 0)
        self.assertEqual(outcome.units, ["2:A1", "2:A1", "1:A", "0:T"] * 2)
        self.assertEqual((outcome.material("T"), outcome.material("A"), outcome.material("A1"), outcome.material("X")), ((2, 0, 2), (0, 2, 2), (0, 4, 4), (96, 4, 0)))
        self.assertEqual(outcome.lines.count("synthesis count: crafted 1 [90005] of the top ingredient (depth 2)"), 4)

    def test_ingredients_run_out(self) -> None:
        outcome = self.play("B=12", count="20")
        self.assertEqual(outcome.reported, 1)
        self.assertEqual(outcome.material("T"), (12, 0, 12))
        self.assert_progress(outcome, 12, 20)
        self.assertEqual(
            outcome.lines[-2:],
            [
                "synthesis count: depth 0 (the opened material): the lower left ingredient is short and the game offers 去查看 (View) for it, not 可加工 (Craftable); stopped without crafting more at this depth",
                "synthesis count: stopped after 12/20: an ingredient is short and the game does not offer to craft it",
            ],
        )

    def test_grey_lower_right_while_the_top_is_yellow(self) -> None:
        outcome = self.play("A=0", "C=0", count="5")
        self.assertEqual(outcome.reported, 1)
        self.assertEqual(outcome.units, [], "nothing is crafted at that depth, the top ingredient included")
        self.assertEqual(outcome.material("A"), (0, 0, 0))
        self.assertIn("the lower right ingredient is short and the game offers 去查看", outcome.lines[-2])
        self.assertTrue(outcome.lines[-2].startswith("synthesis count: depth 0 (the opened material):"))
        # MaaCore alone crafts the top ingredient first and only then finds the grey one.
        plain = self.play("A=0", "C=0", hook=False)
        self.assertEqual((plain.result, plain.material("A")[2] > 0, plain.material("T")[2]), (1, True, 0))

    def test_grey_at_depth_1(self) -> None:
        outcome = self.play("A=2", "A2=0", count="5")
        self.assertEqual(outcome.reported, 1)
        self.assertEqual(outcome.units, ["0:T", "0:T"])
        self.assertEqual((outcome.material("A"), outcome.material("A1")), ((0, 2, 0), (1000, 0, 0)))
        self.assertEqual(
            outcome.lines[-2:],
            [
                "synthesis count: depth 1 (1 level below the opened material): the lower left ingredient is short and the game offers 去查看 (View) for it, not 可加工 (Craftable); stopped without crafting more at this depth",
                "synthesis count: stopped after 2/5: an ingredient is short and the game does not offer to craft it",
            ],
        )

    def test_ingredient_that_stays_short(self) -> None:
        outcome = self.play("A=0", "need_A=12", count="3")
        self.assertEqual(outcome.reported, 1)
        self.assertEqual((outcome.material("T"), outcome.material("A")), ((0, 0, 0), (9, 0, 9)))
        self.assertEqual(outcome.lines[-2], "synthesis count: depth 0 (the opened material): the top ingredient is still short after 9 batches of it were crafted for one unit of its parent")
        self.assertEqual(outcome.lines[-1], "synthesis count: stopped after 0/3: an ingredient stayed short")

    def test_no_return_arrow(self) -> None:
        outcome = self.play("A=0", "arrow=0", count="3")
        self.assertEqual(outcome.reported, 4)
        self.assertEqual((outcome.units, outcome.material("A")), (["1:A"], (1, 0, 1)))
        self.assertEqual(outcome.lines[-2], "synthesis count: depth 1 (1 level below the opened material): could not return to the parent recipe (no return arrow found) after crafting the top ingredient")
        self.assertEqual(outcome.lines[-1], "synthesis count: stopped after 0/3: could not return to the parent recipe")

    # Workshop operators ----------------------------------------------------------------------------------------

    def test_operator_changes_after_exactly_its_morale(self) -> None:
        outcome = self.play("spares=2", "per=3", count="5")
        self.assertEqual((outcome.reported, outcome.material("T"), outcome.number("operator_changes")), (0, (5, 0, 5), 2))

    def test_last_operator_exhausted_at_depth_0(self) -> None:
        outcome = self.play("spares=2", "per=4", count="20")
        self.assertEqual((outcome.reported, outcome.material("T"), outcome.number("operator_changes")), (2, (8, 0, 8), 2))
        self.assertEqual(outcome.lines[-1], "synthesis count: stopped after 8/20: no workshop operator with full morale is left")

    def test_count_20_ingredients_for_12_operators_for_8(self) -> None:
        outcome = self.play("B=12", "spares=2", "per=4", count="20")
        self.assertEqual((outcome.reported, outcome.material("T"), outcome.material("B")), (2, (8, 0, 8), (4, 8, 0)))
        self.assert_progress(outcome, 8, 20)
        self.assertEqual(outcome.lines[-1], "synthesis count: stopped after 8/20: no workshop operator with full morale is left")

    def test_last_operator_exhausted_at_depth_1(self) -> None:
        outcome = self.play("A=0", "spares=1", "per=2", count="5")
        self.assertEqual(outcome.reported, 2, "the true reason, not insufficient ingredients")
        self.assertEqual(outcome.units, ["1:A", "0:T"])
        self.assertEqual((outcome.material("T"), outcome.material("A")), ((1, 0, 1), (0, 1, 1)))
        self.assertEqual(outcome.lines[-1], "synthesis count: stopped after 1/5: no workshop operator with full morale is left")

    def test_operator_list_empty_from_the_start(self) -> None:
        outcome = self.play("spares=0", count="5")
        self.assertEqual((outcome.reported, outcome.units), (2, []))

    def test_missed_empty_slot_is_caught_before_crafting(self) -> None:
        outcome = self.play("spares=0", "miss_slot=1", count="5")
        self.assertEqual((outcome.reported, outcome.units, outcome.number("no_operator")), (2, [], 0))
        self.assertEqual(outcome.lines[-2], "synthesis count: depth 0 (the opened material): the workshop operator slot was empty right before 加工; nothing is crafted without an operator")
        # MaaCore alone crafts without an operator after that miss (it keeps "the current operator", which is none).
        plain = self.play("spares=0", "miss_slot=1", hook=False)
        self.assertGreater(plain.number("no_operator"), 0)

    # Rested operators without a room ------------------------------------------------------------------------------

    def kept(self, outcome: Outcome) -> list[str]:
        """The label readings that came back non-empty from read_facility_number, in the order of the scan."""
        self.assertEqual(outcome.values["facility_bad"], "", "a reading comes back as it was or empty, never changed otherwise")
        return [label for label in outcome.values["facility_kept"].split(",") if label]

    def test_every_reading_of_up_to_five_characters(self) -> None:
        # Every text of 0 to 5 characters of [BF0-9] (a room has 4, so any longer text is 2 or more away from each).
        outcome = self.play("labels=all", count="1")
        self.assertEqual(outcome.number("facility_reads"), sum(len(LABEL_ALPHABET) ** length for length in range(6)))
        expected = set().union(*(one_character_away(room) for room in ROOMS))
        self.assertEqual(set(self.kept(outcome)), expected)
        self.assertEqual(len(self.kept(outcome)), len(expected), "each once")

    def test_rooms_misreads_and_noise(self) -> None:
        misreads = ["8104", "B10", "F01", "B1044", "B4011", "1F0", "B24", "1F002"]
        labels = [*ROOMS, *misreads, *NOISE, ""]
        for strings in ("canonical", "spare"):
            with self.subTest(strings=strings):
                outcome = self.play("labels=" + ",".join(labels), f"strings={strings}", count="1")
                self.assertEqual(self.kept(outcome), [*ROOMS, *misreads], "rooms and a one-character misread of one keep their reading; noise comes back empty")
                self.assertEqual(outcome.number("facility_reads"), len(labels))

    def test_rested_operators_without_a_room_are_chosen(self) -> None:
        # One rested operator in a dormitory, one in the control centre, one whose dormitory label is misread, and two
        # without a room: MaaCore alone keeps all but the dormitory's out.
        labels = "labels=74,1F01,B104,1000,B24"
        fixed = self.play(labels, "per=1", count="4")
        self.assertEqual((fixed.material("T"), fixed.number("operator_changes")), ((3, 0, 3), 3), "74, B104 and 1000")
        self.assertEqual(fixed.lines[-1], "synthesis count: stopped after 3/4: no workshop operator with full morale is left")
        self.assertEqual(self.kept(fixed), ["1F01", "B104", "B24"])
        maacore = self.play(labels, "per=1", count="4", library="nofacility")
        self.assertEqual((maacore.material("T"), maacore.number("operator_changes")), ((1, 0, 1), 1), "B104 only")

    def test_only_while_our_craft_runs(self) -> None:
        labels = "labels=74,1F01,B104,1000"
        for name, outcome in (("MaaCore's own run", self.play(labels, "per=1")), ("not preloaded", self.play(labels, "per=1", hook=False))):
            with self.subTest(case=name):
                self.assertEqual(self.kept(outcome), ["74", "1F01", "B104", "1000"])
                self.assertEqual(outcome.number("operator_changes"), 1)

    def test_maacore_without_read_facility_number(self) -> None:
        outcome = self.play("labels=74,B104", "queue=oo", "per=1", count="2", library="nofacility")
        warnings = [line for line in outcome.lines if "read_facility_number" in line]
        self.assertEqual(warnings, ["synthesis count: libMaaCore.so has no read_facility_number; rested operators without a room may be passed over, as MaaCore does"], "one warning in the process")
        self.assertEqual(outcome.material("T"), (2, 0, 2), "crafting goes on, with MaaCore's own choice: B104 in each run")

    # Stop ----------------------------------------------------------------------------------------------------

    def test_cancelled_at_depth_1(self) -> None:
        outcome = self.play("A=0", "cancel_after=1", count="5")
        self.assertEqual((outcome.result, outcome.reported), (5, None))
        self.assertEqual((outcome.units, outcome.material("T")), (["1:A"], (0, 0, 0)))
        self.assertEqual(outcome.lines[-1], "synthesis count: cancelled after 0/5")
        self.assertFalse([line for line in outcome.lines if "去查看" in line or "stopped" in line], "nothing misleading after Stop, on which every look answers true")

    def test_cancelled_at_depth_0(self) -> None:
        outcome = self.play("cancel_after=3", count="5")
        self.assertEqual((outcome.result, outcome.reported, outcome.material("T")), (5, None, (3, 0, 3)))
        self.assertEqual(outcome.lines[-1], "synthesis count: cancelled after 3/5")

    # Batches read back from the page ---------------------------------------------------------------------------

    def test_device_page_in_batches(self) -> None:
        outcome = self.play(*DEVICE_PAGE, count="7", readings=True)
        self.assertEqual(outcome.reported, 0)
        self.assertEqual(outcome.units, ["0:Tx3", "0:Tx2", "1:Ax2", "0:Tx2"])
        self.assertEqual(self.progress(outcome), ["crafted 3 [90001] (3/7)", "crafted 2 [90001] (5/7)", "crafted 2 [90002] of the top ingredient (depth 1)", "crafted 2 [90001] (7/7)"])
        self.assertEqual(outcome.lines[0], "synthesis count: crafting 7 of the opened material, in batches read back from the page")
        self.assertEqual(outcome.lines[-1], "synthesis count: done: crafted 7/7")
        self.assertEqual((outcome.material("T"), outcome.material("A"), outcome.material("B"), outcome.material("C"), outcome.material("A1"), outcome.material("A2")), ((7, 0, 7), (0, 7, 2), (22, 7, 0), (13, 14, 0), (98, 2, 0), (98, 2, 0)))
        # 4 presses of 加工 instead of 9, the same 3 operator choices, 20 overload looks instead of 68 (92 before the look before
        # choosing an operator went from 6 to 2).
        self.assertEqual((outcome.presses("Start"), outcome.presses("Increase"), outcome.presses("Decrease"), outcome.number("operator_changes")), (4, 6, 0, 3))
        self.assertEqual(outcome.looks("LowMood"), 20)
        self.assertEqual(outcome.reads, {"Count": 8, "MoraleCost": 8, "MoneyCost": 4, "Morale": 4})
        self.assertEqual(outcome.calls["MaaWebuiSynthesisLoaded"], (1, 0, 1), "the marker is asked once per run")
        one_at_a_time = self.play(*DEVICE_PAGE, count="7")
        self.assertEqual((one_at_a_time.presses("Start"), one_at_a_time.looks("LowMood"), one_at_a_time.number("operator_changes")), (9, 68, 3))

    def test_one_batch_when_morale_covers_all(self) -> None:
        outcome = self.play("per=24", "cost_T=1", count="5", readings=True)
        self.assertEqual((outcome.units, outcome.presses("Increase"), outcome.presses("Start")), (["0:Tx5"], 4, 1))
        self.assertEqual(outcome.material("T"), (5, 0, 5), "never more than N")

    def test_last_unit_reads_but_does_not_raise(self) -> None:
        outcome = self.play("per=24", "cost_T=8", count="1", readings=True)
        self.assertEqual((outcome.units, outcome.presses("Increase"), outcome.looks("LowMood")), (["0:T"], 0, 2))
        self.assertEqual(outcome.reads, {"Count": 1, "MoraleCost": 1, "MoneyCost": 1, "Morale": 1})

    def test_batches_until_the_operators_run_out(self) -> None:
        outcome = self.play("spares=2", "per=24", "cost_T=8", count="20", readings=True)
        self.assertEqual((outcome.reported, outcome.units), (2, ["0:Tx3", "0:Tx3"]))
        self.assertEqual(outcome.lines[-1], "synthesis count: stopped after 6/20: no workshop operator with full morale is left")

    def test_operator_runs_out_inside_depth_1(self) -> None:
        outcome = self.play("A=0", "spares=1", "per=12", "cost_A=4", "cost_T=8", count="5", readings=True)
        self.assertEqual((outcome.reported, outcome.units, outcome.material("T")), (2, ["1:Ax3"], (0, 0, 0)))

    def test_batches_two_levels_down(self) -> None:
        outcome = self.play("A=0", "A1=0", "craft_A1=1", "need_A1=2", "X=100", "per=24", count="2", readings=True)
        self.assertEqual(outcome.reported, 0)
        # Depth 2 makes at most the units still wanted (2), which covers one unit of A; + for a second A only toasts.
        self.assertEqual(outcome.units, ["2:A1x2", "1:A", "0:T", "2:A1", "2:A1", "1:A", "0:T"])
        self.assertEqual((outcome.material("T"), outcome.material("A"), outcome.material("A1"), outcome.material("X")), ((2, 0, 2), (0, 2, 2), (0, 4, 4), (96, 4, 0)))

    def test_cancelled_after_a_batch(self) -> None:
        outcome = self.play(*DEVICE_PAGE, "cancel_after=3", count="7", readings=True)
        self.assertEqual((outcome.result, outcome.reported, outcome.units), (5, None, ["0:Tx3"]))
        self.assertEqual(outcome.lines[-1], "synthesis count: cancelled after 3/7")

    # Readings that fail or lie ------------------------------------------------------------------------------------

    def test_count_misread_once_is_read_again(self) -> None:
        outcome = self.play(*DEVICE_PAGE, "ocr_count=once_wrong", count="7", readings=True)
        self.assertEqual((outcome.units, outcome.reads["Count"]), (["0:Tx3", "0:Tx2", "1:Ax2", "0:Tx2"], 9))

    def test_count_misread_after_raising_goes_back_to_one(self) -> None:
        for kind in ("wrong", "drop", "none"):
            with self.subTest(kind=kind):
                outcome = self.play(*DEVICE_PAGE, f"ocr_count=raised_{kind}", count="7", readings=True)
                self.assertEqual(outcome.reported, 0)
                self.assertEqual(outcome.units, ["0:T"] * 5 + ["1:A", "0:T", "1:A", "0:T"], "one unit per press, each counted")
                self.assertEqual((outcome.presses("Increase"), outcome.presses("MaaWebuiSynthesisFewest"), outcome.presses("Start")), (3, 2, 9))
                self.assertIn("synthesis count: the page's numbers could not be read 2 times; one unit per press of 加工 from now on", outcome.lines)
                self.assertEqual(outcome.lines.count("synthesis count: the number on the page did not read back as expected; back to one unit (depth 0)"), 2)

    def test_cost_misread_is_caught_by_the_money_cost(self) -> None:
        # The 龙门币 cost confirms the number where the morale cost lies; the top ingredient costs no 龙门币, so there
        # the lie sends it back to one unit.
        page = tuple(item for item in DEVICE_PAGE if not item.startswith("money_A"))
        outcome = self.play(*page, "ocr_cost=raised_wrong", count="7", readings=True)
        self.assertEqual(outcome.units, ["0:Tx3", "0:Tx2", "1:A", "0:T", "1:A", "0:T"])
        self.assertEqual(outcome.material("T"), (7, 0, 7))
        plain = self.play(*page[:-1], "ocr_cost=raised_wrong", count="7", readings=True)  # no 龙门币 at all
        self.assertEqual(plain.units, ["0:T"] * 5 + ["1:A", "0:T", "1:A", "0:T"])

    def test_count_unreadable_at_one(self) -> None:
        outcome = self.play(*DEVICE_PAGE, "ocr_count=all_none", count="7", readings=True)
        self.assertEqual((outcome.reported, outcome.presses("Start"), outcome.presses("Increase")), (0, 9, 0))
        self.assertEqual(outcome.reads["Count"], 4, "two units, each read twice, then no more readings")

    def test_morale_unreadable(self) -> None:
        outcome = self.play(*DEVICE_PAGE, "ocr_morale=all_none", count="7", readings=True)
        self.assertEqual((outcome.reported, outcome.presses("Start"), outcome.presses("Increase")), (0, 9, 0))
        self.assertEqual(outcome.reads["Morale"], 4)

    def test_morale_misread_high_never_overloads(self) -> None:
        # Morale 4 reads as 9: two units look affordable, the page shows 超负荷加工 at two, the batch goes back to one.
        outcome = self.play("operator=4", "spares=0", "cost_T=4", "ocr_morale=all_wrong", count="3", readings=True)
        self.assertEqual((outcome.reported, outcome.units, outcome.presses("Increase"), outcome.presses("Decrease")), (2, ["0:T"], 1, 1))

    def test_readings_not_loaded(self) -> None:
        outcome = self.play(*DEVICE_PAGE, "user_resource=0", count="7", readings=True)
        self.assertEqual((outcome.reported, outcome.presses("Start"), sum(outcome.reads.values())), (0, 9, 0), "no reading of an unknown task, which would crash MaaCore")
        self.assertEqual(outcome.calls["MaaWebuiSynthesisLoaded"], (1, 0, 0))
        self.assertEqual(outcome.lines[1], "synthesis count: the web UI's page readings are not loaded; one unit per press of 加工")

    # Off and fail-safe -------------------------------------------------------------------------------------------

    def test_off_unless_a_whole_number_from_1_to_999(self) -> None:
        page = ("A=0", "required=2")
        plain = self.play(*page, hook=False)
        # MaaCore alone: the game's 2, but + does nothing while the top ingredient covers one unit only, so one at a time.
        self.assertEqual(plain.units, ["1:A", "0:T", "1:A", "0:T"])
        for value in (None, "", "0", "-3", "abc", "12x", " 5", "1000", "99999999999999999999"):
            with self.subTest(value=value):
                outcome = self.play(*page, count=value)
                self.assertEqual(outcome.stdout, plain.stdout)
                if value in (None, ""):
                    self.assertEqual(outcome.stderr, "")
                else:
                    self.assertEqual(outcome.lines, ["synthesis count: MAA_WEBUI_SYNTHESIS_COUNT is not a whole number from 1 to 999; crafting only what the game says is missing"])
        self.assertEqual(self.play("required=1", count="999").material("T"), (999, 0, 999))

    def test_long_strings_with_spare_capacity(self) -> None:
        canonical = self.play(*USER_PAGE, count="7")
        spare = self.play(*USER_PAGE, "strings=spare", count="7")
        self.assertEqual(spare.stdout, canonical.stdout)

    def test_originals_not_found(self) -> None:
        outcome = self.play(*USER_PAGE, count="7", library="other")
        self.assertEqual((outcome.result, outcome.reported, outcome.units), (4, None, []))
        self.assertEqual(outcome.lines, ["synthesis count: libMaaCore.so is not loaded; the hook stops the synthesis without crafting"])


if __name__ == "__main__":
    unittest.main()

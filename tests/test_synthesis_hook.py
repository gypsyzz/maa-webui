"""native/synthesis_count.c against a fake libMaaCore.so (tests/fake_maacore.c), loaded the way maa-cli loads MaaCore (DESIGN 7.1).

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

HOOK_SOURCE = REPO_DIR / "native" / "synthesis_count.c"
CC = shlex.split(os.environ.get("CC") or "cc")
HAVE_CC = shutil.which(CC[0]) is not None
STRICT = ["-Wall", "-Wextra", "-Werror"]
PROBES = "Begin|MiniGame@Synthesis@Cut|MiniGame@Synthesis@Long|MiniGame@MaterialSynthesis@Material|"
# The user's page: 7 wanted, the game asks for 2, the top ingredient at 5/1, the other two ample (the lower right needs 2 a unit).
USER_PAGE = ("required=2", "A=5", "B=29", "C=27", "need_C=2", "sub=badge", "A1=100", "A2=100")


def compile_c(*args: str) -> None:
    result = subprocess.run([*CC, *args], capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise AssertionError(f"{shlex.join([*CC, *args])} failed:\n{result.stderr}")


class Outcome:
    """What one run printed: the fake's summary (stdout) and the hook's lines (stderr)."""

    def __init__(self, stdout: str, stderr: str) -> None:
        self.values: dict[str, str] = {}
        for line in stdout.splitlines():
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


@unittest.skipUnless(HAVE_CC, f"no C compiler ({CC[0]})")
class SynthesisHookTest(unittest.TestCase):
    tmp: Path

    @classmethod
    def setUpClass(cls) -> None:
        handle = tempfile.TemporaryDirectory(prefix="maa-webui-hook-")
        cls.addClassCleanup(handle.cleanup)
        cls.tmp = Path(handle.name)
        compile_c("-shared", "-fPIC", "-O2", *STRICT, "-o", str(cls.tmp / "synthesis_count.so"), str(HOOK_SOURCE), "-ldl")
        fake = ["-shared", "-fPIC", "-O0", *STRICT, "-fsemantic-interposition"]
        (cls.tmp / "core").mkdir()
        (cls.tmp / "other").mkdir()
        compile_c(*fake, "-Wl,-soname,libMaaCore.so", "-o", str(cls.tmp / "core" / "libMaaCore.so"), str(TESTS_DIR / "fake_maacore.c"))
        # The same library under another soname: the hook cannot find its originals.
        compile_c(*fake, "-Wl,-soname,libOther.so", "-o", str(cls.tmp / "other" / "libMaaCore.so"), str(TESTS_DIR / "fake_maacore.c"))
        compile_c(*STRICT, "-o", str(cls.tmp / "driver"), str(TESTS_DIR / "fake_maacore_driver.c"), "-ldl")

    def play(self, *page: str, count: str | None = None, hook: bool = True, library: str = "core") -> Outcome:
        env = {key: value for key, value in os.environ.items() if key not in ("LD_PRELOAD", "MAA_WEBUI_SYNTHESIS_COUNT")}
        if hook:
            env["LD_PRELOAD"] = str(self.tmp / "synthesis_count.so")
        if count is not None:
            env["MAA_WEBUI_SYNTHESIS_COUNT"] = count
        result = subprocess.run([str(self.tmp / "driver"), str(self.tmp / library / "libMaaCore.so"), *page], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        outcome = Outcome(result.stdout, result.stderr)
        if library == "core":
            self.assertEqual(outcome.values["probe"], PROBES, "names of both std::string forms reach the original unchanged")
        self.assertEqual(outcome.values["unknown"], "", "the loop only used the plugin's own task names")
        # The hard rule: never a unit with an empty operator slot or with 超负荷加工 showing, at any depth.
        self.assertEqual(outcome.number("overloaded"), 0, "a unit was crafted with 超负荷加工 showing")
        if hook or "miss_slot" not in " ".join(page):
            self.assertEqual(outcome.number("no_operator"), 0, "a unit was crafted without an operator")
        return outcome

    def assert_progress(self, outcome: Outcome, crafted: int, target: int) -> None:
        self.assertEqual(outcome.lines[0], f"synthesis count: crafting {target} of the opened material, one unit at a time")
        self.assertEqual([line for line in outcome.lines if "/" in line and line.startswith("synthesis count: crafted ")], [f"synthesis count: crafted {index}/{target}" for index in range(1, crafted + 1)])

    # The user's case and the game's own markers ------------------------------------------------------------------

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
        self.assertEqual(outcome.lines.count("synthesis count: crafted 1 of the top ingredient (depth 1)"), 2)
        self.assertEqual(outcome.lines[-1], "synthesis count: done: crafted 7/7")
        # Without the hook the same page makes the game's 2, in one batch.
        plain = self.play(*USER_PAGE, hook=False)
        self.assertEqual((plain.material("T"), plain.units, plain.stderr), ((2, 0, 2), ["0:T*n"], ""))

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
        self.assertEqual(outcome.lines.count("synthesis count: crafted 1 of the top ingredient (depth 2)"), 4)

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
        self.assertEqual(outcome.lines[-2], "synthesis count: depth 0 (the opened material): the top ingredient is still short after 9 units of it were crafted for one unit of its parent")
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

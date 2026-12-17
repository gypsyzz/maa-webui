"""库存合成 in native/stock_craft.c against the fake libMaaCore.so (tests/fake_maacore.c), loaded the way maa-cli loads MaaCore (DESIGN 7.2).

The fake's materials have item ids (T 90001 as a gold item, A 90002 as a purple one, the rest other); its screens and
the web UI's navigation tasks are modelled as on the device. Plans are written into a temporary folder before the run
(or while it waits). Needs a C compiler (`$CC`, else `cc`); skipped without one.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from support import TESTS_DIR
from test_synthesis_hook import CC, HAVE_CC, HOOK_SOURCES, STRICT, Outcome, compile_c

IDS = {"T": "90001", "A": "90002", "B": "90003", "C": "90004", "A1": "90005", "A2": "90006", "X": "90007"}
NAMES = {"T": "金色T", "A": "紫色A", "B": "材料B", "C": "材料C", "A1": "材料A1", "A2": "材料A2", "X": "材料X"}
KINDS = {"T": "gold", "A": "purple"}
RECIPES = {"T": ("A", "B", "C"), "A": ("A1", "A2"), "A1": ("X",)}
PREFIX = "stock crafting: "
TAKEN_OUT = "the operator was taken out of the workshop, so the next base shift can send them to a dormitory"
NOT_SURE = "could not make sure that no operator is left in the workshop ({}); one left there is not sent to a dormitory by the base shift"


# 双芯片: the classes as the fake's chip list has them (MaaCore's role names), each dual chip and its 芯片组.
CHIPS = {
    "Pioneer": ("3213", "3212", "先锋"),
    "Warrior": ("3223", "3222", "近卫"),
    "Tank": ("3233", "3232", "重装"),
    "Sniper": ("3243", "3242", "狙击"),
}
CATALYST = "32001"


def plan_text(stock: dict[str, int], wants: list[tuple[str, int]], need: dict[str, int] | None = None, chips: list[tuple[str, int]] | None = None, chip_stock: dict[str, int] | None = None) -> str:
    """A plan as the web UI writes it for the fake's materials (stock 1000 for any not given, as the fake starts), and
    for dual chips: `chips` (role, target), `chip_stock` by id (0 for any not given)."""
    need = need or {}
    chip_stock = chip_stock or {}
    lines = ["maa-webui stock plan 1"]
    lines += [f"item {IDS[name]} {stock.get(name, 0 if name == 'T' else 1000)} {KINDS.get(name, 'other')} {NAMES[name]}" for name in IDS]
    if chips:
        lines.append(f"item {CATALYST} {chip_stock.get(CATALYST, 0)} other 芯片助剂")
        for role, _ in chips:
            chip, pack, label = CHIPS[role]
            lines += [f"item {pack} {chip_stock.get(pack, 0)} other {label}芯片组", f"item {chip} {chip_stock.get(chip, 0)} dualchip {label}双芯片"]
    lines += [f"recipe {IDS[name]} " + " ".join(f"{IDS[part]}:{need.get(part, 1)}" for part in parts) for name, parts in RECIPES.items()]
    lines += [f"recipe {CHIPS[role][0]} {CATALYST}:1 {CHIPS[role][1]}:2" for role, _ in chips or []]
    lines += [f"want {IDS[name]} {target}" for name, target in wants]
    lines += [f"want {CHIPS[role][0]} {target}" for role, target in chips or []]
    return "\n".join([*lines, "end"]) + "\n"


@unittest.skipUnless(HAVE_CC, f"no C compiler ({CC[0]})")
class StockHookTest(unittest.TestCase):
    tmp: Path

    @classmethod
    def setUpClass(cls) -> None:
        handle = tempfile.TemporaryDirectory(prefix="maa-webui-stock-")
        cls.addClassCleanup(handle.cleanup)
        cls.tmp = Path(handle.name)
        compile_c("-shared", "-fPIC", "-O2", *STRICT, "-o", str(cls.tmp / "synthesis_count.so"), *(str(source) for source in HOOK_SOURCES), "-ldl")
        (cls.tmp / "core").mkdir()
        compile_c("-shared", "-fPIC", "-O0", *STRICT, "-fsemantic-interposition", "-Wl,-soname,libMaaCore.so", "-o", str(cls.tmp / "core" / "libMaaCore.so"), str(TESTS_DIR / "fake_maacore.c"))
        compile_c(*STRICT, "-o", str(cls.tmp / "driver"), str(TESTS_DIR / "fake_maacore_driver.c"), "-ldl")

    def setUp(self) -> None:
        self.plans = Path(tempfile.mkdtemp(dir=self.tmp))

    def write_plan(self, number: int, text: str) -> None:
        partial = self.plans / f".{number}.tmp"
        partial.write_text(text, encoding="utf-8")
        os.replace(partial, self.plans / f"{number}.plan")

    def play(self, *page: str, runs: str = "1", plans: dict[int, str] | None = None, dry: bool = False, waits: str = "0,3000,0,0", late: tuple[float, int, str] | None = None, extra: dict[str, str] | None = None) -> Outcome:
        for number, text in (plans or {}).items():
            self.write_plan(number, text)
        env = {key: value for key, value in os.environ.items() if not key.startswith("MAA_WEBUI_") and key != "LD_PRELOAD"}
        env.update({"LD_PRELOAD": str(self.tmp / "synthesis_count.so"), "MAA_WEBUI_SYNTHESIS_READINGS": "1", "MAA_WEBUI_STOCK_PLANS": str(self.plans), "MAA_WEBUI_STOCK_RUNS": runs, "MAA_WEBUI_STOCK_WAITS": waits})
        if dry:
            env["MAA_WEBUI_STOCK_DRY"] = "1"
        env.update(extra or {})
        timer = None
        if late is not None:
            timer = threading.Timer(late[0], self.write_plan, (late[1], late[2]))
            timer.start()
        try:
            result = subprocess.run([str(self.tmp / "driver"), str(self.tmp / "core" / "libMaaCore.so"), *page], env=env, capture_output=True, text=True, timeout=60)
        finally:
            if timer is not None:
                timer.cancel()
        self.assertEqual(result.returncode, 0, result.stderr)
        outcome = Outcome(result.stdout, result.stderr)
        self.assertEqual(outcome.values["unknown"], "", "only tasks the web UI defines or MaaCore's own")
        self.assertEqual(outcome.number("overloaded"), 0, "a unit was crafted with 超负荷加工 showing")
        self.assertEqual(outcome.number("no_operator"), 0, "a unit was crafted without an operator")
        return outcome

    def stock_lines(self, outcome: Outcome) -> list[str]:
        return [line.removeprefix(PREFIX) for line in outcome.lines if line.startswith(PREFIX)]

    def results(self, outcome: Outcome) -> list[int]:
        return [int(value) for value in outcome.values["results"].split(",") if value]

    def visits(self, outcome: Outcome) -> list[str]:
        return [value for value in outcome.values["visits"].split(",") if value]

    # The plan ----------------------------------------------------------------------------------------------------

    def test_crafts_each_want_up_to_its_target(self) -> None:
        outcome = self.play("queue=c", "screen=home", plans={1: plan_text({"T": 0}, [("T", 3), ("A", 900)])})
        lines = self.stock_lines(outcome)
        self.assertEqual(lines[0], "asking for plan 1")
        self.assertIn("金色T [90001]: 0 of 3, crafting 3", lines)
        self.assertIn("金色T [90001]: reached 3 (crafted 3)", lines)
        self.assertEqual(lines[-2:], ["done: 1 of 1 items below their target reached it", TAKEN_OUT])
        self.assertEqual(outcome.material("T"), (3, 0, 3))
        self.assertEqual((outcome.reported, self.results(outcome)), (0, [0]))
        self.assertEqual(self.visits(outcome)[:4], ["base", "facility", "recipe", "list"], "from the main menu: the base view, the workshop, a recipe page, the list")
        self.assertFalse([line for line in outcome.lines if line.startswith("synthesis count: ")], "no count-mode lines")

    def test_purple_after_gold_used_it(self) -> None:
        # Gold T uses one A a unit: A was at its target before and is below it once T has been crafted.
        outcome = self.play("queue=c", "screen=recipe", "A=1000", plans={1: plan_text({"T": 0, "A": 1000}, [("T", 3), ("A", 1000)])})
        lines = self.stock_lines(outcome)
        self.assertIn("紫色A [90002]: 997 of 1000, crafting 3", lines)
        self.assertEqual(outcome.material("A"), (1000, 3, 3))
        self.assertEqual(lines[-2:], ["done: 2 of 2 items below their target reached it", TAKEN_OUT])

    def test_stock_follows_crafts_at_depth_1(self) -> None:
        # T needs one A a unit and A is at 0: each unit of T crafts one A on the way, which T then uses.
        outcome = self.play("queue=c", "A=0", plans={1: plan_text({"T": 0, "A": 0}, [("T", 2), ("A", 1)])})
        lines = self.stock_lines(outcome)
        self.assertIn("crafted 1 [90002] of the top ingredient (depth 1)", lines)
        self.assertIn("紫色A [90002]: 0 of 1, crafting 1", lines, "+1 for each A crafted, -1 for each T crafted")
        self.assertEqual((outcome.material("T"), outcome.material("A")), ((2, 0, 2), (1, 2, 3)))

    def test_stock_below_zero_stays_zero(self) -> None:
        # The plan's stock of A is lower than the game's: crafting T uses more A than the plan knew of.
        outcome = self.play("queue=c", "A=1000", plans={1: plan_text({"T": 0, "A": 1}, [("T", 3), ("A", 2)])})
        self.assertIn("紫色A [90002]: 0 of 2, crafting 2", self.stock_lines(outcome))

    def test_nothing_to_craft_does_not_navigate(self) -> None:
        outcome = self.play("queue=c", "screen=home", plans={1: plan_text({"T": 5}, [("T", 3), ("A", 900)])})
        self.assertEqual(self.stock_lines(outcome)[-1], "nothing to craft: all 2 items are at or above their target")
        self.assertEqual((self.visits(outcome), outcome.reported), ([], 0))

    def test_none_answer(self) -> None:
        outcome = self.play("queue=c", "screen=home", plans={1: "maa-webui stock plan 1\nnone\nend\n"})
        self.assertEqual(self.stock_lines(outcome)[-1], "the web UI has no plan for this run; nothing is crafted")
        self.assertEqual((self.visits(outcome), outcome.reported, outcome.units), ([], 0, []))

    def test_late_plan(self) -> None:
        outcome = self.play("queue=c", late=(0.6, 1, plan_text({"T": 0}, [("T", 1)])))
        self.assertEqual((outcome.reported, outcome.material("T")), (0, (1, 0, 1)))

    def test_no_plan(self) -> None:
        outcome = self.play("queue=c", "screen=home", waits="0,800")
        self.assertEqual(self.stock_lines(outcome)[-1], "no plan 1 from the web UI within 0 s; nothing is crafted")
        self.assertEqual((outcome.reported, self.visits(outcome), outcome.units), (3, [], []))

    def test_strict_plan(self) -> None:
        good = plan_text({"T": 0}, [("T", 1)])
        cases = {
            "header": good.replace("plan 1", "plan 2"),
            "no end": good.removesuffix("end\n"),
            "cut": good[: len(good) // 2],
            "unknown line": good.replace("end\n", "extra 1\nend\n"),
            "after end": good + "want 90002 1\n",
            "bad stock": good.replace("item 90001 0 ", "item 90001 -1 "),
            "bad kind": good.replace(" gold ", " golden "),
            "bad target": good.replace("want 90001 1", "want 90001 0"),
            "big target": good.replace("want 90001 1", "want 90001 10000"),
            "want of other kind": good.replace("want 90001 1", "want 90003 1"),
            "want twice": good.replace("want 90001 1", "want 90001 1\nwant 90001 2"),
            "unknown ingredient": good.replace("recipe 90001 ", "recipe 90001 99999:1 "),
            "carriage return": good.replace("\n", "\r\n"),
            "no want": "\n".join(line for line in good.splitlines() if not line.startswith("want")) + "\n",
            "none and more": good.replace("end\n", "none\nend\n"),
        }
        for name, text in cases.items():
            with self.subTest(name=name):
                outcome = self.play("queue=c", "screen=home", plans={1: text})
                self.assertRegex(self.stock_lines(outcome)[-1], r"^plan 1 refused, line [0-9]+: .+; nothing is crafted$")
                self.assertEqual((outcome.reported, self.visits(outcome), outcome.units), (3, [], []))

    # Ends ----------------------------------------------------------------------------------------------------------

    def test_no_operator_ends_everything(self) -> None:
        outcome = self.play("queue=c", "spares=0", plans={1: plan_text({"T": 0, "A": 0}, [("T", 3), ("A", 5)])})
        lines = self.stock_lines(outcome)
        self.assertEqual(lines[-1], "stopped: 0 of 1 items below their target reached it; no workshop operator with full morale is left")
        self.assertNotIn("紫色A [90002]: 0 of 5, crafting 5", lines)
        self.assertEqual((outcome.reported, outcome.units), (0, []), "a planned end: Completed for MaaCore")

    def test_short_ingredients_go_on(self) -> None:
        outcome = self.play("queue=c", "C=0", plans={1: plan_text({"T": 0, "A": 1000}, [("T", 3), ("A", 1001)])})
        lines = self.stock_lines(outcome)
        self.assertIn("金色T [90001]: crafted 0 of 3; an ingredient is short and the game does not offer to craft it; on to the next item", lines)
        self.assertIn("紫色A [90002]: reached 1001 (crafted 1)", lines)
        self.assertEqual((outcome.reported, lines[-2:]), (0, ["done: 1 of 2 items below their target reached it", TAKEN_OUT]))

    def test_item_not_in_the_list(self) -> None:
        outcome = self.play("queue=c", "list_T=0", plans={1: plan_text({"T": 0, "A": 1000}, [("T", 3), ("A", 1001)])})
        lines = self.stock_lines(outcome)
        self.assertIn("金色T [90001]: not found in the workshop's list; nothing crafted, the next item starts from the base", lines)
        self.assertIn("紫色A [90002]: reached 1001 (crafted 1)", lines)
        self.assertEqual(outcome.reported, 0)
        self.assertEqual(outcome.calls["MaaWebuiStockListSwipe"][0], 32, "16 swipes, then once more from the top")

    def test_two_navigation_failures_in_a_row_fail(self) -> None:
        outcome = self.play("queue=c", "list_T=0", "misread_A=1", plans={1: plan_text({"T": 0, "A": 0}, [("T", 3), ("A", 1)])})
        lines = self.stock_lines(outcome)
        self.assertIn("紫色A [90002]: the opened recipe was recognised as 90003; nothing crafted, the next item starts from the base", lines)
        self.assertEqual(lines[-1], "stopped: 0 of 2 items below their target reached it; the workshop's pages were not recognised twice in a row")
        self.assertEqual((outcome.reported, outcome.units), (4, []))

    def test_wrong_facility_is_left(self) -> None:
        outcome = self.play("queue=c", "screen=home", "tile_wrong=1", plans={1: plan_text({"T": 0}, [("T", 1)])})
        self.assertEqual(self.visits(outcome)[:5], ["base", "other", "base", "facility", "recipe"])
        self.assertEqual(outcome.material("T"), (1, 0, 1))

    def test_the_tile_is_looked_for_before_a_swipe(self) -> None:
        seen = self.play("queue=c", "screen=home", plans={1: plan_text({"T": 0}, [("T", 1)])})
        self.assertNotIn("MaaWebuiStockBaseSwipe", seen.calls, "the base view keeps its scroll: the tile may be there already")
        hidden = self.play("queue=c", "screen=home", "tile_hidden=1", plans={1: plan_text({"T": 0}, [("T", 1)])})
        self.assertEqual((hidden.calls["MaaWebuiStockBaseSwipe"][0], hidden.material("T")), (1, (1, 0, 1)))

    def test_base_view_never_reached(self) -> None:
        outcome = self.play("queue=c", "screen=home", "base_fails=1", plans={1: plan_text({"T": 0, "A": 0}, [("T", 1), ("A", 1)])})
        self.assertEqual(self.stock_lines(outcome)[-2:], ["stopped: 0 of 2 items below their target reached it; the workshop's pages were not recognised twice in a row", NOT_SURE.format("the workshop's recipe page was not reached")])
        self.assertEqual((outcome.reported, outcome.units), (4, []))

    def test_a_reward_screen_left_open_is_closed(self) -> None:
        outcome = self.play("queue=c", "late_reward=1", plans={1: plan_text({"T": 0, "A": 1000}, [("T", 2), ("A", 1001)])})
        self.assertEqual(self.visits(outcome)[:1], ["list"])
        after = self.visits(outcome)[self.visits(outcome).index("reward") :]
        self.assertEqual(after[:6], ["reward", "recipe", "facility", "base", "facility", "recipe"], "closed, then out to the base and in again")
        lines = self.stock_lines(outcome)
        self.assertTrue(any("T [" in line and "the next item starts from the base" in line for line in lines), lines)
        self.assertEqual(lines[-2:], ["done: 1 of 2 items below their target reached it", TAKEN_OUT])

    def test_stop_at_each_stage(self) -> None:
        stages = [
            "MaaWebuiStockNever:1",
            "MaaWebuiStockBaseView:1",
            "MaaWebuiStock@InfrastBegin:1",
            "MaaWebuiStockBaseSwipe:1",
            "MaaWebuiStockProcessingTile:1",
            "MaaWebuiStockWorkshopFlag:1",
            "MaaWebuiStockProcessButton:1",
            "MaaWebuiStockRecipePage:1",
            "MaaWebuiStockOpenList:1",
            "MaaWebuiStockCategoryElite:1",
            "MaaWebuiStockListSwipe:1",
            "MaaWebuiStockFind90001:1",
            "MaaWebuiStockFind90002:1",
            "MiniGame@MaterialSynthesis@Start:1",
            "MiniGame@MaterialSynthesis@Start:2",
            "MaaWebuiStockNever:6",
        ]
        for stage, screen in [*((stage, "home") for stage in stages), ("MaaWebuiStockBack:1", "list"), ("MaaWebuiStockBack:3", "list")]:
            with self.subTest(stage=stage):
                started = time.monotonic()
                outcome = self.play("queue=c", f"screen={screen}", "swipes_T=1", "tile_hidden=1", f"stop_at={stage}", plans={1: plan_text({"T": 0, "A": 1000}, [("T", 2), ("A", 1001)])})
                self.assertGreater(outcome.calls[stage.split(":")[0].removeprefix("MiniGame@MaterialSynthesis@")][0], 0, "the stage was reached")
                self.assertEqual(outcome.result, 5, "cancelled")
                self.assertIsNone(outcome.reported, "MaaCore does not report a cancelled run")
                self.assertLess(time.monotonic() - started, 20)
                crafted_after = [line for line in self.stock_lines(outcome) if "reached" in line and "A [" in line]
                self.assertEqual(crafted_after, [])

    def test_cancelled_while_waiting_for_the_plan(self) -> None:
        outcome = self.play("queue=c", "stop_at=MaaWebuiStockNever:2", waits="0,5000")
        self.assertEqual((outcome.result, outcome.reported, self.visits(outcome)), (5, None, []))

    # The operator taken out at the end -----------------------------------------------------------------------------

    def assert_panel_left_closed(self, outcome: Outcome) -> None:
        self.assertEqual((outcome.values["panel"], outcome.values["stray"]), ("closed", "0,0"), "the panel closed again; no tap at 清空's or 进驻信息's place elsewhere")

    def test_operator_taken_out_after_the_items(self) -> None:
        outcome = self.play("queue=c", plans={1: plan_text({"T": 0}, [("T", 3)])})
        self.assertEqual(self.stock_lines(outcome)[-2:], ["done: 1 of 1 items below their target reached it", TAKEN_OUT])
        self.assertEqual((outcome.values["stationed"], outcome.number("cleared"), outcome.reported, self.results(outcome)), ("0", 1, 0, [0]))
        self.assertEqual(self.visits(outcome)[-2:], ["facility", "recipe"], "out to the facility view and back to a recipe page")
        self.assertEqual((outcome.calls["MaaWebuiStockStationedInfo"][0], outcome.calls["MaaWebuiStockClearRoom"][0]), (1, 1))
        self.assert_panel_left_closed(outcome)

    def test_operator_taken_out_when_no_rested_one_is_left(self) -> None:
        # One spare with 2 morale crafts 2 of 5; it stays in the workshop at 0 morale.
        outcome = self.play("queue=c", "spares=1", "per=2", plans={1: plan_text({"T": 0}, [("T", 5)])})
        lines = self.stock_lines(outcome)
        self.assertEqual(lines[-2:], ["stopped: 0 of 1 items below their target reached it; no workshop operator with full morale is left", TAKEN_OUT])
        self.assertEqual((outcome.material("T"), outcome.values["stationed"], outcome.reported), ((2, 0, 2), "0", 0))
        self.assert_panel_left_closed(outcome)

    def test_an_empty_slot_is_left_alone(self) -> None:
        outcome = self.play("queue=c", "spares=0", plans={1: plan_text({"T": 0}, [("T", 3)])})
        self.assertEqual(self.stock_lines(outcome)[-1], "stopped: 0 of 1 items below their target reached it; no workshop operator with full morale is left")
        self.assertEqual(outcome.calls["MaaWebuiStockNoOperator"], (1, 1, 1), "one look at the slot")
        self.assertNotIn("MaaWebuiStockStationedInfo", outcome.calls)
        self.assertNotIn("MaaWebuiStockClearRoom", outcome.calls)

    def test_a_lost_tap_is_tried_again(self) -> None:
        lost = self.play("queue=c", "clear_lost=1", plans={1: plan_text({"T": 0}, [("T", 1)])})
        self.assertEqual(self.stock_lines(lost)[-1], TAKEN_OUT)
        self.assertEqual((lost.calls["MaaWebuiStockClearRoom"][0], lost.number("cleared"), lost.values["stationed"]), (2, 1, "0"))
        self.assert_panel_left_closed(lost)
        # 进驻信息 not taken: the panel stays closed, so that one 清空 hits the top bar's 龙门币 count, then the next try works.
        info = self.play("queue=c", "info_lost=1", plans={1: plan_text({"T": 0}, [("T", 1)])})
        self.assertEqual((self.stock_lines(info)[-1], info.values["stationed"], info.values["panel"], info.values["stray"]), (TAKEN_OUT, "0", "closed", "0,1"))

    def test_never_taken_out(self) -> None:
        outcome = self.play("queue=c", "clear_lost=9", plans={1: plan_text({"T": 0}, [("T", 1)])})
        lines = self.stock_lines(outcome)
        self.assertEqual(lines[-2:], ["done: 1 of 1 items below their target reached it", NOT_SURE.format("the operator slot was not empty after 3 tries of 清空")])
        self.assertEqual((outcome.reported, self.results(outcome)), (0, [0]), "the run's result does not change")
        self.assertEqual((outcome.calls["MaaWebuiStockClearRoom"][0], outcome.values["stationed"], outcome.values["screen"]), (3, "1", "recipe"))
        self.assert_panel_left_closed(outcome)

    def test_the_panel_left_open_is_closed(self) -> None:
        # 清空 works, but the bottom left button's taps are not taken while the server answers: the panel stays open and
        # the facility view shows. The next try comes in from the base view, where that button's first tap closes it.
        outcome = self.play("queue=c", "button_lost=3", plans={1: plan_text({"T": 0}, [("T", 1)])})
        self.assertEqual((self.stock_lines(outcome)[-1], outcome.number("cleared"), outcome.values["stationed"]), (TAKEN_OUT, 1, "0"))
        self.assertEqual(outcome.calls["MaaWebuiStockClearRoom"][0], 1)
        self.assertEqual(self.visits(outcome)[-6:], ["facility", "base", "facility", "base", "facility", "recipe"], "in from the base view: one way in only closes the panel")
        self.assert_panel_left_closed(outcome)

    def test_after_a_failed_end(self) -> None:
        outcome = self.play("queue=c", "operator=5", "list_T=0", "misread_A=1", plans={1: plan_text({"T": 0, "A": 0}, [("T", 3), ("A", 1)])})
        lines = self.stock_lines(outcome)
        self.assertEqual(lines[-2:], ["stopped: 0 of 2 items below their target reached it; the workshop's pages were not recognised twice in a row", TAKEN_OUT])
        self.assertEqual((outcome.reported, outcome.values["stationed"]), (4, "0"), "still NavigationFailed")
        after = self.visits(outcome)[-5:]
        self.assertEqual(after, ["base", "facility", "recipe", "facility", "recipe"], "from the base view, not from the page the failure left")

    def test_stop_while_taking_out(self) -> None:
        # Stop at 清空 leaves the panel open: nothing acts after Stop (the next way in costs a tap that closes it).
        for stage, cleared, panel in (("MaaWebuiStockNoOperator:1", 0, "closed"), ("MaaWebuiStockStationedInfo:1", 0, "closed"), ("MaaWebuiStockClearRoom:1", 0, "open"), ("MaaWebuiStockProcessButton:2", 1, "closed")):
            with self.subTest(stage=stage):
                started = time.monotonic()
                outcome = self.chips(f"stop_at={stage}", wants=[("T", 1)], stock={"T": 0}, chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
                self.assertGreater(outcome.calls[stage.split(":")[0]][0], 0, "the stage was reached")
                self.assertEqual((outcome.result, outcome.reported, self.made(outcome)), (5, None, {}), "cancelled, no dual chips after it")
                self.assertNotIn(TAKEN_OUT, self.stock_lines(outcome))
                self.assertEqual((outcome.number("cleared"), outcome.values["panel"]), (cleared, panel))
                self.assertNotIn("mfg_facility", self.visits(outcome))
                self.assertLess(time.monotonic() - started, 20)

    def test_before_the_dual_chips(self) -> None:
        outcome = self.chips(wants=[("T", 1)], stock={"T": 0}, chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        lines = self.stock_lines(outcome)
        self.assertLess(lines.index(TAKEN_OUT), lines.index("先锋双芯片 [3213]: 0 of 1, making 1"))
        visits = self.visits(outcome)
        self.assertEqual(visits[visits.index("mfg_facility") - 4 : visits.index("mfg_facility") + 1], ["facility", "recipe", "facility", "base", "mfg_facility"])
        self.assertEqual((self.made(outcome), outcome.values["stationed"], outcome.reported), ({"Pioneer": 1}, "0", 0))

    def test_not_without_workshop_crafting(self) -> None:
        dry = self.play("queue=c", dry=True, plans={1: plan_text({"T": 0}, [("T", 3)])})
        nothing = self.play("queue=c", "operator=5", plans={1: plan_text({"T": 5}, [("T", 3)])})
        chips_only = self.chips("operator=5", wants=[("T", 3)], stock={"T": 5}, chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        for name, outcome in (("dry", dry), ("nothing to craft", nothing), ("only dual chips", chips_only)):
            with self.subTest(case=name):
                self.assertNotIn("MaaWebuiStockNoOperator", outcome.calls)
                self.assertNotIn("MaaWebuiStockClearRoom", outcome.calls)
                self.assertNotIn(TAKEN_OUT, self.stock_lines(outcome))
        self.assertEqual(nothing.values["stationed"], "1", "a stationed operator stays when nothing was crafted")

    def test_the_next_run_stations_an_operator_again(self) -> None:
        # The plugin's operator_selection_initialized flag and its operator cache are a plugin run's own (MaaCore's
        # _run), so a later run in the process starts without them; it finds the slot empty and chooses again.
        outcome = self.play("queue=cc", runs="1,2", plans={1: plan_text({"T": 0}, [("T", 1)]), 2: plan_text({"T": 1}, [("T", 2)])})
        self.assertEqual([line for line in self.stock_lines(outcome) if line == TAKEN_OUT], [TAKEN_OUT, TAKEN_OUT])
        self.assertEqual((outcome.material("T"), outcome.number("operator_changes"), self.results(outcome)), ((2, 0, 2), 2, [0, 0]))

    # Which plugin runs are ours -----------------------------------------------------------------------------------

    def test_other_plugin_runs_stay_maacores(self) -> None:
        # OperProgress (o) and a user's own Custom synthesis (the first c) on T's recipe page run as MaaCore's; the second
        # Custom run is ours.
        plain = self.play("queue=oc", runs="9", extra={"LD_PRELOAD": ""})
        hooked = self.play("queue=occ", runs="2", plans={2: plan_text({"T": 3}, [("T", 4)])})
        self.assertEqual((plain.units, self.results(plain)), (["0:Tx3"], [0, 0]), "MaaCore's own: the game's 3, then 已满足")
        self.assertEqual(hooked.units, ["0:Tx3", "0:T"])
        self.assertEqual(self.results(hooked), [0, 0, 0])
        self.assertEqual((plain.values["stationed"], hooked.calls["MaaWebuiStockNoOperator"][0], hooked.number("cleared")), ("1", 2, 1), "the operator is taken out in our run only")
        self.assertEqual(self.stock_lines(hooked)[0], "asking for plan 2")
        self.assertEqual(len([line for line in hooked.lines if "asking for plan" in line]), 1)

    def test_operators_without_a_room_in_our_runs_only(self) -> None:
        # The label readings of the operator list (DESIGN 7.1): noise ("74") is no room while a plan crafts, so that
        # operator is chosen too; OperProgress, MaaCore's own run, reads it as MaaCore does.
        ours = self.play("queue=c", "labels=74,B104", "per=1", plans={1: plan_text({"T": 0}, [("T", 2)])})
        self.assertEqual((ours.values["facility_kept"], ours.material("T"), ours.number("operator_changes")), ("B104,", (2, 0, 2), 2))
        theirs = self.play("queue=o", "labels=74,B104", "per=1")
        self.assertEqual((theirs.values["facility_kept"], theirs.number("operator_changes")), ("74,B104,", 1))

    def test_two_stock_runs(self) -> None:
        outcome = self.play("queue=cc", runs="1,2", plans={1: plan_text({"T": 0}, [("T", 1)]), 2: plan_text({"T": 1}, [("T", 2)])})
        self.assertEqual([line for line in self.stock_lines(outcome) if line.startswith("asking")], ["asking for plan 1", "asking for plan 2"])
        self.assertEqual((self.results(outcome), outcome.material("T")), ([0, 0], (2, 0, 2)))

    def test_invalid_settings_refuse_every_counted_run(self) -> None:
        outcome = self.play("queue=c", runs="1,x", plans={1: plan_text({"T": 0}, [("T", 1)])})
        self.assertEqual(self.stock_lines(outcome), ["MAA_WEBUI_STOCK_RUNS is not a list of run numbers like 1,3; nothing is crafted"])
        self.assertEqual((outcome.reported, outcome.units), (3, []))

    def test_without_the_web_uis_tasks(self) -> None:
        outcome = self.play("queue=c", "user_resource=0", plans={1: plan_text({"T": 0}, [("T", 1)])})
        self.assertEqual(self.stock_lines(outcome), ["the web UI's tasks are not loaded (maa-cli's user resource); nothing is crafted"])
        self.assertEqual((outcome.reported, outcome.units), (3, []))

    # 双芯片 -----------------------------------------------------------------------------------------------------------

    def made(self, outcome: Outcome) -> dict[str, int]:
        return {role: int(count) for role, _, count in (entry.partition(":") for entry in outcome.values["made"].split(",") if entry)}

    def chips(self, *page: str, chips: list[tuple[str, int]], chip_stock: dict[str, int], wants: list[tuple[str, int]] | None = None, stock: dict[str, int] | None = None, **options: Any) -> Outcome:
        return self.play("queue=c", *page, plans={1: plan_text(stock or {"T": 9}, wants or [], chips=chips, chip_stock=chip_stock)}, **options)

    def test_dual_chips_made_and_the_line_set_back(self) -> None:
        outcome = self.chips("screen=home", chips=[("Pioneer", 4), ("Tank", 2)], chip_stock={"3212": 6, "3232": 10, CATALYST: 10})
        lines = self.stock_lines(outcome)
        self.assertIn("先锋双芯片 [3213]: 0 of 4, making 3 (6 先锋芯片组 [3212] are enough for 3)", lines)
        self.assertIn("重装双芯片 [3233]: 0 of 2, making 2", lines)
        self.assertIn("crafted 3 [3213] in the factory, from 6 [3212] and 3 [32001]", lines)
        self.assertIn("crafted 2 [3233] in the factory, from 4 [3232] and 2 [32001]", lines)
        self.assertEqual(lines[-1], "dual chips: 5 made in 2 of 2 classes; the line makes its product again")
        self.assertEqual((self.made(outcome), outcome.values["product"], outcome.number("collected")), ({"Pioneer": 3, "Tank": 2}, "PureGold", 2))
        self.assertEqual(self.visits(outcome)[:4], ["base", "mfg_facility", "mfg_page", "mfg_list"])
        self.assertEqual((outcome.reported, outcome.units), (0, []))
        self.assertNotIn("nothing to craft", " ".join(lines), "only dual chips wanted")

    def test_the_product_label_is_waited_for_after_collecting(self) -> None:
        outcome = self.chips("screen=home", "label_hidden=8", chips=[("Pioneer", 1), ("Tank", 1)], chip_stock={"3212": 2, "3232": 2, CATALYST: 2})
        self.assertEqual(self.stock_lines(outcome)[-1], "dual chips: 2 made in 2 of 2 classes; the line makes its product again")

    def test_catalyst_is_shared_and_ten_at_most(self) -> None:
        outcome = self.chips("screen=home", chips=[("Pioneer", 50), ("Warrior", 50), ("Tank", 50)], chip_stock={"3212": 100, "3222": 100, "3232": 100, CATALYST: 12})
        lines = self.stock_lines(outcome)
        self.assertIn("先锋双芯片 [3213]: 0 of 50, making 10 (at most 10 a class and run (the factory's places))", lines)
        self.assertIn("近卫双芯片 [3223]: 0 of 50, making 2 (2 芯片助剂 [32001] left for it)", lines)
        self.assertIn("重装双芯片 [3233]: 0 of 50; not made: no 芯片助剂 [32001] left for it", lines)
        self.assertEqual(self.made(outcome), {"Pioneer": 10, "Warrior": 2})

    def test_nothing_to_make_does_not_navigate(self) -> None:
        outcome = self.chips("screen=home", chips=[("Pioneer", 4), ("Sniper", 3)], chip_stock={"3212": 1, "3243": 3, CATALYST: 5})
        lines = self.stock_lines(outcome)
        self.assertIn("先锋双芯片 [3213]: 0 of 4; not made: fewer than 2 先锋芯片组 [3212] (1)", lines)
        self.assertEqual(lines[-1], "dual chips: nothing to make")
        self.assertEqual((self.visits(outcome), outcome.reported), ([], 0))

    def test_after_the_workshop_and_its_planned_end(self) -> None:
        both = self.chips("spares=0", "screen=recipe", wants=[("T", 3)], stock={"T": 0}, chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        lines = self.stock_lines(both)
        self.assertIn("stopped: 0 of 1 items below their target reached it; no workshop operator with full morale is left", lines)
        self.assertEqual((self.made(both), both.reported), ({"Pioneer": 1}, 0))
        failed = self.chips("list_T=0", "misread_A=1", wants=[("T", 3), ("A", 2000)], stock={"T": 0, "A": 0}, chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual((self.made(failed), failed.reported), ({}, 4), "not after a failed end")
        self.assertNotIn("mfg_page", self.visits(failed))
        at_target = self.chips(wants=[("T", 3)], stock={"T": 5}, chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertIn("nothing to craft in the workshop: all 1 items are at or above their target", self.stock_lines(at_target))
        self.assertEqual(self.made(at_target), {"Pioneer": 1})

    def test_reaching_the_factory(self) -> None:
        goods = self.chips("screen=home", "goods=1", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual((goods.calls["MaaWebuiStockMfgTile"][0], self.made(goods)), (2, {"Pioneer": 1}), "the first tap only collected: tapped again")
        wrong = self.chips("screen=home", "mfg_wrong=1", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual(self.visits(wrong)[:5], ["base", "other", "base", "mfg_facility", "mfg_page"], "another facility is left with the back arrow")
        self.assertEqual(self.made(wrong), {"Pioneer": 1})
        never = self.chips("screen=home", "base_fails=1", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual(self.stock_lines(never)[-1], "dual chips: the production page of a factory was not reached; nothing was made")
        self.assertEqual(never.reported, 4)

    def test_a_class_the_game_does_not_take_is_skipped(self) -> None:
        outcome = self.chips("short_Warrior=1", chips=[("Warrior", 1), ("Tank", 1)], chip_stock={"3222": 2, "3232": 2, CATALYST: 2})
        self.assertIn("近卫双芯片 [3223]: the game did not take it (an ingredient is short); skipped", self.stock_lines(outcome))
        self.assertEqual((self.made(outcome), outcome.reported), ({"Tank": 1}, 0))
        missing = self.chips("missing_Warrior=1", chips=[("Warrior", 1), ("Tank", 1)], chip_stock={"3222": 2, "3232": 2, CATALYST: 2})
        self.assertIn("近卫双芯片 [3223]: not found in the factory's chip list; skipped", self.stock_lines(missing))
        self.assertEqual(self.made(missing), {"Tank": 1})

    def test_the_number_is_read_back(self) -> None:
        lost = self.chips("plus_lost=1", chips=[("Pioneer", 3), ("Tank", 1)], chip_stock={"3212": 6, "3232": 2, CATALYST: 4})
        self.assertIn("先锋双芯片 [3213]: the number chosen was read as 2, not 3; cancelled, skipped", self.stock_lines(lost))
        self.assertEqual((self.made(lost), lost.values["product"]), ({"Tank": 1}, "PureGold"))
        unreadable = self.chips("unreadable=1", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertIn("先锋双芯片 [3213]: the number chosen could not be read; cancelled, skipped", self.stock_lines(unreadable))
        self.assertEqual((self.made(unreadable), unreadable.number("changes")), ({}, 0))
        self.assertEqual(self.stock_lines(unreadable)[-1], "dual chips: 0 made in 0 of 1 classes; the line was not changed")

    def test_setting_the_line_back(self) -> None:
        retried = self.chips("restore_fails=2", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual((retried.values["product"], retried.reported), ("PureGold", 0), "the third try")
        failed = self.chips("restore_fails=3", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual(self.stock_lines(failed)[-1], "the factory line could not be set back to 赤金, which it made before; it has to be set back by hand")
        self.assertEqual((failed.values["product"], failed.reported), ("Chip", 4))
        for product in ("BattleRecord", "OriginiumShard"):
            with self.subTest(product=product):
                other = self.chips(f"product={product}", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
                self.assertEqual((other.values["product"], self.made(other)), (product, {"Pioneer": 1}))
        chip = self.chips("product=Chip", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual(self.stock_lines(chip)[-1], "dual chips: 1 made in 1 of 1 classes; the line made chips before and is left on dual chips, as MaaCore does")
        self.assertNotIn("ChoosePureGoldTab", chip.calls)
        unknown = self.chips("product=none", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual(self.stock_lines(unknown)[-1], "dual chips: the factory's product was not recognised, so it could not be set back; nothing was changed")
        self.assertEqual((unknown.number("changes"), unknown.reported), (0, 0))

    def test_the_chip_list_does_not_open(self) -> None:
        outcome = self.chips("no_chip_tab=1", chips=[("Pioneer", 1), ("Tank", 1)], chip_stock={"3212": 2, "3232": 2, CATALYST: 2})
        lines = self.stock_lines(outcome)
        self.assertIn("先锋双芯片 [3213]: the factory's chip list did not open; no dual chip is made", lines)
        self.assertEqual(lines[-1], "dual chips: 0 made in 0 of 2 classes; the line was not changed; the factory's pages were lost on the way")
        self.assertEqual((self.made(outcome), outcome.reported), ({}, 4))

    def test_stop_in_the_factory(self) -> None:
        changed = self.chips("stop_at=ConfirmProductChange:1", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual((changed.result, changed.reported), (5, None))
        self.assertEqual(self.stock_lines(changed)[-1], "stopped while a factory line was changed to dual chips; it made 赤金 before and has to be set back by hand")
        for stage in ("MaaWebuiStockMfgTile:1", "ChooseDualchip-Pioneer:1", "MaaWebuiStockChipCancel:1"):
            with self.subTest(stage=stage):
                outcome = self.chips(f"stop_at={stage}", "plus_lost=1" if "Cancel" in stage else "goods=0", chips=[("Pioneer", 2)], chip_stock={"3212": 4, CATALYST: 2})
                self.assertEqual((outcome.result, outcome.reported), (5, None))
                self.assertGreater(outcome.calls[stage.split(":")[0]][0], 0)
                self.assertFalse([line for line in self.stock_lines(outcome) if "changed to dual chips" in line], "nothing was changed")
        restoring = self.chips("stop_at=ChoosePureGoldTab:1", chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        self.assertEqual((restoring.result, self.stock_lines(restoring)[-1]), (5, "stopped while a factory line was changed to dual chips; it made 赤金 before and has to be set back by hand"))

    def test_dry_run_looks_at_the_chip_list(self) -> None:
        outcome = self.chips("screen=home", "missing_Tank=1", dry=True, wants=[("T", 3)], stock={"T": 50}, chips=[("Pioneer", 1), ("Tank", 1)], chip_stock={})
        lines = self.stock_lines(outcome)
        self.assertIn("dry run: 金色T [90001]: found, opened and recognised", lines)
        self.assertIn("dry run: 1 of 1 items found, opened and recognised; nothing was crafted", lines)
        self.assertIn("dry run: the factory's line makes 赤金", lines)
        self.assertIn("dry run: 先锋双芯片 [3213]: found in the factory's chip list", lines)
        self.assertIn("dry run: 重装双芯片 [3233]: not found in the factory's chip list", lines)
        self.assertEqual(lines[-1], "dry run: 1 of 2 dual chips found in the factory's chip list; back on the production page; nothing was made")
        self.assertEqual((outcome.number("changes"), outcome.values["product"], outcome.units), (0, "PureGold", []))
        self.assertNotIn("ChooseDualchip-Pioneer", outcome.calls, "looked for without a tap")

    def test_strict_dual_chip_wants(self) -> None:
        good = plan_text({"T": 9}, [], chips=[("Pioneer", 1)], chip_stock={"3212": 2, CATALYST: 1})
        cases = {
            "one ingredient": good.replace("recipe 3213 32001:1 3212:2", "recipe 3213 3212:2"),
            "no catalyst": good.replace("recipe 3213 32001:1 3212:2", "recipe 3213 90003:1 3212:2"),
            "unknown class": good.replace("3213", "3299"),
        }
        for name, text in cases.items():
            with self.subTest(name=name):
                outcome = self.play("queue=c", "screen=home", plans={1: text})
                self.assertRegex(self.stock_lines(outcome)[-1], r"^plan 1 refused, line [0-9]+: .+; nothing is crafted$")

    # Dry mode -------------------------------------------------------------------------------------------------------

    def test_dry_run_opens_every_want_and_crafts_nothing(self) -> None:
        outcome = self.play("queue=c", "screen=home", "swipes_A=3", dry=True, plans={1: plan_text({"T": 50, "A": 1000}, [("T", 3), ("A", 900)])})
        lines = self.stock_lines(outcome)
        self.assertIn("dry run: 金色T [90001]: found, opened and recognised", lines)
        self.assertIn("dry run: 紫色A [90002]: found, opened and recognised", lines)
        self.assertEqual(lines[-1], "dry run: 2 of 2 items found, opened and recognised; nothing was crafted")
        self.assertEqual((outcome.units, outcome.reported, outcome.calls["MaaWebuiStockListSwipe"][0]), ([], 0, 3))


if __name__ == "__main__":
    unittest.main()

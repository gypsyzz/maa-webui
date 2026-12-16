"""The 干员培养 operator list (`GET /api/options/operators`, DESIGN 6.5) from battle_data.json: what is listed, its
order, names that several operators share, the hot-update copy first, and no data."""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from typing import Any

from support import TempDirMixin, write_json

from maa_webui.operators import operator_options
from maa_webui.resource import ResourceIndex


def char(name: str, name_en: str, profession: str, rarity: int, **extra: Any) -> dict[str, Any]:
    return {"name": name, "name_en": name_en, "name_jp": name, "name_kr": name, "name_tw": name, "position": "RANGED", "profession": profession, "rangeId": ["1-1"], "rarity": rarity, "sortIndex": 1, "subProfessionId": "x", **extra}


# As in the resource: operators under char_ ids, summons (TOKEN) and devices (TRAP) beside them.
CHARS: dict[str, Any] = {
    "char_103_angel": char("能天使", "Exusiai", "SNIPER", 6),
    "char_172_svrash": char("银灰", "SilverAsh", "WARRIOR", 6),
    "char_102_texas": char("德克萨斯", "Texas", "PIONEER", 5),
    "char_130_doberm": char("杜宾", "Dobermann", "WARRIOR", 4),
    "char_123_fang": char("芬", "Fang", "PIONEER", 3),
    "char_502_nblade": char("夜刀", "Yato", "PIONEER", 2),
    "char_285_medic2": char("Lancet-2", "Lancet-2", "MEDIC", 1),
    # The GUI leaves out the three 阿米娅 forms and reserve or event-only entries (one of two 暮落 here).
    "char_002_amiya": char("阿米娅", "Amiya", "CASTER", 5),
    "char_1001_amiya2": char("阿米娅", "Amiya", "WARRIOR", 5),
    "char_1037_amiya3": char("阿米娅", "Amiya", "MEDIC", 5),
    "char_512_aprot": char("暮落", "Shalem", "TANK", 5),
    "char_4025_aprot2": char("暮落", "Shalem", "TANK", 5),
    "char_504_rguard": char("预备干员-近战", "Reserve Operator - Melee", "WARRIOR", 3),
    # Two listed operators of one name.
    "char_9001_twin": char("双子", "Twins", "WARRIOR", 5),
    "char_9002_twin": char("双子", "Twins", "MEDIC", 5),
    # Not operators, or not usable.
    "token_10000_silent_healrb": char("医疗无人机", "Medic Drone", "TOKEN", 1),
    "trap_001_crate": char("障碍物", "Roadblock", "TRAP", 1),
    "char_9003_odd": char("坏数据", "Odd", "SNIPER", "6"),
    "char_9004_noname": char("", "Nameless", "SNIPER", 6),
    "char_9005_noen": {"name": "无英文", "profession": "caster", "rarity": 4},
}


class OperatorOptionsTest(unittest.TestCase):
    def test_list_order_and_fields(self) -> None:
        doc = operator_options({"chars": CHARS, "ranges": {}})
        self.assertTrue(doc["available"])
        names = [(option["name"], option["role"], option["rarity"]) for option in doc["options"]]
        # Rarity from high to low, then the name (the page orders one rarity by the name in its language).
        self.assertEqual(
            names,
            [
                ("能天使", "Sniper", 6),
                ("银灰", "Warrior", 6),
                ("双子", "Medic", 5),
                ("双子", "Warrior", 5),
                ("德克萨斯", "Pioneer", 5),
                ("暮落", "Tank", 5),
                ("无英文", "Caster", 4),
                ("杜宾", "Warrior", 4),
                ("芬", "Pioneer", 3),
                ("夜刀", "Pioneer", 2),
                ("Lancet-2", "Medic", 1),
            ],
        )
        # Only what the page needs; the English name falls back to the Chinese one.
        self.assertEqual(doc["options"][0], {"name": "能天使", "name_en": "Exusiai", "role": "Sniper", "rarity": 6})
        self.assertEqual(next(option for option in doc["options"] if option["name"] == "无英文")["name_en"], "无英文")

    def test_left_out_as_by_the_gui(self) -> None:
        listed = {option["name"] for option in operator_options({"chars": CHARS})["options"]}
        for name in ("阿米娅", "预备干员-近战", "医疗无人机", "障碍物", "坏数据", "Nameless"):
            self.assertNotIn(name, listed)

    def test_shared_names(self) -> None:
        options = operator_options({"chars": CHARS})["options"]
        shared = sorted((option["name"], option["role"]) for option in options if option.get("shared"))
        # 暮落 is one operator once the reserve entry is left out.
        self.assertEqual(shared, [("双子", "Medic"), ("双子", "Warrior")])
        self.assertNotIn("shared", next(option for option in options if option["name"] == "暮落"))

    def test_no_usable_data(self) -> None:
        for doc in (None, [], {"chars": []}, {"ranges": {}}, {"chars": {"trap_001_crate": CHARS["trap_001_crate"]}}):
            with self.subTest(doc=doc):
                self.assertEqual(operator_options(doc), {"options": [], "available": False})


class ResourceOperatorsTest(TempDirMixin, unittest.TestCase):
    def setUp(self) -> None:
        self.make_tmp()
        self.base = self.tmp / "resource"
        self.overlay = self.tmp / "MaaResource" / "resource"
        self.base.mkdir()
        self.index = ResourceIndex(lambda: [self.base, self.overlay] if self.overlay.is_dir() else [self.base])

    def names(self) -> list[str]:
        return [option["name"] for option in self.index.operators_sync()["options"]]

    @staticmethod
    def touch_later(path: Path) -> None:
        stamp = time.time() + 5
        os.utime(path, (stamp, stamp))

    def test_hot_update_copy_first(self) -> None:
        write_json(self.base / "battle_data.json", {"chars": {"char_103_angel": CHARS["char_103_angel"]}})
        self.assertEqual(self.names(), ["能天使"])
        write_json(self.overlay / "battle_data.json", {"chars": {"char_172_svrash": CHARS["char_172_svrash"]}})
        self.assertEqual(self.names(), ["银灰"])
        # An overlay that cannot be read: the base copy.
        (self.overlay / "battle_data.json").write_text("{ not json", encoding="utf-8")
        self.touch_later(self.overlay / "battle_data.json")
        self.assertEqual(self.names(), ["能天使"])

    def test_missing_or_unreadable_file(self) -> None:
        self.assertEqual(self.index.operators_sync(), {"options": [], "available": False})
        (self.base / "battle_data.json").write_text("{ not json", encoding="utf-8")
        self.assertEqual(self.index.operators_sync(), {"options": [], "available": False})
        # Read again once the file changes.
        write_json(self.base / "battle_data.json", {"chars": CHARS})
        self.touch_later(self.base / "battle_data.json")
        self.assertTrue(self.index.operators_sync()["available"])


if __name__ == "__main__":
    unittest.main()

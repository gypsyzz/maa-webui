"""The operator list of the 干员培养 form (`options_from: operators`, DESIGN 6.5), from the resource's battle_data.json,
as the GUI's OperProgressTaskUserControlModel.OperatorNames lists them (DataHelper.Operators, MaaWpfGui v6.23.4)."""

from __future__ import annotations

from typing import Any

# battle_data.json `profession` -> the class as the GUI writes it into a plan's `role` (its OperatorRole names, which
# MaaCore reads as its battle::Role, any case). TOKEN and TRAP are summons and devices: no operators.
ROLES: dict[str, str] = {
    "WARRIOR": "Warrior",
    "PIONEER": "Pioneer",
    "MEDIC": "Medic",
    "TANK": "Tank",
    "SNIPER": "Sniper",
    "CASTER": "Caster",
    "SUPPORT": "Support",
    "SPECIAL": "Special",
}

# Left out as by the GUI: entries of battle_data.json that are no operator one can own (DataHelper._virtualOperators:
# reserve operators and the event-only versions), and the three 阿米娅 forms, which the GUI's list holds back until
# their training is verified.
EXCLUDED: frozenset[str] = frozenset(
    {
        "char_504_rguard",
        "char_505_rcast",
        "char_506_rmedic",
        "char_507_rsnipe",
        "char_508_aguard",
        "char_509_acast",
        "char_510_amedic",
        "char_511_asnipe",
        "char_512_aprot",
        "char_513_apionr",
        "char_514_rdfend",
        "char_600_cpione",
        "char_601_cguard",
        "char_602_cdfend",
        "char_603_csnipe",
        "char_604_ccast",
        "char_605_cmedic",
        "char_606_csuppo",
        "char_607_cspec",
        "char_608_acpion",
        "char_609_acguad",
        "char_610_acfend",
        "char_611_acnipe",
        "char_612_accast",
        "char_613_acmedc",
        "char_614_acsupo",
        "char_615_acspec",
        "char_616_pithst",
        "char_617_sharp2",
        "char_618_acrbot",
        "char_002_amiya",
        "char_1001_amiya2",
        "char_1037_amiya3",
    }
)


def operator_options(doc: Any) -> dict[str, Any]:
    """`GET /api/options/operators` from a parsed battle_data.json (None when there is none): every operator with the
    name MaaCore takes (Chinese), the English one, class and rarity; rarity from high to low, then name (the page
    orders names of one rarity in its own language). `shared` marks a name that more than one listed operator has, which
    the page then shows with the class, as the GUI does. `available` is false without usable data."""
    chars = doc.get("chars") if isinstance(doc, dict) else None
    if not isinstance(chars, dict):
        return {"options": [], "available": False}
    options: list[dict[str, Any]] = []
    for key, char in chars.items():
        if key in EXCLUDED or not isinstance(char, dict):
            continue
        role = ROLES.get(str(char.get("profession", "")).upper())
        name = char.get("name")
        rarity = char.get("rarity")
        if role is None or not isinstance(name, str) or not name.strip() or type(rarity) is not int or not 1 <= rarity <= 6:
            continue
        name_en = char.get("name_en")
        options.append({"name": name, "name_en": name_en if isinstance(name_en, str) and name_en.strip() else name, "role": role, "rarity": rarity})
    counts: dict[str, int] = {}
    for option in options:
        counts[option["name"]] = counts.get(option["name"], 0) + 1
    for option in options:
        if counts[option["name"]] > 1:
            option["shared"] = True
    options.sort(key=lambda option: (-option["rarity"], option["name"], option["role"]))
    return {"options": options, "available": bool(options)}

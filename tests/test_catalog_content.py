"""Content checks for the shipped catalog (DESIGN section 6): task schemas, _order.json, minigames.json and the UI strings.

Run from the repository root: .venv/bin/python -m unittest tests.test_catalog_content -v
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from typing import Any

CATALOG = Path(__file__).resolve().parents[1] / "maa_webui" / "catalog"
TASKS_DIR = CATALOG / "tasks"

TASK_TYPES = (
    "StartUp",
    "CloseDown",
    "Fight",
    "Recruit",
    "Infrast",
    "Mall",
    "Award",
    "Roguelike",
    "Copilot",
    "SSSCopilot",
    "ParadoxCopilot",
    "Depot",
    "OperBox",
    "Reclamation",
    "Custom",
    "SingleStep",
    "VideoRecognition",
    "SwitchTheme",
    "OperProgress",
    "StrongholdProtocol",
)
# The web UI's own task types (DESIGN 7.2), rendered into maa-cli tasks.
QUEUE_TASK_TYPES = (*TASK_TYPES, "StockCraft")
# Shown read-only in a list that still holds one (DESIGN 6.1): the copilots moved to 牛杂 (7.3), 自定任务 needs raw JSON.
NOT_ADDABLE = {"SingleStep", "VideoRecognition", "Copilot", "SSSCopilot", "ParadoxCopilot", "Custom"}
CLIENT_TYPES = ("Official", "Bilibili", "txwy", "YoStarEN", "YoStarJP", "YoStarKR")
# No `json`: no form shows raw JSON (DESIGN 6.1).
KINDS = {"bool", "int", "float", "duration", "string", "text", "enum", "multi", "ordered_multi", "list", "int_list", "oper_plans", "oper_skills", "oper_support", "drops", "readonly"}
OPERATOR_KINDS = {"oper_plans", "oper_skills", "oper_support"}
OPTION_KINDS = {"enum", "multi", "ordered_multi"}
SUGGESTION_KINDS = {"string", "list"}
FIELD_KEYS = {"key", "kind", "label", "help", "tab", "default", "omit", "options", "options_from", "min", "max", "step", "placeholder", "show_if", "beside", "from"}
TASK_KEYS = {"type", "label", "help", "info", "addable", "weekly_schedule", "defaults", "fields"}
# The GUI's 周计划: 理智作战, 基建换班 and 更新数据 (仓库识别 and 干员识别 in maa-cli).
WEEKLY_SCHEDULE = {"Fight", "Infrast", "Depot", "OperBox"}
ENTRY_KEYS = {"value", "label", "tip", "category", "build", "check_task", "task_type", "spends_currency", "shared_with_list", "fields"}
BUILDS = {"plain", "event_shop", "auto_raise_potential", "secret_front", "material_synthesis", "task", "copilot"}
CATEGORIES = ("current_event", "permanent_feature", "permanent", "copilot", "modes")
# The page of each category (DESIGN 6.2): 牛杂, or 自动战斗 for the last two.
PAGES = {"current_event": "niuza", "permanent_feature": "niuza", "permanent": "niuza", "copilot": "battle", "modes": "battle"}
OPTION_SOURCES = {"stages", "operators", "items"}


def load(path: Path) -> Any:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "list"
    return "object"


def same(a: Any, b: Any) -> bool:
    """JSON equality that keeps true and 1 apart."""
    return json_type(a) == json_type(b) and a == b


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def fits_kind(field: dict[str, Any], value: Any) -> str | None:
    """Return None when `value` is a valid stored value for the field, else the reason."""
    kind = field["kind"]
    values = [opt["value"] for opt in field.get("options", [])]
    if kind == "bool":
        return None if isinstance(value, bool) else "expected a boolean"
    if kind == "int":
        return None if is_int(value) else "expected an integer"
    if kind == "float":
        return None if json_type(value) == "number" else "expected a number"
    if kind == "duration":
        return None if is_int(value) and value >= 0 else "expected minutes, a whole number from 0"
    if kind in ("string", "text"):
        return None if isinstance(value, str) else "expected a string"
    if kind == "enum":
        return None if any(same(value, v) for v in values) else f"{value!r} is not an option value"
    if kind in ("multi", "ordered_multi"):
        if not isinstance(value, list):
            return "expected a list"
        unknown = [v for v in value if not any(same(v, o) for o in values)]
        if unknown:
            return f"{unknown!r} are not option values"
        if len({json.dumps(v) for v in value}) != len(value):
            return "repeated values"
        return None
    if kind == "list":
        return None if isinstance(value, list) and all(isinstance(v, str) for v in value) else "expected a list of strings"
    if kind == "int_list":
        return None if isinstance(value, list) and all(is_int(v) for v in value) else "expected a list of integers"
    if kind == "readonly":
        return None
    if kind in OPERATOR_KINDS:
        return None if isinstance(value, list) and all(isinstance(v, dict) for v in value) else "expected a list of objects"
    if kind == "drops":
        return None if value is None or (isinstance(value, dict) and all(isinstance(k, str) and is_int(v) for k, v in value.items())) else "expected null or {item id: count}"
    return f"unknown kind {kind!r}"


def is_i18n(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"zh", "en"} and all(isinstance(text, str) and text.strip() for text in value.values())


def condition_keys(cond: Any, problems: list[str], where: str) -> list[str]:
    """Collect the keys referenced by a show_if condition, reporting malformed parts."""
    if not isinstance(cond, dict):
        problems.append(f"{where}: condition must be an object")
        return []
    for group in ("all", "any"):
        if group in cond:
            if set(cond) != {group} or not isinstance(cond[group], list) or not cond[group]:
                problems.append(f"{where}: {group!r} must be the only key and hold a non-empty list")
                return []
            keys: list[str] = []
            for index, sub in enumerate(cond[group]):
                keys += condition_keys(sub, problems, f"{where}.{group}.{index}")
            return keys
    ops = [op for op in ("eq", "in", "ne") if op in cond]
    if len(ops) != 1 or set(cond) != {"key", ops[0]} or not isinstance(cond.get("key"), str):
        problems.append(f"{where}: expected {{'key': ..., 'eq'|'in'|'ne': ...}}, got {cond!r}")
        return []
    if ops[0] == "in" and not isinstance(cond["in"], list):
        problems.append(f"{where}: 'in' must be a list")
    return [cond["key"]]


def check_fields(fields: Any, where: str) -> list[str]:
    """All problems of a field list (DESIGN 6.1)."""
    problems: list[str] = []
    if not isinstance(fields, list):
        return [f"{where}: fields must be a list"]
    keys: list[str] = []
    for index, field in enumerate(fields):
        at = f"{where}.fields[{index}]"
        if not isinstance(field, dict):
            problems.append(f"{at}: must be an object")
            continue
        key = field.get("key")
        if not isinstance(key, str) or not key or any(not part for part in key.split(".")):
            problems.append(f"{at}: 'key' must be a non-empty dot path")
            continue
        at = f"{where}.{key}"
        keys.append(key)
        unknown = set(field) - FIELD_KEYS
        if unknown:
            problems.append(f"{at}: unknown keys {sorted(unknown)}")
        kind = field.get("kind")
        if kind not in KINDS:
            problems.append(f"{at}: kind {kind!r} is not allowed")
            continue
        if not is_i18n(field.get("label")):
            problems.append(f"{at}: label needs non-empty zh and en")
        for text_key in ("help", "placeholder"):
            if text_key in field and not is_i18n(field[text_key]):
                problems.append(f"{at}: {text_key} needs non-empty zh and en")
        if field.get("tab", "general") not in ("general", "advanced"):
            problems.append(f"{at}: tab must be general or advanced")
        if field.get("omit", "never") not in ("never", "empty", "default"):
            problems.append(f"{at}: omit must be never, empty or default")
        if "options_from" in field:
            if field["options_from"] not in OPTION_SOURCES:
                problems.append(f"{at}: unknown options_from {field['options_from']!r}")
            if field["options_from"] == "stages" and kind not in SUGGESTION_KINDS:
                problems.append(f"{at}: options_from stages only applies to string and list kinds")
        if kind in OPERATOR_KINDS and field.get("options_from") != "operators":
            problems.append(f"{at}: kind {kind} needs options_from operators")
        if field.get("options_from") == "operators" and kind not in OPERATOR_KINDS | {"string"}:
            problems.append(f"{at}: options_from operators goes with an operator list or a string field")
        if (kind == "drops") != (field.get("options_from") == "items"):
            problems.append(f"{at}: kind drops and options_from items go together")
        for number_key in ("min", "max", "step"):
            if number_key in field:
                if kind not in ("int", "float", "duration"):
                    problems.append(f"{at}: {number_key} only applies to int, float and duration")
                elif json_type(field[number_key]) != "number":
                    problems.append(f"{at}: {number_key} must be a number")
                elif kind == "duration" and (not is_int(field[number_key]) or field[number_key] < (1 if number_key == "step" else 0)):
                    problems.append(f"{at}: {number_key} of a duration is whole minutes")
        if kind == "duration" and is_int(field.get("step")) and field["step"] > 0:
            # What the form can store: `min` and `max` (a time outside them becomes one of the two) and the default are times the step allows.
            for number_key in ("min", "max", "default"):
                if is_int(field.get(number_key)) and field[number_key] % field["step"]:
                    problems.append(f"{at}: {number_key} is not a multiple of step")
        options = field.get("options")
        if kind in OPTION_KINDS and (not isinstance(options, list) or not options):
            problems.append(f"{at}: kind {kind} needs non-empty options")
            continue
        if options is not None:
            if kind not in OPTION_KINDS | SUGGESTION_KINDS:
                problems.append(f"{at}: options do not apply to kind {kind}")
            if not isinstance(options, list):
                problems.append(f"{at}: options must be a list")
                continue
            seen_values: list[Any] = []
            for opt_index, opt in enumerate(options):
                if not isinstance(opt, dict) or not {"value", "label"} <= set(opt) <= {"value", "label", "ask"}:
                    problems.append(f"{at}.options[{opt_index}]: must be {{'value', 'label'}} and an optional 'ask'")
                    continue
                if "ask" in opt and (kind != "multi" or not is_i18n(opt["ask"])):
                    problems.append(f"{at}.options[{opt_index}]: 'ask' needs non-empty zh and en, on a multi field")
                if json_type(opt["value"]) not in ("string", "number", "bool", "null"):
                    problems.append(f"{at}.options[{opt_index}]: value must be a string, number, boolean or null")
                if not is_i18n(opt["label"]):
                    problems.append(f"{at}.options[{opt_index}]: label needs non-empty zh and en")
                if any(same(opt["value"], v) for v in seen_values):
                    problems.append(f"{at}.options[{opt_index}]: repeated value {opt['value']!r}")
                seen_values.append(opt["value"])
        if "default" not in field:
            problems.append(f"{at}: default is required")
        else:
            reason = fits_kind(field, field["default"])
            if reason:
                problems.append(f"{at}: default does not fit kind {kind}: {reason}")
        if "min" in field and "default" in field and json_type(field["default"]) == "number" and field["default"] < field["min"]:
            problems.append(f"{at}: default is below min")
        if "max" in field and "default" in field and json_type(field["default"]) == "number" and field["default"] > field["max"]:
            problems.append(f"{at}: default is above max")
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        problems.append(f"{where}: duplicate keys {duplicates}")
    key_set = set(keys)
    for key in keys:
        if any(other.startswith(key + ".") for other in key_set):
            problems.append(f"{where}.{key}: is also the parent of another field key")
    by_key = {field["key"]: field for field in fields if isinstance(field, dict) and isinstance(field.get("key"), str)}
    for field in fields:
        if isinstance(field, dict) and "from" in field:
            # A field derived from another (DESIGN 6.1): both multi, the source not derived itself, and the default by the rule.
            source = by_key.get(field["from"]) if isinstance(field["from"], str) else None
            at = f"{where}.{field.get('key')}.from"
            if field.get("kind") != "multi" or source is None or source is field or source.get("kind") != "multi" or "from" in source:
                problems.append(f"{at}: must name another multi field, not derived itself")
            elif field.get("default") != [opt["value"] for opt in field.get("options", []) if opt["value"] in source.get("default", [])]:
                problems.append(f"{at}: the default does not follow the rule")
    for field in fields:
        if isinstance(field, dict) and "show_if" in field:
            at = f"{where}.{field.get('key')}.show_if"
            for ref in condition_keys(field["show_if"], problems, at):
                if ref not in key_set:
                    problems.append(f"{at}: refers to {ref!r}, which is not a field of the same schema")
                if ref == field.get("key"):
                    problems.append(f"{at}: refers to its own field")
    return problems


DEPRECATED = re.compile(r"弃用|废弃|deprecated", re.IGNORECASE)


def deprecated_labels(fields: list[dict[str, Any]], where: str) -> list[str]:
    """Fields whose label marks them deprecated. Deprecated or inert MaaCore params get no field (DESIGN 6.1)."""
    problems: list[str] = []
    for field in fields:
        label = field.get("label") if isinstance(field, dict) else None
        if not isinstance(label, dict):
            continue
        for text in label.values():
            if isinstance(text, str) and DEPRECATED.search(text):
                problems.append(f"{where}.{field.get('key')}: label {text!r}")
    return problems


def check_defaults(defaults: dict[str, Any], fields: list[dict[str, Any]], where: str) -> list[str]:
    """Every default must address a field (nested objects are expanded into dot paths) and fit its kind."""
    by_key = {field["key"]: field for field in fields if isinstance(field, dict) and "key" in field}
    problems: list[str] = []

    def walk(obj: dict[str, Any], prefix: str) -> None:
        for name, value in obj.items():
            path = prefix + name
            if path in by_key:
                reason = fits_kind(by_key[path], value)
                if reason:
                    problems.append(f"{where}.defaults.{path}: {reason}")
            elif isinstance(value, dict) and value and any(key.startswith(path + ".") for key in by_key):
                walk(value, path + ".")
            else:
                problems.append(f"{where}.defaults.{path}: not a field")

    walk(defaults, "")
    return problems


class TaskSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schemas = {path.stem: load(path) for path in sorted(TASKS_DIR.glob("*.json")) if not path.name.startswith("_")}

    def test_every_file_is_valid_json(self) -> None:
        for path in sorted(CATALOG.rglob("*.json")):
            with self.subTest(file=str(path.relative_to(CATALOG))):
                load(path)

    def test_all_types_present(self) -> None:
        self.assertEqual(sorted(self.schemas), sorted(QUEUE_TASK_TYPES))

    def test_type_matches_file_name(self) -> None:
        for name, schema in self.schemas.items():
            with self.subTest(task=name):
                self.assertIsInstance(schema, dict)
                self.assertEqual(schema.get("type"), name)

    def test_top_level(self) -> None:
        for name, schema in self.schemas.items():
            with self.subTest(task=name):
                self.assertLessEqual(set(schema), TASK_KEYS, "unknown top-level keys")
                self.assertTrue(is_i18n(schema.get("label")), "label needs non-empty zh and en")
                self.assertIsInstance(schema.get("addable"), bool)
                self.assertEqual(schema["addable"], name not in NOT_ADDABLE)
                self.assertIsInstance(schema.get("defaults"), dict)
                self.assertIsInstance(schema.get("fields"), list)
                self.assertIsInstance(schema.get("weekly_schedule", False), bool)

    def test_weekly_schedule_on_exactly_four_types(self) -> None:
        self.assertEqual({name for name, schema in self.schemas.items() if schema.get("weekly_schedule") is True}, WEEKLY_SCHEDULE)

    def test_order(self) -> None:
        order = load(TASKS_DIR / "_order.json")
        self.assertIsInstance(order, list)
        self.assertEqual(len(order), len(set(order)), "repeated type in _order.json")
        self.assertEqual(sorted(order), sorted(QUEUE_TASK_TYPES))

    def test_fields(self) -> None:
        for name, schema in self.schemas.items():
            with self.subTest(task=name):
                self.assertEqual(check_fields(schema.get("fields"), name), [])

    def test_defaults(self) -> None:
        for name, schema in self.schemas.items():
            with self.subTest(task=name):
                self.assertEqual(check_defaults(schema.get("defaults", {}), schema.get("fields", []), name), [])

    def test_derived_fields_follow_their_rule_in_the_task_defaults(self) -> None:
        for name, schema in self.schemas.items():
            fields = {field["key"]: field for field in schema.get("fields", [])}
            for field in fields.values():
                if "from" in field:
                    with self.subTest(task=name, field=field["key"]):
                        chosen = schema["defaults"].get(field["from"], fields[field["from"]]["default"])
                        self.assertEqual(schema["defaults"].get(field["key"], field["default"]), [opt["value"] for opt in field["options"] if opt["value"] in chosen])

    def test_recruit_confirms_and_selects_as_the_gui(self) -> None:
        # One row of 自动确认 boxes; 选择 is derived (RecruitTaskUserControlModel: 3★ confirm only, 4★ to 6★ both).
        fields = {field["key"]: field for field in self.schemas["Recruit"]["fields"]}
        self.assertEqual([opt["value"] for opt in fields["confirm"]["options"]], [3, 4, 5, 6])
        self.assertEqual((fields["select"]["from"], [opt["value"] for opt in fields["select"]["options"]]), ("confirm", [4, 5, 6]))
        self.assertEqual([opt["value"] for opt in fields["confirm"]["options"] if "ask" in opt], [6], "only 6★ asks first")

    def test_recruit_times_are_hours_and_minutes(self) -> None:
        # The GUI's hour and minute boxes (RecruitTaskUserControlModel.ChooseLevel3Time): 1:00 to 9:00 in steps of 10 minutes,
        # stored in minutes as MaaCore takes them.
        fields = {field["key"]: field for field in self.schemas["Recruit"]["fields"]}
        for star in "3456":
            with self.subTest(star=star):
                field = fields[f"recruitment_time.{star}"]
                self.assertEqual((field["kind"], field["default"], field["min"], field["max"], field["step"], field.get("omit", "never")), ("duration", 540, 60, 540, 10, "never"))
                self.assertNotIn("分钟）", field["label"]["zh"])
                self.assertNotIn("minutes", field["label"]["en"])
                self.assertEqual(self.schemas["Recruit"]["defaults"]["recruitment_time"][star], 540)

    def test_no_deprecated_fields(self) -> None:
        problems = [problem for name, schema in self.schemas.items() for problem in deprecated_labels(schema.get("fields", []), name)]
        self.assertEqual(problems, [])

    def test_operator_plans_are_a_form_not_json(self) -> None:
        # 干员培养 (DESIGN 6.5): the plan list with the operator source, no raw JSON box; the stored value is MaaCore's `plans`.
        fields = self.schemas["OperProgress"]["fields"]
        self.assertEqual([(field["key"], field["kind"], field.get("options_from"), field["default"]) for field in fields], [("plans", "oper_plans", "operators", [])])
        self.assertEqual(self.schemas["OperProgress"]["defaults"], {"plans": []})

    def test_no_raw_json_anywhere(self) -> None:
        # No form shows raw JSON (DESIGN 6.1): no field of the catalog has the kind, and no help or placeholder shows a
        # JSON value to type (a path to a JSON file, as Infrast's plan file, is a path).
        found = []
        for path in sorted(CATALOG.rglob("*.json")):
            text = path.read_text(encoding="utf-8")
            if '"kind": "json"' in text:
                found.append(str(path.relative_to(CATALOG)))
        self.assertEqual(found, [])
        for name, schema in self.schemas.items():
            for field in schema["fields"]:
                for text in [*(field.get("help") or {}).values(), *(field.get("placeholder") or {}).values()]:
                    with self.subTest(task=name, field=field["key"]):
                        self.assertNotRegex(text, r"\{\s*\"|\[\s*[{\"]", "a help or placeholder that asks for JSON")

    def test_types_that_cannot_be_added_have_their_line(self) -> None:
        # A list that still holds one shows it read-only (DESIGN 6.1); the copilots say where they live now: the 自动战斗 tab,
        # their own entry (7.3).
        for name, zh, en in (("Copilot", "理智作业", "Stage copilot"), ("SSSCopilot", "保全派驻", "SSS"), ("ParadoxCopilot", "悖论模拟", "Paradox Simulation")):
            with self.subTest(task=name):
                self.assertIn(f"「自动战斗」页 →「{zh}」", self.schemas[name]["help"]["zh"])
                self.assertIn(f"Auto battle tab → {en}", self.schemas[name]["help"]["en"])
                self.assertNotIn("牛杂", self.schemas[name]["help"]["zh"])
        # 自动肉鸽 stays in the list as it was: addable, editable.
        self.assertTrue(self.schemas["Roguelike"]["addable"])
        self.assertNotIn("help", self.schemas["Roguelike"])
        self.assertEqual([field["kind"] for field in self.schemas["Custom"]["fields"]], ["list", "readonly"])

    def test_drops_is_a_material_and_a_number(self) -> None:
        # 理智作战's 指定材料 (DESIGN 6.7): the item source, nothing chosen by default, dropped when empty, as before.
        drops = next(field for field in self.schemas["Fight"]["fields"] if field["key"] == "drops")
        self.assertEqual((drops["kind"], drops["options_from"], drops["default"], drops["omit"]), ("drops", "items", None, "empty"))

    def test_roguelike_fields_say_what_they_hold(self) -> None:
        # 自动肉鸽: three values that may be unset (MaaCore then decides by mode) and two lists of operators.
        fields = {field["key"]: field for field in self.schemas["Roguelike"]["fields"]}
        for key in ("use_foldartal", "check_collapsal_paradigms", "double_check_collapsal_paradigms"):
            with self.subTest(field=key):
                self.assertEqual((fields[key]["kind"], [opt["value"] for opt in fields[key]["options"]], fields[key]["default"], fields[key]["omit"]), ("enum", [None, True, False], None, "empty"))
        for key in ("core_char_list", "collectible_mode_core_char_list"):
            with self.subTest(field=key):
                self.assertEqual((fields[key]["kind"], fields[key]["options_from"], fields[key]["default"], fields[key]["omit"]), ("oper_support", "operators", [], "empty"))

    def test_stage_fields_use_stage_source(self) -> None:
        stage = next(field for field in self.schemas["Fight"]["fields"] if field["key"] == "stage")
        self.assertEqual(stage["kind"], "string")
        self.assertEqual(stage.get("options_from"), "stages")


class StageListTests(unittest.TestCase):
    """stages.json: the GUI's permanent stages (StageManager.AddPermanentStages), open weekdays 1 (Monday) to 7."""

    def test_permanent_stages(self) -> None:
        doc = load(CATALOG / "stages.json")
        self.assertEqual(set(doc), {"permanent"})
        stages = doc["permanent"]
        shown = [stage["value"] for stage in stages if not stage.get("hidden")]
        self.assertEqual(shown, ["1-7", "R8-11", "12-17-HARD", "CE-6", "AP-5", "CA-5", "LS-6", "SK-5", "PR-A-1", "PR-A-2", "PR-B-1", "PR-B-2", "PR-C-1", "PR-C-2", "PR-D-1", "PR-D-2"])
        self.assertEqual(len({stage["value"] for stage in stages}), len(stages))
        for stage in stages:
            with self.subTest(stage=stage.get("value")):
                self.assertLessEqual(set(stage), {"value", "label", "tip", "days", "hidden", "drops"})
                self.assertTrue(is_i18n(stage["label"]))
                if "tip" in stage:
                    self.assertTrue(is_i18n(stage["tip"]))
                days = stage["days"]
                self.assertTrue(all(is_int(day) and 1 <= day <= 7 for day in days) and days == sorted(set(days)))
                self.assertIsInstance(stage.get("hidden", False), bool)
        # The GUI's DropGroups: CA-5 its three skill summaries; a chip series chips, chip packs and dualchips of its two
        # classes, which PR-X-2 shows as well.
        drops = {stage["value"]: stage["drops"] for stage in stages if "drops" in stage}
        self.assertEqual(drops.pop("CA-5"), [["3301", "3302", "3303"]])
        chips = {"A": ("326", "323"), "B": ("325", "324"), "C": ("321", "327"), "D": ("322", "328")}
        for series, (first, second) in chips.items():
            groups = [[f"{first}{tier}", f"{second}{tier}"] for tier in (1, 2, 3)]
            self.assertEqual((drops.pop(f"PR-{series}-1"), drops.pop(f"PR-{series}-2")), (groups, groups))
        self.assertEqual(drops, {})
        fight = load(TASKS_DIR / "Fight.json")
        annihilation = next(field for field in fight["fields"] if field["key"] == "stage")["options"]
        self.assertFalse({option["value"] for option in annihilation} & {stage["value"] for stage in stages}, "Annihilation stays a static option of Fight.stage")


class MinigameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = load(CATALOG / "minigames.json")
        cls.task_types = {path.stem for path in TASKS_DIR.glob("*.json") if not path.name.startswith("_")}

    def test_top_level(self) -> None:
        self.assertEqual(set(self.doc), {"categories", "event_shop_presets", "entries"})

    def test_categories(self) -> None:
        categories = self.doc["categories"]
        self.assertEqual([cat.get("key") for cat in categories], list(CATEGORIES))
        for cat in categories:
            with self.subTest(category=cat.get("key")):
                self.assertLessEqual(set(cat), {"key", "label", "page"})
                self.assertTrue(is_i18n(cat["label"]))
                self.assertEqual(cat.get("page", "niuza"), PAGES[cat["key"]])

    def test_presets(self) -> None:
        presets = self.doc["event_shop_presets"]
        self.assertEqual(len(presets), 4)
        keys = [preset.get("key") for preset in presets]
        self.assertEqual(len(keys), len(set(keys)))
        for preset in presets:
            with self.subTest(preset=preset.get("key")):
                self.assertEqual(set(preset), {"key", "label", "keyword"})
                self.assertIsInstance(preset["key"], str)
                self.assertTrue(is_i18n(preset["label"]))
                self.assertEqual(set(preset["keyword"]), set(CLIENT_TYPES))
                for client, keyword in preset["keyword"].items():
                    self.assertTrue(isinstance(keyword, str) and keyword.strip(), f"empty keyword for {client}")

    def test_entries(self) -> None:
        entries = self.doc["entries"]
        values = [entry.get("value") for entry in entries]
        self.assertEqual(len(values), len(set(values)), "repeated entry value")
        preset_keys = [preset["key"] for preset in self.doc["event_shop_presets"]]
        for entry in entries:
            value = entry.get("value")
            with self.subTest(entry=value):
                self.assertIsInstance(value, str)
                self.assertTrue(value)
                self.assertNotIn("PixelPaint", value)
                self.assertLessEqual(set(entry), ENTRY_KEYS, "unknown entry keys")
                for required in ("value", "label", "category", "build", "spends_currency", "fields"):
                    self.assertIn(required, entry)
                self.assertTrue(is_i18n(entry["label"]))
                # A tip is the GUI's own text where it has one; an entry may go without (自动肉鸽), and then shows no box.
                if "tip" in entry:
                    self.assertTrue(is_i18n(entry["tip"]))
                self.assertIn(entry["category"], CATEGORIES)
                self.assertNotEqual(entry["category"], "current_event", "current_event entries come from the activity file")
                self.assertIn(entry["build"], BUILDS)
                self.assertIsInstance(entry["spends_currency"], bool)
                self.assertEqual(check_fields(entry["fields"], f"minigames/{value}"), [])
                field_keys = {field["key"]: field for field in entry["fields"]}
                if "shared_with_list" in entry:
                    self.assertEqual((entry["shared_with_list"], entry["build"]), (True, "task"))
                if entry["build"] == "task":
                    self.assertNotIn("check_task", entry)
                    self.assertIn(entry.get("task_type"), self.task_types, "build task needs a task_type with a schema")
                    self.assertEqual(entry["fields"], [], "build task uses the task schema as its form")
                elif entry["build"] == "copilot":
                    # 抄作业 Copilot (DESIGN 7.3): its own fields, never the queue schema's file paths.
                    self.assertNotIn("check_task", entry)
                    self.assertEqual(entry["task_type"], entry["value"])
                    self.assertEqual(entry["category"], "copilot")
                    self.assertFalse({"filename", "copilot_list", "list", "jobs"} & set(field_keys))
                else:
                    self.assertNotIn("task_type", entry)
                    self.assertTrue(isinstance(entry.get("check_task"), str) and entry["check_task"])
                if entry["build"] == "event_shop":
                    self.assertTrue(entry["spends_currency"])
                    self.assertEqual(field_keys["presets"]["kind"], "multi")
                    self.assertEqual([opt["value"] for opt in field_keys["presets"]["options"]], preset_keys)
                    self.assertEqual(field_keys["custom"]["kind"], "string")
                if entry["build"] == "auto_raise_potential":
                    self.assertEqual(field_keys["use_normal_token"]["kind"], "bool")
                if entry["build"] == "material_synthesis":
                    # 合成数量 (DESIGN 7.1): 0, the default, leaves MaaCore as it is.
                    count = field_keys["count"]
                    self.assertEqual((count["kind"], count["default"], count["min"], count["max"], count.get("omit", "never")), ("int", 0, 0, 999, "never"))
                    self.assertEqual(set(field_keys), {"count"})
                    self.assertTrue(entry["spends_currency"])
                    for lang in ("zh", "en"):
                        self.assertIn("超负荷加工", count["help"][lang], "the help states the operator rule")
                if entry["build"] == "secret_front":
                    self.assertEqual(field_keys["ending"]["kind"], "enum")
                    self.assertEqual([opt["value"] for opt in field_keys["ending"]["options"]], list("ABCDE"))
                    self.assertEqual(field_keys["event"]["kind"], "enum")
                    self.assertIn("", [opt["value"] for opt in field_keys["event"]["options"]])

    def test_required_entries(self) -> None:
        by_value = {entry["value"]: entry for entry in self.doc["entries"]}
        shops = ("SS@Store@Begin", "GreenTicket@Store@Begin", "YellowTicket@Store@Begin", "RA@Store@Begin")
        expected = {
            "SS@Store@Begin": "event_shop",
            "GreenTicket@Store@Begin": "plain",
            "YellowTicket@Store@Begin": "plain",
            "RA@Store@Begin": "plain",
            "MiniGame@AutoRaisePotential@Begin": "auto_raise_potential",
            "MiniGame@MaterialSynthesis@Begin": "material_synthesis",
            "MiniGame@CursedRelic@Begin": "plain",
            "MiniGame@SecretFront": "secret_front",
            "Reclamation": "task",
            "StrongholdProtocol@Farm@Begin": "task",
            "Copilot": "copilot",
            "SSSCopilot": "copilot",
            "ParadoxCopilot": "copilot",
            "Roguelike": "task",
        }
        self.assertEqual(set(by_value), set(expected))
        for value, build in expected.items():
            with self.subTest(entry=value):
                self.assertEqual(by_value[value]["build"], build)
        for value in shops:
            with self.subTest(shop=value):
                self.assertTrue(by_value[value]["spends_currency"])
        self.assertEqual(by_value["MiniGame@SecretFront"]["check_task"], "MiniGame@SecretFront@Begin")
        self.assertEqual(by_value["Reclamation"]["task_type"], "Reclamation")
        self.assertEqual(by_value["StrongholdProtocol@Farm@Begin"]["task_type"], "StrongholdProtocol")
        # 自动战斗's entries come last: the three 抄作业 ones in the GUI's order, with the GUI's options, then the three game
        # modes, which share the list's first task of their type (DESIGN 7.4). The first is 理智作业, not 自动战斗, the name of
        # its page.
        battle = ["Copilot", "SSSCopilot", "ParadoxCopilot", "Roguelike", "Reclamation", "StrongholdProtocol@Farm@Begin"]
        self.assertEqual([entry["value"] for entry in self.doc["entries"][-6:]], battle)
        self.assertEqual([entry["category"] for entry in self.doc["entries"][-6:]], ["copilot"] * 3 + ["modes"] * 3)
        self.assertEqual(by_value["Copilot"]["label"], {"zh": "理智作业", "en": "Stage copilot"})
        self.assertEqual([(entry["value"], entry["task_type"]) for entry in self.doc["entries"] if entry.get("shared_with_list")], [("Roguelike", "Roguelike"), ("Reclamation", "Reclamation"), ("StrongholdProtocol@Farm@Begin", "StrongholdProtocol")])
        rogue = by_value["Roguelike"]
        self.assertEqual((rogue["category"], rogue["label"]), ("modes", load(TASKS_DIR / "Roguelike.json")["label"]))
        # 常驻活动 of 牛杂 keeps what is left.
        self.assertEqual([entry["value"] for entry in self.doc["entries"] if entry["category"] == "permanent"], ["MiniGame@SecretFront"])
        # It has no tip, so the page shows no box above its options.
        self.assertNotIn("tip", rogue)
        copilot = {field["key"]: field for field in by_value["Copilot"]["fields"]}
        self.assertEqual(list(copilot), ["loop_times", "use_sanity_potion", "formation", "formation_index", "support_unit_usage", "support_unit_name", "add_trust", "ignore_requirements", "user_additional"])
        self.assertEqual((copilot["user_additional"]["kind"], copilot["support_unit_name"].get("options_from")), ("oper_skills", "operators"))
        self.assertEqual([field["key"] for field in by_value["SSSCopilot"]["fields"]], ["loop_times"])
        self.assertEqual(by_value["ParadoxCopilot"]["fields"], [])


class I18nTests(unittest.TestCase):
    def test_same_keys_and_no_empty_value(self) -> None:
        zh = load(CATALOG / "i18n" / "zh.json")
        en = load(CATALOG / "i18n" / "en.json")
        self.assertIsInstance(zh, dict)
        self.assertIsInstance(en, dict)
        self.assertEqual(sorted(zh), sorted(en))
        for lang, strings in (("zh", zh), ("en", en)):
            for key, text in strings.items():
                with self.subTest(lang=lang, key=key):
                    self.assertTrue(isinstance(text, str) and text.strip())
            # The 牛杂 confirmation names the 合成数量 (DESIGN 7.1).
            self.assertIn("{count}", strings["niuza.confirm_count"])


class CheckerSelfTests(unittest.TestCase):
    """The checks above must catch broken schemas, not only pass on good ones."""

    def test_rejects_bad_fields(self) -> None:
        enum = {"key": "mode", "kind": "enum", "label": {"zh": "模式", "en": "Mode"}, "default": 2, "options": [{"value": 0, "label": {"zh": "a", "en": "a"}}]}
        self.assertTrue(check_fields([enum], "t"))
        flag = {"key": "flag", "kind": "bool", "label": {"zh": "x", "en": ""}, "default": 1, "show_if": {"key": "missing", "eq": 1}}
        problems = check_fields([flag, dict(flag)], "t")
        self.assertTrue(any("label" in p for p in problems))
        self.assertTrue(any("default" in p for p in problems))
        self.assertTrue(any("missing" in p for p in problems))
        self.assertTrue(any("duplicate" in p for p in problems))
        self.assertTrue(check_fields([{"key": "x", "kind": "colour", "label": {"zh": "x", "en": "x"}, "default": ""}], "t"))

    def test_bool_is_not_an_int_option(self) -> None:
        field = {"key": "n", "kind": "enum", "label": {"zh": "n", "en": "n"}, "default": True, "options": [{"value": 1, "label": {"zh": "1", "en": "1"}}]}
        self.assertTrue(check_fields([field], "t"))

    def test_finds_deprecated_labels(self) -> None:
        labels = [{"zh": "（已弃用）旧选项", "en": "Old"}, {"zh": "（已废弃）旧选项", "en": "Old"}, {"zh": "旧选项", "en": "(DEPRECATED) Old"}]
        fields = [{"key": f"k{index}", "kind": "bool", "label": label, "default": False} for index, label in enumerate(labels)]
        self.assertEqual(len(deprecated_labels(fields, "t")), 3)
        self.assertEqual(deprecated_labels([{"key": "k", "kind": "bool", "label": {"zh": "保留", "en": "Keep"}, "default": False}], "t"), [])

    def test_rejects_bad_defaults(self) -> None:
        fields = [{"key": "a.b", "kind": "int", "label": {"zh": "a", "en": "a"}, "default": 0}]
        self.assertEqual(check_defaults({"a": {"b": 1}}, fields, "t"), [])
        self.assertTrue(check_defaults({"a": {"b": "1"}}, fields, "t"))
        self.assertTrue(check_defaults({"c": 1}, fields, "t"))


if __name__ == "__main__":
    unittest.main()

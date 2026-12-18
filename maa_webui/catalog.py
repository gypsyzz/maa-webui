"""Loads the catalog directory (task schemas, 牛杂 entries, UI strings, permanent stages) and validates it against DESIGN section 6.

Invalid parts are dropped and reported in `problems` instead of failing, so a half-written catalog still serves.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .constants import CLIENT_TYPES, COPILOT_TYPES, FIELD_KINDS, INFO_SOURCES, MINIGAME_BUILDS, NIUZA_PAGES, OPERATOR_KINDS, OPTION_KINDS, OPTION_SOURCES, QUEUE_TASK_TYPES, TASK_TYPES
from .util import deep_copy, is_number, read_json

FIELD_KEYS = ("key", "kind", "label", "help", "tab", "default", "omit", "options", "options_from", "min", "max", "step", "placeholder", "show_if", "beside", "from")
TASK_KEYS = ("type", "label", "help", "info", "addable", "weekly_schedule", "defaults", "fields")
ENTRY_KEYS = ("value", "label", "tip", "category", "build", "check_task", "task_type", "spends_currency", "shared_with_list", "fields")
CATEGORY_KEYS = ("key", "label", "page")
STAGE_KEYS = ("value", "label", "tip", "days", "hidden", "drops")


@dataclass
class Catalog:
    tasks: dict[str, dict[str, Any]] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)
    minigames: dict[str, Any] = field(default_factory=lambda: {"categories": [], "event_shop_presets": [], "entries": []})
    i18n: dict[str, dict[str, str]] = field(default_factory=lambda: {"zh": {}, "en": {}})
    stages: list[dict[str, Any]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def task_defaults(self, task_type: str) -> dict[str, Any] | None:
        schema = self.tasks.get(task_type)
        return deep_copy(schema["defaults"]) if schema else None

    def entry(self, value: str) -> dict[str, Any] | None:
        for entry in self.minigames["entries"]:
            if entry["value"] == value:
                return entry
        return None

    def shared_entries(self) -> dict[str, str]:
        """Task type -> value of the 牛杂 entry that shares the settings of the list's first task of that type (DESIGN 7.4)."""
        return {entry["task_type"]: entry["value"] for entry in self.minigames["entries"] if entry.get("shared_with_list")}

    def page_of(self, category: Any) -> str:
        """The page that lists a category's entries (DESIGN 6.2): 牛杂 unless the category names another."""
        return next((cat["page"] for cat in self.minigames["categories"] if cat["key"] == category), "niuza")

    def weekly_types(self) -> frozenset[str]:
        """Task types whose `weekdays` decide whether a queue run includes them (`weekly_schedule`, DESIGN 6.1)."""
        return frozenset(task_type for task_type, schema in self.tasks.items() if schema["weekly_schedule"])

    def fields_by_type(self) -> dict[str, list[dict[str, Any]]]:
        return {task_type: schema["fields"] for task_type, schema in self.tasks.items()}

    def preset_keywords(self) -> dict[str, dict[str, str]]:
        return {preset["key"]: preset["keyword"] for preset in self.minigames["event_shop_presets"]}

    def to_api(self) -> dict[str, Any]:
        return {"tasks": self.tasks, "order": self.order, "minigames": self.minigames, "i18n": self.i18n, "problems": self.problems}


def _is_i18n(value: Any) -> bool:
    return isinstance(value, dict) and set(value) == {"zh", "en"} and all(isinstance(text, str) for text in value.values())


def _check_condition(cond: Any, path: str, keys: set[str], problems: list[str]) -> None:
    if not isinstance(cond, dict):
        problems.append(f"{path}: condition must be an object")
        return
    if "all" in cond or "any" in cond:
        if len(cond) != 1 or not isinstance(next(iter(cond.values())), list):
            problems.append(f"{path}: 'all'/'any' must be the only key and hold a list")
            return
        for index, sub in enumerate(next(iter(cond.values()))):
            _check_condition(sub, f"{path}.{next(iter(cond))}.{index}", keys, problems)
        return
    ops = [op for op in ("eq", "in", "ne") if op in cond]
    if not isinstance(cond.get("key"), str) or len(ops) != 1 or set(cond) != {"key", ops[0]}:
        problems.append(f"{path}: expected {{'key': ..., 'eq'|'in'|'ne': ...}}")
        return
    if ops[0] == "in" and not isinstance(cond["in"], list):
        problems.append(f"{path}: 'in' must be a list")
    if cond["key"] not in keys:
        problems.append(f"{path}: 'key' {cond['key']!r} is not a field of the same form")


def validate_fields(fields: Any, path: str, problems: list[str]) -> list[dict[str, Any]]:
    """Validate a field list (DESIGN 6.1). Fields that cannot be rendered are dropped; smaller problems are only reported."""
    if not isinstance(fields, list):
        problems.append(f"{path}: fields must be a list")
        return []
    kept: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(fields):
        where = f"{path}.{index}"
        if not isinstance(item, dict):
            problems.append(f"{where}: field must be an object (dropped)")
            continue
        key = item.get("key")
        where = f"{path}.{key}" if isinstance(key, str) and key else where
        fatal = []
        if not isinstance(key, str) or not key or any(not part for part in key.split(".")):
            fatal.append("'key' must be a non-empty dot path")
        elif key in seen:
            fatal.append("duplicate key")
        if item.get("kind") == "json":
            fatal.append("kind 'json' is not offered: no form shows raw JSON (DESIGN 6.1)")
        elif item.get("kind") not in FIELD_KINDS:
            fatal.append(f"'kind' must be one of {', '.join(FIELD_KINDS)}")
        if not _is_i18n(item.get("label")):
            fatal.append("'label' must be {'zh': ..., 'en': ...}")
        if "default" not in item:
            fatal.append("'default' is required")
        options = item.get("options")
        if item.get("kind") in OPTION_KINDS and options is None:
            fatal.append(f"kind {item.get('kind')!r} needs 'options'")
        if options is not None:
            if not isinstance(options, list) or not all(isinstance(opt, dict) and {"value", "label"} <= set(opt) <= {"value", "label", "ask"} and _is_i18n(opt["label"]) and (opt["value"] is None or isinstance(opt["value"], (str, int, float, bool))) for opt in options):
                fatal.append("'options' must be a list of {'value': scalar, 'label': {'zh', 'en'}, 'ask'?: {'zh', 'en'}}")
            elif any("ask" in opt and (item.get("kind") != "multi" or not _is_i18n(opt["ask"])) for opt in options):
                fatal.append("an option's 'ask' is {'zh': ..., 'en': ...}, on a multi field")
        # The operator lists (DESIGN 6.5, 6.6) take their operators from that source only; a string field may have it as
        # suggestions, no other kind.
        kind = item.get("kind")
        if kind in OPERATOR_KINDS and item.get("options_from") != "operators":
            fatal.append(f"kind {kind!r} needs options_from 'operators'")
        if item.get("options_from") == "operators" and kind not in (*OPERATOR_KINDS, "string"):
            fatal.append("options_from 'operators' goes with an operator list kind or a string field")
        if kind in OPERATOR_KINDS and ("default" in item and not isinstance(item["default"], list) or options is not None):
            fatal.append(f"kind {kind!r} needs a list as 'default' and no 'options'")
        # 指定材料 (DESIGN 6.7): the item source and nothing but it.
        if (kind == "drops") != (item.get("options_from") == "items"):
            fatal.append("kind 'drops' and options_from 'items' go together")
        if kind == "drops" and ("default" in item and item["default"] is not None or options is not None):
            fatal.append("kind 'drops' needs null as 'default' and no 'options'")
        if kind == "readonly" and (options is not None or "options_from" in item):
            fatal.append("kind 'readonly' has no 'options' and no 'options_from'")
        if fatal:
            problems.append(f"{where}: {'; '.join(fatal)} (dropped)")
            continue
        seen.add(key)
        for extra in item:
            if extra not in FIELD_KEYS:
                problems.append(f"{where}: unknown key {extra!r}")
        for i18n_key in ("help", "placeholder"):
            if i18n_key in item and not _is_i18n(item[i18n_key]):
                problems.append(f"{where}: {i18n_key!r} must be {{'zh': ..., 'en': ...}}")
        if item.get("tab", "general") not in ("general", "advanced"):
            problems.append(f"{where}: 'tab' must be 'general' or 'advanced'")
        if item.get("omit", "never") not in ("never", "empty", "default"):
            problems.append(f"{where}: 'omit' must be 'never', 'empty' or 'default'")
        if "options_from" in item and item["options_from"] not in OPTION_SOURCES:
            problems.append(f"{where}: unknown options_from {item['options_from']!r}")
        for number_key in ("min", "max", "step"):
            if number_key in item and not is_number(item[number_key]):
                problems.append(f"{where}: {number_key!r} must be a number")
        kept.append(item)
    keys = {item["key"] for item in kept}
    by_key = {item["key"]: item for item in kept}
    boxes: dict[str, str] = {}
    for item in kept:
        source = by_key.get(item["from"]) if isinstance(item.get("from"), str) else None
        if "from" in item and (item["kind"] != "multi" or source is None or source is item or source["kind"] != "multi" or "from" in source):
            problems.append(f"{path}.{item['key']}: 'from' derives a multi field from another multi field of the same form, which is not derived itself (ignored)")
            del item["from"]
        if "show_if" in item:
            _check_condition(item["show_if"], f"{path}.{item['key']}.show_if", keys, problems)
        tab = item.get("tab", "general")
        if "beside" in item and (item["kind"] not in ("int", "float") or not isinstance(item["beside"], str) or boxes.get(item["beside"]) != tab):
            problems.append(f"{path}.{item['key']}: 'beside' puts an int or float field into the row of a bool field that comes before it in the same tab")
        if item["kind"] == "bool":
            boxes[item["key"]] = tab
    return kept


def _load_task(path: Path, problems: list[str]) -> dict[str, Any] | None:
    name = path.stem
    try:
        schema = read_json(path)
    except (OSError, ValueError) as exc:
        problems.append(f"tasks/{path.name}: cannot read: {exc}")
        return None
    fatal = []
    if not isinstance(schema, dict):
        problems.append(f"tasks/{path.name}: must be a JSON object (dropped)")
        return None
    if schema.get("type") != name:
        fatal.append("'type' must equal the file name")
    if name not in QUEUE_TASK_TYPES:
        fatal.append(f"{name!r} is not a maa-cli task type nor one of the web UI's")
    if not _is_i18n(schema.get("label")):
        fatal.append("'label' must be {'zh': ..., 'en': ...}")
    if not isinstance(schema.get("addable"), bool):
        fatal.append("'addable' must be true or false")
    if not isinstance(schema.get("defaults"), dict):
        fatal.append("'defaults' must be an object")
    if fatal:
        problems.append(f"tasks/{path.name}: {'; '.join(fatal)} (dropped)")
        return None
    for extra in schema:
        if extra not in TASK_KEYS:
            problems.append(f"tasks/{path.name}: unknown key {extra!r}")
    schema = dict(schema)
    if "help" in schema and not _is_i18n(schema["help"]):
        problems.append(f"tasks/{path.name}: 'help' must be {{'zh': ..., 'en': ...}}")
    if "info" in schema and schema["info"] not in INFO_SOURCES:
        problems.append(f"tasks/{path.name}: unknown info {schema['info']!r} (dropped)")
        del schema["info"]
    if not isinstance(schema.get("weekly_schedule", False), bool):
        problems.append(f"tasks/{path.name}: 'weekly_schedule' must be true or false (treated as false)")
    schema["weekly_schedule"] = schema.get("weekly_schedule") is True
    schema["fields"] = validate_fields(schema.get("fields", []), f"tasks/{name}", problems)
    return schema


def _load_minigames(path: Path, problems: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = {"categories": [], "event_shop_presets": [], "entries": []}
    if not path.exists():
        return result
    try:
        doc = read_json(path)
    except (OSError, ValueError) as exc:
        problems.append(f"minigames.json: cannot read: {exc}")
        return result
    if not isinstance(doc, dict):
        problems.append("minigames.json: must be a JSON object")
        return result
    for extra in doc:
        if extra not in result:
            problems.append(f"minigames.json: unknown key {extra!r}")

    for index, cat in enumerate(doc.get("categories", [])):
        if isinstance(cat, dict) and isinstance(cat.get("key"), str) and _is_i18n(cat.get("label")):
            cat = dict(cat)
            for extra in cat:
                if extra not in CATEGORY_KEYS:
                    problems.append(f"minigames.json: categories.{cat['key']}: unknown key {extra!r}")
            if cat.setdefault("page", "niuza") not in NIUZA_PAGES:
                problems.append(f"minigames.json: categories.{cat['key']}: 'page' must be one of {', '.join(NIUZA_PAGES)} (shown on niuza)")
                cat["page"] = "niuza"
            result["categories"].append(cat)
        else:
            problems.append(f"minigames.json: categories.{index} must be {{'key', 'label'}} (dropped)")
    category_keys = {cat["key"] for cat in result["categories"]}

    for index, preset in enumerate(doc.get("event_shop_presets", [])):
        keyword = preset.get("keyword") if isinstance(preset, dict) else None
        if isinstance(preset, dict) and isinstance(preset.get("key"), str) and _is_i18n(preset.get("label")) and isinstance(keyword, dict) and all(isinstance(keyword.get(client), str) for client in CLIENT_TYPES):
            result["event_shop_presets"].append(preset)
        else:
            problems.append(f"minigames.json: event_shop_presets.{index} needs 'key', 'label' and a 'keyword' string for each of {', '.join(CLIENT_TYPES)} (dropped)")

    seen: set[str] = set()
    shared_types: set[str] = set()
    for index, entry in enumerate(doc.get("entries", [])):
        where = f"minigames.json: entries.{index}"
        if not isinstance(entry, dict):
            problems.append(f"{where}: must be an object (dropped)")
            continue
        value = entry.get("value")
        if isinstance(value, str) and value:
            where = f"minigames.json: entries.{value}"
        fatal = []
        if not isinstance(value, str) or not value:
            fatal.append("'value' must be a non-empty string")
        elif value in seen:
            fatal.append("duplicate value")
        if not _is_i18n(entry.get("label")):
            fatal.append("'label' must be {'zh': ..., 'en': ...}")
        if "tip" in entry and not _is_i18n(entry["tip"]):
            fatal.append("'tip' must be {'zh': ..., 'en': ...}")
        if entry.get("category") not in category_keys:
            fatal.append(f"'category' must be one of {sorted(category_keys)}")
        build = entry.get("build")
        if build not in MINIGAME_BUILDS:
            fatal.append(f"'build' must be one of {', '.join(MINIGAME_BUILDS)}")
        if build == "task":
            if entry.get("task_type") not in TASK_TYPES:
                fatal.append("build 'task' needs a maa-cli 'task_type'")
        elif build == "copilot":
            if entry.get("task_type") not in COPILOT_TYPES:
                fatal.append(f"build 'copilot' needs a 'task_type' of {', '.join(COPILOT_TYPES)}")
            if "check_task" in entry:
                fatal.append("build 'copilot' has no 'check_task'")
        elif not isinstance(entry.get("check_task"), str) or not entry.get("check_task"):
            fatal.append(f"build {build!r} needs 'check_task'")
        if "spends_currency" in entry and not isinstance(entry["spends_currency"], bool):
            fatal.append("'spends_currency' must be true or false")
        if entry.get("shared_with_list", False) is not False:
            if entry["shared_with_list"] is not True or build != "task":
                fatal.append("'shared_with_list' is true or absent, on a build 'task' entry")
            elif entry.get("task_type") in shared_types:
                fatal.append(f"another entry already shares the list's {entry.get('task_type')} task")
        if fatal:
            problems.append(f"{where}: {'; '.join(fatal)} (dropped)")
            continue
        seen.add(value)
        if entry.get("shared_with_list"):
            shared_types.add(entry["task_type"])
        for extra in entry:
            if extra not in ENTRY_KEYS:
                problems.append(f"{where}: unknown key {extra!r}")
        entry = dict(entry)
        entry.setdefault("spends_currency", False)
        entry["fields"] = validate_fields(entry.get("fields", []), f"minigames/{value}", problems)
        result["entries"].append(entry)
    return result


def _load_i18n(directory: Path, problems: list[str]) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    for lang in ("zh", "en"):
        path = directory / f"{lang}.json"
        strings: dict[str, str] = {}
        if path.exists():
            try:
                doc = read_json(path)
            except (OSError, ValueError) as exc:
                problems.append(f"i18n/{lang}.json: cannot read: {exc}")
                doc = {}
            if isinstance(doc, dict):
                for key, text in doc.items():
                    if isinstance(text, str):
                        strings[key] = text
                    else:
                        problems.append(f"i18n/{lang}.json: {key!r} must be a string")
            else:
                problems.append(f"i18n/{lang}.json: must be a flat JSON object")
        result[lang] = strings
    only_zh = sorted(set(result["zh"]) - set(result["en"]))
    only_en = sorted(set(result["en"]) - set(result["zh"]))
    if only_zh:
        problems.append(f"i18n: keys only in zh.json: {', '.join(only_zh[:20])}")
    if only_en:
        problems.append(f"i18n: keys only in en.json: {', '.join(only_en[:20])}")
    return result


def _load_stages(path: Path, problems: list[str]) -> list[dict[str, Any]]:
    """stages.json (DESIGN 6.4): the permanent stages of the stage suggestions. Missing file: none."""
    if not path.exists():
        return []
    try:
        doc = read_json(path)
    except (OSError, ValueError) as exc:
        problems.append(f"stages.json: cannot read: {exc}")
        return []
    if not isinstance(doc, dict) or not isinstance(doc.get("permanent"), list):
        problems.append("stages.json: must be an object with a 'permanent' list")
        return []
    stages: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, stage in enumerate(doc["permanent"]):
        value = stage.get("value") if isinstance(stage, dict) else None
        where = f"stages.json: permanent.{value if isinstance(value, str) and value else index}"
        if not isinstance(stage, dict) or not isinstance(value, str) or not value or value in seen:
            problems.append(f"{where}: needs a unique non-empty 'value' (dropped)")
            continue
        days = stage.get("days", [])
        fatal = []
        if not _is_i18n(stage.get("label")):
            fatal.append("'label' must be {'zh': ..., 'en': ...}")
        if "tip" in stage and not _is_i18n(stage["tip"]):
            fatal.append("'tip' must be {'zh': ..., 'en': ...}")
        if not isinstance(days, list) or not all(type(day) is int and 1 <= day <= 7 for day in days) or len(set(days)) != len(days):
            fatal.append("'days' must be a list of distinct weekdays 1 (Monday) to 7 (Sunday)")
        if not isinstance(stage.get("hidden", False), bool):
            fatal.append("'hidden' must be true or false")
        drops = stage.get("drops", [])
        if not isinstance(drops, list) or not all(isinstance(group, list) and group and all(isinstance(item, str) and item for item in group) for group in drops):
            fatal.append("'drops' must be a list of non-empty lists of item ids")
        if fatal:
            problems.append(f"{where}: {'; '.join(fatal)} (dropped)")
            continue
        for extra in stage:
            if extra not in STAGE_KEYS:
                problems.append(f"{where}: unknown key {extra!r}")
        seen.add(value)
        stages.append({**stage, "days": sorted(days), "hidden": stage.get("hidden", False)})
    return stages


def load_catalog(directory: Path) -> Catalog:
    """Load and validate a catalog directory. Missing parts are empty; problems are listed, never raised."""
    catalog = Catalog()
    problems = catalog.problems
    tasks_dir = directory / "tasks"
    if tasks_dir.is_dir():
        for path in sorted(tasks_dir.glob("*.json")):
            if path.name.startswith("_"):
                continue
            schema = _load_task(path, problems)
            if schema is not None:
                catalog.tasks[schema["type"]] = schema
    missing = [task_type for task_type in QUEUE_TASK_TYPES if task_type not in catalog.tasks]
    if missing:
        problems.append(f"tasks: no schema for {', '.join(missing)}")

    order_path = tasks_dir / "_order.json"
    order: list[str] = []
    if order_path.exists():
        try:
            raw_order = read_json(order_path)
        except (OSError, ValueError) as exc:
            problems.append(f"tasks/_order.json: cannot read: {exc}")
            raw_order = []
        if not isinstance(raw_order, list):
            problems.append("tasks/_order.json: must be a JSON array of type names")
            raw_order = []
        for name in raw_order:
            if name in catalog.tasks and name not in order:
                order.append(name)
            else:
                problems.append(f"tasks/_order.json: {name!r} is not a loaded task type or is repeated")
        for name, schema in catalog.tasks.items():
            if schema["addable"] and name not in order:
                problems.append(f"tasks/_order.json: addable type {name!r} is missing; appended")
                order.append(name)
    else:
        order = [name for name in QUEUE_TASK_TYPES if name in catalog.tasks and catalog.tasks[name]["addable"]]
    catalog.order = order

    catalog.minigames = _load_minigames(directory / "minigames.json", problems)
    for entry in catalog.minigames["entries"]:
        if entry["build"] == "task" and entry["task_type"] not in catalog.tasks:
            problems.append(f"minigames.json: entries.{entry['value']}: task_type {entry['task_type']!r} has no task schema")
    catalog.i18n = _load_i18n(directory / "i18n", problems)
    catalog.stages = _load_stages(directory / "stages.json", problems)
    return catalog


class CatalogLoader:
    """Caches the loaded catalog and reloads it when any file under the directory changes."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._signature: tuple[Any, ...] | None = None
        self._catalog = Catalog()
        self._lock = threading.Lock()

    def _current_signature(self) -> tuple[Any, ...]:
        items = []
        if self.directory.is_dir():
            for path in sorted(self.directory.rglob("*.json")):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                items.append((str(path), stat.st_mtime_ns, stat.st_size))
        return tuple(items)

    def get_sync(self) -> Catalog:
        with self._lock:
            signature = self._current_signature()
            if signature != self._signature:
                self._catalog = load_catalog(self.directory)
                self._signature = signature
            return self._catalog

    async def get(self) -> Catalog:
        return await asyncio.to_thread(self.get_sync)

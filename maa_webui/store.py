"""config.json and queue.json: defaults, strict validation, atomic writes and content-hash revisions (DESIGN sections 3 and 4)."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import string
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .connection import check_command_words
from .constants import CLIENT_TYPES, CONNECTION_PRESETS, CONTAINER_STOP_DELAY_MINUTES, DEFAULT_QUEUE, POST_ACTIONS, QUEUE_TASK_TYPES, TASK_TYPES, TIMER_COUNT, TOUCH_MODES, UI_LANGS, UI_THEMES, UPDATE_INTERVAL_HOURS, WEEKDAYS
from .settings import CONTAINER_NAME_MAX, CONTAINER_NAME_RE, Paths
from .util import ApiError, ValidationError, atomic_write_json, content_rev, deep_copy, is_int, now_local, read_json

CONFIG_VERSION = 1
QUEUE_VERSION = 1

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_ID_ALPHABET = string.ascii_lowercase + string.digits


def default_config() -> dict[str, Any]:
    return {
        "version": CONFIG_VERSION,
        "connection": {"preset": "ADB", "adb_path": "adb", "address": "127.0.0.1:5555", "config": ""},
        "instance_options": {"touch_mode": "MaaTouch", "deployment_with_pause": False, "adb_lite_enabled": False, "kill_adb_on_exit": False},
        "static_options": {"gpu_ocr": None},
        "client_type": "Official",
        "post_action": "none",
        "timers": {"force": False, "items": [{"enabled": False, "time": f"{index * 3:02d}:00"} for index in range(TIMER_COUNT)]},
        "niuza": {"selected": "SS@Store@Begin", "selected_battle": "Copilot", "options": {}},
        "updates": {"auto": False, "interval_hours": 24},
        # `name`: the device's container (DESIGN 9.2); null: MAA_WEBUI_CONTAINER, "": none.
        "container": {"name": None, "start": False, "stop": False, "stop_delay_minutes": 6},
        "ui": {"lang": "zh", "theme": "system", "hide_closed_stages": True},
    }


def _join(path: str, key: str | int) -> str:
    return f"{path}.{key}" if path else str(key)


def _obj(value: Any, path: str, allowed: tuple[str, ...] | None = None, required: tuple[str, ...] = ()) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValidationError(f"{path or 'document'} must be an object", path or None)
    if allowed is not None:
        for key in value:
            if key not in allowed:
                raise ValidationError(f"unknown key {key!r}", _join(path, key))
    for key in required:
        if key not in value:
            raise ValidationError(f"{_join(path, key)} is required", _join(path, key))
    return value


def _bool(value: Any, path: str) -> None:
    if not isinstance(value, bool):
        raise ValidationError(f"{path} must be true or false", path)


def _str(value: Any, path: str) -> None:
    if not isinstance(value, str):
        raise ValidationError(f"{path} must be a string", path)


def _enum(value: Any, path: str, choices: tuple[str, ...]) -> None:
    if value not in choices:
        raise ValidationError(f"{path} must be one of {', '.join(choices)}", path)


_SECTIONS: dict[str, tuple[str, ...]] = {
    "connection": ("preset", "adb_path", "address", "config"),
    "instance_options": ("touch_mode", "deployment_with_pause", "adb_lite_enabled", "kill_adb_on_exit"),
    "static_options": ("gpu_ocr",),
    "timers": ("force", "items"),
    "niuza": ("selected", "selected_battle", "options"),
    "updates": ("auto", "interval_hours"),
    "container": ("name", "start", "stop", "stop_delay_minutes"),
    "ui": ("lang", "theme", "hide_closed_stages"),
}
_TOP_KEYS: tuple[str, ...] = ("version", "connection", "instance_options", "static_options", "client_type", "post_action", "timers", "niuza", "updates", "container", "ui")
# Keys that older versions stored. A stored config loses them on load instead of failing validation; the API still rejects them.
_LEGACY_KEYS: dict[str, tuple[str, ...]] = {"static_options": ("cpu_ocr",), "niuza": ("startup_first",)}
# Values that older versions offered (macOS only). A stored config gets the default instead on load; the API rejects them.
_LEGACY_VALUES: dict[str, dict[str, tuple[str, ...]]] = {"connection": {"preset": ("PlayCover", "MuMuPro")}, "instance_options": {"touch_mode": ("MacPlayTools",)}}


def validate_config(config: Any) -> dict[str, Any]:
    """Validate a complete config document; raises ValidationError with the field path."""
    _obj(config, "", _TOP_KEYS, _TOP_KEYS)
    if config["version"] != CONFIG_VERSION or not is_int(config["version"]):
        raise ValidationError(f"version must be {CONFIG_VERSION}", "version")
    for section, keys in _SECTIONS.items():
        _obj(config[section], section, keys, keys)

    conn = config["connection"]
    _enum(conn["preset"], "connection.preset", CONNECTION_PRESETS)
    for key in ("adb_path", "address", "config"):
        _str(conn[key], f"connection.{key}")

    inst = config["instance_options"]
    _enum(inst["touch_mode"], "instance_options.touch_mode", TOUCH_MODES)
    for key in ("deployment_with_pause", "adb_lite_enabled", "kill_adb_on_exit"):
        _bool(inst[key], f"instance_options.{key}")

    gpu = config["static_options"]["gpu_ocr"]
    if gpu is not None and not (is_int(gpu) and gpu >= 0):
        raise ValidationError("static_options.gpu_ocr must be null or a GPU index (integer >= 0)", "static_options.gpu_ocr")

    _enum(config["client_type"], "client_type", CLIENT_TYPES)
    _enum(config["post_action"], "post_action", POST_ACTIONS)

    timers = config["timers"]
    _bool(timers["force"], "timers.force")
    items = timers["items"]
    if not isinstance(items, list) or len(items) != TIMER_COUNT:
        raise ValidationError(f"timers.items must be a list of exactly {TIMER_COUNT} entries", "timers.items")
    for index, item in enumerate(items):
        path = f"timers.items.{index}"
        _obj(item, path, ("enabled", "time"), ("enabled", "time"))
        _bool(item["enabled"], f"{path}.enabled")
        if not isinstance(item["time"], str) or not _TIME_RE.match(item["time"]):
            raise ValidationError(f"{path}.time must be HH:MM", f"{path}.time")

    niuza = config["niuza"]
    _str(niuza["selected"], "niuza.selected")
    _str(niuza["selected_battle"], "niuza.selected_battle")
    _obj(niuza["options"], "niuza.options")
    for key, value in niuza["options"].items():
        _obj(value, f"niuza.options.{key}")

    updates = config["updates"]
    _bool(updates["auto"], "updates.auto")
    low, high = UPDATE_INTERVAL_HOURS
    if not (is_int(updates["interval_hours"]) and low <= updates["interval_hours"] <= high):
        raise ValidationError(f"updates.interval_hours must be a whole number of hours from {low} to {high}", "updates.interval_hours")

    container = config["container"]
    name = container["name"]
    # Only the shape: that a name is one of the containers docker lists is checked when the page changes it (DESIGN 9.2).
    if name is not None and not (isinstance(name, str) and (name == "" or (len(name) <= CONTAINER_NAME_MAX and CONTAINER_NAME_RE.fullmatch(name)))):
        raise ValidationError(f"container.name must be null, empty or a Docker container name (letters, digits, _ . -, starting with a letter or digit, at most {CONTAINER_NAME_MAX})", "container.name")
    _bool(container["start"], "container.start")
    _bool(container["stop"], "container.stop")
    low, high = CONTAINER_STOP_DELAY_MINUTES
    if not (is_int(container["stop_delay_minutes"]) and low <= container["stop_delay_minutes"] <= high):
        raise ValidationError(f"container.stop_delay_minutes must be a whole number of minutes from {low} to {high}", "container.stop_delay_minutes")

    _enum(config["ui"]["lang"], "ui.lang", UI_LANGS)
    _enum(config["ui"]["theme"], "ui.theme", UI_THEMES)
    _bool(config["ui"]["hide_closed_stages"], "ui.hide_closed_stages")
    return config


def fill_config(raw: Any) -> dict[str, Any]:
    """Fill keys missing from a stored config with defaults (newer versions may add keys) and drop legacy keys and values. Other unknown keys stay and fail validation."""
    defaults = default_config()
    if not isinstance(raw, dict):
        return raw
    filled = deep_copy(raw)
    for section, keys in _LEGACY_KEYS.items():
        if isinstance(filled.get(section), dict):
            for key in keys:
                filled[section].pop(key, None)
    for section, values in _LEGACY_VALUES.items():
        if isinstance(filled.get(section), dict):
            for key, gone in values.items():
                if filled[section].get(key) in gone:
                    del filled[section][key]  # the default is filled in below
    for key, default in defaults.items():
        if key not in filled:
            filled[key] = default
        elif isinstance(default, dict) and isinstance(filled[key], dict):
            for sub, sub_default in default.items():
                filled[key].setdefault(sub, sub_default)
    items = filled.get("timers", {}).get("items") if isinstance(filled.get("timers"), dict) else None
    if isinstance(items, list) and len(items) < TIMER_COUNT:
        items.extend(defaults["timers"]["items"][len(items) :])
    return filled


def merge_config(current: dict[str, Any], partial: Any) -> dict[str, Any]:
    """Merge partial sections into `current`. Sections merge key by key; `niuza.options` merges per entry (null removes one); lists are replaced."""
    _obj(partial, "", _TOP_KEYS)
    merged = deep_copy(current)
    for key, value in partial.items():
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            section = merged[key]
            for sub, sub_value in value.items():
                if key == "niuza" and sub == "options" and isinstance(sub_value, dict) and isinstance(section.get("options"), dict):
                    for entry, entry_options in sub_value.items():
                        if entry_options is None:
                            section["options"].pop(entry, None)
                        else:
                            section["options"][entry] = deep_copy(entry_options)
                else:
                    section[sub] = deep_copy(sub_value)
        else:
            merged[key] = deep_copy(value)
    validated = validate_config(merged)
    # Only when a change is saved: a stored file that fails validation is set aside, and all its settings with it.
    if "connection" in partial:
        check_command_words(validated["connection"])
    return validated


def shared_task(tasks: list[dict[str, Any]], task_type: str) -> dict[str, Any] | None:
    """The task whose params a shared 牛杂 entry shows (DESIGN 7.4): the list's first of that type, ticked or not."""
    return next((task for task in tasks if isinstance(task, dict) and task.get("type") == task_type), None)


def kept_settings(old: list[dict[str, Any]], new: list[dict[str, Any]], shared: dict[str, str]) -> dict[str, Any]:
    """For each shared type that `old` has and `new` lacks: entry value -> the params of old's first task of that type."""
    kept: dict[str, Any] = {}
    for task_type, value in shared.items():
        first = shared_task(old, task_type)
        if first is not None and shared_task(new, task_type) is None and isinstance(first.get("params"), dict):
            kept[value] = deep_copy(first["params"])
    return kept


def new_task_id(existing: set[str]) -> str:
    while True:
        candidate = "".join(secrets.choice(_ID_ALPHABET) for _ in range(6))
        if candidate not in existing:
            return candidate


def _weekdays(value: Any, path: str) -> list[int]:
    """A task's `weekdays`: ISO weekday numbers, returned sorted and without duplicates. An empty list is valid (never in the queue)."""
    if not isinstance(value, list):
        raise ValidationError(f"{path} must be a list of weekday numbers, 1 (Monday) to 7 (Sunday)", path)
    for index, day in enumerate(value):
        if not (is_int(day) and day in WEEKDAYS):
            raise ValidationError(f"{path}.{index} must be a weekday number, 1 (Monday) to 7 (Sunday)", f"{path}.{index}")
    return sorted(set(value))


def validate_tasks(tasks: Any, path: str = "tasks") -> list[dict[str, Any]]:
    """Validate a task list. Missing `id`s are assigned, missing `name`/`enabled`/`weekdays`/`params` get their defaults."""
    if not isinstance(tasks, list):
        raise ValidationError(f"{path} must be a list", path)
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, task in enumerate(tasks):
        task_path = f"{path}.{index}"
        _obj(task, task_path, ("id", "type", "name", "enabled", "weekdays", "params"), ("type",))
        task_id = task.get("id")
        if task_id not in (None, ""):
            if not isinstance(task_id, str) or not _ID_RE.match(task_id):
                raise ValidationError(f"{task_path}.id must be 1-32 letters, digits, '-' or '_'", f"{task_path}.id")
            if task_id in seen:
                raise ValidationError(f"duplicate task id {task_id!r}", f"{task_path}.id")
            seen.add(task_id)
        if task["type"] not in QUEUE_TASK_TYPES:
            raise ValidationError(f"{task_path}.type: unknown task type {task['type']!r}", f"{task_path}.type")
        name = task.get("name", "")
        _str(name, f"{task_path}.name")
        enabled = task.get("enabled", True)
        _bool(enabled, f"{task_path}.enabled")
        weekdays = _weekdays(task.get("weekdays", list(WEEKDAYS)), f"{task_path}.weekdays")
        params = task.get("params", {})
        _obj(params, f"{task_path}.params")
        result.append({"id": task_id or "", "type": task["type"], "name": name, "enabled": enabled, "weekdays": weekdays, "params": deep_copy(params)})
    for task in result:
        if not task["id"]:
            task["id"] = new_task_id(seen)
            seen.add(task["id"])
    return result


def parse_task_file(text: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Read a maa-cli task file (JSON) into queue tasks. Returns the tasks (without ids) and warnings for ignored parts."""
    if not isinstance(text, str):
        raise ValidationError("text must be a string", "text")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"text is not valid JSON: {exc.msg} at line {exc.lineno} column {exc.colno}", "text") from None
    warnings: list[str] = []
    if isinstance(doc, list):
        raw_tasks = doc
    elif isinstance(doc, dict):
        if not isinstance(doc.get("tasks"), list):
            raise ValidationError("the task file must have a 'tasks' list", "tasks")
        raw_tasks = doc["tasks"]
        for key in doc:
            if key not in ("tasks", "$schema"):
                warnings.append(f"top-level key {key!r} ignored")
    else:
        raise ValidationError("the task file must be a JSON object with a 'tasks' list", "text")
    tasks: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_tasks):
        path = f"tasks.{index}"
        if not isinstance(raw, dict):
            raise ValidationError(f"{path} must be an object", path)
        task_type = raw.get("type")
        if task_type not in TASK_TYPES:
            raise ValidationError(f"{path}.type: unknown task type {task_type!r}", f"{path}.type")
        name = raw.get("name")
        if name is None:
            name = ""
        _str(name, f"{path}.name")
        params = raw.get("params", {})
        if params is None:
            params = {}
        _obj(params, f"{path}.params")
        label = f"task {index + 1} ({name or task_type})"
        ignored = [key for key in ("variants", "strategy") if key in raw]
        if ignored:
            warnings.append(f"{label}: {' and '.join(ignored)} ignored; only the base params were imported")
        for key in raw:
            if key not in ("type", "name", "params", "variants", "strategy"):
                warnings.append(f"{label}: key {key!r} ignored")
        tasks.append({"type": task_type, "name": name, "enabled": True, "params": deep_copy(params)})
    return tasks, warnings


class Store:
    """In-memory config and queue backed by JSON files. All mutations go through an asyncio lock and are written atomically."""

    def __init__(self, paths: Paths, task_defaults: Callable[[str], dict[str, Any] | None], shared_entries: Callable[[], dict[str, str]] | None = None) -> None:
        self.paths = paths
        self._task_defaults = task_defaults
        # Task type -> the 牛杂 entry that shares the settings of the list's first task of that type (DESIGN 7.4).
        self._shared_entries = shared_entries or dict
        self._config: dict[str, Any] = default_config()
        self._tasks: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()
        # Called with (old, new) after a config change was saved through update_config.
        self.on_config_change: list[Callable[[dict[str, Any], dict[str, Any]], Awaitable[None]]] = []

    # Loading -----------------------------------------------------------------

    def load(self) -> list[str]:
        """Load (or create) both files. Returns warnings; an invalid file is renamed aside and replaced with defaults."""
        warnings: list[str] = []
        self.paths.data.mkdir(parents=True, exist_ok=True)
        config_path = self.paths.config_json
        if config_path.exists():
            try:
                raw_config = read_json(config_path)
                self._config = validate_config(fill_config(raw_config))
            except (OSError, ValueError, ValidationError) as exc:
                warnings.append(self._set_aside(config_path, exc))
                self._config = default_config()
                atomic_write_json(config_path, self._config)
            else:
                if self._config != raw_config:
                    # Legacy keys dropped or missing keys filled in: write the normalized form.
                    atomic_write_json(config_path, self._config)
        else:
            self._config = default_config()
            atomic_write_json(config_path, self._config)

        queue_path = self.paths.queue_json
        raw_tasks: Any = None
        if queue_path.exists():
            try:
                doc = read_json(queue_path)
                _obj(doc, "", ("version", "tasks"), ("tasks",))
                raw_tasks = doc["tasks"]
                self._tasks = validate_tasks(raw_tasks)
            except (OSError, ValueError, ValidationError) as exc:
                warnings.append(self._set_aside(queue_path, exc))
                self._tasks = self.seed_tasks()
        else:
            self._tasks = self.seed_tasks()
        if self._tasks != raw_tasks:
            # New file, defaults filled in, or ids assigned: write the normalized form.
            atomic_write_json(queue_path, self._queue_doc())
        return warnings

    @staticmethod
    def _set_aside(path: Path, exc: Exception) -> str:
        stamp = now_local().strftime("%Y%m%d-%H%M%S")
        target = path.with_name(f"{path.name}.invalid-{stamp}")
        try:
            path.replace(target)
            moved = f"; moved to {target.name}"
        except OSError:
            moved = ""
        detail = exc.message if isinstance(exc, ValidationError) else str(exc)
        if isinstance(exc, ValidationError) and exc.field:
            detail = f"{detail} (at {exc.field})"
        return f"{path.name} was invalid ({detail}){moved}; using defaults"

    def seed_tasks(self) -> list[dict[str, Any]]:
        tasks = []
        for task_type, enabled in DEFAULT_QUEUE:
            params = self._task_defaults(task_type) or {}
            tasks.append({"type": task_type, "name": "", "enabled": enabled, "params": deep_copy(params)})
        return validate_tasks(tasks)

    # Config ------------------------------------------------------------------

    @property
    def config(self) -> dict[str, Any]:
        return deep_copy(self._config)

    @property
    def config_rev(self) -> str:
        return content_rev(self._config)

    def config_doc(self) -> dict[str, Any]:
        return {"config": self.config, "rev": self.config_rev}

    async def update_config(self, partial: Any, rev: Any = None, check_rev: bool = True) -> dict[str, Any]:
        async with self._lock:
            if check_rev:
                _check_rev(rev, self.config_rev)
            merged = merge_config(self._config, partial)
            if merged != self._config:
                await asyncio.to_thread(atomic_write_json, self.paths.config_json, merged)
                old, self._config = self._config, merged
                for callback in self.on_config_change:
                    await callback(deep_copy(old), deep_copy(merged))
            return self.config_doc()

    # Queue -------------------------------------------------------------------

    @property
    def tasks(self) -> list[dict[str, Any]]:
        return deep_copy(self._tasks)

    @property
    def queue_rev(self) -> str:
        return content_rev({"tasks": self._tasks})

    def queue_doc(self) -> dict[str, Any]:
        return {"tasks": self.tasks, "rev": self.queue_rev}

    def _queue_doc(self) -> dict[str, Any]:
        return {"version": QUEUE_VERSION, "tasks": self._tasks}

    def find_task(self, task_id: str) -> dict[str, Any] | None:
        for task in self._tasks:
            if task["id"] == task_id:
                return deep_copy(task)
        return None

    async def set_tasks(self, tasks: Any, rev: Any) -> dict[str, Any]:
        async with self._lock:
            _check_rev(rev, self.queue_rev)
            validated = validate_tasks(tasks)
            await self._write_tasks(validated)
            return self.queue_doc()

    async def update_task(self, task_id: str, change: Callable[[dict[str, Any]], dict[str, Any] | None]) -> bool:
        """A change the server makes to one task by itself (the next base plan, DESIGN 9.6), under the lock: `change` gets a
        copy of the task and returns it changed, or None to leave it. Validated and written like PUT /api/queue, with a new
        rev. False when there is no such task or nothing changed."""
        async with self._lock:
            index = next((index for index, task in enumerate(self._tasks) if task["id"] == task_id), None)
            if index is None:
                return False
            changed = change(deep_copy(self._tasks[index]))
            if changed is None or changed == self._tasks[index]:
                return False
            await self._write_tasks(validate_tasks([*self._tasks[:index], changed, *self._tasks[index + 1 :]]))
            return True

    async def import_tasks(self, tasks: list[dict[str, Any]], mode: str) -> dict[str, Any]:
        async with self._lock:
            base = [] if mode == "replace" else self._tasks
            combined = deep_copy(base) + [dict(task, id="") for task in tasks]
            validated = validate_tasks(combined)
            await self._write_tasks(validated)
            return self.queue_doc()

    async def _write_tasks(self, tasks: list[dict[str, Any]]) -> None:
        kept = kept_settings(self._tasks, tasks, self._shared_entries())
        if kept:
            # The list's last task of a shared type is going: its params become the entry's own settings (DESIGN 7.4),
            # written before the list, so that they are in one place or the other whatever happens in between.
            merged = merge_config(self._config, {"niuza": {"options": kept}})
            if merged != self._config:
                await asyncio.to_thread(atomic_write_json, self.paths.config_json, merged)
                old, self._config = self._config, merged
                for callback in self.on_config_change:
                    await callback(deep_copy(old), deep_copy(merged))
        self._tasks = tasks
        await asyncio.to_thread(atomic_write_json, self.paths.queue_json, self._queue_doc())


def _check_rev(rev: Any, current: str) -> None:
    if not isinstance(rev, str) or not rev:
        raise ValidationError("rev is required", "rev")
    if rev != current:
        raise ApiError(409, "the document was changed elsewhere; reload and try again", "rev")

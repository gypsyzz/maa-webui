"""config + queue -> maa-cli files (DESIGN section 5)."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from typing import Any

from .settings import Paths
from .util import atomic_write_bytes, atomic_write_json, deep_copy, get_path, has_path, json_equal, remove_path

PROFILE_SECTIONS = ("connection", "instance_options")

# Catalog fields per task type, used to leave out params whose `show_if` is false or whose value `omit` drops.
FieldMap = Mapping[str, list[dict[str, Any]]]


def render_profile(config: dict[str, Any], user_resource: bool = False) -> dict[str, Any]:
    """profiles/default.json: connection and instance_options copied over without empty strings and nulls; static_options is CPU or GPU OCR, never both.
    `user_resource`: maa-cli also loads `<config dir>/resource` (the 合成数量 page readings, DESIGN 7.1), for that run only."""
    profile: dict[str, Any] = {}
    for section in PROFILE_SECTIONS:
        values = {key: deep_copy(value) for key, value in config[section].items() if value is not None and value != ""}
        if values:
            profile[section] = values
    gpu = config["static_options"]["gpu_ocr"]
    profile["static_options"] = {"cpu_ocr": True} if gpu is None else {"gpu_ocr": gpu}
    if user_resource:
        profile["resource"] = {"user_resource": True}
    return profile


def condition_true(cond: Any, params: dict[str, Any], fields: Mapping[str, dict[str, Any]]) -> bool:
    """Evaluate a `show_if` condition (DESIGN 6.1) against params; an absent key takes its field's `default`."""
    if not isinstance(cond, dict):
        return True
    if "all" in cond:
        return all(condition_true(sub, params, fields) for sub in cond["all"] or [])
    if "any" in cond:
        return any(condition_true(sub, params, fields) for sub in cond["any"] or [])
    key = cond.get("key")
    if not isinstance(key, str):
        return True
    if has_path(params, key):
        value = get_path(params, key)
    else:
        value = deep_copy(fields[key].get("default")) if key in fields else None
    if "eq" in cond:
        return json_equal(value, cond["eq"])
    if "ne" in cond:
        return not json_equal(value, cond["ne"])
    if "in" in cond and isinstance(cond["in"], list):
        return any(json_equal(value, option) for option in cond["in"])
    return True


def is_omitted(field: dict[str, Any], value: Any) -> bool:
    """Whether the form drops `value` on save instead of storing it (`omit`, DESIGN 6.1). Mirrors isOmitted in static/js/schema.js."""
    omit = field.get("omit", "never")
    if omit == "empty":
        return value is None or value == "" or value == []
    if omit == "default":
        return json_equal(value, field.get("default"))
    return False


def sent_params(params: dict[str, Any], fields: list[dict[str, Any]]) -> dict[str, Any]:
    """Params without the ones whose catalog field is hidden by `show_if` and without values the form would drop (`omit`). Conditions and values are read from the unpruned params."""
    by_key = {item["key"]: item for item in fields}
    result = deep_copy(params)
    for item in fields:
        key = item["key"]
        hidden = "show_if" in item and not condition_true(item["show_if"], params, by_key)
        if hidden or (has_path(params, key) and is_omitted(item, get_path(params, key))):
            remove_path(result, key)
    return result


def task_entry(task: dict[str, Any], fields: FieldMap | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"type": task["type"]}
    if task.get("name"):
        entry["name"] = task["name"]
    params = task.get("params") or {}
    type_fields = fields.get(task["type"]) if fields else None
    entry["params"] = sent_params(params, type_fields) if type_fields else deep_copy(params)
    return entry


def startup_entry() -> dict[str, Any]:
    return {"type": "StartUp", "params": {"start_game_enabled": True}}


def starts_game(task: dict[str, Any] | None) -> bool:
    """A stored StartUp task that launches the game client."""
    return task is not None and task["type"] == "StartUp" and (task.get("params") or {}).get("start_game_enabled") is True


def render_queue(config: dict[str, Any], tasks: list[dict[str, Any]], fields: FieldMap | None = None, restart_game: bool = False) -> dict[str, Any]:
    """tasks/run.json for a queue run: the enabled ones of `tasks` (the caller passes those scheduled for the game day) in order, plus CloseDown for `post_action: exit_game`. `weekdays` is never sent.
    `restart_game` (a timed start with `timers.force`): CloseDown first, then StartUp with the client launched unless the first task already is one."""
    enabled = [task for task in tasks if task.get("enabled")]
    entries = [task_entry(task, fields) for task in enabled]
    if config["post_action"] == "exit_game" and not (entries and entries[-1]["type"] == "CloseDown"):
        entries.append({"type": "CloseDown", "params": {}})
    if restart_game:
        lead = [{"type": "CloseDown", "params": {}}]
        if not starts_game(enabled[0] if enabled else None):
            lead.append(startup_entry())
        entries = lead + entries
    return {"client_type": config["client_type"], "tasks": entries}


def render_single(config: dict[str, Any], entry: dict[str, Any], startup_first: bool, fields: FieldMap | None = None) -> dict[str, Any]:
    """tasks/run.json for a one-off run of one task (queue task or 牛杂), optionally with StartUp in front."""
    entries = [startup_entry()] if startup_first else []
    entries.append(task_entry(entry, fields))
    return {"client_type": config["client_type"], "tasks": entries}


def write_run_files(paths: Paths, profile: dict[str, Any], run: dict[str, Any], synthesis_tasks: bytes | None = None) -> None:
    """The profile and task file of a run; `synthesis_tasks` (DESIGN 7.1) is written into maa-cli's user resource for
    that run and removed for every other one."""
    paths.maa_state_dir.mkdir(parents=True, exist_ok=True)
    if synthesis_tasks is not None:
        atomic_write_bytes(paths.synthesis_task_file, synthesis_tasks)
    else:
        with contextlib.suppress(FileNotFoundError):
            paths.synthesis_task_file.unlink()
        for directory in (paths.synthesis_task_file.parent, paths.user_resource_dir):
            with contextlib.suppress(OSError):
                directory.rmdir()  # only when empty
    atomic_write_json(paths.profile_json, profile)
    atomic_write_json(paths.run_json, run)


def run_argv(maa: str) -> list[str]:
    return [maa, "run", "run", "-p", "default", "--batch"]

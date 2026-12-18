"""config + queue -> maa-cli files (DESIGN section 5)."""

from __future__ import annotations

import contextlib
from collections.abc import Mapping
from typing import Any

from . import baseplan, stock
from .settings import Paths
from .util import atomic_write_bytes, atomic_write_json, deep_copy, get_path, has_path, json_equal, remove_path, set_path

PROFILE_SECTIONS = ("connection", "instance_options")

# Catalog fields per task type, used to leave out params whose `show_if` is false or whose value `omit` drops.
FieldMap = Mapping[str, list[dict[str, Any]]]


def render_profile(config: dict[str, Any], user_resource: bool = False, address: str | None = None) -> dict[str, Any]:
    """profiles/default.json: connection and instance_options copied over without empty strings and nulls; static_options is CPU or GPU OCR, never both.
    `user_resource`: maa-cli also loads `<config dir>/resource` (the web UI's task files, DESIGN 5), for that run only.
    Preset Waydroid (DESIGN 9.5): maa-cli gets a plain adb device, preset ADB with `address` (the one in the settings, or
    the one the web UI found when that is empty) and the connection config `Waydroid` unless one is set, so maa-cli neither starts nor stops Waydroid."""
    profile: dict[str, Any] = {}
    for section in PROFILE_SECTIONS:
        values = {key: deep_copy(value) for key, value in config[section].items() if value is not None and value != ""}
        if values:
            profile[section] = values
    if config["connection"]["preset"] == "Waydroid":
        connection = profile.setdefault("connection", {})
        connection.update(preset="ADB", config=config["connection"]["config"] or "Waydroid")
        if address:
            connection["address"] = address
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


def derived_value(field: dict[str, Any], source: Any) -> list[Any]:
    """`from` (DESIGN 6.1): the values of the source field that are among this field's options, in option order.
    Mirrors derivedValue in static/js/schema.js."""
    chosen = source if isinstance(source, list) else []
    return [deep_copy(option["value"]) for option in field.get("options") or [] if any(json_equal(item, option["value"]) for item in chosen)]


def with_derived(params: dict[str, Any], fields: list[dict[str, Any]]) -> dict[str, Any]:
    """Params with every field that has `from` set from its source (the stored value, else the source's default),
    whatever is stored, so a task saved or imported with another value is sent by the rule too."""
    by_key = {item["key"]: item for item in fields}
    result = params
    for item in fields:
        source = by_key.get(item["from"]) if isinstance(item.get("from"), str) else None
        if source is None or source is item:
            continue
        value = get_path(params, source["key"]) if has_path(params, source["key"]) else source.get("default")
        if result is params:
            result = deep_copy(params)
        set_path(result, item["key"], derived_value(item, value))
    return result


def sent_params(params: dict[str, Any], fields: list[dict[str, Any]]) -> dict[str, Any]:
    """Params with the fields derived by `from`, without the ones whose catalog field is hidden by `show_if` and without
    values the form would drop (`omit`). Conditions and values are read from the unpruned params."""
    params = with_derived(params, fields)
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


CUSTOM = "Custom"


def nothing_to_do(task: dict[str, Any]) -> str | None:
    """Why a task of the list would run nothing (section 5): a 自定任务 without a task name (the old form allowed an
    empty list); None for every other task."""
    if task.get("type") != CUSTOM:
        return None
    params = task.get("params") if isinstance(task.get("params"), dict) else {}
    names = params.get("task_names")
    if names is None or (isinstance(names, list) and not any(isinstance(name, str) and name.strip() for name in names)):
        return "no task name"
    return None


def task_name(task: dict[str, Any]) -> str:
    return task.get("name") or task["type"]


def left_out_note(task: dict[str, Any]) -> str | None:
    """The note of a task the renderer leaves out because it runs nothing, None for the others."""
    why = nothing_to_do(task)
    return None if why is None else f"{task_name(task)}: {why}, nothing to run; left out of this run"


def _entries(tasks: list[dict[str, Any]], fields: FieldMap | None, runs: list[stock.StockRun] | None, notes: list[str] | None, infrast: list[tuple[str, dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
    """The maa-cli tasks of `tasks`, a 库存合成 task as its two (DESIGN 7.2), or none with a note when no box can be used.
    A 自定任务 without a task name is left out with a note. `runs` gets, for each 库存合成 task rendered, which Custom run
    of the plugin's entry task is its own. `infrast` gets, for each Infrast task rendered, in order, its id and the params
    sent (the next base plan, 9.6)."""
    entries: list[dict[str, Any]] = []
    ours: list[tuple[int, stock.StockRun]] = []
    for task in tasks:
        empty = left_out_note(task)
        if empty is not None:
            if notes is not None:
                notes.append(empty)
            continue
        if task["type"] != stock.TASK_TYPE:
            entries.append(task_entry(task, fields))
            if infrast is not None and task["type"] == baseplan.TASK_TYPE:
                infrast.append((task.get("id", ""), entries[-1]["params"]))
            continue
        name = stock.task_name(task)
        groups, problems = stock.selection(task.get("params"))
        for problem in problems:
            if notes is not None:
                notes.append(f"库存合成 ({name}): {problem}")
        if not groups:
            if notes is not None:
                notes.append(f"库存合成 ({name}): no box with a usable target is ticked; left out of this run")
            continue
        entries.extend(stock.render_tasks(task))
        ours.append((len(entries) - 1, stock.StockRun(0, name, groups)))
    for index, run in ours:
        run.number = sum(1 for entry in entries[: index + 1] if stock.counts_as_synthesis(entry))
        if runs is not None:
            runs.append(run)
    return entries


def render_queue(
    config: dict[str, Any], tasks: list[dict[str, Any]], fields: FieldMap | None = None, restart_game: bool = False, runs: list[stock.StockRun] | None = None, notes: list[str] | None = None, device_stops: bool = False, infrast: list[tuple[str, dict[str, Any]]] | None = None
) -> dict[str, Any]:
    """tasks/run.json for a queue run: the enabled ones of `tasks` (the caller passes those scheduled for the game day) in order, plus CloseDown for `post_action: exit_game`. `weekdays` is never sent.
    `post_action: exit_container` adds no CloseDown when the web UI stops the device after the run (`device_stops`: a container or Waydroid), else it acts as exit_game.
    `restart_game` (a timed start with `timers.force`): CloseDown first, as the GUI does. Only a StartUp task in the list starts the game again; none is ever added.
    A 库存合成 task becomes a Depot and a Custom task (`runs`, `notes` and `infrast` as in _entries)."""
    entries = _entries([task for task in tasks if task.get("enabled")], fields, runs, notes, infrast)
    close_game = config["post_action"] == "exit_game" or (config["post_action"] == "exit_container" and not device_stops)
    if close_game and not (entries and entries[-1]["type"] == "CloseDown"):
        entries.append({"type": "CloseDown", "params": {}})
    if restart_game:
        entries.insert(0, {"type": "CloseDown", "params": {}})
    return {"client_type": config["client_type"], "tasks": entries}


def render_single(config: dict[str, Any], entry: dict[str, Any], fields: FieldMap | None = None, runs: list[stock.StockRun] | None = None, notes: list[str] | None = None, infrast: list[tuple[str, dict[str, Any]]] | None = None) -> dict[str, Any]:
    """tasks/run.json for a one-off run of one task (queue task or 牛杂): that task alone (a 库存合成 task as its two)."""
    return {"client_type": config["client_type"], "tasks": _entries([entry], fields, runs, notes, infrast)}


def write_run_files(paths: Paths, profile: dict[str, Any], run: dict[str, Any], synthesis_tasks: bytes | None = None, waits: bytes | None = None, permits: bytes | None = None) -> None:
    """The profile and task file of a run; `synthesis_tasks` (DESIGN 7.1, 7.2), `waits` (5) and `permits` (9.7) are
    written into maa-cli's user resource for that run, and a file a run does not get is removed. The plans of 库存合成
    (7.2) of an earlier run are removed."""
    paths.maa_state_dir.mkdir(parents=True, exist_ok=True)
    stock.clear_plans(paths.stock_plans_dir)
    for target, content in ((paths.synthesis_task_file, synthesis_tasks), (paths.waits_task_file, waits), (paths.permits_task_file, permits)):
        if content is not None:
            atomic_write_bytes(target, content)
        else:
            with contextlib.suppress(FileNotFoundError):
                target.unlink()
    for directory in (paths.synthesis_task_file.parent, paths.user_resource_dir):
        with contextlib.suppress(OSError):
            directory.rmdir()  # only when empty
    atomic_write_json(paths.profile_json, profile)
    atomic_write_json(paths.run_json, run)


def run_argv(maa: str) -> list[str]:
    return [maa, "run", "run", "-p", "default", "--batch"]

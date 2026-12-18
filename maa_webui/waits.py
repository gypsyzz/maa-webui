"""Longer waits for the game's server (DESIGN section 5): the MaaCore steps that send a request without waiting for the
game's own "request under way" band, and the task file that makes MaaCore look longer for the screen after them. It is
generated at the start of a run from the resource installed at that moment, so a MaaCore update that changes a step is
followed by itself, and a step that no longer qualifies is left out.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

log = logging.getLogger("maa_webui.waits")

# Looks for the next screen after a listed tap before MaaCore's own retries take over: one look is MaaCore's task delay
# and a screenshot, about 0.7 s, so about 30 s. The same for every step.
WAIT_LOOKS = 40
# MaaCore steps that tap something which changes the account on the game's server and then only look for the next
# screen (MaaCore v6.23.4: 21 looks, about 14 s, or fewer where its code asks for fewer). Each one's next screens always
# come after a successful tap, so a miss is never the normal way on and the longer wait costs nothing when all is well.
STEPS: tuple[str, ...] = (
    "MiniGame@MaterialSynthesis@Start",  # 开始加工 in the workshop -> 获得物资 (seen up to 3.3 s; twice later than MaaCore's 4 looks)
    "VisitNext",  # 访问下位: the next friend's base, credit points (seen up to 3.0 s)
    "VisitNextOcr",  # the same button, found by its text
    "OperProgress@LevelUpPageConfirm",  # 确定 on the level-up page -> the operator's file
    "OperProgress@EliteUpPageConfirm",  # elite promotion -> its animation's skip button
    "GreenTicket@Store@Purchase",  # buying in the certificate shops -> 获得物资
    "GreenTicket@Store@SecondFloorPurchase",
    "YellowTicket@Store@Purchase",
    "RedTicket@Store@Purchase",
    "SS@Store@Purchase",  # the event shop -> 获得物资, a recruit or costume animation, or the shortage mark
    "RA@Store@Purchase",  # the Reclamation Algorithm shop, the same
    "OrundumActivitiesConfirm",  # daily rewards (领取奖励): the orundum draw -> 获得物资
    "MiningActivityConfirm",  # the mining event's reward -> 获得物资
    "SpecialAccessActivitiesConfirm",  # the anniversary gift -> 获得物资
    "SignInEventClaim",  # a sign-in card -> 获得物资, a costume page or the popup
)
NAME_PREFIX = "MaaWebuiWait-"
# Clients whose tasks are the base resource's; the others add their own global/<client>/resource (as maa-cli does).
BASE_CLIENTS = ("Official", "Bilibili")
TAPS = ("ClickSelf", "ClickRect")
# MaaCore's own waits for the band ("正在提交" and the black loading triangle); a step with one needs nothing.
BANDS = ("LoadingText", "LoadingIcon")
# A task name as it stands in a list. Anything else is an expression (#self, A#next, A*3, A+B, ...), which is not
# resolved here and could mean something else in the wait's own tasks (#self, #back).
PLAIN_NAME = re.compile(r"^[^\s,(){}#*+^]+$")
MAX_DEPTH = 64


def client_layers(dirs: list[Path], client_type: str) -> list[Path]:
    """The client's own task layers (`global/<client>/resource` of each resource folder); none for Official and Bilibili.
    maa-cli loads them after the user resource, so they win over the web UI's file."""
    return [] if client_type in BASE_CLIENTS else [directory / "global" / client_type / "resource" for directory in dirs]


def read_layer(layer: Path) -> dict[str, Any]:
    """The tasks of one resource folder as MaaCore reads them: every .json under `tasks/`, else `tasks.json`. Raises
    OSError or ValueError for a file MaaCore could not load either."""
    folder = layer / "tasks"
    if folder.is_dir():
        files = sorted(path for path in folder.rglob("*.json") if path.is_file())
    elif (layer / "tasks.json").is_file():
        files = [layer / "tasks.json"]
    else:
        return {}
    found: dict[str, Any] = {}
    for path in files:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(doc, dict) or not all(isinstance(task, dict) for task in doc.values()):
            raise ValueError(f"{path}: not an object of tasks")
        found.update(doc)
    return found


def merge(tasks: dict[str, dict[str, Any]], layer: dict[str, Any]) -> None:
    """A later layer over the earlier ones, as MaaCore's TaskData::lazy_parse does it: a task with `baseTask` replaces the
    earlier one (`#none` drops the key), any other replaces only the fields it names."""
    for name, task in layer.items():
        if "baseTask" in task:
            tasks[name] = {key: value for key, value in task.items() if (key, value) != ("baseTask", "#none")}
        else:
            tasks[name] = {**tasks.get(name, {}), **task}


def base_of(tasks: dict[str, dict[str, Any]], name: str) -> tuple[str, str] | None:
    """The task a task inherits from and the prefix it adds (TaskData::generate_raw_task_and_base): its `baseTask`, else
    for `A@B` the first part after an `@` that is a task of its own (the prefix is what stands before). None: neither."""
    task = tasks.get(name)
    if task is not None and isinstance(task.get("baseTask"), str):
        return task["baseTask"], ""
    at = name.find("@")
    while at >= 0:
        if name[at + 1 :] in tasks:
            return name[at + 1 :], name[:at]
        at = name.find("@", at + 1)
    return None


def with_prefix(names: list[str], prefix: str) -> list[str]:
    """TaskData::append_prefix: `prefix@name`, except for names that already have the prefix as one of their parts."""
    prefix = prefix.removesuffix("@")
    if not prefix:
        return list(names)
    result = []
    for name in names:
        if prefix in name.split("@")[:-1]:
            result.append(name)
        elif not name or name.startswith("#"):
            result.append(prefix + name)
        else:
            result.append(f"{prefix}@{name}")
    return result


def task_list(tasks: dict[str, dict[str, Any]], name: str, key: str, depth: int = 0) -> list[str]:
    """A list field (`next`, `onErrorNext`) as MaaCore gives it to the task before expressions are resolved: its own, else
    its base's with the prefix added."""
    if depth > MAX_DEPTH:
        raise ValueError(f"{name}: its base tasks go round in a circle")
    task = tasks.get(name)
    if task is not None and key in task:
        value = task[key]
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError(f"{name}: {key} is not a list of task names")
        return list(value)
    base = base_of(tasks, name)
    return [] if base is None else with_prefix(task_list(tasks, base[0], key, depth + 1), base[1])


def field(tasks: dict[str, dict[str, Any]], name: str, key: str, default: Any) -> Any:
    """Any other field: its own, else its base's, else MaaCore's default."""
    for _ in range(MAX_DEPTH):
        task = tasks.get(name)
        if task is not None and key in task:
            return task[key]
        base = base_of(tasks, name)
        if base is None:
            return default
        name = base[0]
    raise ValueError(f"{name}: its base tasks go round in a circle")


def waits_for_band(tasks: dict[str, dict[str, Any]], name: str) -> bool:
    """Whether a task is, or derives from, MaaCore's wait for the band (`X@LoadingText`, the base's `...ButtonWait`)."""
    for _ in range(MAX_DEPTH):
        if name in BANDS:
            return True
        base = base_of(tasks, name)
        if base is None:
            return False
        name = base[0]
    return False


def problem(tasks: dict[str, dict[str, Any]], late: dict[str, set[str]], step: str, names: tuple[str, ...]) -> str | None:
    """Why a step gets no longer wait, None when it qualifies. `late`: the fields of the tasks that maa-cli loads after
    the web UI's file."""
    if step not in tasks:
        return "not in the resource"
    if late.get(step, set()) & {"next", "baseTask"}:
        return "the client's own resource sets its next, and maa-cli loads that after the web UI's file"
    if field(tasks, step, "action", "DoNothing") not in TAPS:
        return "it no longer taps"
    nexts = task_list(tasks, step, "next")
    if not nexts:
        return "no next screen to look for"
    for name in nexts:
        if not PLAIN_NAME.match(name):
            return f"{name} in its next is an expression"
        if name not in tasks and base_of(tasks, name) is None:
            return f"{name} in its next is not a task"
        if field(tasks, name, "algorithm", "MatchTemplate") == "JustReturn":
            return f"{name} in its next is no recognition (JustReturn)"
        if field(tasks, name, "action", "DoNothing") == "Stop":
            return f"{name} in its next stops the chain"
        if waits_for_band(tasks, name):
            return f"it waits for the game's band itself ({name})"
    for name in task_list(tasks, step, "onErrorNext"):
        if not PLAIN_NAME.match(name):
            return f"{name} in its onErrorNext is an expression"
    if any(name in tasks for name in names):
        return f"{' or '.join(names)} is a task of the resource already"
    return None


def generate(tasks: dict[str, dict[str, Any]], late: dict[str, set[str]] | None = None, steps: tuple[str, ...] = STEPS, looks: int = WAIT_LOOKS) -> dict[str, dict[str, Any]]:
    """The overrides and wait tasks for the steps that qualify. A step's `next` becomes its own next tasks plus a first
    look that sets the loop's count back (MaaCore counts a task's runs per ProcessTask, and one ProcessTask can tap a step
    many times: every friend of a visit, every purchase), then up to `looks - 1` more looks; each look takes the step's
    own next screens first, so the wait ends as soon as one shows, and after the last one MaaCore's own retries decide.
    The step's `onErrorNext` goes along, because MaaCore takes it from the task that ran last."""
    late = late or {}
    generated: dict[str, dict[str, Any]] = {}
    for step in steps:
        first = NAME_PREFIX + step.replace("@", "-")
        loop = f"{first}-Loop"
        try:
            reason = problem(tasks, late, step, (first, loop)) or (f"{first} is generated twice" if first in generated else None)
        except ValueError as exc:
            reason = str(exc)
        if reason is not None:
            log.debug("no longer wait after %s: %s", step, reason)
            continue
        nexts = task_list(tasks, step, "next")
        errors = task_list(tasks, step, "onErrorNext")
        generated[step] = {"next": [*nexts, first]}
        generated[first] = {"algorithm": "JustReturn", "reduceOtherTimes": [f"{loop}*{looks - 1}"], "next": [*nexts, loop]}
        generated[loop] = {"algorithm": "JustReturn", "maxTimes": looks - 1, "next": [*nexts, loop], "exceededNext": nexts}
        if errors:
            generated[first]["onErrorNext"] = generated[loop]["onErrorNext"] = errors
    return generated


def load(dirs: list[Path], client_type: str) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
    """The tasks as MaaCore has them for the client type, from the resource folders (the installed one and its hot
    update, in maa-cli's order) and the client's own, and the fields of each task that the client's own folders set
    (`late`: maa-cli loads those after the user resource). Raises OSError or ValueError for a file MaaCore could not load."""
    tasks: dict[str, dict[str, Any]] = {}
    late: dict[str, set[str]] = {}
    for layer in dirs:
        merge(tasks, read_layer(layer))
    for layer in client_layers(dirs, client_type):
        own = read_layer(layer)
        merge(tasks, own)
        for name, task in own.items():
            late.setdefault(name, set()).update(task)
    return tasks, late


def encode(generated: dict[str, dict[str, Any]]) -> bytes | None:
    return json.dumps(generated, ensure_ascii=False, indent=1).encode("utf-8") if generated else None


def task_file(dirs: list[Path], client_type: str) -> bytes | None:
    """The task file for maa-cli's user resource; None when no step qualifies or a task file cannot be read, so the run
    starts without it."""
    try:
        tasks, late = load(dirs, client_type)
    except (OSError, ValueError) as exc:
        log.warning("cannot read the resource's tasks, so runs do not wait longer for the game's server: %s", exc)
        return None
    return encode(generate(tasks, late))

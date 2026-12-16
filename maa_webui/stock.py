"""库存合成 (StockCraft, DESIGN 7.2): a task type of the web UI that maa-cli does not have. Each run scans the depot
(maa-cli's Depot task), then the preloaded hook (native/stock_craft.c) crafts every item of the ticked groups up to its
target in MaaCore's material synthesis plugin, which a Custom task starts, and makes dual chips in a factory
(native/dual_chip.c). This module checks the params, renders the two maa-cli tasks, expands the groups into items,
writes the plan the hook asks for and the per-item tasks it needs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .util import atomic_write_bytes, is_int

log = logging.getLogger("maa_webui.stock")

TASK_TYPE = "StockCraft"
LABEL = "库存合成"
ENTRY = "MiniGame@MaterialSynthesis@Begin"
DEPOT_SUFFIX = " (仓库识别)"
PLANS_ENV = "MAA_WEBUI_STOCK_PLANS"
RUNS_ENV = "MAA_WEBUI_STOCK_RUNS"
PLAN_HEADER = "maa-webui stock plan 1"
TARGET_RANGE = (1, 9999)
# Seconds the backend waits for a depot scan of this run when the hook asks for a plan (output may lag).
SCAN_WAIT = 5.0
# The hook's plan request (its log line, without maa-cli's prefix).
REQUEST_RE = re.compile(r"^stock crafting: asking for plan ([0-9]{1,3})$")
_ELITE_RE = re.compile(r"^3[01][0-9]{3}$")

# The boxes in their crafting order: key, its target's key, label for the log, the target's default (the form's, in
# catalog/tasks/StockCraft.json). Gold first, since gold uses up purple; 卷3 before 卷2 for the same reason; the dual
# chips last, in a factory, after the workshop.
GROUPS: tuple[tuple[str, str, str, int], ...] = (
    ("gold", "gold_target", "全部金色", 10),
    ("purple", "purple_target", "全部紫色", 10),
    ("skill3", "skill3_target", "技巧概要·卷3", 10),
    ("skill2", "skill2_target", "技巧概要·卷2", 10),
    ("dual_chip", "dual_chip_target", "双芯片", 4),
)
SKILL_ITEMS = {"skill3": "3303", "skill2": "3302"}
# The eight dual chips in the order of the factory's list (先锋, 近卫, 重装, 狙击, 术师, 医疗, 辅助, 特种): each from two of
# its class's 芯片组 and one 芯片助剂 (32001), as item_index.json's formula says.
DUAL_CHIPS = ("3213", "3223", "3233", "3243", "3253", "3263", "3273", "3283")
# The two name columns of the workshop's list, where a row's icon is wholly on screen (a name's top from y 80 to about
# 560; a row is 180 px high, its icon 140 px).
NAME_ROI = [420, 80, 680, 500]
# From the matched name to its icon, which the row's tap opens: the icon is left of the name and below it.
NAME_TO_ICON = [-116, 58, 30, 30]

ItemTable = Mapping[str, Mapping[str, Any]]


def task_name(task: Mapping[str, Any]) -> str:
    return task.get("name") or LABEL


def selection(params: Any) -> tuple[list[tuple[str, int]], list[str]]:
    """The ticked boxes with their targets, in crafting order, and a note for every box that cannot be used. Strict: a
    box counts only when it is `true`, and a ticked box needs a whole number target from 1 to 9999; nothing is
    guessed. A target that is not stored at all is the form's default, which the form shows (a task saved before its
    box existed)."""
    groups: list[tuple[str, int]] = []
    notes: list[str] = []
    params = params if isinstance(params, dict) else {}
    low, high = TARGET_RANGE
    for key, target_key, label, default in GROUPS:
        ticked = params.get(key, False)
        if not isinstance(ticked, bool):
            notes.append(f"{label}: {key} is not true or false; left out")
            continue
        if not ticked:
            continue
        target = params.get(target_key, default)
        if not (is_int(target) and low <= target <= high):
            notes.append(f"{label}: the target ({target_key}) is not a whole number from {low} to {high}; left out")
            continue
        groups.append((key, target))
    return groups, notes


def selection_error(params: Any) -> tuple[str, str] | None:
    """Why a single run of the task cannot start (message, field), or None."""
    groups, notes = selection(params)
    if groups:
        return None
    if notes:
        params = params if isinstance(params, dict) else {}
        for key, target_key, _, _ in GROUPS:
            if params.get(key) is True:
                return notes[0], f"params.{target_key}"
        return notes[0], "params.gold"
    return "no box is ticked: tick 全部金色, 全部紫色, a 技巧概要 box or 双芯片", "params.gold"


def render_tasks(task: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The two maa-cli tasks of one 库存合成 task: a depot scan, then the plugin the hook takes over."""
    name = task_name(task)
    return [
        {"type": "Depot", "name": f"{name}{DEPOT_SUFFIX}", "params": {}},
        {"type": "Custom", "name": name, "params": {"task_names": [ENTRY]}},
    ]


def counts_as_synthesis(entry: Mapping[str, Any]) -> bool:
    """A rendered task that runs the plugin through its entry task: verify answers true once for it."""
    params = entry.get("params")
    names = params.get("task_names") if isinstance(params, dict) else None
    return entry.get("type") == "Custom" and isinstance(names, list) and ENTRY in names


def kind_of(item: str, row: Mapping[str, Any]) -> str:
    if item in SKILL_ITEMS.values():
        return "skill"
    if item in DUAL_CHIPS and row.get("formula"):
        return "dualchip"
    if _ELITE_RE.match(item) and row.get("formula"):
        if row.get("rarity") == 4:
            return "gold"
        if row.get("rarity") == 3:
            return "purple"
    return "other"


def group_items(group: str, table: ItemTable) -> list[str]:
    """The items of a box in the order of the game's list (descending ids): all gold or all purple items with a recipe in
    the workshop (ids 30xxx and 31xxx; no chips, which MaaCore's plugin does not recognise), or one skill summary."""
    if group in SKILL_ITEMS:
        item = SKILL_ITEMS[group]
        return [item] if table.get(item, {}).get("formula") else []
    if group == "dual_chip":
        return [item for item in DUAL_CHIPS if table.get(item, {}).get("formula")]
    rarity = 4 if group == "gold" else 3
    items = [item for item, row in table.items() if _ELITE_RE.match(item) and row.get("formula") and row.get("rarity") == rarity]
    # Descending ids are the order of the game's list (gold 30165 ... 30115; purple 31114 ... 31014, 30104 ... 30014).
    # The list reopens where it was left, so in this order the search only goes down.
    return sorted(items, key=int, reverse=True)


def wants(groups: list[tuple[str, int]], table: ItemTable) -> list[tuple[str, int]]:
    """Items to craft with their targets, in crafting order: the boxes' order, each in the game's order. That order
    puts every product before what it consumes (gold uses purple, 卷3 uses 卷2), which the hook relies on."""
    result: list[tuple[str, int]] = []
    seen: set[str] = set()
    order = [key for key, _, _, _ in GROUPS]
    for group, target in sorted(groups, key=lambda pair: order.index(pair[0])):
        for item in group_items(group, table):
            if item not in seen:
                seen.add(item)
                result.append((item, target))
    return result


def reachable(items: list[str], table: ItemTable) -> list[str]:
    """The items and every item their recipes reach, each once, the items first."""
    order: list[str] = []
    seen: set[str] = set()
    queue = list(items)
    while queue:
        item = queue.pop(0)
        if item in seen or item not in table:
            continue
        seen.add(item)
        order.append(item)
        queue.extend(sorted(table[item].get("formula") or {}))
    return order


def _plan_name(name: str) -> str:
    """A name for the plan's item line: no control characters, at most 63 bytes of UTF-8."""
    clean = "".join(char for char in name if char >= " " and char != "\x7f").strip() or "?"
    while len(clean.encode("utf-8")) > 63:
        clean = clean[:-1]
    return clean


def plan_text(planned: list[tuple[str, int]], table: ItemTable, stock: Mapping[str, int]) -> str:
    """The plan file (format in native/stock_craft.c): every item the wants reach, with its stock (0 when the scan did not
    list it), their recipes, then the wants in crafting order."""
    items = reachable([item for item, _ in planned], table)
    lines = [PLAN_HEADER]
    for item in items:
        count = stock.get(item, 0)
        lines.append(f"item {item} {count if is_int(count) and count >= 0 else 0} {kind_of(item, table[item])} {_plan_name(str(table[item]['name']))}")
    for item in items:
        formula = table[item].get("formula") or {}
        if formula:
            lines.append(f"recipe {item} " + " ".join(f"{ingredient}:{amount}" for ingredient, amount in formula.items() if ingredient in table))
    lines.extend(f"want {item} {target}" for item, target in planned if item in table)
    lines.append("end")
    return "\n".join(lines) + "\n"


def none_text() -> str:
    return f"{PLAN_HEADER}\nnone\nend\n"


def below_line(name: str, planned: list[tuple[str, int]], table: ItemTable, stock: Mapping[str, int]) -> str:
    """The readable line the backend logs with a plan: how many items are below their target, and which."""
    below = [(item, stock.get(item, 0), target) for item, target in planned if stock.get(item, 0) < target]
    if not below:
        return f"stock crafting ({name}): all {len(planned)} items are at or above their target"
    shown = ", ".join(f"{table[item]['name']} {count}/{target}" for item, count, target in below)
    return f"stock crafting ({name}): {len(below)} of {len(planned)} items below their target: {shown}"


def _name_pattern(name: str) -> list[list[str]]:
    """OCR replacements that bring the usual misreadings of a name back to it before the full match: a middle dot read
    as something else or not at all, and O for 0 or a long dash for - in ASCII names."""
    replace: list[list[str]] = []
    if "·" in name:
        left, _, right = name.partition("·")
        replace.append([f"{re.escape(left)}.{{0,2}}{re.escape(right)}", name])
    elif re.search(r"[0-9-]", name):
        pattern = "".join("[0Oo]" if char == "0" else "[-—–~]" if char == "-" else re.escape(char) for char in name)
        if pattern != re.escape(name):
            replace.append([pattern, name])
    return replace


def navigation_tasks(planned: list[tuple[str, int]], table: ItemTable) -> dict[str, Any]:
    """The per-item tasks the hook taps a list row with (MaaWebuiStockFind<id>): the item's name as the client shows it,
    matched in full in the two name columns where a row's icon is wholly on screen; the tap goes to the icon."""
    tasks: dict[str, Any] = {}
    for item, _ in planned:
        if kind_of(item, table[item]) == "dualchip":
            continue  # made in a factory, by MaaCore's own tasks
        name = str(table[item]["name"])
        task: dict[str, Any] = {
            "doc": f"库存合成: the row of {item} in the workshop's list",
            "algorithm": "OcrDetect",
            "text": [name],
            "fullMatch": True,
            "roi": NAME_ROI,
            "action": "ClickSelf",
            "rectMove": NAME_TO_ICON,
            "postDelay": 2500,
            "next": [],
        }
        replace = _name_pattern(name)
        if replace:
            task["ocrReplace"] = replace
        tasks[f"MaaWebuiStockFind{item}"] = task
    return tasks


@dataclass
class StockRun:
    """One 库存合成 task in a run: which counted plugin run is its own, and what it wants."""

    number: int
    name: str
    groups: list[tuple[str, int]]


@dataclass
class Handshake:
    """Answers the hook's plan requests during one run (DESIGN 7.2). The stock must come from a depot scan completed in
    this run after the previous request (`scans` counts completed scans); without one the answer is `none`."""

    directory: Path
    runs: dict[int, StockRun]
    table: Callable[[], ItemTable]
    scans: Callable[[], int]
    stock: Callable[[], dict[str, int]]
    log: Callable[[str, str], Any]
    scan_wait: float = SCAN_WAIT
    seen: int = 0
    tasks: set[asyncio.Task[None]] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.seen = self.scans()

    def line(self, text: str, message: str) -> None:
        """An output line of maa (runner.on_child_line)."""
        match = REQUEST_RE.match(message)
        if match:
            task = asyncio.ensure_future(self.answer(int(match.group(1))))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def answer(self, number: int) -> None:
        run = self.runs.get(number)
        text = none_text()
        try:
            if run is None:
                self.log(f"stock crafting: the hook asked for plan {number}, which no 库存合成 task of this run has; nothing is crafted there", "warn")
            else:
                text = await self._plan(run)
        except Exception as exc:  # never leave the hook without an answer
            log.exception("stock plan")
            self.log(f"stock crafting ({run.name if run else number}): no plan ({exc}); nothing is crafted", "error")
            text = none_text()
        try:
            await asyncio.to_thread(atomic_write_bytes, self.directory / f"{number}.plan", text.encode("utf-8"))
        except OSError as exc:
            self.log(f"stock crafting: cannot write plan {number}: {exc}", "error")

    async def _plan(self, run: StockRun) -> str:
        deadline = asyncio.get_running_loop().time() + self.scan_wait
        while self.scans() <= self.seen and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.1)
        if self.scans() <= self.seen:
            self.log(f"stock crafting ({run.name}): no depot scan completed in this run before it; nothing is crafted (an older stock is never used)", "warn")
            return none_text()
        self.seen = self.scans()
        table = await asyncio.to_thread(self.table)
        stock = dict(self.stock())
        planned = wants(run.groups, table)
        if not planned:
            self.log(f"stock crafting ({run.name}): the resource lists none of the ticked items; nothing is crafted", "warn")
            return none_text()
        self.log(below_line(run.name, planned, table, stock), "info")
        return plan_text(planned, table, stock)

    async def flush(self) -> None:
        while self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)


def clear_plans(directory: Path) -> None:
    """Before every run: no plan of an earlier run can answer a request."""
    if not directory.is_dir():
        return
    for path in directory.iterdir():
        with contextlib.suppress(OSError):
            if path.is_file() or path.is_symlink():
                path.unlink()


def task_file(base: bytes, planned: list[tuple[str, int]], table: ItemTable) -> bytes:
    """The web UI's task file for a run with 库存合成: native/synthesis_tasks.json plus the per-item tasks."""
    doc = json.loads(base.decode("utf-8"))
    doc.update(navigation_tasks(planned, table))
    return json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8")

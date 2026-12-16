"""Depot stock (DESIGN 9.4): the last completed 仓库识别 (Depot task) of this instance, read from maa's output and kept in
`depot.json`, with the drops of later battles added to it as the GUI does (ToolboxViewModel.UpdateDepotFromDrops) and
the crafts of the material synthesis hook (合成数量, 库存合成) applied with their recipes. It gives the stock numbers of
the stage suggestions (6.4) and the plans of 库存合成 (7.2)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .resource import ResourceIndex
from .util import atomic_write_json, is_int, now_iso, read_json

log = logging.getLogger("maa_webui.depot")

DEPOT_VERSION = 1
# Items the GUI never adds from drops: furniture parts, carbon, EXP (ShouldExcludeItem; ids that are not numbers too).
EXCLUDED_DROPS = frozenset({"3401", "3112", "3113", "3114", "5001"})
# maa-cli prints a Depot callback as `Depot: ` plus pretty JSON over many lines; a block that grows past this is dropped.
MAX_BLOCK_CHARS = 4 << 20
_DROP_RE = re.compile(r"\s*(.+?) × ([0-9]{1,7})\s*(?:,|$)")
# The hook's line for each craft seen through, at any depth (native/synthesis_count.c, start_craft).
_CRAFTED_RE = re.compile(r"^(?:synthesis count|stock crafting): crafted ([0-9]{1,4}) \[([0-9]{1,7})\] ")


def depot_items(details: Any) -> dict[str, int] | None:
    """Item counts of a Depot callback's `details`: `data`, a JSON object or a string holding one (MaaCore v6), else the
    older `arkplanner.object.items` list. None when it has none."""
    if not isinstance(details, dict):
        return None
    data = details.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = None
    items: dict[str, int] = {}
    if isinstance(data, dict):
        items = {key: value for key, value in data.items() if isinstance(key, str) and key and is_int(value) and value >= 0}
    planner = details.get("arkplanner")
    rows = planner.get("object", {}).get("items") if not items and isinstance(planner, dict) and isinstance(planner.get("object"), dict) else None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] and is_int(row.get("have")) and row["have"] >= 0:
            items[row["id"]] = row["have"]
    return items or None


def parse_drops(text: str) -> list[tuple[str, int]]:
    """`<name> × <count>, …` of maa-cli's `Drops:` line, the drops of one battle; `none` or anything that does not parse
    as a whole gives []."""
    text = text.strip()
    drops: list[tuple[str, int]] = []
    pos = 0
    while pos < len(text):
        match = _DROP_RE.match(text, pos)
        if not match:
            return []
        drops.append((match.group(1).strip(), int(match.group(2))))
        pos = match.end()
    return drops


def _valid_doc(doc: Any) -> bool:
    if not isinstance(doc, dict) or type(doc.get("version")) is not int or doc["version"] != DEPOT_VERSION or not isinstance(doc.get("synced_at"), str):
        return False
    items = doc.get("items")
    return isinstance(items, dict) and all(isinstance(key, str) and key and is_int(value) and value >= 0 for key, value in items.items())


class Depot:
    """The stock: read from depot.json at startup, replaced by a completed scan, raised by drops. `line` gets every
    output line of maa from the runner, `run_ended` the end of a run; `on_change` is called after each change."""

    def __init__(self, path: Path, resource: ResourceIndex, client_type: Callable[[], str], on_change: Callable[[], None], warn: Callable[[str], Any]) -> None:
        self.path = path
        self.resource = resource
        self.client_type = client_type
        self.on_change = on_change
        self.warn = warn
        self.items: dict[str, int] = {}
        self.synced_at: str | None = None
        # Completed scans read since the service started: 库存合成 asks whether one came after its last request (7.2).
        self.scans = 0
        self._block: list[str] | None = None
        self._block_chars = 0
        self._write_lock = asyncio.Lock()
        self._writes: set[asyncio.Task[None]] = set()

    # depot.json ----------------------------------------------------------------

    def load(self) -> str | None:
        """Read depot.json; a missing file is no stock, an invalid one too, with a warning to log."""
        self.items, self.synced_at = {}, None
        try:
            doc = read_json(self.path)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            return f"depot.json cannot be read ({exc}); no depot stock until the next Depot scan"
        if not _valid_doc(doc):
            return "depot.json is not valid; no depot stock until the next Depot scan"
        self.items, self.synced_at = dict(doc["items"]), doc["synced_at"]
        return None

    def doc(self) -> dict[str, Any]:
        return {"version": DEPOT_VERSION, "items": dict(self.items), "synced_at": self.synced_at}

    def _changed(self) -> None:
        task = asyncio.ensure_future(self._write())
        self._writes.add(task)
        task.add_done_callback(self._writes.discard)
        self.on_change()

    async def _write(self) -> None:
        # One write at a time, each of the stock as it is when its turn comes, so the last one written is the latest.
        async with self._write_lock:
            try:
                await asyncio.to_thread(atomic_write_json, self.path, self.doc())
            except OSError as exc:
                self.warn(f"cannot write depot.json: {exc}")

    async def flush(self) -> None:
        while self._writes:
            await asyncio.gather(*list(self._writes), return_exceptions=True)

    # maa's output ----------------------------------------------------------------

    def line(self, text: str, message: str) -> None:
        """One line of maa's output: `text` as printed, `message` without maa-cli's `[time LEVEL]` prefix."""
        if self._block is not None:
            # Inside a Depot block: its JSON goes on with indented lines and ends with `}` alone. Another line in
            # between (a message printed meanwhile) is not part of it and is looked at on its own below.
            if text == "}" or text[:1] in (" ", "\t"):
                self._block.append(text)
                self._block_chars += len(text) + 1
                if text == "}":
                    block, self._block = self._block, None
                    self._depot("\n".join(block))
                elif self._block_chars > MAX_BLOCK_CHARS:
                    self._block = None
                return
        if message.startswith("Depot: "):
            rest = message[7:].strip()
            # A new block replaces one that never ended.
            self._block, self._block_chars = (["{"], 2) if rest == "{" else (None, 0)
            if rest.startswith("{") and rest != "{":
                self._depot(rest)
        elif message.startswith("Drops: "):
            self._drops(message[7:])
        elif (crafted := _CRAFTED_RE.match(message)) is not None:
            self._crafted(crafted.group(2), int(crafted.group(1)))

    def run_ended(self) -> None:
        """A block still open when maa has ended was cut off."""
        self._block = None

    def _depot(self, text: str) -> None:
        """A Depot callback (`SubTaskExtraInfo` of the Depot task chain). Only the one that says the scan is done
        replaces the stock; an empty result is a failed scan, after which the GUI keeps the stock it had."""
        try:
            doc = json.loads(text)
        except ValueError:
            return
        if not isinstance(doc, dict) or doc.get("what", "DepotInfo") != "DepotInfo" or doc.get("taskchain", "Depot") != "Depot":
            return
        details = doc.get("details")
        items = depot_items(details) if isinstance(details, dict) and details.get("done") is True else None
        if items:
            self.items, self.synced_at = items, now_iso()
            self.scans += 1
            self._changed()

    def _crafted(self, item: str, units: int) -> None:
        """A craft of the material synthesis hook: the item + units, each ingredient of its recipe (the client type's
        item_index.json, else the base one) - units * its amount, never below 0. Only to a stock that has been scanned."""
        if not self.items or units <= 0:
            return
        try:
            table = self.resource.item_table_sync(self.client_type())
        except Exception:
            log.exception("cannot read the item index")
            return
        self.items[item] = self.items.get(item, 0) + units
        for ingredient, amount in (table.get(item, {}).get("formula") or {}).items():
            self.items[ingredient] = max(0, self.items.get(ingredient, 0) - units * amount)
        self._changed()

    def _drops(self, text: str) -> None:
        """One battle's drops, added to a stock that has been scanned before (without one there is nothing to add to).
        An item the scan did not list starts at the dropped count, as in the GUI. Names are those of the client type's
        item_index.json; an unknown name is skipped."""
        if not self.items:
            return
        drops = parse_drops(text)
        if not drops:
            return
        try:
            _, ids = self.resource.item_index_sync(self.client_type())
        except Exception:
            log.exception("cannot read the item index")
            return
        changed = False
        for name, count in drops:
            item = ids.get(name)
            if item is None or item in EXCLUDED_DROPS or count <= 0:
                continue
            self.items[item] = self.items.get(item, 0) + count
            changed = True
        if changed:
            self._changed()

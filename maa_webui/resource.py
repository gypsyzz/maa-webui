"""Read-only views of the installed MAA resource: task names, version.json, item names, the stages' main drops, the
operators of battle_data.json, and the longer waits and the reading of the recruitment permits generated from its tasks.

Scans are cached and redone only when a file or directory under the scanned trees changes (mtime/size signature).
"""

from __future__ import annotations

import asyncio
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import permits, waits
from .operators import operator_options
from .util import read_json


def _tree_signature(roots: list[Path]) -> tuple[Any, ...]:
    items: list[tuple[str, int, int]] = []
    for root in roots:
        if not root.is_dir():
            items.append((str(root), -1, -1))
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            try:
                stat = os.stat(dirpath)
                items.append((dirpath, stat.st_mtime_ns, 0))
            except OSError:
                continue
            for name in sorted(filenames):
                if name.endswith(".json"):
                    try:
                        stat = os.stat(os.path.join(dirpath, name))
                    except OSError:
                        continue
                    items.append((os.path.join(dirpath, name), stat.st_mtime_ns, stat.st_size))
    return tuple(items)


def _file_signature(paths: list[Path]) -> tuple[Any, ...]:
    items = []
    for path in paths:
        try:
            stat = path.stat()
            items.append((str(path), stat.st_mtime_ns, stat.st_size))
        except OSError:
            items.append((str(path), -1, -1))
    return tuple(items)


def _layers_signature(dirs: list[Path], client_type: str) -> tuple[Any, ...]:
    """The task files of every layer MaaCore loads for the client type (DESIGN 5)."""
    layers = [*dirs, *waits.client_layers(dirs, client_type)]
    return _tree_signature([layer / "tasks" for layer in layers]) + _file_signature([layer / "tasks.json" for layer in layers])


class _Cached:
    def __init__(self) -> None:
        self.signature: tuple[Any, ...] | None = None
        self.value: Any = None
        self.lock = threading.Lock()

    def get(self, signature: Callable[[], tuple[Any, ...]], build: Callable[[], Any]) -> Any:
        with self.lock:
            current = signature()
            if current != self.signature:
                self.value = build()
                self.signature = current
            return self.value


_ITEM_ID_RE = re.compile(r"^[0-9]+$")


def is_item_number(value: Any) -> bool:
    """A numeric item id (`30012`); events also have ids like `act24side_token` that the depot never counts."""
    return isinstance(value, str) and bool(_ITEM_ID_RE.match(value))


def has_task(name: str, names: frozenset[str] | set[str]) -> bool:
    """DESIGN section 7: exact key, or for `A@B@C` without an exact key, the base name `B@C`."""
    if name in names:
        return True
    if name.count("@") >= 2:
        return name.split("@", 1)[1] in names
    return False


class ResourceIndex:
    def __init__(self, dirs: Callable[[], list[Path]]) -> None:
        self._dirs = dirs
        self._tasks = _Cached()
        self._version = _Cached()
        self._items: dict[str, _Cached] = {}
        self._stages = _Cached()
        self._operators = _Cached()
        self._paradox = _Cached()
        self._waits: dict[str, _Cached] = {}
        self._permits: dict[str, _Cached] = {}

    # Task names ------------------------------------------------------------

    def _task_roots(self) -> list[Path]:
        return [directory / "tasks" for directory in self._dirs()]

    def task_names_sync(self) -> frozenset[str]:
        def build() -> frozenset[str]:
            names: set[str] = set()
            for root in self._task_roots():
                if not root.is_dir():
                    continue
                for path in root.rglob("*.json"):
                    try:
                        doc = read_json(path)
                    except (OSError, ValueError):
                        continue
                    if isinstance(doc, dict):
                        names.update(key for key in doc if isinstance(key, str))
            return frozenset(names)

        return self._tasks.get(lambda: _tree_signature(self._task_roots()), build)

    async def task_names(self) -> frozenset[str]:
        return await asyncio.to_thread(self.task_names_sync)

    # version.json --------------------------------------------------------------

    def version_sync(self) -> dict[str, str]:
        files = [directory / "version.json" for directory in self._dirs()]

        def build() -> dict[str, str]:
            best = {"last_updated": "", "activity": ""}
            for path in files:
                try:
                    doc = read_json(path)
                except (OSError, ValueError):
                    continue
                if not isinstance(doc, dict):
                    continue
                last = str(doc.get("last_updated") or "")
                activity = doc.get("activity") if isinstance(doc.get("activity"), dict) else {}
                if last >= best["last_updated"]:
                    best = {"last_updated": last, "activity": str(activity.get("name") or "")}
            return best

        return dict(self._version.get(lambda: _file_signature(files), build))

    async def version(self) -> dict[str, str]:
        return await asyncio.to_thread(self.version_sync)

    # Items and stage drops ----------------------------------------------------------

    def _last_json(self, files: list[Path]) -> Any:
        """The copy MaaCore loads last (the hot-update overlay's when it has one), parsed; None when there is none."""
        for path in reversed(files):
            try:
                return read_json(path)
            except (OSError, ValueError):
                continue
        return None

    def item_index_sync(self, client_type: str) -> tuple[dict[str, str], dict[str, str]]:
        """The item_index.json MaaCore uses for the client type (Official and Bilibili: the base one, others their
        `global/<client>/resource` one), as (id -> name, name -> numeric id). A name of two numeric ids is left out."""
        relative = "item_index.json" if client_type in ("Official", "Bilibili") else f"global/{client_type}/resource/item_index.json"
        files = [directory / relative for directory in self._dirs()]

        def build() -> tuple[dict[str, str], dict[str, str]]:
            doc = self._last_json(files)
            names = {key: str(value["name"]) for key, value in doc.items() if isinstance(value, dict) and isinstance(value.get("name"), str) and value["name"]} if isinstance(doc, dict) else {}
            ids: dict[str, str | None] = {}
            for key, name in names.items():
                if is_item_number(key):
                    ids[name] = key if name not in ids else None
            return names, {name: key for name, key in ids.items() if key}

        return self._items.setdefault(relative, _Cached()).get(lambda: _file_signature(files), build)

    def item_table_sync(self, client_type: str) -> dict[str, dict[str, Any]]:
        """Items with what 库存合成 (DESIGN 7.2) and the depot's crafted lines (9.4) need: id -> {"name", "rarity", "sort",
        "formula"}. Names come from the client type's item_index.json (as item_index_sync), rarity, sortId and formula
        from it too, else from the base one (the hot-update copy first in both). `formula` is {ingredient id: amount},
        empty without one; only numeric ids."""
        relative = "item_index.json" if client_type in ("Official", "Bilibili") else f"global/{client_type}/resource/item_index.json"
        own = [directory / relative for directory in self._dirs()]
        base = [directory / "item_index.json" for directory in self._dirs()]

        def build() -> dict[str, dict[str, Any]]:
            local = self._last_json(own)
            common = self._last_json(base) if relative != "item_index.json" else local
            local = local if isinstance(local, dict) else {}
            common = common if isinstance(common, dict) else {}
            table: dict[str, dict[str, Any]] = {}
            for key in set(local) | set(common):
                if not is_item_number(key):
                    continue
                mine = local.get(key) if isinstance(local.get(key), dict) else {}
                theirs = common.get(key) if isinstance(common.get(key), dict) else {}
                name = mine.get("name") if isinstance(mine.get("name"), str) and mine.get("name") else theirs.get("name")
                if not isinstance(name, str) or not name:
                    continue
                rarity = mine.get("rarity", theirs.get("rarity"))
                sort = mine.get("sortId", theirs.get("sortId"))
                formula = mine.get("formula") if isinstance(mine.get("formula"), dict) else theirs.get("formula")
                ingredients = {item: amount for item, amount in formula.items() if is_item_number(item) and type(amount) is int and amount > 0} if isinstance(formula, dict) else {}
                table[key] = {"name": name, "rarity": rarity if type(rarity) is int else None, "sort": sort if type(sort) is int else None, "formula": ingredients}
            return table

        return self._items.setdefault(f"table:{relative}", _Cached()).get(lambda: _file_signature(own + base), build)

    def main_drops_sync(self) -> dict[str, str]:
        """Stage code -> its one main drop (`NORMAL_DROP`) from the resource's stages.json, for stages with exactly one
        numeric main drop; a code listed more than once (normal and tough) only when every listing agrees."""
        files = [directory / "stages.json" for directory in self._dirs()]

        def build() -> dict[str, str]:
            doc = self._last_json(files)
            found: dict[str, str | None] = {}
            for stage in doc if isinstance(doc, list) else []:
                if not isinstance(stage, dict) or not isinstance(stage.get("code"), str) or not isinstance(stage.get("dropInfos"), list):
                    continue
                normal = [drop.get("itemId") for drop in stage["dropInfos"] if isinstance(drop, dict) and drop.get("dropType") == "NORMAL_DROP"]
                item = normal[0] if len(normal) == 1 and is_item_number(normal[0]) else None
                found[stage["code"]] = item if found.get(stage["code"], item) == item else None
            return {code: item for code, item in found.items() if item}

        return self._stages.get(lambda: _file_signature(files), build)

    # Operators ---------------------------------------------------------------------------------------------------

    def operators_sync(self) -> dict[str, Any]:
        """The 干员培养 operator list (DESIGN 6.5) from battle_data.json, the hot-update copy first."""
        files = [directory / "battle_data.json" for directory in self._dirs()]
        return self._operators.get(lambda: _file_signature(files), lambda: operator_options(self._last_json(files)))

    async def operators(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.operators_sync)

    def paradox_names_sync(self) -> dict[str, dict[str, str]]:
        """Code name -> the operator's names, from battle_data.json's keys `char_<number>_<code name>` (the hot-update
        copy first): which operator a 悖论模拟 作业 is for (DESIGN 7.3)."""
        files = [directory / "battle_data.json" for directory in self._dirs()]

        def build() -> dict[str, dict[str, str]]:
            doc = self._last_json(files)
            chars = doc.get("chars") if isinstance(doc, dict) else None
            names: dict[str, dict[str, str]] = {}
            for key, char in chars.items() if isinstance(chars, dict) else []:
                match = re.fullmatch(r"char_[0-9]+_(.+)", key) if isinstance(key, str) else None
                if match and isinstance(char, dict) and isinstance(char.get("name"), str) and char["name"]:
                    name_en = char.get("name_en")
                    names.setdefault(match.group(1), {"zh": char["name"], "en": name_en if isinstance(name_en, str) and name_en else char["name"]})
            return names

        return self._paradox.get(lambda: _file_signature(files), build)

    # Longer waits ------------------------------------------------------------------------------------------------

    def waits_sync(self, client_type: str) -> bytes | None:
        """The task file of the longer waits for the game's server (DESIGN 5) for the client type, None without one;
        generated again when a task file of the resource changes."""
        dirs = self._dirs()
        return self._waits.setdefault(client_type, _Cached()).get(lambda: _layers_signature(dirs, client_type), lambda: waits.task_file(dirs, client_type))

    def permits_sync(self, client_type: str) -> bytes | None:
        """The task file that reads the recruitment permits (DESIGN 9.7) for the client type, None without one; generated
        again when a task file of the resource changes."""
        dirs = self._dirs()
        return self._permits.setdefault(client_type, _Cached()).get(lambda: _layers_signature(dirs, client_type), lambda: permits.task_file(dirs, client_type))

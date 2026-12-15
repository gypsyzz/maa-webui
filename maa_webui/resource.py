"""Read-only views of the installed MAA resource: task names, stage codes and version.json.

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

from .util import read_json

# Keys of tasks/Stages/*.json that are stage codes ("AD-8", "OF-F3", "AveMujica-3"), not navigation tasks ("AD-Open", "StageOF-F3").
_STAGE_KEY_RE = re.compile(r"^(?!Stage)[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*-[A-Za-z]?\d+$")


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
        self._stages = _Cached()
        self._version = _Cached()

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

    # Stages ------------------------------------------------------------------

    def stages_sync(self) -> list[str]:
        dirs = self._dirs()
        stage_files = [directory / "stages.json" for directory in dirs]
        stage_dirs = [directory / "tasks" / "Stages" for directory in dirs]

        def build() -> list[str]:
            codes: list[str] = []
            seen: set[str] = set()

            def add(code: Any) -> None:
                if isinstance(code, str) and code and code not in seen:
                    seen.add(code)
                    codes.append(code)

            for stage_dir in stage_dirs:
                if not stage_dir.is_dir():
                    continue
                for path in sorted(stage_dir.glob("*.json")):
                    try:
                        doc = read_json(path)
                    except (OSError, ValueError):
                        continue
                    if isinstance(doc, dict):
                        for key in doc:
                            if "@" not in key and _STAGE_KEY_RE.match(key):
                                add(key)
            for path in stage_files:
                try:
                    doc = read_json(path)
                except (OSError, ValueError):
                    continue
                if isinstance(doc, list):
                    for item in doc:
                        if isinstance(item, dict):
                            add(item.get("code"))
            return codes

        return self._stages.get(lambda: _file_signature(stage_files) + _tree_signature(stage_dirs), build)

    async def stages(self) -> list[str]:
        return await asyncio.to_thread(self.stages_sync)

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

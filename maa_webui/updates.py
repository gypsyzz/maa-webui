"""What the installed maa-cli is: versions (`maa version`), known task types (binary scan), and the update commands."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from typing import Any

from . import __version__
from .constants import TASK_TYPES, UPDATE_TARGETS
from .resource import ResourceIndex
from .settings import Settings
from .util import ApiError, run_command

_CLI_RE = re.compile(r"^maa-cli\s+(\S+)", re.MULTILINE)
_CORE_RE = re.compile(r"^MaaCore\s+(\S+)", re.MULTILINE)


def scan_task_types(path: Path) -> list[str]:
    """Task types whose names occur in the binary: a maa-cli build knows a type iff its name is compiled in."""
    data = path.read_bytes()
    return [name for name in TASK_TYPES if name.encode() in data]


class MaaInfo:
    def __init__(self, settings: Settings, resource: ResourceIndex) -> None:
        self.settings = settings
        self.resource = resource
        self._types_key: tuple[str, int, int] | None = None
        self._types: list[str] = list(TASK_TYPES)
        self._versions: dict[str, Any] | None = None
        self._versions_key: tuple[str, int, int] | None = None
        self._versions_time = 0.0
        self._lock = asyncio.Lock()
        self._installation: tuple[Any, ...] | None = None

    def _binary_key(self) -> tuple[Path, tuple[str, int, int]] | None:
        path = self.settings.resolve_maa()
        if path is None:
            return None
        try:
            stat = path.stat()
        except OSError:
            return None
        return path, (str(path), stat.st_mtime_ns, stat.st_size)

    async def cli_types(self) -> tuple[list[str], bool]:
        """(types, binary_found). Without a binary every type is assumed known."""
        found = self._binary_key()
        if found is None:
            return list(TASK_TYPES), False
        path, key = found
        if key != self._types_key:
            try:
                self._types = await asyncio.to_thread(scan_task_types, path)
            except OSError:
                return list(TASK_TYPES), False
            self._types_key = key
        return list(self._types), True

    def invalidate(self) -> None:
        self._versions = None

    def _installation_signature(self) -> tuple[Any, ...]:
        """What an update changes, whichever instance ran it (they share one installation): the maa-cli binary, MaaCore
        (`lib/libMaaCore.so` beside the resource) and every version.json of the resource."""
        files: list[Path] = [self.settings.resource_dir.parent / "lib" / "libMaaCore.so", *(directory / "version.json" for directory in self.settings.resource_dirs())]
        maa = self.settings.resolve_maa()
        if maa is not None:
            files.insert(0, maa)
        stamps: list[Any] = []
        for path in files:
            try:
                stat = path.stat()
                stamps.append((str(path), stat.st_mtime_ns, stat.st_size))
            except OSError:
                stamps.append((str(path), None))
        return tuple(stamps)

    def installation_changed(self) -> bool:
        """For the scheduler's tick (DESIGN 10): whether the installation has changed since the last look, in which case
        the cached versions are dropped. The first look only remembers."""
        signature = self._installation_signature()
        changed = self._installation is not None and signature != self._installation
        self._installation = signature
        if changed:
            self.invalidate()
        return changed

    async def _probe(self) -> dict[str, Any]:
        found = self._binary_key()
        if found is None:
            return {"maa_cli": "", "maa_core": "", "notes": [f"maa-cli not found ({self.settings.maa_bin}); runs cannot start and task types are not checked"]}
        path, _ = found
        result = await run_command([str(path), "version"], self.settings.command_timeout, env=self.settings.child_env())
        output = result.text()
        cli = _CLI_RE.search(output)
        core = _CORE_RE.search(output)
        notes = []
        if result.error:
            notes.append(result.error)
        if not core:
            detail = result.err_text().splitlines()[-1:] or ["no output"]
            notes.append(f"MaaCore version unavailable: {detail[0]}")
        return {"maa_cli": cli.group(1) if cli else "", "maa_core": core.group(1) if core else "", "notes": notes}

    async def versions(self) -> dict[str, Any]:
        async with self._lock:
            found = self._binary_key()
            key = found[1] if found else None
            stale = self._versions is None or key != self._versions_key or time.monotonic() - self._versions_time > self.settings.versions_ttl
            if stale:
                self._versions = await self._probe()
                self._versions_key = key
                self._versions_time = time.monotonic()
            probed = dict(self._versions or {})
        resource = await self.resource.version()
        return {
            "webui": __version__,
            "maa_cli": probed.get("maa_cli", ""),
            "maa_core": probed.get("maa_core", ""),
            "resource": resource,
            "notes": list(probed.get("notes", [])),
        }


def update_argvs(maa: str, target: Any) -> list[list[str]]:
    """The commands of an update target, in the order they run."""
    if target not in UPDATE_TARGETS:
        raise ApiError(400, f"target must be one of {', '.join(UPDATE_TARGETS)}", "target")
    return [[maa, *command] for command in UPDATE_TARGETS[target]]

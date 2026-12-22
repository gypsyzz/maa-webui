"""Small helpers shared by the modules: JSON files, hashing, time, dot paths, subprocesses."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import json
import os
import signal
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


class ApiError(Exception):
    """An error that the HTTP layer turns into `{"error": message, "field": path, "code": code}`; `code` names a cause the page shows in its own way."""

    def __init__(self, status: int, message: str, field: str | None = None, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.field = field
        self.code = code

    def body(self) -> dict[str, Any]:
        body: dict[str, Any] = {"error": self.message}
        if self.field:
            body["field"] = self.field
        if self.code:
            body["code"] = self.code
        return body


class ValidationError(ApiError):
    """A document failed validation; `field` is the dot path of the offending value."""

    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(400, message, field)


async def read_json_body(request: Any) -> dict[str, Any]:
    """The JSON object in a request's body (`{}` when it is empty); 400 for anything else."""
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "request body is not valid JSON") from None
    if not isinstance(body, dict):
        raise ApiError(400, "request body must be a JSON object")
    return body


def exact_fields(body: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """The body when it has exactly `fields`; 400 naming the first unknown or missing one otherwise."""
    for name in body:
        if name not in fields:
            raise ValidationError(f"unknown field {name}", name)
    for name in fields:
        if name not in body:
            raise ValidationError(f"{name} is required", name)
    return body


def switch_body(body: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """A timer switch request (DESIGN 12.4): exactly `fields`, `enabled` true or false. The gateway checks its `slug` itself."""
    exact_fields(body, fields)
    if not isinstance(body["enabled"], bool):
        raise ValidationError("enabled must be true or false", "enabled")
    return body


def now_local() -> datetime:
    return datetime.now().astimezone()


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.isoformat(timespec="seconds")


def now_iso() -> str:
    return iso(now_local()) or ""


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_rev(value: Any) -> str:
    """Content hash used as `rev` for optimistic concurrency."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()[:16]


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write `data` to `path` so that readers see either the old or the new file, never a partial one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def read_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


_MISSING = object()


def get_path(obj: Any, path: str, default: Any = None) -> Any:
    """Read a dot path (`a.b.3`). Every segment is an object key, numeric ones too (`recruitment_time.3` is obj["recruitment_time"]["3"])."""
    current = obj
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return default
        current = current[part]
    return current


def has_path(obj: Any, path: str) -> bool:
    return get_path(obj, path, _MISSING) is not _MISSING


def set_path(obj: dict[str, Any], path: str, value: Any) -> None:
    """Set a dot path, creating intermediate objects (a non-object in the way is replaced)."""
    parts = path.split(".")
    current = obj
    for part in parts[:-1]:
        if not isinstance(current.get(part), dict):
            current[part] = {}
        current = current[part]
    current[parts[-1]] = value


def remove_path(obj: dict[str, Any], path: str) -> bool:
    """Delete a dot path. Parents that this removal leaves empty are deleted too; objects that were already empty stay."""
    parts = path.split(".")
    chain: list[dict[str, Any]] = [obj]
    for part in parts[:-1]:
        child = chain[-1].get(part)
        if not isinstance(child, dict):
            return False
        chain.append(child)
    if parts[-1] not in chain[-1]:
        return False
    del chain[-1][parts[-1]]
    for depth in range(len(chain) - 1, 0, -1):
        if chain[depth]:
            break
        del chain[depth - 1][parts[depth - 1]]
    return True


def json_equal(left: Any, right: Any) -> bool:
    """Equality of JSON values: true/false never equal 1/0, numbers compare by value."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if is_number(left) and is_number(right):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[key], right[key]) for key in left)
    return type(left) is type(right) and left == right


def deep_copy(value: Any) -> Any:
    return copy.deepcopy(value)


@dataclass
class CommandResult:
    returncode: int | None
    stdout: bytes
    stderr: bytes
    timed_out: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out and not self.error

    def text(self) -> str:
        return (self.stdout or b"").decode("utf-8", "replace").strip()

    def err_text(self) -> str:
        return (self.stderr or b"").decode("utf-8", "replace").strip()


async def run_command(argv: list[str], timeout: float, env: dict[str, str] | None = None, cwd: Path | None = None) -> CommandResult:
    """Run a short command without blocking the event loop; kill its process group on timeout."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
    except OSError as exc:
        return CommandResult(None, b"", b"", error=f"cannot run {argv[0]}: {exc.strerror or exc}")
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5)
        return CommandResult(proc.returncode, b"", b"", timed_out=True, error=f"{Path(argv[0]).name} timed out after {timeout:g} s")
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        # Reap it, so no process is left behind (a container wait given up by a stop ends this way).
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(proc.wait(), 2)
        raise
    return CommandResult(proc.returncode, stdout, stderr)

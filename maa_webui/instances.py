"""The instance selector (DESIGN 12.3): the extra instances of this checkout, read from `instances/*/local.env` through
`scripts/common.sh` `load_settings` (so they agree with `scripts/run.sh`), and their run state, asked from their own
`/api/state`. Only names, ports, run state, task label and next timer ever leave this module for the page."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("maa_webui.instances")

# As INSTANCE_NAME_RE in scripts/common.sh (ASCII only).
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
RUN_STATES = ("idle", "starting", "running", "stopping")
OFFLINE: dict[str, Any] = {"state": "offline", "label": "", "next_timer": None}
DEFAULT_HOST = "127.0.0.1"
MAX_LABEL = 200
MAX_BODY = 64 * 1024
# $1 common.sh, $2 the checkout, $3 the instance. local.env may print; only the printf after it is read.
_READ = '. "$1" && load_settings "$2" "$3" >/dev/null && printf "%s\\0%s\\0%s\\0" "${MAA_WEBUI_NAME:-}" "${MAA_WEBUI_HOST:-}" "${MAA_WEBUI_PORT:-}"'


@dataclass(frozen=True)
class Instance:
    name: str
    host: str
    port: int
    main: bool = False


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


class InstanceList:
    """The extra instances, each read once per change of its `local.env` (or of the project's `local.env` or `common.sh`)."""

    def __init__(self, root: Path, common_sh: Path, timeout: float = 5.0) -> None:
        self.root = root
        self.common_sh = common_sh
        self.timeout = timeout
        self._cache: dict[str, tuple[Any, Instance | None]] = {}

    def extras(self) -> list[Instance]:
        """Instances that load, by port, then name. One that does not (bad name, no port, an error in its file) is left out, with a log line."""
        directory = self.root / "instances"
        try:
            names = sorted(path.parent.name for path in directory.glob("*/local.env") if path.is_file())
        except OSError:
            names = []
        shared = (_stamp(self.root / "local.env"), _stamp(self.common_sh))
        found = []
        for name in names:
            if not NAME_RE.fullmatch(name):
                continue
            key = (shared, _stamp(directory / name / "local.env"))
            cached = self._cache.get(name)
            if cached is None or cached[0] != key:
                cached = (key, self._read(name))
                self._cache[name] = cached
            if cached[1] is not None:
                found.append(cached[1])
        for gone in set(self._cache) - set(names):
            del self._cache[gone]
        return sorted(found, key=lambda instance: (instance.port, instance.name))

    def _read(self, name: str) -> Instance | None:
        # The environment a service would start with: nothing of this (main) instance's own settings.
        env = {key: value for key, value in os.environ.items() if not key.startswith("MAA_WEBUI_")}
        try:
            done = subprocess.run(["bash", "-c", _READ, "bash", str(self.common_sh), str(self.root), name], env=env, cwd=self.root, capture_output=True, timeout=self.timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("instance %s left out of the selector: cannot read its settings: %s", name, exc)
            return None
        fields = done.stdout.split(b"\0")
        if done.returncode != 0 or len(fields) != 4:
            reason = done.stderr.decode("utf-8", "replace").strip() or f"exit code {done.returncode}"
            log.warning("instance %s left out of the selector: %s", name, reason)
            return None
        label, host, port_text = (field.decode("utf-8", "replace").strip() for field in fields[:3])
        port = int(port_text) if port_text.isascii() and port_text.isdigit() else 0
        if not 1 <= port <= 65535:
            log.warning("instance %s left out of the selector: MAA_WEBUI_PORT is not a port number", name)
            return None
        return Instance(label or name, host or DEFAULT_HOST, port)


def run_status(doc: Any) -> dict[str, Any]:
    """`{state, label, next_timer}` from an instance's `/api/state` document; anything unexpected counts as offline."""
    run = doc.get("run") if isinstance(doc, dict) else None
    state = run.get("state") if isinstance(run, dict) else None
    if state not in RUN_STATES:
        return dict(OFFLINE)
    label = run.get("label") if state != "idle" else ""
    next_timer = doc.get("next_timer")
    if isinstance(next_timer, str):
        try:
            datetime.fromisoformat(next_timer)
        except ValueError:
            next_timer = None
    else:
        next_timer = None
    return {"state": state, "label": label[:MAX_LABEL] if isinstance(label, str) else "", "next_timer": next_timer}


def state_url(host: str, port: int) -> tuple[str, str]:
    """Where to ask an instance bound to `host` for its state, and the Host value its guard accepts. A wildcard bind is asked on loopback."""
    bare = host.strip().strip("[]")
    if bare in ("", "0.0.0.0"):
        bare = "127.0.0.1"
    elif bare == "::":
        bare = "::1"
    name = f"[{bare}]" if ":" in bare else bare
    return f"http://{name}:{port}/api/state", f"{name}:{port}"


def url_on_port(host_header: str, scheme: str, port: int, path: str) -> str:
    """The same host name the page was opened with, on another port: the links between instances."""
    host = host_header.strip()
    if host.startswith("["):
        name = host[: host.find("]") + 1] if "]" in host else host
    else:
        name = host.rsplit(":", 1)[0] if ":" in host else host
    return f"{scheme}://{name}:{port}{path}"


class StatusBoard:
    """The extra instances' run states, asked in parallel with a short timeout; one result is shared for `ttl` seconds."""

    def __init__(self, timeout: float = 1.5, ttl: float = 2.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.timeout = timeout
        self.ttl = ttl
        self.transport = transport
        self._lock = asyncio.Lock()
        self._last: tuple[float, tuple[Instance, ...], list[dict[str, Any]]] | None = None

    async def statuses(self, instances: list[Instance]) -> list[dict[str, Any]]:
        key = tuple(instances)
        async with self._lock:
            if self._last and self._last[1] == key and time.monotonic() - self._last[0] < self.ttl:
                return self._last[2]
            if instances:
                async with httpx.AsyncClient(transport=self.transport, trust_env=False, follow_redirects=False) as client:
                    result = list(await asyncio.gather(*(self._ask(client, instance) for instance in instances)))
            else:
                result = []
            self._last = (time.monotonic(), key, result)
            return result

    async def _ask(self, client: httpx.AsyncClient, instance: Instance) -> dict[str, Any]:
        url, host = state_url(instance.host, instance.port)
        try:
            response = await asyncio.wait_for(client.get(url, headers={"Host": host, "Accept": "application/json"}, timeout=self.timeout), self.timeout)
            if response.status_code != 200 or len(response.content) > MAX_BODY:
                return dict(OFFLINE)
            return run_status(response.json())
        except (httpx.HTTPError, TimeoutError, ValueError, UnicodeDecodeError):
            return dict(OFFLINE)

"""The instance selector (DESIGN 12.3): the extra instances of this checkout, read from `instances/*/local.env` through
`scripts/common.sh` `load_settings` (so they agree with `scripts/run.sh`), and their run state, asked from their own
`/api/state`. Only names, ports, run state, task label, next timer and the timer switch ever leave this module for
the page. The main instance also passes the timer switch on to the others (DESIGN 12.4)."""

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

from .util import ApiError

log = logging.getLogger("maa_webui.instances")

# As INSTANCE_NAME_RE in scripts/common.sh (ASCII only).
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
RUN_STATES = ("idle", "starting", "running", "stopping")
OFFLINE: dict[str, Any] = {"state": "offline", "label": "", "next_timer": None, "enabled": None}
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
    """`{state, label, next_timer, enabled}` from an instance's `/api/state` document; anything unexpected counts as
    offline. `enabled` is the timer switch, true when an older instance does not report it."""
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
    enabled = doc.get("enabled") is not False
    return {"state": state, "label": label[:MAX_LABEL] if isinstance(label, str) else "", "next_timer": next_timer if enabled else None, "enabled": enabled}


def state_url(host: str, port: int, path: str = "/api/state") -> tuple[str, str]:
    """Where to ask an instance bound to `host` for its state (or `path`), and the Host value its guard accepts. A wildcard bind is asked on loopback."""
    bare = host.strip().strip("[]")
    if bare in ("", "0.0.0.0"):
        bare = "127.0.0.1"
    elif bare == "::":
        bare = "::1"
    name = f"[{bare}]" if ":" in bare else bare
    return f"http://{name}:{port}{path}", f"{name}:{port}"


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

    def __init__(self, timeout: float = 1.5, ttl: float = 2.0, transport: httpx.AsyncBaseTransport | None = None, switch_timeout: float = 3.0) -> None:
        self.timeout = timeout
        self.ttl = ttl
        self.transport = transport
        self.switch_timeout = switch_timeout
        self._lock = asyncio.Lock()
        self._last: tuple[float, tuple[Instance, ...], list[dict[str, Any]]] | None = None
        self._generation = 0  # raised by invalidate(): a result asked for before it is not shared

    def invalidate(self) -> None:
        """Drop the shared result, so the next poll asks again (after a switch was changed)."""
        self._generation += 1
        self._last = None

    async def statuses(self, instances: list[Instance]) -> list[dict[str, Any]]:
        key = tuple(instances)
        async with self._lock:
            if self._last and self._last[1] == key and time.monotonic() - self._last[0] < self.ttl:
                return self._last[2]
            generation = self._generation
            if instances:
                async with httpx.AsyncClient(transport=self.transport, trust_env=False, follow_redirects=False) as client:
                    result = list(await asyncio.gather(*(self._ask(client, instance) for instance in instances)))
            else:
                result = []
            if generation == self._generation:
                self._last = (time.monotonic(), key, result)
            return result

    async def set_enabled(self, instance: Instance, enabled: bool) -> bool:
        """Pass the timer switch on to another instance: POST /api/enabled to the address and Host its state is asked
        on, with the header its guard wants. Returns the switch as that instance reports it. 502 when it does not
        answer or refuses."""
        url, host = state_url(instance.host, instance.port, "/api/enabled")
        who = f"instance {instance.name} (port {instance.port})"
        try:
            async with httpx.AsyncClient(transport=self.transport, trust_env=False, follow_redirects=False) as client:
                request = client.post(url, json={"enabled": enabled}, headers={"Host": host, "X-MAA-WebUI": "1", "Accept": "application/json"}, timeout=self.switch_timeout)
                response = await asyncio.wait_for(request, self.switch_timeout)
        except (httpx.HTTPError, TimeoutError) as exc:
            raise ApiError(502, f"{who} is offline or did not answer ({type(exc).__name__})") from None
        finally:
            self.invalidate()
        try:
            doc = response.json() if len(response.content) <= MAX_BODY else None
        except (ValueError, UnicodeDecodeError):
            doc = None
        if response.status_code != 200:
            reason = doc.get("error") if isinstance(doc, dict) and isinstance(doc.get("error"), str) else f"HTTP {response.status_code}"
            raise ApiError(502, f"{who} refused: {reason[:MAX_LABEL]}")
        if not isinstance(doc, dict) or not isinstance(doc.get("enabled"), bool):
            raise ApiError(502, f"{who} answered without the timer switch; it may run an older version")
        return doc["enabled"]

    async def _ask(self, client: httpx.AsyncClient, instance: Instance) -> dict[str, Any]:
        url, host = state_url(instance.host, instance.port)
        try:
            response = await asyncio.wait_for(client.get(url, headers={"Host": host, "Accept": "application/json"}, timeout=self.timeout), self.timeout)
            if response.status_code != 200 or len(response.content) > MAX_BODY:
                return dict(OFFLINE)
            return run_status(response.json())
        except (httpx.HTTPError, TimeoutError, ValueError, UnicodeDecodeError):
            return dict(OFFLINE)

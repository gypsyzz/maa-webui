"""The instances of this checkout as the gateway sees them (DESIGN 12.3, 12.5): the main instance and every
`instances/*/local.env`, read through `scripts/common.sh` `load_settings` (so they agree with `scripts/run.sh`), each
with its slug, and their run state, asked from their own `/api/state`. Only slugs, names, run state, task label, next
timer and the timer switch ever leave this module for the page. The gateway also passes the timer switch on to them
(DESIGN 12.4)."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import subprocess
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from .guards import SLUG_RE
from .util import ApiError

log = logging.getLogger("maa_webui.instances")

# As INSTANCE_NAME_RE in scripts/common.sh (ASCII only).
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
# The gateway's own first path segments and the words a login will want: never an instance's slug.
RESERVED_SLUGS = frozenset({"api", "static", "login", "logout", "auth"})
MAIN_SLUG = "main"
RUN_STATES = ("idle", "starting", "running", "stopping")
OFFLINE: dict[str, Any] = {"state": "offline", "label": "", "next_timer": None, "enabled": None}
DEFAULT_HOST = "127.0.0.1"
MAX_LABEL = 200
MAX_BODY = 64 * 1024
# $1 common.sh, $2 the checkout, $3 the instance (empty: the main one). local.env may print; only the printf after it is read.
_READ = '. "$1" && load_settings "$2" "$3" >/dev/null && printf "%s\\0%s\\0%s\\0%s\\0" "${MAA_WEBUI_NAME:-}" "${MAA_WEBUI_HOST:-}" "${MAA_WEBUI_PORT:-}" "${MAA_WEBUI_SLUG:-}"'


@dataclass(frozen=True)
class Instance:
    slug: str
    name: str
    host: str
    port: int
    main: bool = False


@dataclass(frozen=True)
class _Read:
    name: str
    host: str
    port: int
    slug: str


def _stamp(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


class InstanceList:
    """The main instance, then the extra ones by port and name. Each `local.env` is read again only when it (or the
    project's `local.env`, or `common.sh`) changes, so instances added or removed show up without a restart."""

    def __init__(self, root: Path, common_sh: Path, timeout: float = 5.0) -> None:
        self.root = root
        self.common_sh = common_sh
        self.timeout = timeout
        self._cache: dict[str, tuple[Any, _Read | None]] = {}
        self._last: tuple[Any, list[Instance]] | None = None

    def all(self) -> list[Instance]:
        """Instances that load and have a slug of their own. One that does not (bad name, no port, an error in its file,
        a reserved slug, a slug that another instance has too) is left out, with a log line once per change."""
        directory = self.root / "instances"
        try:
            names = sorted(path.parent.name for path in directory.glob("*/local.env") if path.is_file())
        except OSError:
            names = []
        names = [name for name in names if NAME_RE.fullmatch(name)]
        shared = (_stamp(self.root / "local.env"), _stamp(self.common_sh))
        keys = {name: (shared, _stamp(directory / name / "local.env")) for name in ["", *names]}
        if self._last is not None and self._last[0] == keys:
            return self._last[1]
        found: list[Instance] = []
        for name, key in keys.items():
            cached = self._cache.get(name)
            if cached is None or cached[0] != key:
                cached = (key, self._read(name))
                self._cache[name] = cached
            read = cached[1]
            if read is None:
                continue
            slug = (read.slug or MAIN_SLUG).lower() if not name else name.lower()
            who = f"instance {name}" if name else "the main instance"
            if not SLUG_RE.fullmatch(slug):
                log.warning("%s left out of the gateway: MAA_WEBUI_SLUG is not letters, digits, - and _ (at most 32, starting with a letter or digit)", who)
            elif slug in RESERVED_SLUGS:
                log.warning("%s left out of the gateway: /%s is reserved; %s", who, slug, "rename its folder" if name else "set another MAA_WEBUI_SLUG")
            else:
                found.append(Instance(slug, read.name or name, read.host or DEFAULT_HOST, read.port, main=not name))
        for gone in set(self._cache) - set(keys):
            del self._cache[gone]
        counts = Counter(instance.slug for instance in found)
        for slug in sorted(slug for slug, count in counts.items() if count > 1):
            log.warning("/%s left out of the gateway: more than one instance has that slug (instance folder names in lower case, MAA_WEBUI_SLUG of the main one)", slug)
        unique = [instance for instance in found if counts[instance.slug] == 1]
        result = [instance for instance in unique if instance.main] + sorted((instance for instance in unique if not instance.main), key=lambda instance: (instance.port, instance.slug))
        self._last = (keys, result)
        return result

    def address(self, name: str) -> tuple[str, int] | None:
        """(host, port) of the main instance (empty name) or of an extra one, read as for the list; None when it does not load.
        For the web UI's update, which waits until each restarted instance answers (DESIGN 13)."""
        if name and not NAME_RE.fullmatch(name):
            return None
        read = self._read(name)
        return (read.host or DEFAULT_HOST, read.port) if read else None

    def _read(self, name: str) -> _Read | None:
        who = f"instance {name}" if name else "the main instance"
        # The environment a service would start with: nothing of the caller's own MAA_WEBUI_* settings.
        env = {key: value for key, value in os.environ.items() if not key.startswith("MAA_WEBUI_")}
        try:
            done = subprocess.run(["bash", "-c", _READ, "bash", str(self.common_sh), str(self.root), name], env=env, cwd=self.root, capture_output=True, timeout=self.timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            log.warning("%s left out of the gateway: cannot read its settings: %s", who, exc)
            return None
        fields = done.stdout.split(b"\0")
        if done.returncode != 0 or len(fields) != 5:
            reason = done.stderr.decode("utf-8", "replace").strip() or f"exit code {done.returncode}"
            log.warning("%s left out of the gateway: %s", who, reason)
            return None
        label, host, port_text, slug = (field.decode("utf-8", "replace").strip() for field in fields[:4])
        if not port_text and not name:
            port_text = "3001"  # the app's default port
        port = int(port_text) if port_text.isascii() and port_text.isdigit() else 0
        if not 1 <= port <= 65535:
            log.warning("%s left out of the gateway: MAA_WEBUI_PORT is not a port number", who)
            return None
        return _Read(label, host, port, slug)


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


def instance_url(host: str, port: int, path: str = "") -> tuple[str, str]:
    """Where to reach an instance bound to `host`, and the Host value its guard accepts. A wildcard bind is reached on loopback."""
    bare = host.strip().strip("[]")
    if bare in ("", "0.0.0.0"):
        bare = "127.0.0.1"
    elif bare == "::":
        bare = "::1"
    name = f"[{bare}]" if ":" in bare else bare
    return f"http://{name}:{port}{path}", f"{name}:{port}"


class StatusBoard:
    """The instances' run states, asked in parallel with a short timeout; one result is shared for `ttl` seconds."""

    def __init__(self, timeout: float = 1.5, ttl: float = 2.0, switch_timeout: float = 3.0) -> None:
        self.timeout = timeout
        self.ttl = ttl
        self.switch_timeout = switch_timeout
        self._lock = asyncio.Lock()
        self._last: tuple[float, tuple[Instance, ...], list[dict[str, Any]]] | None = None
        self._generation = 0  # raised by invalidate(): a result asked for before it is not shared

    def invalidate(self) -> None:
        """Drop the shared result, so the next poll asks again (after a switch was changed)."""
        self._generation += 1
        self._last = None

    async def statuses(self, client: httpx.AsyncClient, instances: list[Instance]) -> list[dict[str, Any]]:
        key = tuple(instances)
        async with self._lock:
            if self._last and self._last[1] == key and time.monotonic() - self._last[0] < self.ttl:
                return self._last[2]
            generation = self._generation
            result = list(await asyncio.gather(*(self._ask(client, instance) for instance in instances)))
            if generation == self._generation:
                self._last = (time.monotonic(), key, result)
            return result

    async def set_enabled(self, client: httpx.AsyncClient, instance: Instance, enabled: bool) -> bool:
        """Pass the timer switch on to an instance: POST /api/enabled to the address and Host its state is asked on,
        with the header its guard wants. Returns the switch as that instance reports it. 502 when it does not answer
        or refuses."""
        url, host = instance_url(instance.host, instance.port, "/api/enabled")
        who = f"instance {instance.name or instance.slug} (/{instance.slug})"
        try:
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

    async def wait_until_answers(self, client: httpx.AsyncClient, instance: Instance, limit: float, interval: float = 0.25) -> bool:
        """Ask an instance's state a few times a second until it answers, for at most `limit` seconds (a user just added, DESIGN 12.5)."""
        deadline = time.monotonic() + limit
        while (await self._ask(client, instance))["state"] == "offline":
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(interval)
        return True

    async def _ask(self, client: httpx.AsyncClient, instance: Instance) -> dict[str, Any]:
        url, host = instance_url(instance.host, instance.port, "/api/state")
        try:
            response = await asyncio.wait_for(client.get(url, headers={"Host": host, "Accept": "application/json"}, timeout=self.timeout), self.timeout)
            if response.status_code != 200 or len(response.content) > MAX_BODY:
                return dict(OFFLINE)
            return run_status(response.json())
        except (httpx.HTTPError, TimeoutError, ValueError, UnicodeDecodeError):
            return dict(OFFLINE)

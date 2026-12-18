"""牛杂 (mini games): the remote activity list, entry merging, usability checks and one-off task building (DESIGN sections 6.2 and 7)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from . import __version__
from .catalog import Catalog
from .resource import ResourceIndex, has_task
from .synthesis import synthesis_count
from .util import ValidationError, atomic_write_json, deep_copy, get_path, has_path, read_json, set_path

log = logging.getLogger("maa_webui.niuza")

Fetcher = Callable[[str], Awaitable[Any]]
MIN_TIME = datetime.min.replace(tzinfo=UTC)


async def http_fetch(url: str) -> Any:
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers={"User-Agent": f"maa-webui/{__version__}"}) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()


def utc_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class ActivitySource:
    """StageActivityV2.json with a file cache: refetched after the TTL, served from the cache when fetching fails. Never raises."""

    def __init__(self, url: str, cache_path: Path, ttl: float, retry: float, fetch: Fetcher | None = None, clock: Callable[[], datetime] | None = None) -> None:
        self.url = url
        self.cache_path = cache_path
        self.ttl = ttl
        self.retry = retry
        self._fetch = fetch or http_fetch
        self._clock = clock or (lambda: datetime.now(UTC))
        self._data: dict[str, Any] | None = None
        self._fetched_at: datetime | None = None
        self._disk_loaded = False
        self._last_failure: datetime | None = None
        self._lock = asyncio.Lock()

    def _load_disk(self) -> None:
        self._disk_loaded = True
        try:
            doc = read_json(self.cache_path)
            fetched_at = datetime.fromisoformat(doc["fetched_at"])
            if fetched_at.tzinfo is None:
                fetched_at = fetched_at.replace(tzinfo=UTC)
            if isinstance(doc.get("data"), dict):
                self._data = doc["data"]
                self._fetched_at = fetched_at
        except (OSError, ValueError, KeyError, TypeError):
            pass

    async def get(self, force: bool = False) -> tuple[dict[str, Any] | None, datetime | None, str, str]:
        """Returns (data, fetched_at, source, error); source is `remote` (fetched now), `cache` or `none`."""
        try:
            async with self._lock:
                if not self._disk_loaded:
                    await asyncio.to_thread(self._load_disk)
                now = self._clock()
                fresh = self._fetched_at is not None and (now - self._fetched_at).total_seconds() < self.ttl
                backoff = self._last_failure is not None and (now - self._last_failure).total_seconds() < self.retry
                error = ""
                if force or (not fresh and not backoff):
                    try:
                        data = await self._fetch(self.url)
                        if not isinstance(data, dict):
                            raise ValueError("the activity file is not a JSON object")
                        self._data, self._fetched_at, self._last_failure = data, now, None
                        try:
                            await asyncio.to_thread(atomic_write_json, self.cache_path, {"fetched_at": utc_iso(now), "url": self.url, "data": data})
                        except OSError as exc:
                            log.warning("cannot write activity cache: %s", exc)
                        return data, now, "remote", ""
                    except Exception as exc:  # network, HTTP status, JSON: all fall back to the cache
                        self._last_failure = now
                        error = f"fetching the activity list failed: {exc}"
                        log.warning("%s", error)
                if self._data is not None:
                    return self._data, self._fetched_at, "cache", error
                return None, None, "none", error
        except Exception as exc:
            log.exception("activity source failed")
            return None, None, "none", str(exc)


def _parse_time(token: dict[str, Any], key: str, tz_hours: int) -> datetime:
    text = token.get(key)
    if not isinstance(text, str) or not text:
        return MIN_TIME
    try:
        local = datetime.strptime(text, "%Y/%m/%d %H:%M:%S")
    except ValueError:
        return MIN_TIME
    return (local - timedelta(hours=tz_hours)).replace(tzinfo=UTC)


def activity_times(token: dict[str, Any]) -> tuple[datetime, datetime] | None:
    """UtcStartTime / UtcExpireTime of an activity token in UTC (the GUI's ParseDateTime: local time minus `TimeZone` hours). A missing or bad time is MIN_TIME; None when `TimeZone` is not a number."""
    try:
        tz_hours = int(token.get("TimeZone") or 0)
    except (TypeError, ValueError):
        return None
    return _parse_time(token, "UtcStartTime", tz_hours), _parse_time(token, "UtcExpireTime", tz_hours)


def parse_activity_entry(token: Any) -> dict[str, Any] | None:
    """Mirror of the GUI's ParseMiniGameEntry: a string or an object with Display/DisplayKey/Value/Tip/UtcStartTime/UtcExpireTime/TimeZone."""
    if isinstance(token, str):
        return {"value": token, "display": token, "tip": None, "start": MIN_TIME, "expire": MIN_TIME, "minimum_required": None}
    if not isinstance(token, dict):
        return None
    display = token.get("Display")
    display_key = token.get("DisplayKey")
    value = token.get("Value") or token.get("value")
    value = str(value) if value else ""
    if display:
        final = str(display)
    elif display_key:
        final = value or str(display_key)
    elif value:
        final = value
    else:
        final = str(token)
    if not value:
        value = final
    times = activity_times(token)
    if times is None:
        return None
    tip = token.get("Tip")
    minimum = token.get("MinimumRequired")
    return {
        "value": value,
        "display": final,
        "tip": str(tip) if tip else None,
        "start": times[0],
        "expire": times[1],
        "minimum_required": str(minimum) if minimum else None,
    }


def activity_client_key(client_type: str) -> str:
    # The GUI reads the Official block for Bilibili.
    return "Official" if client_type == "Bilibili" else client_type


def activity_block(data: Any, client_type: str) -> dict[str, Any] | None:
    """The client type's block of the activity file, or None."""
    block = data.get(activity_client_key(client_type)) if isinstance(data, dict) else None
    return block if isinstance(block, dict) else None


def open_activity_entries(data: dict[str, Any] | None, client_type: str, now: datetime) -> list[dict[str, Any]]:
    """Entries of the client's `miniGame` block that are open now (start < now < expire), as catalog-style entries."""
    block = activity_block(data, client_type)
    if block is None or block.get("miniGame") is None:
        return []
    token = block["miniGame"]
    tokens = token if isinstance(token, list) else [token]
    entries = []
    for item in tokens:
        parsed = parse_activity_entry(item)
        if parsed is None or not (parsed["start"] < now < parsed["expire"]):
            continue
        entry: dict[str, Any] = {
            "value": parsed["value"],
            "label": {"zh": parsed["display"], "en": parsed["display"]},
            "category": "current_event",
            "build": "plain",
            "check_task": parsed["value"],
            "spends_currency": False,
            "fields": [],
            "start": utc_iso(parsed["start"]) if parsed["start"] > MIN_TIME else None,
            "expire": utc_iso(parsed["expire"]),
            "minimum_required": parsed["minimum_required"],
        }
        if parsed["tip"]:
            entry["tip"] = {"zh": parsed["tip"], "en": parsed["tip"]}
        entries.append(entry)
    return entries


def merge_entries(catalog: Catalog, activity: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Open activity entries first, then the catalog's. An activity entry whose value the catalog knows takes the catalog's texts, build and fields."""
    by_value = {entry["value"]: entry for entry in catalog.minigames["entries"]}
    used: set[str] = set()
    merged: list[dict[str, Any]] = []
    for entry in activity:
        if entry["value"] in used:
            continue
        known = by_value.get(entry["value"])
        if known is not None:
            combined = deep_copy(known)
            combined.update({"category": "current_event", "start": entry["start"], "expire": entry["expire"], "minimum_required": entry["minimum_required"]})
            merged.append(combined)
        else:
            merged.append(deep_copy(entry))
        used.add(entry["value"])
    merged.extend(deep_copy(entry) for entry in catalog.minigames["entries"] if entry["value"] not in used)
    for entry in merged:
        entry["page"] = catalog.page_of(entry.get("category"))
    return merged


def annotate(entries: list[dict[str, Any]], task_names: frozenset[str], cli_types: list[str]) -> list[dict[str, Any]]:
    for entry in entries:
        reason = ""
        check = entry.get("check_task")
        if check and not task_names:
            reason = "no MAA resource found"
        elif check and not has_task(check, task_names):
            reason = f"task {check!r} is not in the installed resource"
        elif entry.get("build") in ("task", "copilot") and entry.get("task_type") not in cli_types:
            reason = f"the installed maa-cli does not know task type {entry.get('task_type')!r}"
        entry["usable"] = not reason
        entry["reason"] = reason
    return entries


def _fill_defaults(fields: list[dict[str, Any]], options: dict[str, Any]) -> dict[str, Any]:
    effective = deep_copy(options)
    for item in fields:
        if not has_path(effective, item["key"]):
            set_path(effective, item["key"], deep_copy(item.get("default")))
    return effective


_ENDING_RE = re.compile(r"^[A-Za-z0-9]+$")


def build_task(entry: dict[str, Any], options: Any, client_type: str, catalog: Catalog) -> dict[str, Any]:
    """The one-off task for an entry (DESIGN section 7), in run.json task form."""
    if not isinstance(options, dict):
        raise ValidationError("options must be an object", "options")
    value = entry["value"]
    build = entry["build"]
    if build == "task":
        params = deep_copy(options) if options else (catalog.task_defaults(entry["task_type"]) or {})
        return {"type": entry["task_type"], "params": params}

    opts = _fill_defaults(entry.get("fields", []), options)
    task: dict[str, Any] = {"type": "Custom", "params": {"task_names": [value]}}
    if build == "event_shop":
        blacklist: list[str] = []
        custom = opts.get("custom") or ""
        if not isinstance(custom, str):
            raise ValidationError("options.custom must be a string", "options.custom")
        blacklist.extend(item.strip() for item in custom.split(";") if item.strip())
        presets = opts.get("presets") or []
        if not isinstance(presets, list):
            raise ValidationError("options.presets must be a list", "options.presets")
        keywords = catalog.preset_keywords()
        for key in presets:
            keyword = keywords.get(key, {}).get(client_type) if isinstance(key, str) else None
            if keyword:
                blacklist.append(keyword)
        unique = list(dict.fromkeys(blacklist))
        if unique:
            task["params"]["params"] = {"event_shop": {"blacklist": unique}}
    elif build == "auto_raise_potential":
        if get_path(opts, "use_normal_token") is True:
            task["params"]["params"] = {"auto_raise_potential": {"use_normal_token": True}}
    elif build == "material_synthesis":
        synthesis_count(opts)  # the task stays plain; a count above 0 travels as run environment (DESIGN 7.1)
    elif build == "secret_front":
        ending = opts.get("ending") or "A"
        event = opts.get("event") or ""
        if not isinstance(ending, str) or not _ENDING_RE.match(ending):
            raise ValidationError("options.ending must be an ending letter", "options.ending")
        if not isinstance(event, str):
            raise ValidationError("options.event must be a string", "options.event")
        task["params"]["task_names"] = [f"{value}@Begin@Ending{ending}" + (f"@{event}" if event else "")]
    return task


class Niuza:
    def __init__(self, activity: ActivitySource, resource: ResourceIndex) -> None:
        self.activity = activity
        self.resource = resource

    async def entries(self, catalog: Catalog, client_type: str, cli_types: list[str], force: bool = False) -> dict[str, Any]:
        data, fetched_at, source, error = await self.activity.get(force=force)
        now = datetime.now(UTC)
        try:
            activity = open_activity_entries(data, client_type, now)
        except Exception:
            log.exception("cannot parse the activity list")
            activity = []
        entries = merge_entries(catalog, activity)
        try:
            names = await self.resource.task_names()
        except Exception:
            log.exception("cannot scan the resource tasks")
            names = frozenset()
        result: dict[str, Any] = {"entries": annotate(entries, names, cli_types), "fetched_at": utc_iso(fetched_at), "source": source}
        if error:
            result["error"] = error
        return result

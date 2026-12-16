"""Fight stage suggestions (`options_from: stages`, DESIGN 6.4): the open event's stages from the activity file plus the
catalog's permanent stages, each marked open or not on the current game day, as the GUI's StageManager does, with what
they drop and how many of it are in the depot (9.4). Where MAA's data names no item, the game's stage table fills in
(stagedrops.py)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .catalog import CatalogLoader
from .niuza import MIN_TIME, ActivitySource, activity_block, activity_times, utc_iso
from .resource import ResourceIndex
from .stagedrops import CLIENT_TYPES, StageDrops
from .updates import MaaInfo

log = logging.getLogger("maa_webui.stages")

# Server time zone per client type; the game day changes at 04:00 server time (maa-cli's server_time_zone is offset - 4).
SERVER_UTC_OFFSET: dict[str, int] = {"Official": 8, "Bilibili": 8, "txwy": 8, "YoStarEN": -7, "YoStarJP": 9, "YoStarKR": 9}
DAY_CHANGE_HOUR = 4

# A typed stage as the resource's stages.json names it: `12-17-HARD` is `12-17` (the tough stage drops the same).
_DIFFICULTY_RE = re.compile(r"-(HARD|NORMAL)$", re.IGNORECASE)
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")

# An activity's `Drop` that is an id (an item the resource does not name, an event token), not a text to show.
_ITEM_ID_RE = re.compile(r"[A-Za-z0-9_]*")

Version = tuple[int, int, int, tuple[Any, ...]]


def game_day(now: datetime, client_type: str) -> date:
    """The in-game date: server time of the client type, with the day changing at 04:00."""
    return (now.astimezone(UTC) + timedelta(hours=SERVER_UTC_OFFSET.get(client_type, 8) - DAY_CHANGE_HOUR)).date()


def parse_version(text: Any) -> Version | None:
    """A semantic version (`v6.21.1`, `6.22.1-beta.1`) as a sort key; None when it does not parse (as the GUI's SemVersion.TryParse)."""
    match = _SEMVER_RE.match(text.strip()) if isinstance(text, str) else None
    if not match:
        return None
    major, minor, patch, pre = match.groups()
    # A release sorts after its pre-releases; numeric identifiers sort before alphanumeric ones.
    pre_key: tuple[Any, ...] = (1,) if pre is None else (0, *((0, int(part), "") if part.isdigit() else (1, 0, part) for part in pre.split(".")))
    return int(major), int(minor), int(patch), pre_key


def in_resource(value: str, task_names: frozenset[str]) -> bool:
    """MaaCore navigates to a stage through its task in resource/tasks/Stages; `SSReopen-XX` needs `XX-OpenOpt` (FightTask)."""
    if value.startswith("SSReopen-") and len(value) == 11:
        return f"{value[9:]}-OpenOpt" in task_names
    return value in task_names


def event_stages(block: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Stages of the block's `sideStoryStage` groups, with their activity's times. Like the GUI, a stage without a parsable `MinimumRequired` (its own or its group's) is skipped."""
    groups = block.get("sideStoryStage") if block else None
    if not isinstance(groups, dict):
        return []
    stages = []
    for group in groups.values():
        if not isinstance(group, dict):
            continue
        group_activity = group.get("Activity") or group.get("activity")
        group_minimum = group.get("MinimumRequired") or group.get("minimumRequired")
        items = group.get("Stages") or group.get("stages")
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            value = str(item.get("Value") or "")
            minimum = item.get("MinimumRequired") or group_minimum
            activity = item.get("Activity") or group_activity
            times = activity_times(activity) if isinstance(activity, dict) else (MIN_TIME, MIN_TIME)
            if not value or parse_version(minimum) is None or times is None:
                continue
            name = (activity.get("StageName") or activity.get("Tip")) if isinstance(activity, dict) else None
            stages.append({"value": value, "display": str(item.get("Display") or value), "event": str(name) if name else "", "minimum_required": str(minimum), "start": times[0], "expire": times[1], "drop": str(item.get("Drop") or "")})
    return stages


def resource_collection_open(block: dict[str, Any] | None, now: datetime) -> bool:
    """While the `resourceCollection` activity runs, every resource stage is open every day."""
    token = block.get("resourceCollection") if block else None
    times = activity_times(token) if isinstance(token, dict) else None
    return times is not None and times[0] < now < times[1]


@dataclass(frozen=True)
class DropData:
    """What the drops of the stage suggestions are made of: item names in both page languages (id -> {"zh", "en"}), the
    resource's main drops (stage code -> item id), the depot stock (id -> count; empty when nothing was scanned) and the
    stage table's normal drops (stage code -> item ids; empty for client types other than Official and Bilibili)."""

    names: dict[str, dict[str, str]] = field(default_factory=dict)
    main: dict[str, str] = field(default_factory=dict)
    stock: dict[str, int] = field(default_factory=dict)
    table: dict[str, list[str]] = field(default_factory=dict)


def stage_code(value: str) -> str:
    return _DIFFICULTY_RE.sub("", value)


def _add_drops(result: dict[str, Any], events: dict[str, str], permanent: dict[str, dict[str, Any]], drops: DropData) -> None:
    """Each entry's `drops`, groups of item ids as the GUI shows them: an event stage its activity's `Drop`, a permanent
    stage the catalog's `drops` (CA-5, chip stages), else the resource's one main drop. An event stage whose `Drop` is a
    text (代理1~9关, 每理智0.7玉) gets that as `drop_text`. Then `main_drops` for codes typed by hand and `items`, the
    names and counts of every id.

    The stage table only fills gaps: an event stage without drop groups (not `SSReopen-XX`) gets `table_drops`, its
    normal drops, each an item of its own; `table_drops` at the top does the same for the codes typed by hand that MAA
    has no main drop for. Ids without a name are left out, and so is an empty list."""
    used: set[str] = set()

    def named(code: str) -> list[str]:
        return [item for item in drops.table.get(code, []) if item in drops.names]

    for entry in result["options"]:
        if entry["kind"] == "event":
            drop = events.get(entry["value"], "")
            groups = [[drop]] if drop in drops.names else []
            entry["drop_text"] = "" if groups or _ITEM_ID_RE.fullmatch(drop) else drop
            table = [] if groups or entry["value"].startswith("SSReopen-") else named(entry["value"])
            if table:
                entry["table_drops"] = table
                used.update(table)
        else:
            groups = [list(group) for group in permanent.get(entry["value"], {}).get("drops", [])]
            main = drops.main.get(stage_code(entry["value"]))
            if not groups and main in drops.names:
                groups = [[main]]
        entry["drops"] = groups
        used.update(item for group in groups for item in group)
    result["main_drops"] = {code: item for code, item in drops.main.items() if item in drops.names}
    used.update(result["main_drops"].values())
    listed = {entry["value"] for entry in result["options"]}
    result["table_drops"] = {code: items for code in sorted(drops.table) if code not in result["main_drops"] and code not in listed and (items := named(code))}
    used.update(item for items in result["table_drops"].values() for item in items)
    result["items"] = {item: {"name": drops.names.get(item, {}), "count": drops.stock.get(item)} for item in sorted(used)}


def table_gaps(result: dict[str, Any], table: dict[str, list[str]]) -> list[str]:
    """Usable event stages (not `SSReopen-XX`) that MAA's data names no item for and the stage table does not list: the
    reason to fetch the table again."""
    return [entry["value"] for entry in result["options"] if entry["kind"] == "event" and entry["usable"] and not entry["drops"] and not entry["value"].startswith("SSReopen-") and entry["value"] not in table]


def stage_options(permanent: list[dict[str, Any]], data: Any, client_type: str, now: datetime, task_names: frozenset[str], core_version: str, drops: DropData | None = None) -> dict[str, Any]:
    """The `stages` option source. Events that ended are left out; the front end hides entries that are not `open` (or not `usable`) when `ui.hide_closed_stages` is on."""
    block = activity_block(data, client_type)
    day = game_day(now, client_type)
    collection = resource_collection_open(block, now)
    core = parse_version(core_version)
    options: list[dict[str, Any]] = []
    seen: set[str] = set()
    event_drops: dict[str, str] = {}
    try:
        events = event_stages(block)
    except Exception:
        log.exception("cannot parse the event stages of the activity list")
        events = []
    for stage in events:
        if stage["value"] in seen or now >= stage["expire"]:
            continue
        seen.add(stage["value"])
        minimum = parse_version(stage["minimum_required"])
        if core is not None and minimum is not None and core < minimum:
            reason = "core_too_old"
        elif not task_names:
            reason = "no_resource"
        elif not in_resource(stage["value"], task_names):
            reason = "not_in_resource"
        else:
            reason = ""
        options.append(
            {
                "value": stage["value"],
                "label": {"zh": stage["display"], "en": stage["display"]},
                "kind": "event",
                "open": stage["start"] < now,
                "usable": not reason,
                "reason": reason,
                "event": stage["event"],
                "start": utc_iso(stage["start"]) if stage["start"] > MIN_TIME else None,
                "expire": utc_iso(stage["expire"]),
                "minimum_required": stage["minimum_required"],
            }
        )
        event_drops[stage["value"]] = stage["drop"]
    for stage in permanent:
        if stage["value"] in seen:
            continue
        seen.add(stage["value"])
        days = stage.get("days") or []
        entry: dict[str, Any] = {"value": stage["value"], "label": stage["label"], "kind": "permanent", "open": not days or collection or day.isoweekday() in days, "days": list(days)}
        if stage.get("tip"):
            entry["tip"] = stage["tip"]
        if stage.get("hidden"):
            entry["hidden"] = True
        options.append(entry)
    result = {"options": options, "game_day": day.isoformat(), "weekday": day.isoweekday(), "resource_collection": collection, "activity": block is not None}
    _add_drops(result, event_drops, {stage["value"]: stage for stage in permanent}, drops or DropData())
    return result


class StageSource:
    """Gathers the inputs of `stage_options`: catalog, the activity file (the same cache as 牛杂), resource task names,
    the MaaCore version, item names, main drops, the depot stock and the stage table's drops (Official and Bilibili)."""

    def __init__(self, catalog: CatalogLoader, activity: ActivitySource, resource: ResourceIndex, maa: MaaInfo, client_type: Callable[[], str], clock: Callable[[], datetime] | None = None, stock: Callable[[], dict[str, int]] | None = None, stage_drops: StageDrops | None = None) -> None:
        self.catalog = catalog
        self.activity = activity
        self.resource = resource
        self.maa = maa
        self.client_type = client_type
        self.clock = clock or (lambda: datetime.now(UTC))
        self.stock = stock or dict
        self.stage_drops = stage_drops

    def _drop_data(self, stock: dict[str, int], client: str) -> DropData:
        """Item names of the page's two languages: Chinese from the base resource, English from the YoStarEN one."""
        zh, _ = self.resource.item_index_sync("Official")
        en, _ = self.resource.item_index_sync("YoStarEN")
        names = {item: {lang: name for lang, name in (("zh", zh.get(item)), ("en", en.get(item))) if name} for item in zh.keys() | en.keys()}
        table = self.stage_drops.table() if self.stage_drops is not None and client in CLIENT_TYPES else {}
        return DropData(names, self.resource.main_drops_sync(), stock, table)

    async def options(self) -> dict[str, Any]:
        catalog = await self.catalog.get()
        data, fetched_at, source, error = await self.activity.get()
        try:
            names = await self.resource.task_names()
        except Exception:
            log.exception("cannot scan the resource tasks")
            names = frozenset()
        core = (await self.maa.versions()).get("maa_core", "")
        client = self.client_type()
        try:
            drops = await asyncio.to_thread(self._drop_data, dict(self.stock()), client)
        except Exception:
            log.exception("cannot read the item index or the stage drops")
            drops = DropData(stock=dict(self.stock()))
        result = stage_options(catalog.stages, data, client, self.clock(), names, core, drops)
        if self.stage_drops is not None and client in CLIENT_TYPES:
            # In the background, never holding up this answer; open pages hear of a new extract on the event stream.
            self.stage_drops.want(table_gaps(result, drops.table))
        result.update({"fetched_at": utc_iso(fetched_at), "source": source})
        if error:
            result["error"] = error
        return result

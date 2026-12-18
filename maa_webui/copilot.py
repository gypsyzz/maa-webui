"""抄作业 Copilot (DESIGN 7.3): the 作业 codes of prts.plus, the 作业 files in `<data>/copilot/`, what the page shows of a
作业 and the maa-cli task each of the three 牛杂 entries runs.

A code names a 作业 or a set of them (the Windows GUI's forms, CopilotViewModel v6.23.4). Only its number ever reaches
a URL or a file name. Everything prts.plus answers is untrusted: its shape is checked strictly, and the summary for the
page has bounded lengths. The page never sends or receives a path."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import httpx

from . import __version__
from .render import sent_params
from .util import ApiError, ValidationError, atomic_write_bytes, deep_copy, has_path, set_path

log = logging.getLogger("maa_webui.copilot")

# A 作业's number as the GUI reads it (an int), and no more of them in one list or set than a page can handle.
MAX_ID = 2_147_483_647
MAX_JOBS = 50
MAX_ANSWER = 2 * 1024 * 1024
MAX_TILE_FILE = 8 * 1024 * 1024
TIMEOUT = httpx.Timeout(20.0, connect=10.0)
FETCH_AT_ONCE = 4
# The folder is pruned once it holds more files than this: files no stored option refers to, older than KEEP_SECONDS
# (a 作业 just loaded is in no option until the page has saved it).
MAX_FILES = 200
KEEP_SECONDS = 3600
FILE_RE = re.compile(r"([1-9][0-9]{0,9})\.json")
# The forms of code the GUI accepts (TryParseCopilotCode): prts://s<id> and s<id> a set, prts://<id>, maa://<id> and
# <id> a 作业; the prefixes in any case.
CODE_RE = re.compile(r"(?:(?P<set>prts://s|s)|prts://|(?P<old>maa://))?(?P<id>[0-9]{1,10})(?P<old_set>s)?", re.IGNORECASE)
# What the page gets of a 作业: texts clipped, lists cut.
TITLE_MAX = 120
DETAILS_MAX = 600
NAME_MAX = 40
OPERS_MAX = 24
GROUPS_MAX = 12
LIST_MAX = 12

ENTRY_LABELS = {"Copilot": "自动战斗", "SSSCopilot": "保全派驻", "ParadoxCopilot": "悖论模拟"}


class CopilotError(ApiError):
    """A load or a run the page explains in its own words: `code` names the case, `vars` what the words need."""

    def __init__(self, status: int, code: str, message: str, **values: Any) -> None:
        super().__init__(status, message, "code", code)
        self.values = values

    def at(self, field: str) -> CopilotError:
        """The same error for another field (a run's `options.jobs`)."""
        self.field = field
        return self

    def body(self) -> dict[str, Any]:
        return {**super().body(), "vars": self.values}


def parse_code(text: Any) -> tuple[str, int]:
    """(`job` or `set`, id) of a code; CopilotError for anything else."""
    match = CODE_RE.fullmatch(text.strip()) if isinstance(text, str) and len(text) <= 200 else None
    number = int(match.group("id")) if match else 0
    # `maa://<id>s`, the older code of a set, as maa-cli reads it; the suffix means nothing after another prefix.
    if not match or not 1 <= number <= MAX_ID or (match.group("old_set") and not match.group("old")):
        raise CopilotError(400, "bad_code", "not a 作业 code: use prts://12345 for a 作业 or prts://s12345 for a set (the 复制神秘代码 button of prts.plus)")
    return ("set" if match.group("set") or match.group("old_set") else "job"), number


def job_id(value: Any) -> int | None:
    return value if type(value) is int and 1 <= value <= MAX_ID else None


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def strict_json(text: str | bytes) -> Any:
    return json.loads(text, parse_constant=_no_constant)


def is_sss(content: dict[str, Any]) -> bool:
    """A 保全派驻 作业: `type` (any case of the key, as the GUI's CopilotContentConverter reads it) is "SSS"."""
    return any(isinstance(key, str) and key.lower() == "type" and value == "SSS" for key, value in content.items())


def check_content(content: Any) -> dict[str, Any]:
    """The 作业 itself, when it looks like one: an object with a stage, and the battle's actions unless it is 保全派驻."""
    if not isinstance(content, dict):
        raise ValueError("the 作业 is not a JSON object")
    stage = content.get("stage_name")
    if not isinstance(stage, str) or not stage.strip() or len(stage) > 200:
        raise ValueError("the 作业 names no stage")
    if not is_sss(content) and not isinstance(content.get("actions"), list):
        raise ValueError("the 作业 has no actions")
    for key in ("opers", "groups"):
        if key in content and not isinstance(content[key], list):
            raise ValueError(f"the 作业's {key} is not a list")
    if "doc" in content and not isinstance(content["doc"], dict):
        raise ValueError("the 作业's doc is not an object")
    return content


def job_from_answer(answer: Any) -> dict[str, Any]:
    """`{"status_code": 200, "data": {"content": "<the 作业 as JSON text>"}}` -> the 作业."""
    data = answer.get("data") if isinstance(answer, dict) else None
    content = data.get("content") if isinstance(data, dict) else None
    if not isinstance(content, str):
        raise ValueError("the answer holds no 作业")
    try:
        parsed = strict_json(content)
    except (ValueError, RecursionError) as exc:
        raise ValueError("the 作业 is not JSON") from exc
    return check_content(parsed)


def set_from_answer(answer: Any) -> dict[str, Any]:
    """`{"status_code": 200, "data": {"name", "description", "copilot_ids": [...]}}` -> name, description, ids."""
    data = answer.get("data") if isinstance(answer, dict) else None
    ids = data.get("copilot_ids") if isinstance(data, dict) else None
    if not isinstance(ids, list) or not all(job_id(item) is not None for item in ids):
        raise ValueError("the answer holds no list of 作业 numbers")
    assert isinstance(data, dict)
    name = data.get("name") if isinstance(data.get("name"), str) else ""
    description = data.get("description") if isinstance(data.get("description"), str) else ""
    return {"name": name, "description": description, "ids": list(dict.fromkeys(ids))}


def clip(value: Any, limit: int) -> str:
    """Text for the page: a string, line ends made plain, at most `limit` characters."""
    if not isinstance(value, str):
        return ""
    text = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _opers(items: Any, limit: int) -> list[dict[str, Any]]:
    result = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
            skill = item.get("skill")
            result.append({"name": clip(item["name"], NAME_MAX), "skill": skill if type(skill) is int and 0 <= skill <= 3 else None})
            if len(result) == limit:
                break
    return result


def summary(number: int, content: dict[str, Any], stage: dict[str, str] | None, operator: dict[str, str] | None = None) -> dict[str, Any]:
    """What the page shows of a 作业 (plain text, bounded); `stage` from the installed resource, `operator` the one a
    悖论模拟 作业 is for."""
    doc = content.get("doc") if isinstance(content.get("doc"), dict) else {}
    difficulty = content.get("difficulty")
    result: dict[str, Any] = {
        "id": number,
        "kind": kind_of(content, stage),
        "title": clip(doc.get("title"), TITLE_MAX),
        "details": clip(doc.get("details"), DETAILS_MAX),
        "stage": {"name": clip(content.get("stage_name"), NAME_MAX), "code": clip(stage["code"], NAME_MAX) if stage else "", "title": clip(stage["name"], NAME_MAX) if stage else "", "known": stage is not None},
        "difficulty": difficulty if type(difficulty) is int and 0 <= difficulty <= 3 else 0,
        "opers": _opers(content.get("opers"), OPERS_MAX),
        "groups": [],
    }
    for group in content.get("groups") if isinstance(content.get("groups"), list) else []:
        if isinstance(group, dict) and isinstance(group.get("name"), str):
            result["groups"].append({"name": clip(group["name"], NAME_MAX), "opers": _opers(group.get("opers"), LIST_MAX)})
            if len(result["groups"]) == GROUPS_MAX:
                break
    if is_sss(content):
        tool_men = content.get("tool_men") if isinstance(content.get("tool_men"), dict) else {}
        equipment = content.get("equipment") if isinstance(content.get("equipment"), list) else []
        result["sss"] = {
            "buff": clip(content.get("buff"), NAME_MAX),
            "strategy": clip(content.get("strategy"), NAME_MAX),
            "tool_men": [{"role": clip(role, NAME_MAX), "count": count} for role, count in list(tool_men.items())[:LIST_MAX] if type(count) is int],
            "equipment": [clip(item, NAME_MAX) for item in equipment[:LIST_MAX] if isinstance(item, str)],
        }
    if operator:
        result["operator"] = {"zh": clip(operator.get("zh"), NAME_MAX), "en": clip(operator.get("en"), NAME_MAX)}
    return result


def kind_of(content: dict[str, Any], stage: dict[str, str] | None) -> str:
    """Which entry runs a 作业, as the GUI tells them apart (GetCopilotType): 保全派驻 by its type, 悖论模拟 by a stage id
    `mem_…` (the installed resource's, else the 作业's own stage name), 自动战斗 everything else."""
    if is_sss(content):
        return "SSSCopilot"
    stage_id = stage["stageId"] if stage and stage.get("stageId") else str(content.get("stage_name", ""))
    return "ParadoxCopilot" if stage_id.startswith("mem_") else "Copilot"


class Stages:
    """Stage code and name of a 作业's stage, found as maa-cli's `copilot` finds them (get_stage_info): a file of
    `Arknights-Tile-Pos/` whose name starts with the stage id, the last resource folder that has one winning. Within a
    folder the stage's own file comes before a variant (`#f#`, the tough one). The folder listings are cached by mtime."""

    def __init__(self, dirs: Callable[[], list[Path]]) -> None:
        self._dirs = dirs
        self._listings: dict[Path, tuple[int, list[str]]] = {}
        self._found: dict[tuple[str, int, int], dict[str, str] | None] = {}
        self._lock = threading.Lock()

    def _listing(self, folder: Path) -> list[str]:
        try:
            mtime = folder.stat().st_mtime_ns
        except OSError:
            return []
        cached = self._listings.get(folder)
        if cached and cached[0] == mtime:
            return cached[1]
        try:
            names = sorted(name for name in os.listdir(folder) if name.endswith("json"))
        except OSError:
            names = []
        self._listings[folder] = (mtime, names)
        return names

    def find(self, stage_name: str) -> dict[str, str] | None:
        if not isinstance(stage_name, str) or not stage_name:
            return None
        with self._lock:
            hit: Path | None = None
            for directory in self._dirs():
                folder = directory / "Arknights-Tile-Pos"
                names = [name for name in self._listing(folder) if name.startswith(stage_name)]
                if names:
                    own = [name for name in names if name.startswith((f"{stage_name}-", f"{stage_name}."))]
                    hit = folder / (own or names)[0]
            if hit is None:
                return None
            try:
                stat = hit.stat()
            except OSError:
                return None
            key = (str(hit), stat.st_mtime_ns, stat.st_size)
            if key not in self._found:
                self._found[key] = self._read(hit, stat.st_size)
            return self._found[key]

    @staticmethod
    def _read(path: Path, size: int) -> dict[str, str] | None:
        if size > MAX_TILE_FILE:
            return None
        try:
            doc = strict_json(path.read_bytes())
        except (OSError, ValueError, RecursionError):
            return None
        if not isinstance(doc, dict) or not isinstance(doc.get("code"), str):
            return None
        return {key: doc[key] for key in ("code", "name", "stageId") if isinstance(doc.get(key), str)}


def paradox_operator(stage: dict[str, str] | None, content: dict[str, Any], names: dict[str, dict[str, str]]) -> dict[str, str] | None:
    """The operator a 悖论模拟 作业 is for: its stage id is `mem_<code name>_<n>` (the GUI takes stageId[4..^2]) and
    `names` maps code names to operators (ResourceIndex.paradox_names_sync)."""
    stage_id = stage["stageId"] if stage and stage.get("stageId") else str(content.get("stage_name", ""))
    if not stage_id.startswith("mem_") or len(stage_id) <= 6:
        return None
    return names.get(stage_id[4:-2])


def jobs_of(options: Any, task_type: str) -> list[dict[str, Any]]:
    """The 作业 of an entry's options (`jobs`: rows of {"id", "raid"?}); ValidationError with the field otherwise."""
    jobs = options.get("jobs") if isinstance(options, dict) else None
    if jobs is None or jobs == []:
        raise ValidationError("no 作业 is loaded: paste a code from prts.plus and load it", "options.jobs")
    if not isinstance(jobs, list) or len(jobs) > MAX_JOBS:
        raise ValidationError(f"options.jobs must be a list of at most {MAX_JOBS} 作业", "options.jobs")
    rows = []
    for index, row in enumerate(jobs):
        where = f"options.jobs.{index}"
        if not isinstance(row, dict) or set(row) - {"id", "raid"} or job_id(row.get("id")) is None:
            raise ValidationError(f'{where} must be {{"id": <作业 number>, "raid": true|false}}', where)
        if not isinstance(row.get("raid", False), bool):
            raise ValidationError(f"{where}.raid must be true or false", f"{where}.raid")
        rows.append({"id": row["id"], "raid": row.get("raid", False) is True and task_type == "Copilot"})
    if task_type == "SSSCopilot" and len(rows) > 1:
        raise ValidationError("保全派驻 runs one 作业", "options.jobs")
    return rows


def task_params(task_type: str, options: dict[str, Any], fields: list[dict[str, Any]], files: dict[int, Path]) -> dict[str, Any]:
    """The params of the maa-cli task (DESIGN 7.3): the entry's options with its fields' defaults, pruned as every form's
    (`show_if`, `omit`), then the 作业 as MaaCore takes them. One 作业 is `filename`; several (or one 自动战斗 with 突袭)
    are `copilot_list` items `{"id", "filename", "is_raid"}` as the GUI sends them (its AsstCopilotTask.MultiTask; no
    `nav_name_override`, so MaaCore takes the stage code from the map), or 悖论模拟's `list` of `{"id", "filename"}`."""
    jobs = jobs_of(options, task_type)
    opts = {key: deep_copy(value) for key, value in options.items() if key != "jobs"}
    for item in fields:
        if not has_path(opts, item["key"]):
            set_path(opts, item["key"], deep_copy(item.get("default")))
    params = sent_params(opts, fields)
    path = {number: str(file) for number, file in files.items()}
    if task_type == "ParadoxCopilot":
        if len(jobs) == 1:
            return {**params, "filename": path[jobs[0]["id"]]}
        return {**params, "list": [{"id": index, "filename": path[row["id"]]} for index, row in enumerate(jobs)]}
    if task_type == "SSSCopilot" or (len(jobs) == 1 and not jobs[0]["raid"]):
        return {**params, "filename": path[jobs[0]["id"]]}
    params.pop("loop_times", None)  # MaaCore reads it for one 作业 only, as maa-cli drops it for a list
    return {**params, "copilot_list": [{"id": index, "filename": path[row["id"]], "is_raid": row["raid"]} for index, row in enumerate(jobs)]}


def referenced_ids(niuza_options: Any, queue_tasks: Iterable[Any] = ()) -> set[int]:
    """Every 作业 a stored option names, and every file of the folder that a task of the list names by path."""
    found: set[int] = set()
    for options in niuza_options.values() if isinstance(niuza_options, dict) else []:
        jobs = options.get("jobs") if isinstance(options, dict) else None
        for row in jobs if isinstance(jobs, list) else []:
            if isinstance(row, dict) and job_id(row.get("id")) is not None:
                found.add(row["id"])
    for task in queue_tasks:
        text = json.dumps(task.get("params") if isinstance(task, dict) else None, ensure_ascii=False)
        found.update(int(number) for number in re.findall(r"copilot[/\\\\]+([1-9][0-9]{0,9})\.json", text) if job_id(int(number)) is not None)
    return found


class Copilots:
    """The 作业 files and the outside address. `names()` gives 悖论模拟's operators by code name."""

    def __init__(self, folder: Path, url: str, dirs: Callable[[], list[Path]], names: Callable[[], dict[str, dict[str, str]]], clock: Callable[[], float] | None = None) -> None:
        self.folder = folder
        self.url = url
        self.stages = Stages(dirs)
        self.names = names
        self.clock = clock or time.time
        self._write_lock = threading.Lock()

    def path(self, number: int) -> Path:
        assert job_id(number) is not None
        return self.folder / f"{number}.json"

    # The outside address ---------------------------------------------------------------------------------------------

    async def _get(self, client: httpx.AsyncClient, url: str, number: int, what: str) -> Any:
        """One answer of prts.plus, its `status_code` 200 checked; CopilotError for every way it can fail."""
        try:
            async with client.stream("GET", url) as response:
                body = bytearray()
                if response.status_code == 200:
                    async for chunk in response.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_ANSWER:
                            raise CopilotError(502, "invalid", f"prts.plus's answer for {what} {number} is larger than {MAX_ANSWER // 1024 // 1024} MiB", id=number)
        except httpx.TimeoutException:
            raise CopilotError(504, "network", "prts.plus did not answer in time") from None
        except httpx.HTTPError as exc:
            raise CopilotError(502, "network", f"cannot reach prts.plus ({type(exc).__name__})") from None
        if response.status_code == 404:
            raise CopilotError(404, "not_found", f"prts.plus has no {what} {number}", id=number, set=what == "set")
        if response.status_code != 200:
            raise CopilotError(502, "invalid", f"prts.plus answered HTTP {response.status_code}", id=number)
        try:
            answer = strict_json(bytes(body))
        except (ValueError, RecursionError):
            raise CopilotError(502, "invalid", f"prts.plus's answer for {what} {number} is not JSON", id=number) from None
        status = answer.get("status_code") if isinstance(answer, dict) else None
        if status == 404 or (status == 200 and isinstance(answer, dict) and answer.get("data") is None):
            raise CopilotError(404, "not_found", f"prts.plus has no {what} {number}", id=number, set=what == "set")
        if status != 200:
            raise CopilotError(502, "invalid", f"prts.plus's answer for {what} {number} is not a 作业 (status_code {str(status)[:20]})", id=number)
        return answer

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False, headers={"User-Agent": f"maa-webui/{__version__}", "Accept": "application/json"})

    async def _fetch_job(self, client: httpx.AsyncClient, number: int) -> dict[str, Any]:
        answer = await self._get(client, f"{self.url}/copilot/get/{number}", number, "作业")
        try:
            return job_from_answer(answer)
        except ValueError as exc:
            raise CopilotError(502, "invalid", f"prts.plus's 作业 {number} is not usable: {exc}", id=number) from None

    def _check_url(self) -> None:
        if not self.url:
            raise CopilotError(503, "not_configured", "no address of prts.plus is set (MAA_WEBUI_COPILOT_URL)")

    # Files ----------------------------------------------------------------------------------------------------------

    def _write(self, number: int, content: dict[str, Any]) -> None:
        with self._write_lock:
            atomic_write_bytes(self.path(number), json.dumps(content, ensure_ascii=False).encode("utf-8"))

    def read(self, number: int) -> dict[str, Any] | None:
        """A stored 作业, or None when it is missing or not usable."""
        path = self.path(number)
        try:
            if path.stat().st_size > MAX_ANSWER:
                return None
            return check_content(strict_json(path.read_bytes()))
        except (OSError, ValueError, RecursionError):
            return None

    def describe(self, number: int, content: dict[str, Any]) -> dict[str, Any]:
        stage = self.stages.find(str(content.get("stage_name", "")))
        operator = paradox_operator(stage, content, self.names()) if kind_of(content, stage) == "ParadoxCopilot" else None
        return summary(number, content, stage, operator)

    def summaries(self, numbers: list[int]) -> dict[str, Any]:
        items: dict[str, Any] = {}
        for number in numbers:
            content = self.read(number)
            items[str(number)] = self.describe(number, content) if content is not None else None
        return {"items": items}

    def prune(self, keep: set[int]) -> int:
        """Above MAX_FILES files, remove those that `keep` does not name and that are older than KEEP_SECONDS."""
        try:
            names = [name for name in os.listdir(self.folder) if FILE_RE.fullmatch(name)]
        except OSError:
            return 0
        if len(names) <= MAX_FILES:
            return 0
        removed = 0
        now = self.clock()
        for name in names:
            path = self.folder / name
            with contextlib.suppress(OSError):
                if int(name[:-5]) not in keep and now - path.stat().st_mtime > KEEP_SECONDS:
                    path.unlink()
                    removed += 1
        if removed:
            log.info("copilot: removed %d 作业 files no option refers to", removed)
        return removed

    # Loading a code ------------------------------------------------------------------------------------------------

    def _check_kind(self, task_type: str, numbers_and_kinds: list[tuple[int, str]]) -> None:
        kinds = {kind for _, kind in numbers_and_kinds}
        if kinds == {task_type}:
            return
        if len(kinds) == 1:
            right = kinds.pop()
            first = numbers_and_kinds[0][0]
            raise CopilotError(400, "wrong_kind", f"this 作业 is for {ENTRY_LABELS[right]} ({right}), not {ENTRY_LABELS[task_type]}", entry=right, id=first)
        raise CopilotError(400, "mixed_set", "the set mixes 作业 of different kinds; a battle list takes one kind")

    async def load(self, task_type: str, code: Any) -> dict[str, Any]:
        """Download what a code names, check that it is for this entry, keep its files. Returns the rows for the entry's
        list (自动战斗: one per difficulty of each 作业 of a set, as the GUI adds them), the summaries and the set."""
        kind, number = parse_code(code)
        if kind == "set" and task_type == "SSSCopilot":
            raise CopilotError(400, "set_not_supported", "保全派驻 runs one 作业: a set cannot be used here")
        self._check_url()
        async with self._client() as client:
            if kind == "job":
                contents = {number: await self._fetch_job(client, number)}
                found = [number]
                about = None
                skipped: list[int] = []
            else:
                answer = await self._get(client, f"{self.url}/set/get?id={number}", number, "set")
                try:
                    about = set_from_answer(answer)
                except ValueError as exc:
                    raise CopilotError(502, "invalid", f"prts.plus's set {number} is not usable: {exc}", id=number) from None
                if not about["ids"]:
                    raise CopilotError(400, "empty_set", f"the set {number} holds no 作业", id=number)
                if len(about["ids"]) > MAX_JOBS:
                    raise CopilotError(400, "too_many", f"the set holds {len(about['ids'])} 作业; a battle list takes at most {MAX_JOBS}", count=len(about["ids"]), max=MAX_JOBS)
                gate = asyncio.Semaphore(FETCH_AT_ONCE)

                async def member(item: int) -> dict[str, Any] | None:
                    async with gate:
                        try:
                            return await self._fetch_job(client, item)
                        except CopilotError as exc:
                            if exc.code == "not_found":
                                return None  # deleted from prts.plus since it was put into the set; the GUI goes on too
                            raise

                results = await asyncio.gather(*(member(item) for item in about["ids"]))
                contents = {item: content for item, content in zip(about["ids"], results, strict=True) if content is not None}
                skipped = [item for item, content in zip(about["ids"], results, strict=True) if content is None]
                found = list(contents)
                if not found:
                    raise CopilotError(404, "not_found", f"none of the 作业 of set {number} is on prts.plus any more", id=number, set=True)
        described = {item: await asyncio.to_thread(self.describe, item, content) for item, content in contents.items()}
        self._check_kind(task_type, [(item, described[item]["kind"]) for item in found])
        rows = []
        for item in found:
            difficulty = described[item]["difficulty"]
            if task_type != "Copilot":
                rows.append({"id": item})
            elif kind == "job":
                rows.append({"id": item, "raid": difficulty == 2})
            else:
                if difficulty & 1 or not difficulty & 2:
                    rows.append({"id": item, "raid": False})
                if difficulty & 2:
                    rows.append({"id": item, "raid": True})
        if len(rows) > MAX_JOBS:
            raise CopilotError(400, "too_many", f"the set gives {len(rows)} battles; a battle list takes at most {MAX_JOBS}", count=len(rows), max=MAX_JOBS)
        await asyncio.to_thread(self.folder.mkdir, parents=True, exist_ok=True)
        for item, content in contents.items():
            await asyncio.to_thread(self._write, item, content)
        result: dict[str, Any] = {"kind": kind, "jobs": rows, "items": {str(item): described[item] for item in found}, "set": None, "skipped": skipped}
        if about is not None:
            result["set"] = {"id": number, "name": clip(about["name"], TITLE_MAX), "description": clip(about["description"], DETAILS_MAX)}
        return result

    # A run ----------------------------------------------------------------------------------------------------------

    async def files(self, task_type: str, numbers: list[int]) -> dict[int, Path]:
        """The files of a run's 作业. One that is gone (removed by hand, or the data folder copied without it) is
        downloaded again; every one must still be of the entry's kind."""
        files: dict[int, Path] = {}
        missing = []
        kinds = []
        for number in dict.fromkeys(numbers):
            content = await asyncio.to_thread(self.read, number)
            if content is None:
                missing.append(number)
            else:
                kinds.append((number, (await asyncio.to_thread(self.describe, number, content))["kind"]))
                files[number] = self.path(number)
        if missing:
            self._check_url()
            async with self._client() as client:
                for number in missing:
                    content = await self._fetch_job(client, number)
                    kinds.append((number, (await asyncio.to_thread(self.describe, number, content))["kind"]))
                    await asyncio.to_thread(self.folder.mkdir, parents=True, exist_ok=True)
                    await asyncio.to_thread(self._write, number, content)
                    files[number] = self.path(number)
            log.info("copilot: downloaded again for this run: %s", ", ".join(map(str, missing)))
        self._check_kind(task_type, kinds)
        return {number: files[number].absolute() for number in files}

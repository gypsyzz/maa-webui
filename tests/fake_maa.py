"""A stand-in for the maa-cli binary, used by the tests and for trying the app without a device.

Prints maa-cli style lines (`[YYYY-MM-DD HH:MM:SS LEVEL] message`), sleeps between them and exits cleanly on SIGTERM.
Each task of a run is MaaCore's task chain of its type, printed as maa-cli 0.7.8 does: `<type> Start`, then
`<type> Completed` (or `<type> Error`).

Environment:
  FAKE_MAA_SLEEP   seconds between lines (default 0.05)
  FAKE_MAA_HOLD    seconds to keep running after the tasks (default 0)
  FAKE_MAA_TICK    seconds between `tick N` lines while it holds (default: none), to see that it stands still while paused
  FAKE_MAA_MODE    `normal`, `ignore-term` (SIGTERM is ignored, so only SIGKILL ends it) or `fail` (exit code 1)
  FAKE_MAA_RECORD  file to append one JSON line per call to: argv, the MAA_* environment and the rendered files
  FAKE_MAA_CORE_VERSION  MaaCore version printed by `version` (default v0.0.0-fake)
  FAKE_MAA_NO_SELF_UPDATE  when set, `self update` fails with exit code 1, like a maa-cli built without the self-updater
  FAKE_MAA_LIBRARY_DIR  printed by `dir library`; unset, `dir library` fails like a maa-cli without MaaCore
  FAKE_MAA_DEPOT   JSON list of depot scans (`{"<item id>": count}`), one per Depot task of the run: printed as maa-cli
                   prints MaaCore's callbacks, `Depot: ` and pretty JSON, first half the items unfinished, then all done
  FAKE_MAA_DEPOT_MODE  `complete` (default), `interrupted` (maa ends with exit code 1 in the middle of the last result),
                   `interleaved` (another line in the middle of each result) or `malformed` (the last result is not JSON)
  FAKE_MAA_DROPS   JSON list, one per Fight task, of its battles, each a list of [name, count]: a `Drops:` line per
                   battle, then maa-cli's summary of the Fight with every battle's drops and the total
  MAA_WEBUI_STOCK_PLANS, MAA_WEBUI_STOCK_RUNS (set by the web UI for 库存合成): each Custom task with
                   MiniGame@MaterialSynthesis@Begin counts; for ours the hook's request line is printed and its plan
                   (up to 10 s) is recorded (`plans` in FAKE_MAA_RECORD, one line per plan) and its want lines printed
  FAKE_MAA_CRAFTED JSON list of [units, item id] printed as the hook's crafted lines after each plan of ours
  FAKE_MAA_ERRORS  JSON list of positions (from 0) in the task file whose chain ends with `<type> Error`
  FAKE_MAA_GATE, FAKE_MAA_GATE_TYPE  a file and a task type: each task of that type waits after its Start line until
                   the file exists (at most 10 s; SIGTERM ends the wait like any other)
  FAKE_MAA_PERMITS JSON list, one per Recruit task, of {"text", "score", "taps"} or null: written to MaaCore's own log
                   (`$MAA_STATE_DIR/debug/asst.log`) as MaaCore v6.23.4 writes its callbacks: the chain's start, the
                   reading of the recruitment permits (none for null or without "text"), "taps" RecruitConfirm taps
                   and the chain's end, before maa-cli's `Recruit Completed` (DESIGN 9.7)
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any


def line(level: str, text: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')} {level:<5}] {text}", flush=True)


def read(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def record(args: list[str]) -> None:
    target = os.environ.get("FAKE_MAA_RECORD")
    if not target:
        return
    config_dir = Path(os.environ.get("MAA_CONFIG_DIR", "."))
    entry = {
        "argv": args,
        "MAA_CONFIG_DIR": os.environ.get("MAA_CONFIG_DIR"),
        "MAA_STATE_DIR": os.environ.get("MAA_STATE_DIR"),
        "MAA_LOG": os.environ.get("MAA_LOG"),
        "LD_PRELOAD": os.environ.get("LD_PRELOAD"),
        "MAA_WEBUI_SYNTHESIS_COUNT": os.environ.get("MAA_WEBUI_SYNTHESIS_COUNT"),
        "pgid_is_own": os.getpgid(0) == os.getpid(),
    }
    if args[:1] == ["run"] and len(args) > 1:
        entry["run"] = read(config_dir / "tasks" / f"{args[1]}.json")
        entry["profile"] = read(config_dir / "profiles" / "default.json")
        user_resource = config_dir / "resource"
        entry["user_resource"] = sorted(str(path.relative_to(user_resource)) for path in user_resource.rglob("*") if path.is_file()) if user_resource.is_dir() else None
        entry["MAA_WEBUI_SYNTHESIS_READINGS"] = os.environ.get("MAA_WEBUI_SYNTHESIS_READINGS")
        # Every variable meant for the hook (DESIGN 7.1, 7.2), so a test can show that a run without the hook has none.
        entry["hook_env"] = sorted(key for key in os.environ if key.startswith(("MAA_WEBUI_SYNTHESIS_", "MAA_WEBUI_STOCK_")))
    with open(target, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")


def depot_result(items: dict[str, int], done: bool, mode: str) -> None:
    """What maa-cli 0.7.8 prints for a Depot `SubTaskExtraInfo` of MaaCore v6.23.4 (DepotRecognitionTask::callback_analyze_result)."""
    message = {"class": "asst::DepotRecognitionTask", "details": {"data": json.dumps(items, separators=(",", ":")), "done": done}, "first": ["DepotRecognitionTask"], "pre_task": "", "subtask": "DepotRecognitionTask", "taskchain": "Depot", "taskid": 12, "uuid": "fake-uuid", "what": "DepotInfo"}
    text = json.dumps(message, indent=2, ensure_ascii=False)
    lines = text.split("\n")
    if mode == "malformed" and done:
        text = text.replace('"done": true', '"done": true,')
    elif mode == "interrupted" and done:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')} INFO ] Depot: " + "\n".join(lines[: len(lines) // 2]), flush=True)
        os._exit(1)
    elif mode == "interleaved":
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')} INFO ] Depot: " + "\n".join(lines[:3]), flush=True)
        line("INFO", "another message in between")
        print("\n".join(lines[3:]), flush=True)
        return
    line("INFO", "Depot: " + text)


def depot_scan(items: dict[str, int], mode: str) -> None:
    half = dict(list(items.items())[: max(1, len(items) // 2)])
    depot_result(half, False, mode)
    time.sleep(0.01)
    depot_result(items, True, mode)


def drops_text(drops: list[list[Any]]) -> str:
    return ", ".join(f"{name} × {count}" for name, count in drops) or "none"


def fight_summary(battles: list[list[list[Any]]]) -> None:
    """maa-cli's summary of a Fight (callback/summary.rs, FightDetail): printed to stdout without a prefix."""
    total: dict[str, int] = {}
    print("Summary")
    print("----------------------------------------")
    print("[Fight] 12:00:00 - 12:05:00 (5m) Completed")
    print(f"Fight 1-7 {len(battles)} times, drops:")
    for index, battle in enumerate(battles, 1):
        print(f"{index}. {drops_text(battle)}")
        for name, count in battle:
            total[str(name)] = total.get(str(name), 0) + int(count)
    print("total drops: " + drops_text([[name, count] for name, count in sorted(total.items())]), flush=True)


def stock_plan(number: int) -> None:
    """What the hook does for one of the web UI's runs (native/stock_craft.c): ask, wait for the plan, then craft."""
    line("INFO", f"stock crafting: asking for plan {number}")
    path = Path(os.environ["MAA_WEBUI_STOCK_PLANS"]) / f"{number}.plan"
    deadline = time.monotonic() + 10
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    text = path.read_text(encoding="utf-8") if path.exists() else None
    target = os.environ.get("FAKE_MAA_RECORD")
    if target:
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"plan": number, "text": text}) + "\n")
    for row in (text or "").splitlines():
        if row.startswith("want "):
            line("INFO", f"stock crafting: {row}")
    for units, item in json.loads(os.environ.get("FAKE_MAA_CRAFTED") or "[]"):
        line("INFO", f"stock crafting: crafted {units} [{item}] ({units}/{units})")


def asst_log(what: str, message: dict[str, Any]) -> None:
    """One callback in MaaCore's own log, as Assistant::append_callback writes it; maa-cli prints none of these."""
    path = Path(os.environ.get("MAA_STATE_DIR", ".")) / "debug" / "asst.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)) + f".{int(now % 1 * 1000):03d}"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"[{stamp}][TRC][Px{os.getpid()}][Tx1] ProcessTask::run | enter\n")
        handle.write(f"[{stamp}][INF][Px{os.getpid()}][Tx1] Assistant::append_callback | {what} {json.dumps(message, ensure_ascii=False, separators=(',', ':'))}\n")


def recruit_chain(taskid: int, spec: Any, error: bool) -> None:
    """What MaaCore logs of a Recruit chain that reads the permits (its task file, DESIGN 9.7) and confirms `taps` slots."""
    spec = spec if isinstance(spec, dict) else {}
    head = {"taskchain": "Recruit", "taskid": taskid, "uuid": "fake-uuid"}
    sub = {"class": "asst::ProcessTask", "subtask": "ProcessTask", **head}
    asst_log("TaskChainStart", head)
    if spec.get("text") is not None:
        result = {"rect": [790, 24, 87, 30], "score": spec.get("score", 0.999993), "text": spec["text"]}
        details = {"action": "DoNothing", "algorithm": "OcrDetect", "exec_times": 1, "max_times": 2147483647, "result": result, "task": "MaaWebuiPermitsCount"}
        asst_log("SubTaskStart", {**sub, "details": details, "first": ["RecruitBegin"], "pre_task": "MaaWebuiPermitsPage"})
    for _ in range(int(spec.get("taps", 0))):
        details = {"action": "ClickSelf", "algorithm": "MatchTemplate", "exec_times": 1, "max_times": 2147483647, "result": {"rect": [888, 556, 182, 51], "score": 0.980917, "template": "RecruitConfirm.png"}, "task": "RecruitConfirm"}
        asst_log("SubTaskStart", {**sub, "details": details, "first": ["RecruitConfirm"], "pre_task": ""})
    asst_log("TaskChainError" if error else "TaskChainCompleted", head)


def on_term(signum: int, frame: object) -> None:
    line("ERROR", "Interrupted by user!")
    sys.exit(1)


def main() -> int:
    args = sys.argv[1:]
    mode = os.environ.get("FAKE_MAA_MODE", "normal")
    pause = float(os.environ.get("FAKE_MAA_SLEEP", "0.05"))
    hold = float(os.environ.get("FAKE_MAA_HOLD", "0"))
    signal.signal(signal.SIGTERM, signal.SIG_IGN if mode == "ignore-term" else on_term)
    record(args)

    if args[:1] == ["version"]:
        print("maa-cli v0.0.0-fake")
        print(f"MaaCore {os.environ.get('FAKE_MAA_CORE_VERSION', 'v0.0.0-fake')}")
        return 0
    if args[:2] == ["dir", "library"]:
        if not os.environ.get("FAKE_MAA_LIBRARY_DIR"):
            print("Error: MaaCore not found", file=sys.stderr)
            return 1
        print(os.environ["FAKE_MAA_LIBRARY_DIR"])
        return 0
    if args[:2] == ["self", "update"] and os.environ.get("FAKE_MAA_NO_SELF_UPDATE"):
        print("Error: this maa-cli was built without the self-updater", file=sys.stderr, flush=True)
        return 1
    if args[:1] in (["hot-update"], ["update"]) or args[:2] == ["self", "update"]:
        line("INFO", f"fake {' '.join(args)}: checking")
        time.sleep(pause)
        line("INFO", f"fake {' '.join(args)}: up to date")
        return 0
    if args[:1] == ["run"] and len(args) > 1:
        doc = read(Path(os.environ.get("MAA_CONFIG_DIR", ".")) / "tasks" / f"{args[1]}.json")
        if not isinstance(doc, dict):
            print("Error: Failed to find task file!", file=sys.stderr, flush=True)
            return 1
        line("INFO", "Connected")
        scans = json.loads(os.environ.get("FAKE_MAA_DEPOT") or "[]")
        stock_runs = {int(number) for number in (os.environ.get("MAA_WEBUI_STOCK_RUNS") or "").split(",") if number.isdigit()}
        counted = 0
        fights = json.loads(os.environ.get("FAKE_MAA_DROPS") or "[]")
        errors = json.loads(os.environ.get("FAKE_MAA_ERRORS") or "[]")
        gate = Path(os.environ["FAKE_MAA_GATE"]) if os.environ.get("FAKE_MAA_GATE") else None
        permits = json.loads(os.environ.get("FAKE_MAA_PERMITS") or "[]")
        summaries = []
        for position, task in enumerate(doc.get("tasks", [])):
            chain = task.get("type")
            line("INFO", f"{chain} Start")
            time.sleep(pause)
            if gate is not None and chain == os.environ.get("FAKE_MAA_GATE_TYPE"):
                deadline = time.monotonic() + 10
                while not gate.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
            if task.get("type") == "Depot" and scans:
                depot_scan(scans.pop(0), os.environ.get("FAKE_MAA_DEPOT_MODE", "complete"))
            names = (task.get("params") or {}).get("task_names") or []
            if task.get("type") == "Custom" and "MiniGame@MaterialSynthesis@Begin" in names:
                counted += 1
                if counted in stock_runs:
                    stock_plan(counted)
            if task.get("type") == "Fight" and fights:
                summaries.append(fights.pop(0))
                for battle in summaries[-1]:
                    line("INFO", "Drops: " + drops_text(battle))
            if chain == "Recruit" and permits:
                recruit_chain(position + 1, permits.pop(0), position in errors)
            if position in errors:
                line("ERROR", f"{chain} Error")
            else:
                line("INFO", f"{chain} Completed")
        for battles in summaries:
            fight_summary(battles)
        sys.stdout.write("\x1b[33m[" + time.strftime("%Y-%m-%d %H:%M:%S") + " \x1b[33mWARN \x1b[0m] colored warning\x1b[0m\n")
        sys.stdout.flush()
        print("Summary: all tasks done", file=sys.stderr, flush=True)
        deadline = time.monotonic() + hold
        tick = float(os.environ.get("FAKE_MAA_TICK") or 0)
        ticks = 0
        next_tick = time.monotonic() + tick
        while time.monotonic() < deadline:
            time.sleep(min(0.05, tick) if tick else 0.05)
            if tick and time.monotonic() >= next_tick:
                ticks += 1
                line("INFO", f"tick {ticks}")
                next_tick = time.monotonic() + tick
        if mode == "fail":
            line("ERROR", "Some error occurred during running task!")
            return 1
        line("INFO", "AllTasksCompleted")
        return 0
    print(f"error: unexpected arguments {args}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

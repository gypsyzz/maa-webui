"""Fixtures for the tests: a small catalog, a small MAA resource, and wrapper scripts for the fake maa and adb."""

from __future__ import annotations

import json
import logging
import os
import shlex
import socket
import sys
import tempfile
import threading
import time
import unittest
import warnings
from pathlib import Path
from typing import Any

TESTS_DIR = Path(__file__).resolve().parent
REPO_DIR = TESTS_DIR.parent
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

warnings.filterwarnings("ignore", message=".*httpx.*")
logging.getLogger("maa_webui").setLevel(logging.CRITICAL)

from maa_webui.constants import TASK_TYPES  # noqa: E402
from maa_webui.settings import Settings  # noqa: E402


def write_json(path: Path, value: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def i18n(zh: str, en: str) -> dict[str, str]:
    return {"zh": zh, "en": en}


def make_catalog(root: Path) -> Path:
    """A catalog with a few task types (Fight and Infrast with a weekly schedule), one 牛杂 entry per build kind and two permanent stages."""
    tasks = root / "tasks"
    write_json(tasks / "StartUp.json", {"type": "StartUp", "label": i18n("开始唤醒", "Start Up"), "addable": True, "defaults": {"start_game_enabled": True}, "fields": [{"key": "start_game_enabled", "kind": "bool", "label": i18n("启动游戏", "Start game"), "default": False}]})
    write_json(
        tasks / "Fight.json",
        {
            "type": "Fight",
            "label": i18n("理智作战", "Combat"),
            "addable": True,
            "weekly_schedule": True,
            "defaults": {"stage": "", "medicine": 0},
            "fields": [
                {"key": "stage", "kind": "string", "label": i18n("关卡选择", "Stage"), "default": "", "options_from": "stages"},
                {"key": "medicine", "kind": "int", "label": i18n("理智药", "Medicine"), "default": 0, "min": 0},
                {"key": "drops.30012", "kind": "int", "label": i18n("掉落", "Drops"), "default": 0, "tab": "advanced", "show_if": {"key": "medicine", "ne": 0}},
            ],
        },
    )
    write_json(tasks / "Recruit.json", {"type": "Recruit", "label": i18n("自动公招", "Recruit"), "addable": True, "defaults": {"select": [4], "confirm": [3, 4]}, "fields": []})
    write_json(tasks / "Infrast.json", {"type": "Infrast", "label": i18n("基建换班", "Infrast"), "addable": True, "weekly_schedule": True, "defaults": {"facility": ["Mfg"]}, "fields": []})
    write_json(tasks / "Mall.json", {"type": "Mall", "label": i18n("信用收支", "Mall"), "addable": True, "defaults": {"shopping": True}, "fields": []})
    write_json(tasks / "Award.json", {"type": "Award", "label": i18n("领取奖励", "Award"), "addable": True, "defaults": {"award": True}, "fields": []})
    write_json(tasks / "Roguelike.json", {"type": "Roguelike", "label": i18n("自动肉鸽", "Roguelike"), "addable": True, "defaults": {"theme": "Sami"}, "fields": []})
    write_json(tasks / "Reclamation.json", {"type": "Reclamation", "label": i18n("生息演算", "Reclamation"), "addable": True, "defaults": {"theme": "Tales"}, "fields": []})
    write_json(tasks / "CloseDown.json", {"type": "CloseDown", "label": i18n("关闭游戏", "Close Down"), "addable": True, "defaults": {}, "fields": []})
    write_json(
        tasks / "StrongholdProtocol.json",
        {
            "type": "StrongholdProtocol",
            "label": i18n("卫戍协议", "Stronghold Protocol"),
            "addable": True,
            "defaults": {"mode": "badge", "runs": 1},
            "fields": [
                {"key": "mode", "kind": "enum", "label": i18n("模式", "Mode"), "default": "badge", "options": [{"value": "badge", "label": i18n("刷角标", "Badge")}, {"value": "score", "label": i18n("刷分", "Score")}]},
                {"key": "target", "kind": "int", "label": i18n("目标", "Target"), "default": 3, "show_if": {"key": "mode", "eq": "badge"}},
                {"key": "runs", "kind": "int", "label": i18n("局数", "Runs"), "default": 1},
            ],
        },
    )
    write_json(tasks / "SingleStep.json", {"type": "SingleStep", "label": i18n("单步", "Single step"), "addable": False, "defaults": {}, "fields": []})
    write_json(tasks / "_order.json", ["StartUp", "Fight", "Recruit", "Infrast", "Mall", "Award", "Roguelike", "Reclamation", "CloseDown", "StrongholdProtocol"])
    write_json(
        root / "minigames.json",
        {
            "categories": [{"key": "current_event", "label": i18n("当前活动", "Current event")}, {"key": "permanent_feature", "label": i18n("常驻功能", "Permanent features")}, {"key": "permanent", "label": i18n("常驻活动", "Permanent")}],
            "event_shop_presets": [
                {"key": "lmd", "label": i18n("龙门币", "LMD"), "keyword": {"Official": "龙门币", "Bilibili": "龙门币", "txwy": "龍門幣", "YoStarEN": "LMD", "YoStarJP": "龍門幣", "YoStarKR": "용문폐"}},
                {"key": "furniture", "label": i18n("家具", "Furniture"), "keyword": {"Official": "家具", "Bilibili": "家具", "txwy": "傢俱", "YoStarEN": "Furniture Part", "YoStarJP": "家具", "YoStarKR": "가구 부품"}},
            ],
            "entries": [
                {"value": "SS@Store@Begin", "label": i18n("活动商店", "Event shop"), "tip": i18n("提示", "Tip"), "category": "permanent_feature", "build": "event_shop", "check_task": "SS@Store@Begin", "spends_currency": True, "fields": [{"key": "custom", "kind": "string", "label": i18n("自定义", "Custom"), "default": ""}, {"key": "presets", "kind": "multi", "label": i18n("预设", "Presets"), "default": [], "options": [{"value": "lmd", "label": i18n("龙门币", "LMD")}, {"value": "furniture", "label": i18n("家具", "Furniture")}]}]},
                {"value": "GreenTicket@Store@Begin", "label": i18n("绿票商店", "Green ticket shop"), "category": "permanent_feature", "build": "plain", "check_task": "GreenTicket@Store@Begin", "spends_currency": True, "fields": []},
                {"value": "MiniGame@AutoRaisePotential@Begin", "label": i18n("自动提升潜能", "Raise potential"), "category": "permanent_feature", "build": "auto_raise_potential", "check_task": "MiniGame@AutoRaisePotential@Begin", "fields": [{"key": "use_normal_token", "kind": "bool", "label": i18n("普通信物", "Normal token"), "default": False}]},
                {"value": "MiniGame@SecretFront", "label": i18n("隐秘战线", "Secret front"), "category": "permanent", "build": "secret_front", "check_task": "MiniGame@SecretFront@Begin", "fields": [{"key": "ending", "kind": "enum", "label": i18n("结局", "Ending"), "default": "A", "options": [{"value": "A", "label": i18n("A", "A")}, {"value": "B", "label": i18n("B", "B")}]}, {"key": "event", "kind": "string", "label": i18n("事件", "Event"), "default": ""}]},
                {"value": "StrongholdProtocol@Farm@Begin", "label": i18n("卫戍协议", "Stronghold"), "category": "permanent", "build": "task", "task_type": "StrongholdProtocol", "fields": []},
                {"value": "MiniGame@MaterialSynthesis@Begin", "label": i18n("缺口材料合成", "Missing material synthesis"), "category": "permanent_feature", "build": "material_synthesis", "check_task": "MiniGame@MaterialSynthesis@Begin", "spends_currency": True, "fields": [{"key": "count", "kind": "int", "label": i18n("合成数量", "Number to craft"), "default": 0, "min": 0, "max": 999}]},
                {"value": "Missing@Thing", "label": i18n("缺失", "Missing"), "category": "permanent", "build": "plain", "check_task": "Missing@Thing", "fields": []},
            ],
        },
    )
    write_json(root / "stages.json", {"permanent": [{"value": "1-7", "label": i18n("1-7", "1-7"), "days": []}, {"value": "CE-6", "label": i18n("龙门币-6/5", "CE-6"), "days": [2, 4, 6, 7]}]})
    write_json(root / "i18n" / "zh.json", {"page.farm": "一键长草", "page.niuza": "牛杂"})
    write_json(root / "i18n" / "en.json", {"page.farm": "Farming", "page.niuza": "Mini games"})
    return root


def make_resource(root: Path) -> Path:
    write_json(root / "tasks" / "tasks.json", {"SS@Store@Begin": {}, "Store@Begin": {}, "MiniGame@SecretFront@Begin": {}, "MiniGame@AutoRaisePotential@Begin": {}, "MiniGame@PF@Begin": {}, "MiniGame@MaterialSynthesis@Begin": {}})
    # Navigation tasks of the open event in tests/stage_activity.json: DS-7 and DS-8, not DS-6.
    write_json(root / "tasks" / "Stages" / "DS.json", {"DS-7": {}, "DS-8": {}, "DS-7@SideStoryStage": {}, "DS-8@SideStoryStage": {}, "DS-OpenOpt": {}, "DS-Open": {}})
    write_json(root / "version.json", {"activity": {"name": "Test Event", "time": 0}, "last_updated": "2026-01-02 03:04:05.000"})
    # Items in the base resource (Official, Bilibili) and in YoStarEN's, and the stages' drops (resource/stages.json).
    for relative, names in (("item_index.json", ITEM_NAMES_ZH), ("global/YoStarEN/resource/item_index.json", ITEM_NAMES_EN)):
        write_json(root / relative, {item: {"name": name, "classifyType": "MATERIAL", "sortId": index} for index, (item, name) in enumerate(names.items())})

    def stage(code: str, stage_id: str, *normal: str) -> dict[str, Any]:
        drops = [{"dropType": "NORMAL_DROP", "itemId": item} for item in normal]
        return {"code": code, "stageId": stage_id, "apCost": 6, "dropInfos": [*drops, {"dropType": "EXTRA_DROP", "itemId": "2001"}, {"dropType": "FURNITURE", "itemId": "furni"}]}

    write_json(
        root / "stages.json",
        [
            stage("1-7", "main_01-07", "30012"),
            stage("4-10", "main_04-10", "30063"),
            stage("12-17", "main_12-15", "31053"),
            stage("12-17", "tough_12-15", "31053"),
            stage("10-4", "main_10-03", "30063"),
            stage("10-4", "tough_10-03", "30012"),
            stage("LS-6", "wk_kc_6", "2003", "2004"),
            stage("CE-6", "wk_melee_6"),
            stage("DS-8", "act_08", "31093"),
            stage("XX-1", "act_x", "act_token"),
        ],
    )
    # The operators of the 干员培养 list (battle_data.json): two of them, and a device that is no operator.
    chars = {
        "char_103_angel": {"name": "能天使", "name_en": "Exusiai", "profession": "SNIPER", "rarity": 6},
        "char_123_fang": {"name": "芬", "name_en": "Fang", "profession": "PIONEER", "rarity": 3},
        "trap_001_crate": {"name": "障碍物", "name_en": "Roadblock", "profession": "TRAP", "rarity": 1},
    }
    write_json(root / "battle_data.json", {"chars": chars, "ranges": {}})
    return root


ITEM_NAMES_ZH = {
    "30012": "固源岩",
    "30063": "全新装置",
    "31053": "化合切削液",
    "31093": "类凝结核",
    "31013": "凝胶",
    "4001": "龙门币",
    "2001": "基础作战记录",
    "3401": "家具零件",
    "5001": "声望",
    "3113": "碳素",
    "3261": "医疗芯片",
    "3231": "重装芯片",
    "3262": "医疗芯片组",
    "3232": "重装芯片组",
    "3263": "医疗双芯片",
    "3233": "重装双芯片",
    "3301": "技巧概要·卷1",
    "3302": "技巧概要·卷2",
    "3303": "技巧概要·卷3",
    "act_token": "活动代币",
    "act_coin": "固源岩",  # an event item named like a material: names map to numeric ids only
}
ITEM_NAMES_EN = {"30012": "Orirock Cube", "30063": "Integrated Device", "31093": "Coagulative Nodule", "31013": "Coagulating Gel", "4001": "LMD", "2001": "Drill Battle Record", "3401": "Furniture Part", "3261": "Medic Chip", "3231": "Defender Chip", "3301": "Skill Summary - 1"}


def make_wrapper(directory: Path, name: str, script: Path, extra: str = "") -> Path:
    path = directory / name
    body = f"#!/bin/sh\n{extra}exec {shlex.quote(sys.executable)} {shlex.quote(str(script))} \"$@\"\n"
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


def make_fake_maa(directory: Path, known_types: tuple[str, ...] = TASK_TYPES, user_resource: bool = True) -> Path:
    """Wrapper around fake_maa.py. The task type names go into a comment, so the binary scan finds exactly `known_types`;
    `user_resource` puts that profile key's name there too (a maa-cli that can load a user resource)."""
    comment = "# task types: " + " ".join(known_types) + "\n" if known_types else ""
    if user_resource:
        comment += "# profile keys: user_resource\n"
    return make_wrapper(directory, "maa", TESTS_DIR / "fake_maa.py", comment)


def make_fake_adb(directory: Path) -> Path:
    return make_wrapper(directory, "adb", TESTS_DIR / "fake_adb.py")


class TempDirMixin:
    """Gives each test `self.tmp`, a fresh directory, plus a catalog, a resource and the fakes inside it."""

    tmp: Path

    def make_tmp(self) -> Path:
        handle = tempfile.TemporaryDirectory(prefix="maa-webui-test-")
        assert isinstance(self, unittest.TestCase)
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name)
        return self.tmp

    def make_settings(self, **overrides: Any) -> Settings:
        tmp = self.tmp
        bin_dir = tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        values: dict[str, Any] = {
            "host": "127.0.0.1",
            "port": 3001,
            "data_dir": tmp / "data",
            "maa_bin": str(make_fake_maa(bin_dir)),
            "adb_bin": str(make_fake_adb(bin_dir)),
            "resource_dir": make_resource(tmp / "resource"),
            "catalog_dir": make_catalog(tmp / "catalog"),
            "activity_url": "http://127.0.0.1:9/StageActivityV2.json",
            # No stage table sources (DESIGN 6.4) unless a test names its own, and never the user's cache folder.
            "stage_table_urls": (),
            "shared_cache": tmp / "shared",
            # Never the machine's real Waydroid, systemd or docker: missing unless a test gives fakes (tests/test_waydroid.py,
            # tests/test_container.py).
            "waydroid_bin": str(tmp / "no-waydroid"),
            "docker_bin": str(tmp / "no-docker"),
            "systemd_run_bin": str(tmp / "no-systemd-run"),
            "stop_timeout": 2.0,
            "scheduler_interval": 3600.0,
            "start_scheduler": False,
            "extra_env": {"FAKE_MAA_SLEEP": "0.02", "FAKE_MAA_RECORD": str(tmp / "record.jsonl")},
        }
        values.update(overrides)
        return Settings(**values)

    def records(self) -> list[dict[str, Any]]:
        path = self.tmp / "record.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def env_without(*names: str) -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key not in names}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ServerThread:
    """An ASGI app served by uvicorn on 127.0.0.1, in a thread of its own, on a socket bound before the app is built (so
    the app can know its port, and parallel test runs never race for one). `factory(port)` builds the app. `stop` ends
    it like a service stop."""

    def __init__(self, factory: Any) -> None:
        import uvicorn

        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.app = factory(self.port)
        config = uvicorn.Config(self.app, log_level="critical", access_log=False, lifespan="on", proxy_headers=False, server_header=False, timeout_graceful_shutdown=1)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True)

    def start(self) -> ServerThread:
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("the test server did not start")
            time.sleep(0.01)
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(20)
        self.sock.close()

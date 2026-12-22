"""The questions of the installation and the readiness check (DESIGN 12.6), run by scripts/install.sh:

    python -m maa_webui.setup ask --plan FILE     the questions; writes FILE (the answers) after one confirmation
    python -m maa_webui.setup apply --plan FILE   writes local.env, instances, gateway.env and each config.json
    python -m maa_webui.setup check [--plan FILE] the readiness check, one verdict per user; asks nothing, changes nothing

Plain text prompts, every text in Chinese and English. EOF or Ctrl-C at any question ends `ask` with nothing written.
Programs (docker, waydroid, adb, loginctl, systemctl, xdg-open) run as argument lists with timeouts (devices.Tools);
names, addresses and ports are checked before use, and values go into env files quoted, so sourcing them runs nothing.
config.json is written only through the app's Store and its validation."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import ipaddress
import json
import os
import pwd
import re
import shlex
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from . import devices
from .catalog import CatalogLoader
from .connection import Adb
from .constants import CLIENT_TYPES
from .container import Container, ContainerError, adb_for, effective_name
from .guards import SLUG_RE
from .instances import NAME_RE, RESERVED_SLUGS, instance_url
from .resource import ResourceIndex
from .settings import CONTAINER_NAME_RE, PACKAGE_DIR, Paths, Settings
from .store import Store, default_config, fill_config, validate_config
from .updates import MaaInfo
from .util import read_json

MAIN_PORT = 3001
GATEWAY_PORT = 3000
LOCAL = "127.0.0.1"
DEFAULT_ADDRESS = default_config()["connection"]["address"]
GUIDE = {"zh": "docs/DEVICES.md", "en": "docs/DEVICES.en.md"}
MAX_NAME = 40
# One line of a shell env file that sets KEY (optionally exported), and a commented-out example of one.
_SETTING_RE = re.compile(r"^\s*(export\s+)?([A-Za-z_][A-Za-z0-9_]*)=")
_EXAMPLE_RE = re.compile(r"^#\s?([A-Za-z_][A-Za-z0-9_]*)=")
# $1 common.sh, $2 the checkout, $3 the instance (empty: the main one): its MAA_WEBUI_* settings as scripts/run.sh loads them.
_LOAD = '. "$1" && load_settings "$2" "$3" >/dev/null && for v in ${!MAA_WEBUI_@}; do printf "%s=%s\\0" "$v" "${!v}"; done'
# $1 an env file: the MAA_WEBUI_* values it sets.
_SOURCE = 'set -a; . "$1" >/dev/null 2>&1; for v in ${!MAA_WEBUI_@}; do printf "%s=%s\\0" "$v" "${!v}"; done'

TEXTS: dict[str, tuple[str, str]] = {
    "title": ("maa-webui 安装设置", "maa-webui setup"),
    "intro": ("开始前请确认：安卓设备已经准备好，明日方舟已安装并登录。", "Before you start: the Android device should be set up, with Arknights installed and logged in."),
    "intro.setup": ("当前的设置就是默认值，直接回车即保持不变。", "The current settings are the defaults: press Enter to keep them."),
    "prompt.choose": ("请选择 [{default}]：", "Choose [{default}]: "),
    "prompt.colon": ("：", ": "),
    "summary.item": ("  {label}：{value}", "  {label}: {value}"),
    "summary.change": ("  {label}：{old} → {new}", "  {label}: {old} → {new}"),
    "prompt.number": ("请输入 1 到 {count} 之间的数字。", "Enter a number from 1 to {count}."),
    "yes": ("是", "Yes"),
    "no": ("否", "No"),
    "back": ("返回", "Back"),
    "cancelled": ("已取消，什么也没有写入。", "Cancelled; nothing was written."),
    "users.q": ("有几个人使用？每人一台设备，一个网页实例。", "How many people will use it? One device and one web UI instance each."),
    "users.one": ("一个人（一台设备）", "One person (one device)"),
    "users.several": ("几个人（每人一台设备，从同一个地址进入）", "Several people (a device each, one address for all)"),
    "users.names": ("请逐个输入名字，名字可以是任何文字，空行结束（至少两个）。", "Enter the names one by one, any text; an empty line ends the list (at least two)."),
    "users.name": ("第 {n} 个名字", "Name {n}"),
    "users.two": ("至少需要两个名字；只有一个人时请在上一题选 1。", "At least two names are needed; for one person choose 1 in the question before."),
    "users.bad": ("名字不能含控制字符，最长 {max} 个字。", "A name has no control characters and at most {max} characters."),
    "users.dup": ("这个名字已经有了。", "That name is taken already."),
    "users.slug": ("「{name}」的短名，用在地址和文件夹里（字母、数字、- 和 _）", "Short name for {name}, used in the address and the folder (letters, digits, - and _)"),
    "users.slug_bad": ("只能用字母、数字、- 和 _，以字母或数字开头，最长 32 个字符。", "Letters, digits, - and _ only, starting with a letter or digit, at most 32 characters."),
    "users.slug_taken": ("这个短名已被使用或是保留字。", "That short name is taken or reserved."),
    "users.left_alone": ("其他实例保持不变：{names}", "The other instances are left as they are: {names}"),
    "user.single": ("这台设备", "this device"),
    "device.head": ("—— {name} 的设备 ——", "—— Device of {name} ——"),
    "device.head_one": ("—— 设备 ——", "—— Device ——"),
    "device.q": ("设备在哪里？", "Where is the device?"),
    "device.keep": ("保持现在的设置：{what}", "Keep the current one: {what}"),
    "device.container": ("Docker 容器（Redroid）：{what}", "Docker container (Redroid): {what}"),
    "device.waydroid": ("Waydroid：{what}", "Waydroid: {what}"),
    "device.adb": ("模拟器或手机，通过 adb（AVD、Genymotion、USB 或网络）：{what}", "Emulator or phone over adb (AVD, Genymotion, USB or network): {what}"),
    "device.later": ("以后在网页上设置", "Set it later on the page"),
    "device.later_note": ("以后在网页的 设置 → 连接设置 中填写设备地址；怎样连接设备见 {guide}。", "Set the device's address later under Settings → Connection; how to connect a device: {guide}."),
    "found.n": ("找到 {n} 个", "{n} found"),
    "found.none": ("没有找到", "none found"),
    "found.running": ("正在运行", "running"),
    "found.stopped": ("没有运行", "not running"),
    "found.missing": ("没有安装", "not installed"),
    "found.taken": ("已分配给 {name}", "taken by {name}"),
    "found.denied": ("没有使用权限", "no permission"),
    "found.daemon": ("docker 服务没有运行", "the docker daemon is not running"),
    "found.failed": ("无法查询", "could not be asked"),
    "docker.missing": ("docker 没有安装。", "docker is not installed."),
    "docker.denied": ('没有使用 docker 的权限。请把自己加入 docker 组（sudo usermod -aG docker "$USER"），重新登录后再运行安装。', 'No permission to use docker. Add yourself to the docker group (sudo usermod -aG docker "$USER"), log in again and run the installation again.'),
    "docker.daemon": ("docker 服务没有运行。", "The docker daemon is not running."),
    "docker.failed": ("无法查询 docker。", "docker could not be asked."),
    "docker.none": ("没有找到像安卓设备的容器（镜像名含 redroid，或发布了 5555 端口）。", "No container that looks like an Android device (an image named redroid, or port 5555 published)."),
    "docker.all_taken": ("找到的容器都已分配给别人。", "Every container found is taken by someone else."),
    "docker.guide": ("Redroid 容器的连接方法见 {guide}。", "How to connect a Redroid container: {guide}."),
    "docker.pick": ("选择容器：", "Choose the container:"),
    "docker.item": ("{name}：{image}，{state}，adb {address}", "{name}: {image}, {state}, adb {address}"),
    "docker.no_port": ("没有发布 adb 端口", "no adb port published"),
    "docker.address": ("容器 {name} 的 adb 地址（主机:端口）", "adb address of container {name} (host:port)"),
    "address.bad": ("不是有效的地址：例如 127.0.0.1:5555 或 emulator-5554。", "Not a valid address: for example 127.0.0.1:5555 or emulator-5554."),
    "address.taken": ("这个地址已分配给 {name}。", "That address is taken by {name}."),
    "container.q": ("网页在运行前启动这个容器、运行后停止它吗？", "Should the web UI start this container before a run and stop it afterwards?"),
    "container.both": ("运行前启动，运行结束几分钟后停止（像 Windows 上的 MAA 对待模拟器）", "Start it before a run and stop it some minutes after (as MAA on Windows does with the emulator)"),
    "container.start": ("只在运行前启动", "Only start it before a run"),
    "container.neither": ("都不要，我自己让它一直运行", "Neither: I keep it running myself"),
    "waydroid.missing": ("Waydroid 没有安装。连接方法见 {guide}。", "Waydroid is not installed. How to connect it: {guide}."),
    "waydroid.taken": ("Waydroid 已分配给 {name}：一台电脑只能运行一个 Waydroid，多人使用请用 Redroid 容器。", "Waydroid is taken by {name}: one machine runs one Waydroid; for several people use Redroid containers."),
    "waydroid.stopped": ("! Waydroid 没有运行。请启动它（从应用菜单打开 Waydroid），然后再检查一次。", "! Waydroid is not running. Start it (open Waydroid from the applications menu), then check again."),
    "adb.missing": ("adb 没有安装（Ubuntu 或 Debian：sudo apt install adb）。", "adb is not installed (Ubuntu or Debian: sudo apt install adb)."),
    "adb.pick": ("选择设备：", "Choose the device:"),
    "adb.type": ("输入地址", "Type an address"),
    "adb.address": ("设备地址（主机:端口，或 adb devices 列出的序列号）", "Device address (host:port, or a serial as adb devices lists it)"),
    "check.head": ("检查 {address}：", "Checking {address}:"),
    "check.start_q": ("容器 {name} 没有运行。现在启动它来检查吗？检查完会再停止它。", "Container {name} is not running. Start it now for the check? It is stopped again afterwards."),
    "check.skipped": ("没有检查设备。", "The device was not checked."),
    "check.starting": ("正在启动容器，等待安卓启动完成（最多 {seconds} 秒）……", "Starting the container and waiting for Android to boot (at most {seconds} s)…"),
    "check.start_failed": ("! 容器没有启动成功：{reason}", "! The container did not start: {reason}"),
    "check.stopping": ("容器是为检查而启动的，现在停止它。", "The container was started for the check; stopping it again."),
    "check.stop_failed": ("! 停止容器失败：{reason}", "! Stopping the container failed: {reason}"),
    "check.again_q": ("要怎么做？", "What now?"),
    "check.again": ("再检查一次", "Check again"),
    "check.continue": ("仍然继续", "Continue anyway"),
    "item.no_adb": ("! adb 没有安装（Ubuntu 或 Debian：sudo apt install adb）", "! adb is not installed (Ubuntu or Debian: sudo apt install adb)"),
    "item.connect": ("! 连接不上：{detail}", "! Cannot connect: {detail}"),
    "item.unauthorized": ("! 设备没有允许这台电脑调试：在设备上的提示里点「允许」（勾选「始终允许」）", "! The device has not allowed this computer: accept the USB debugging prompt on the device (tick Always allow)"),
    "item.offline": ("! 设备离线（offline）", "! The device is offline"),
    "item.not_found": ("! 设备没有响应：{detail}", "! The device does not answer: {detail}"),
    "item.booting": ("! 安卓还没有启动完成", "! Android has not finished booting"),
    "item.connected": ("✓ 已连接，安卓已启动", "✓ Connected, Android has booted"),
    "item.size_ok": ("✓ 分辨率 {size}", "✓ Resolution {size}"),
    "item.size_bad": ("! 分辨率 {size}：需要 16:9，至少 1280x720", "! Resolution {size}: 16:9 and at least 1280x720 are needed"),
    "item.size_unknown": ("! 读不到分辨率", "! The resolution could not be read"),
    "item.size_waydroid": ("  改成 1280x720 后重启 Waydroid：", "  Set 1280x720, then restart Waydroid:"),
    "item.size_guide": ("  设置方法见 {guide}", "  How to set it: {guide}"),
    "item.arm_ok": ("✓ 能运行 ARM64 应用", "✓ Runs ARM64 apps"),
    "item.arm_bad": ("! 不能运行 ARM64 应用（{abis}）：明日方舟只有 ARM 版本，x86 设备需要 libhoudini，见 {guide}", "! Cannot run ARM64 apps ({abis}): Arknights is ARM only, an x86 device needs libhoudini, see {guide}"),
    "item.game_ok": ("✓ 已安装明日方舟：{clients}", "✓ Arknights installed: {clients}"),
    "item.game_none": ("! 没有找到明日方舟（六种客户端都没有）", "! No Arknights client found (none of the six)"),
    "client.q": ("{name} 的游戏版本（客户端）：", "Game version (client) of {name}:"),
    "client.installed": ("{label}（已安装）", "{label} (installed)"),
    "access.q": ("谁可以打开网页？", "Who may open the page?"),
    "access.local": ("只有这台电脑", "Only this computer"),
    "access.lan": ("家里网络中的其他设备也可以（手机、平板、其他电脑）", "Other devices in the home network too (phone, tablet, other computers)"),
    "access.pick": ("用哪个局域网地址？", "Which address in the home network?"),
    "access.found": ("局域网地址：{address}", "Address in the home network: {address}"),
    "access.type": ("没有找到局域网地址。请输入本机在局域网中的 IPv4 地址", "No address in the home network was found. Type this computer's IPv4 address there"),
    "access.bad": ("不是有效的局域网 IPv4 地址，例如 192.168.50.10。", "Not a valid home network IPv4 address, for example 192.168.50.10."),
    "access.warn": (
        "注意：网页没有登录。家里网络中任何人打开它都能启动任务，包括消耗游戏资源的商店兑换。绝不要把这个端口转发到互联网。",
        "Note: the page has no login. Anyone in your network who opens it can start tasks, shop exchanges that spend game resources included. Never forward this port to the internet.",
    ),
    "access.fixed": ("网页只监听这个地址：请在路由器里给这台电脑固定这个地址（DHCP 保留）。", "The web UI listens on this address only: reserve it for this computer in the router (DHCP reservation)."),
    "linger.q": ("没有人登录这台电脑时也自动运行吗？（loginctl enable-linger）", "Start automatically also when nobody is logged in? (loginctl enable-linger)"),
    "linger.on": ("没有人登录时也会运行（已开启 linger）。", "It runs also when nobody is logged in (linger is on already)."),
    "browser.q": ("安装结束后在浏览器中打开网页吗？", "Open the page in the browser when the installation has finished?"),
    "busy": ("! {name} 正在运行任务；修改设置需要重启它，会结束这个任务。", "! {name} is running a task; the change restarts it, which ends that task."),
    "busy.q": ("要怎么做？", "What now?"),
    "busy.cancel": ("取消，什么也不写", "Cancel, write nothing"),
    "summary.head": ("—— 确认 ——", "—— Summary ——"),
    "summary.changes": ("将要修改：", "What changes:"),
    "summary.nothing": ("没有要修改的设置。", "Nothing to change."),
    "summary.confirm": ("写入这些设置并安装吗？", "Write this and install?"),
    "summary.yes": ("是，写入并安装", "Yes, write and install"),
    "summary.no": ("否，什么也不写", "No, write nothing"),
    "label.lang": ("语言", "Language"),
    "label.address": ("网址", "Address"),
    "label.device": ("设备", "Device"),
    "label.game": ("游戏版本", "Game version"),
    "label.name": ("名字", "Name"),
    "label.gateway": ("所有人的入口（网关）", "Entry for everyone (gateway)"),
    "label.access": ("谁可以打开", "Who may open it"),
    "label.linger": ("没有人登录时也运行", "Runs when nobody is logged in"),
    "label.browser": ("结束后打开浏览器", "Open the browser at the end"),
    "value.local": ("只有这台电脑", "only this computer"),
    "value.lan": ("家里网络（{address}）", "the home network ({address})"),
    "value.none": ("（无）", "(none)"),
    "value.container": ("容器 {name}，adb {address}，{mode}", "container {name}, adb {address}, {mode}"),
    "value.both": ("运行前启动、结束后停止", "started before a run, stopped after"),
    "value.start": ("运行前启动", "started before a run"),
    "value.neither": ("不自动启动或停止", "not started or stopped by the web UI"),
    "value.waydroid": ("Waydroid，adb {address}", "Waydroid, adb {address}"),
    "value.waydroid_later": ("Waydroid（启动后再取得地址）", "Waydroid (its address once it runs)"),
    "value.adb": ("adb {address}", "adb {address}"),
    "value.later": ("以后在网页上设置", "set later on the page"),
    "done.written": ("设置已写入。", "Settings written."),
    "ready.head": ("—— 检查：{name} ——", "—— Check: {name} ——"),
    "ready.head_one": ("—— 检查 ——", "—— Check ——"),
    "ready.answers": ("✓ 网页服务在运行", "✓ The web UI is running"),
    "ready.no_answer": ("! 网页服务没有响应", "! The web UI does not answer"),
    "ready.maa": ("✓ maa-cli {cli}，MaaCore {core}，资源 {resource}", "✓ maa-cli {cli}, MaaCore {core}, resource {resource}"),
    "ready.no_cli": ("! 找不到 maa-cli", "! maa-cli not found"),
    "ready.no_core": ("! MaaCore 没有安装", "! MaaCore is not installed"),
    "ready.no_resource": ("! MAA 资源没有安装", "! The MAA resource is not installed"),
    "ready.device": ("✓ 设备 {address} 已连接", "✓ Device {address} is connected"),
    "ready.container_off": ("✓ 容器现在没有运行，运行任务时会自动启动（设备之前已检查过）", "✓ The container is off now; a run starts it (its device was checked before)"),
    "ready.container_unchecked": ("! 容器没有运行，这次没有检查设备", "! The container is off, so the device was not checked now"),
    "ready.no_device": ("! 设备 {address} 没有响应：{detail}", "! Device {address} does not answer: {detail}"),
    "ready.no_address": ("! 还没有设置设备", "! No device is set yet"),
    "ready.waydroid_off": ("✓ Waydroid 现在没有运行，运行任务时会自动启动（设备之前已检查过）", "✓ Waydroid is off now; a run starts it (its device was checked before)"),
    "ready.waydroid_unchecked": ("! Waydroid 没有运行，这次没有检查设备", "! Waydroid is off, so its device was not checked now"),
    "ready.game_ok": ("✓ 已安装明日方舟（{client}）", "✓ Arknights ({client}) is installed"),
    "ready.game_bad": ("! 设备上没有明日方舟（{client}）", "! Arknights ({client}) is not on the device"),
    "ready.gateway": ("✓ 网关在运行：{url}", "✓ The gateway is running: {url}"),
    "ready.no_gateway": ("! 网关没有响应：{url}", "! The gateway does not answer: {url}"),
    "ready.ok": ("✓ 就绪：打开 {url} ，点击 Link Start!", "✓ ready: open {url} and press Link Start!"),
    "ready.not": ("! 尚未就绪：", "! not ready yet:"),
    "ready.again": ("改好后再检查一次：scripts/install.sh --check", "When that is done, check again: scripts/install.sh --check"),
    "ready.tasks": (
        "第一次运行前看一下 一键长草 的任务列表：默认是 MAA 的日常任务（开始唤醒、理智作战（当前/上次关卡，不吃药不碎石）、自动公招、基建换班、信用收支、领取奖励）。",
        "Before the first run, look through the task list on 一键长草 (Farming): it starts with MAA's daily tasks (start up, combat on the current or last stage without potions or Originite Prime, recruitment, base, credit store, rewards).",
    ),
    "ready.opening": ("正在浏览器中打开 {url}", "Opening {url} in the browser"),
    "step.service": ("查看服务：systemctl --user status {unit}，日志：journalctl --user -u {unit}", "see systemctl --user status {unit} and journalctl --user -u {unit}"),
    "step.run": ("启动它：scripts/run.sh{name}", "start it: scripts/run.sh{name}"),
    "step.install": ("再运行一次 scripts/install.sh", "run scripts/install.sh again"),
    "step.resource": ("在网页的 设置 → 软件更新 中更新资源，或运行 maa update", "update the resource under Settings → Updates on the page, or run maa update"),
    "step.later": ("在网页的 设置 → 连接设置 中填写设备地址（见 {guide}）", "enter the device's address under Settings → Connection on the page (see {guide})"),
    "step.unauthorized": ("在设备的提示里允许这台电脑调试（勾选「始终允许」）", "accept the USB debugging prompt on the device (tick Always allow)"),
    "step.waydroid_start": ("启动 Waydroid，然后再检查", "start Waydroid, then check again"),
    "step.container_start": ("启动容器（docker start {name}），然后再检查", "start the container (docker start {name}), then check again"),
    "step.container_auto": ("启动容器（docker start {name}），或在网页的 设置 → 容器 中打开「运行前启动容器」", "start the container (docker start {name}), or switch on starting it before a run under Settings → Container"),
    "step.device": ("确认设备在运行，并且 设置 → 连接设置 里的地址正确（见 {guide}）", "make sure the device runs and Settings → Connection has its address (see {guide})"),
    "step.size": ("把设备的分辨率改成 1280x720（见 {guide}）", "set the device's resolution to 1280x720 (see {guide})"),
    "step.size_waydroid": ("waydroid prop set persist.waydroid.width 1280 和 waydroid prop set persist.waydroid.height 720，然后重启 Waydroid", "waydroid prop set persist.waydroid.width 1280 and waydroid prop set persist.waydroid.height 720, then restart Waydroid"),
    "step.arm": ("安装 libhoudini（见 {guide}）", "install libhoudini (see {guide})"),
    "step.game": ("在设备上安装并登录明日方舟（{client}），或在 设置 → 游戏设置 中选择已安装的版本", "install Arknights ({client}) on the device and log in, or choose the installed version under Settings → Game"),
    "step.gateway": ("查看网关：systemctl --user status maa-webui-gateway.service", "see systemctl --user status maa-webui-gateway.service"),
    "apply.linger_failed": ("无法开启 linger（{reason}）。请自己运行：loginctl enable-linger {user}（可能需要 sudo）", "Could not switch on linger ({reason}). Run it yourself: loginctl enable-linger {user} (may need sudo)"),
    "apply.linger": ("已开启 linger：没有人登录时也会运行。", "Linger is on: it runs also when nobody is logged in."),
}


class Cancelled(Exception):
    """EOF or Ctrl-C at a question."""


class SetupError(Exception):
    """A step of `apply` failed; the message says which."""


def env_lang(env: dict[str, str]) -> str:
    """Chinese when the locale (LC_ALL, else LANG) is Chinese, else English."""
    locale = env.get("LC_ALL") or env.get("LANG") or ""
    return "zh" if locale.lower().startswith("zh") else "en"


class Console:
    """Questions and answers on the terminal. `read` raises EOFError at the end of the input (tests pass a script)."""

    def __init__(self, lang: str = "en", read: Callable[[str], str] | None = None, write: Callable[[str], None] | None = None) -> None:
        self.lang = lang
        self._read = read or input
        self._write = write or (lambda text: print(text, flush=True))

    def t(self, key: str, **values: Any) -> str:
        zh, en = TEXTS[key]
        text = zh if self.lang == "zh" else en
        return text.format(**values) if values else text

    def say(self, text: str = "") -> None:
        self._write(text)

    def read(self, prompt: str) -> str:
        try:
            return self._read(prompt)
        except (EOFError, KeyboardInterrupt):
            raise Cancelled from None

    def choose(self, question: str, options: list[str], default: int = 0, prompt: str | None = None) -> int:
        """A numbered choice; Enter takes the default, anything else than a listed number asks again. 0-based."""
        self.say(question)
        for number, option in enumerate(options, 1):
            self.say(f"  {number}) {option}")
        while True:
            answer = self.read((prompt or self.t("prompt.choose")).format(default=default + 1)).strip()
            if not answer:
                return default
            if answer.isascii() and answer.isdigit() and 1 <= int(answer) <= len(options):
                return int(answer) - 1
            self.say(self.t("prompt.number", count=len(options)))

    def yes(self, question: str, default: bool = True) -> bool:
        return self.choose(question, [self.t("yes"), self.t("no")], 0 if default else 1) == 0

    def text(self, question: str, default: str = "", check: Callable[[str], str | None] | None = None) -> str:
        """A line of text; Enter takes the default (when there is one). `check` returns a problem to show, or None."""
        while True:
            answer = self.read(f"{question}{f' [{default}]' if default else ''}{self.t('prompt.colon')}").strip()
            answer = answer or default
            problem = check(answer) if check else None
            if problem is None:
                return answer
            self.say(problem)


# The installation as its files say ------------------------------------------------------------------------------------


@dataclass
class Instance:
    """One instance as its files say: the main one (folder "") or instances/<folder>."""

    folder: str
    env: dict[str, str]  # its MAA_WEBUI_* settings as scripts/run.sh loads them
    own: set[str]  # the keys its own local.env sets
    data: Path
    config: dict[str, Any]

    @property
    def main(self) -> bool:
        return not self.folder

    @property
    def slug(self) -> str:
        return (self.env.get("MAA_WEBUI_SLUG") or "main").lower() if self.main else self.folder.lower()

    @property
    def name(self) -> str:
        return self.env.get("MAA_WEBUI_NAME", "")

    @property
    def host(self) -> str:
        return self.env.get("MAA_WEBUI_HOST") or LOCAL

    @property
    def port(self) -> int:
        text = self.env.get("MAA_WEBUI_PORT") or str(MAIN_PORT)
        return int(text) if text.isascii() and text.isdigit() else 0

    @property
    def unit(self) -> str:
        return "maa-webui.service" if self.main else f"maa-webui@{self.folder}.service"


def _clean_env() -> dict[str, str]:
    """This process's environment without MAA_WEBUI_* values: what a service starts with."""
    return {key: value for key, value in os.environ.items() if not key.startswith("MAA_WEBUI_")}


def _bash_values(script: str, *args: str, cwd: Path) -> dict[str, str] | None:
    try:
        done = subprocess.run(["bash", "-c", script, "bash", *args], env=_clean_env(), cwd=cwd, capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    values: dict[str, str] = {}
    for item in done.stdout.split(b"\0"):
        key, sep, value = item.decode("utf-8", "replace").partition("=")
        if sep:
            values[key] = value
    return values


def env_file_keys(path: Path) -> set[str]:
    """The keys a shell env file sets (active lines only)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return set()
    return {match.group(2) for line in lines if (match := _SETTING_RE.match(line))}


def read_config(data: Path) -> dict[str, Any]:
    """The instance's config.json as the app would load it, read only; the defaults when it is missing or invalid."""
    try:
        return validate_config(fill_config(read_json(data / "config.json")))
    except Exception:
        return default_config()


def load_instance(root: Path, folder: str) -> Instance | None:
    """One instance through scripts/common.sh `load_settings`, as scripts/run.sh starts it. None when it does not load."""
    env = _bash_values(_LOAD, str(root / "scripts" / "common.sh"), str(root), folder, cwd=root)
    if env is None:
        return None
    data_text = env.get("MAA_WEBUI_DATA") or "data"
    data = Path(data_text).expanduser()
    data = data if data.is_absolute() else root / data
    env["MAA_WEBUI_DATA"] = str(data)
    own = env_file_keys(root / "local.env") if not folder else env_file_keys(root / "instances" / folder / "local.env")
    return Instance(folder, env, own, data, read_config(data))


def installation(root: Path) -> tuple[Instance, list[Instance]]:
    """The main instance and the extra ones (by port, then folder), each as its files say."""
    main = load_instance(root, "") or Instance("", {}, set(), root / "data", default_config())
    extras = []
    for path in sorted((root / "instances").glob("*/local.env")):
        folder = path.parent.name
        if NAME_RE.fullmatch(folder) and (loaded := load_instance(root, folder)) is not None and loaded.port:
            extras.append(loaded)
    extras.sort(key=lambda item: (item.port, item.folder))
    return main, extras


def is_installed(root: Path) -> bool:
    """An installation exists: local.env, the main instance's config.json or an extra instance."""
    main, extras = installation(root)
    return (root / "local.env").exists() or (main.data / "config.json").exists() or bool(extras)


def gateway_values(root: Path) -> dict[str, str] | None:
    """gateway.env's settings, or None when there is no gateway.env."""
    path = root / "gateway.env"
    if not path.exists():
        return None
    return _bash_values(_SOURCE, str(path), cwd=root) or {}


# The plan -------------------------------------------------------------------------------------------------------------


@dataclass
class Device:
    kind: str = "later"  # container, waydroid, adb, later
    address: str = ""  # empty: the address in config.json stays
    container: str = ""
    start: bool = False
    stop: bool = False
    keep: bool = False  # --setup: the current device stays as it is


@dataclass
class User:
    slug: str
    name: str
    main: bool
    port: int
    folder: str = ""  # an extra instance's folder under instances/
    existing: bool = False
    device: Device = field(default_factory=Device)
    client: str = "Official"
    checked: bool = False  # its device was reached and found ready during the questions


@dataclass
class Plan:
    lang: str
    several: bool
    users: list[User]
    lan: str = ""  # the address in the home network; empty: only this computer
    gateway_port: int = 0
    linger: bool = False
    open_browser: bool = False

    def dump(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)

    @classmethod
    def load(cls, text: str) -> Plan:
        doc = json.loads(text)
        users = [User(**{**user, "device": Device(**user["device"])}) for user in doc.pop("users")]
        return cls(users=users, **doc).checked()

    def checked(self) -> Plan:
        """The plan, after every value that reaches a file or a command was checked again; raises SetupError."""
        problems = []
        if self.lang not in ("zh", "en") or not self.users or not self.users[0].main or (self.lan and not _lan_address(self.lan)):
            problems.append("language, users or address")
        for user in self.users:
            folder_ok = user.main or bool(NAME_RE.fullmatch(user.folder))
            device = user.device
            if not (SLUG_RE.fullmatch(user.slug) and folder_ok and (not user.name or printable_name(user.name)) and 1 <= user.port <= 65535 and user.client in CLIENT_TYPES):
                problems.append(f"user {user.slug!r}")
            if (device.address and not devices.valid_address(device.address)) or (device.container and not CONTAINER_NAME_RE.fullmatch(device.container)):
                problems.append(f"device of {user.slug!r}")
        if self.several and not 1 <= self.gateway_port <= 65535:
            problems.append("gateway port")
        if problems:
            raise SetupError("the plan has invalid values: " + ", ".join(problems))
        return self


def device_of(instance: Instance) -> Device:
    """The device an instance has now: its container is the one in effect (chosen on the page, else the environment's, DESIGN 9.2)."""
    connection = instance.config["connection"]
    address = connection["address"]
    container = effective_name(instance.config, instance.env.get("MAA_WEBUI_CONTAINER", ""))
    if container:
        return Device("container", address, container, instance.config["container"]["start"], instance.config["container"]["stop"])
    if connection["preset"] == "Waydroid":
        return Device("waydroid", "" if address == DEFAULT_ADDRESS else address)
    if address != DEFAULT_ADDRESS:
        return Device("adb", address)
    return Device("later")


def plan_of(root: Path) -> Plan:
    """The installation as it is, described as a plan (the defaults of --setup and the "before" of its summary)."""
    main, extras = installation(root)
    gateway = gateway_values(root)
    several = bool(extras)
    users = [User(main.slug, main.name, True, main.port, existing=True, device=device_of(main), client=main.config["client_type"])]
    users += [User(item.slug, item.name, False, item.port, item.folder, True, device_of(item), item.config["client_type"]) for item in extras]
    host = (gateway or {}).get("MAA_WEBUI_GATEWAY_HOST") if several and gateway is not None else main.host
    lan = "" if host in (None, "", LOCAL, "localhost", "::1") else host
    return Plan(main.config["ui"]["lang"], several, users if several else users[:1], lan, gateway_port(gateway) or 0)


def gateway_port(values: dict[str, str] | None) -> int | None:
    """The port of an existing gateway (gateway.env's, else its default), None without gateway.env."""
    if values is None:
        return None
    text = values.get("MAA_WEBUI_GATEWAY_PORT") or str(GATEWAY_PORT)
    return int(text) if text.isascii() and text.isdigit() else GATEWAY_PORT


def port_free(port: int) -> bool:
    """Nothing listens on PORT, on any address (as scripts/add-instance.sh checks it)."""
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            continue
        with sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((address, port))
            except OSError as exc:
                if exc.errno != 99:  # EADDRNOTAVAIL: no such address family configured
                    return False
    return True


def derive_slug(name: str) -> tuple[str, bool]:
    """A short name from a display name: (slug, exact). Exact when the name in lower case, spaces as -, is one as it
    is; else what is left after dropping the other characters (possibly empty)."""
    lowered = re.sub(r"\s+", "-", name.strip().lower())
    if SLUG_RE.fullmatch(lowered):
        return lowered, True
    rest = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9_-]+", "-", lowered)).strip("-_")[:32].strip("-_")
    return (rest if SLUG_RE.fullmatch(rest) else ""), False


def printable_name(text: str) -> bool:
    """A display name: 1 to MAX_NAME characters, none of them a control character (also for the gateway's 添加用户)."""
    return bool(text) and text.isprintable() and len(text) <= MAX_NAME


def _lan_address(text: str) -> bool:
    """A private IPv4 address of a machine (not loopback, not 0.0.0.0)."""
    try:
        address = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    return address.is_private and not address.is_loopback and not address.is_unspecified and not address.is_link_local


# The questions --------------------------------------------------------------------------------------------------------


@dataclass
class Found:
    """What the device probes found, once per user."""

    containers: list[devices.ContainerInfo]
    docker: str | None
    waydroid: devices.WaydroidInfo
    adb: list[tuple[str, str]]
    has_adb: bool


class Questions:
    """The questions, in order: language, users, each user's device (with its check) and game version, access, linger,
    browser; then the summary and one confirmation. Returns the plan; writes nothing."""

    def __init__(self, root: Path, console: Console, tools: devices.Tools, setup: bool = False, service: bool = True, free: Callable[[int], bool] = port_free, boot_timeout: float = 180.0) -> None:
        self.root = root
        self.io = console
        self.tools = tools
        self.setup = setup  # --setup on an existing installation: the current values are the defaults
        self.service = service
        self.free = free
        self.boot_timeout = boot_timeout
        self.main, self.extras = installation(root)
        self.before = plan_of(root) if setup else None
        self.strings = {lang: read_json(PACKAGE_DIR / "catalog" / "i18n" / f"{lang}.json") for lang in ("zh", "en")}
        self.taken: dict[str, str] = {}  # device key (address, container:<name>, waydroid) -> the user it belongs to
        self.gateway_port = 0

    def t(self, key: str, **values: Any) -> str:
        return self.io.t(key, **values)

    def client_label(self, client: str) -> str:
        return self.strings[self.io.lang].get(f"client_type.{client}", client)

    # Language and users -------------------------------------------------------------------------------------------

    def ask(self) -> Plan:
        default_lang = self.before.lang if self.before else env_lang(self.tools.env)
        self.io.say(f"{TEXTS['title'][0]} / {TEXTS['title'][1]}")
        self.io.lang = ["zh", "en"][self.io.choose("语言 / Language:", ["中文", "English"], 0 if default_lang == "zh" else 1, "请选择 / Choose [{default}]: ")]
        self.io.say(self.t("intro"))
        if self.setup:
            self.io.say(self.t("intro.setup"))
        users = self.ask_users()
        plan = Plan(self.io.lang, len(users) > 1, users)
        for user in users:
            self.ask_device(plan, user)
        self.ask_access(plan)
        self.ask_linger(plan)
        self.ask_browser(plan)
        return plan

    def ask_users(self) -> list[User]:
        several_now = bool(self.before and self.before.several)
        several = self.io.choose(self.t("users.q"), [self.t("users.one"), self.t("users.several")], 1 if several_now else 0) == 1
        taken_ports = {item.port for item in self.extras} | {self.main.port}
        existing_gateway = gateway_port(gateway_values(self.root))
        if existing_gateway is not None:
            taken_ports.add(existing_gateway)
        main_existing = (self.root / "local.env").exists() or (self.main.data / "config.json").exists()
        main_port = self.main.port if main_existing else self.next_port(MAIN_PORT, taken_ports - {self.main.port})
        taken_ports.add(main_port)
        if not several:
            if self.extras:
                self.io.say(self.t("users.left_alone", names=", ".join(item.name or item.folder for item in self.extras)))
            return [User(self.main.slug, self.main.name, True, main_port, existing=main_existing)]
        names = self.ask_names()
        existing = [self.main, *self.extras] if self.setup and main_existing else []
        slugs: set[str] = {item.slug for item in existing}
        users: list[User] = []
        for index, name in enumerate(names):
            if index < len(existing):
                item = existing[index]
                users.append(User(item.slug, name, item.main, main_port if item.main else item.port, item.folder, existing=True))
                continue
            slug = self.ask_slug(name, index, slugs)
            slugs.add(slug)
            if index == 0:
                users.append(User(slug, name, True, main_port, existing=main_existing))
            else:
                port = self.next_port(MAIN_PORT + 1, taken_ports)
                taken_ports.add(port)
                users.append(User(slug, name, False, port, slug))
        if len(existing) > len(names):
            self.io.say(self.t("users.left_alone", names=", ".join(item.name or item.folder for item in existing[len(names) :])))
        self.gateway_port = existing_gateway if existing_gateway is not None else self.next_port(GATEWAY_PORT, taken_ports)
        return users

    def next_port(self, start: int, taken: set[int]) -> int:
        port = start
        while port in taken or not self.free(port):
            port += 1
        return port

    def ask_names(self) -> list[str]:
        """Names one after another until an empty line (at least two). With --setup, the existing ones are the defaults."""
        defaults = [self.main.name or self.main.slug, *(item.name or item.folder for item in self.extras)] if self.setup else []
        self.io.say(self.t("users.names"))
        names: list[str] = []
        while True:
            default = defaults[len(names)] if len(names) < len(defaults) else ""
            answer = self.io.text(self.t("users.name", n=len(names) + 1), default)
            if not answer:
                if len(names) >= 2:
                    return names
                self.io.say(self.t("users.two"))
            elif not printable_name(answer):
                self.io.say(self.t("users.bad", max=MAX_NAME))
            elif answer.casefold() in (name.casefold() for name in names):
                self.io.say(self.t("users.dup"))
            else:
                names.append(answer)

    def ask_slug(self, name: str, index: int, taken: set[str]) -> str:
        """The folder and address name of a new user: from the name when it is one as it is, else asked."""
        existing_folders = {path.name.lower() for path in (self.root / "instances").glob("*")} if (self.root / "instances").is_dir() else set()
        taken = taken | existing_folders | RESERVED_SLUGS

        def check(text: str) -> str | None:
            if not SLUG_RE.fullmatch(text.lower()):
                return self.t("users.slug_bad")
            return self.t("users.slug_taken") if text.lower() in taken else None

        slug, exact = derive_slug(name)
        if exact and slug not in taken:
            return slug
        suggestion = slug if slug and slug not in taken else ""
        number = index + 1
        while not suggestion:
            candidate = f"user{number}"
            suggestion = candidate if candidate not in taken else ""
            number += 1
        return self.io.text(self.t("users.slug", name=name), suggestion, check).lower()

    # Devices ------------------------------------------------------------------------------------------------------

    def label(self, plan: Plan, user: User) -> str:
        return user.name if plan.several else self.t("user.single")

    def probe(self) -> Found:
        containers, docker = devices.list_containers(self.tools)
        listed, has_adb = devices.adb_devices(self.tools)
        return Found(containers, docker, devices.waydroid_status(self.tools), listed, has_adb)

    def free_containers(self, found: Found) -> list[devices.ContainerInfo]:
        return [item for item in found.containers if f"container:{item.name}" not in self.taken and (not item.address or item.address not in self.taken)]

    def ask_device(self, plan: Plan, user: User) -> None:
        name = self.label(plan, user)
        self.io.say("")
        self.io.say(self.t("device.head", name=name) if plan.several else self.t("device.head_one"))
        before = next((item for item in self.before.users if item.slug == user.slug and item.existing), None) if self.before else None
        found = self.probe()
        while True:
            options, kinds = [], []
            if before is not None:
                options.append(self.t("device.keep", what=self.describe_device(before.device)))
                kinds.append("keep")
            containers = self.free_containers(found)
            what = self.t(f"found.{found.docker}") if found.docker else self.t("found.n", n=len(containers)) if containers else self.t("found.none")
            options.append(self.t("device.container", what=what))
            kinds.append("container")
            owner = self.taken.get("waydroid")
            state = self.t("found.taken", name=owner) if owner else self.t("found.running") if found.waydroid.running else self.t("found.stopped") if found.waydroid.installed else self.t("found.missing")
            options.append(self.t("device.waydroid", what=state))
            kinds.append("waydroid")
            listed = [item for item in found.adb if item[0] not in self.taken]
            options.append(self.t("device.adb", what=self.t("found.n", n=len(listed)) if listed else self.t("found.missing") if not found.has_adb else self.t("found.none")))
            kinds.append("adb")
            options.append(self.t("device.later"))
            kinds.append("later")
            default = "keep" if before is not None else "container" if containers else "waydroid" if found.waydroid.running and not owner else "adb" if listed else "later"
            kind = kinds[self.io.choose(self.t("device.q"), options, kinds.index(default))]
            if kind == "keep":
                assert before is not None
                device: Device | None = Device(**{**asdict(before.device), "keep": True})
            elif kind == "container":
                device = self.pick_container(found, containers)
            elif kind == "waydroid":
                device = self.pick_waydroid(found)
            elif kind == "adb":
                device = self.pick_adb(found, listed)
            else:
                self.io.say(self.t("device.later_note", guide=GUIDE[self.io.lang]))
                device = Device("later")
            if device is not None:
                break
            found = self.probe()
        user.device = device
        check = self.check(device) if device.kind != "later" and (device.address or device.kind == "container") else None
        if check is not None and check.reached:
            user.checked = check.resolution_ok and check.arm64
        for key in self.device_keys(device):
            self.taken[key] = name
        self.ask_client(plan, user, check, before.client if before else None)

    @staticmethod
    def device_keys(device: Device) -> list[str]:
        keys = [device.address] if device.address else []
        if device.container:
            keys.append(f"container:{device.container}")
        if device.kind == "waydroid":
            keys.append("waydroid")
        return keys

    def address_check(self, text: str) -> str | None:
        if not devices.valid_address(text):
            return self.t("address.bad")
        return self.t("address.taken", name=self.taken[text]) if text in self.taken else None

    def pick_container(self, found: Found, containers: list[devices.ContainerInfo]) -> Device | None:
        if found.docker:
            self.io.say(self.t(f"docker.{found.docker}"))
            self.io.say(self.t("docker.guide", guide=GUIDE[self.io.lang]))
            return None
        if not containers:
            self.io.say(self.t("docker.all_taken" if found.containers else "docker.none"))
            self.io.say(self.t("docker.guide", guide=GUIDE[self.io.lang]))
            return None
        options = [self.t("docker.item", name=item.name, image=item.image, state=self.t("found.running" if item.running else "found.stopped"), address=item.address or self.t("docker.no_port")) for item in containers]
        pick = self.io.choose(self.t("docker.pick"), [*options, self.t("back")], 0)
        if pick == len(containers):
            return None
        chosen = containers[pick]
        address = chosen.address or self.io.text(self.t("docker.address", name=chosen.name), "", self.address_check)
        mode = self.io.choose(self.t("container.q"), [self.t("container.both"), self.t("container.start"), self.t("container.neither")], 0)
        return Device("container", address, chosen.name, start=mode in (0, 1), stop=mode == 0)

    def pick_waydroid(self, found: Found) -> Device | None:
        owner = self.taken.get("waydroid")
        if owner:
            self.io.say(self.t("waydroid.taken", name=owner))
            return None
        info = found.waydroid
        if not info.installed:
            self.io.say(self.t("waydroid.missing", guide=GUIDE[self.io.lang]))
            return None
        while not info.address:
            self.io.say(self.t("waydroid.stopped"))
            pick = self.io.choose(self.t("check.again_q"), [self.t("check.again"), self.t("check.continue"), self.t("back")], 0)
            if pick == 2:
                return None
            if pick == 1:
                return Device("waydroid")
            info = devices.waydroid_status(self.tools)
        return Device("waydroid", info.address)

    def pick_adb(self, found: Found, listed: list[tuple[str, str]]) -> Device | None:
        if not found.has_adb:
            self.io.say(self.t("adb.missing"))
            return None
        options = [f"{serial} ({state})" for serial, state in listed]
        pick = self.io.choose(self.t("adb.pick"), [*options, self.t("adb.type"), self.t("back")], 0)
        if pick == len(listed) + 1:
            return None
        if pick < len(listed):
            return Device("adb", listed[pick][0])
        return Device("adb", self.io.text(self.t("adb.address"), "", self.address_check))

    # The check ----------------------------------------------------------------------------------------------------

    def check(self, device: Device) -> devices.DeviceCheck | None:
        """Read-only look at the chosen device, with `check again / continue anyway` for problems of the connection
        itself. A stopped container is started only after a yes, and stopped again afterwards."""
        adb = self.tools.which("adb") or "adb"
        container = None
        started = False
        try:
            if device.container:
                docker = self.tools.which("docker") or "docker"
                container = Container(Settings(container=device.container, docker_bin=docker, command_timeout=15.0), boot_timeout=self.boot_timeout, settle=0.0)
                try:
                    running = asyncio.run(container.running())
                except ContainerError:
                    running = True  # let the check say what adb sees
                if not running:
                    if not self.io.yes(self.t("check.start_q", name=device.container), True):
                        self.io.say(self.t("check.skipped"))
                        return None
                    self.io.say(self.t("check.starting", seconds=f"{self.boot_timeout:g}"))
                    started = True
                    try:
                        asyncio.run(container.prepare(adb, device.address, lambda text, level="info": None))
                    except ContainerError as exc:
                        self.io.say(self.t("check.start_failed", reason=exc))
            while True:
                self.io.say(self.t("check.head", address=device.address))
                result = devices.check_device(self.tools, adb, device.address)
                for line in self.check_lines(result, device.kind):
                    self.io.say(f"  {line}")
                if result.reached and (result.resolution_ok or result.size is None):
                    return result
                if self.io.choose(self.t("check.again_q"), [self.t("check.again"), self.t("check.continue")], 0) == 1:
                    return result
        finally:
            if started and container is not None:
                self.io.say(self.t("check.stopping"))
                try:
                    asyncio.run(container.stop(adb, device.address))
                except ContainerError as exc:
                    self.io.say(self.t("check.stop_failed", reason=exc))

    def check_lines(self, check: devices.DeviceCheck, kind: str) -> list[str]:
        guide = GUIDE[self.io.lang]
        if not check.adb:
            return [self.t("item.no_adb")]
        if check.state != "device":
            lines = [self.t("item.connect", detail=check.connect)] if check.connect and check.state != "unauthorized" else []
            if check.state == "unauthorized":
                return [*lines, self.t("item.unauthorized")]
            if check.state == "offline":
                return [*lines, self.t("item.offline")]
            return lines or [self.t("item.not_found", detail=check.detail or "-")]
        if not check.booted:
            return [self.t("item.booting")]
        lines = [self.t("item.connected")]
        if check.size is None:
            lines.append(self.t("item.size_unknown"))
        elif check.resolution_ok:
            lines.append(self.t("item.size_ok", size=f"{check.size[0]}x{check.size[1]}"))
        else:
            lines.append(self.t("item.size_bad", size=f"{check.size[0]}x{check.size[1]}"))
            if kind == "waydroid":
                lines += [self.t("item.size_waydroid"), "    waydroid prop set persist.waydroid.width 1280", "    waydroid prop set persist.waydroid.height 720"]
            else:
                lines.append(self.t("item.size_guide", guide=guide))
        lines.append(self.t("item.arm_ok") if check.arm64 else self.t("item.arm_bad", abis=check.abilist or "-", guide=guide))
        clients = check.clients
        lines.append(self.t("item.game_ok", clients=", ".join(self.client_label(client) for client in clients)) if clients else self.t("item.game_none"))
        return lines

    def ask_client(self, plan: Plan, user: User, check: devices.DeviceCheck | None, current: str | None) -> None:
        installed = check.clients if check is not None and check.reached else []
        if current and (not installed or current in installed):
            default = current
        else:
            default = installed[0] if installed else "Official"
        options = [self.t("client.installed", label=self.client_label(client)) if client in installed else self.client_label(client) for client in CLIENT_TYPES]
        user.client = CLIENT_TYPES[self.io.choose(self.t("client.q", name=self.label(plan, user)), options, CLIENT_TYPES.index(default))]
        if user.checked and user.client not in installed:
            user.checked = False

    # Access, linger, browser --------------------------------------------------------------------------------------

    def ask_access(self, plan: Plan) -> None:
        if plan.several:
            plan.gateway_port = self.gateway_port
        self.io.say("")
        current = self.before.lan if self.before else ""
        if self.io.choose(self.t("access.q"), [self.t("access.local"), self.t("access.lan")], 1 if current else 0) == 0:
            return
        addresses = devices.lan_addresses(self.tools)
        if current and current not in addresses:
            addresses.insert(0, current)
        if len(addresses) == 1:
            plan.lan = addresses[0]
            self.io.say(self.t("access.found", address=plan.lan))
        elif addresses:
            plan.lan = addresses[self.io.choose(self.t("access.pick"), addresses, addresses.index(current) if current in addresses else 0)]
        else:
            plan.lan = self.io.text(self.t("access.type"), "", self.lan_check)
        self.io.say(self.t("access.warn"))
        self.io.say(self.t("access.fixed"))

    def lan_check(self, text: str) -> str | None:
        return None if _lan_address(text) else self.t("access.bad")

    def ask_linger(self, plan: Plan) -> None:
        if not self.service:
            return
        if linger_on(self.tools):
            self.io.say(self.t("linger.on"))
            return
        plan.linger = self.io.yes(self.t("linger.q"), True)

    def ask_browser(self, plan: Plan) -> None:
        if (self.tools.env.get("DISPLAY") or self.tools.env.get("WAYLAND_DISPLAY")) and self.tools.which("xdg-open"):
            plan.open_browser = self.io.yes(self.t("browser.q"), True)

    # Summary ------------------------------------------------------------------------------------------------------

    def describe_device(self, device: Device) -> str:
        if device.kind == "container":
            mode = "value.both" if device.stop else "value.start" if device.start else "value.neither"
            return self.t("value.container", name=device.container, address=device.address, mode=self.t(mode))
        if device.kind == "waydroid":
            return self.t("value.waydroid", address=device.address) if device.address else self.t("value.waydroid_later")
        if device.kind == "adb":
            return self.t("value.adb", address=device.address)
        return self.t("value.later")

    def describe(self, plan: Plan, names: dict[str, str]) -> dict[str, str]:
        """The plan as the user sees it, label by label; --setup compares two of these. A user's lines carry the name
        from `names` (by slug, the new plan's), so that a new name does not make every line of that user look new."""
        values = {self.t("label.lang"): "中文" if plan.lang == "zh" else "English"}
        gateway = urls(plan)[1]
        for user in plan.users:
            prefix = f"{names.get(user.slug, user.name or user.slug)} · " if plan.several else ""
            if plan.several and self.before is not None:
                values[prefix + self.t("label.name")] = user.name
            values[prefix + self.t("label.address")] = urls(plan)[0][user.slug]
            values[prefix + self.t("label.device")] = self.describe_device(user.device)
            values[prefix + self.t("label.game")] = self.client_label(user.client)
        if gateway:
            values[self.t("label.gateway")] = gateway
        values[self.t("label.access")] = self.t("value.lan", address=plan.lan) if plan.lan else self.t("value.local")
        return values

    def confirm(self, plan: Plan) -> bool:
        self.io.say("")
        self.io.say(self.t("summary.head"))
        names = {user.slug: user.name or user.slug for user in plan.users}
        after = self.describe(plan, names)
        if self.before is None:
            for label, value in after.items():
                self.io.say(self.t("summary.item", label=label, value=value))
        else:
            before = self.describe(self.before, names)
            changes = [(label, before.get(label), value) for label, value in after.items() if before.get(label) != value]
            self.io.say(self.t("summary.changes") if changes else self.t("summary.nothing"))
            for label, old, new in changes:
                self.io.say(self.t("summary.change", label=label, old=old if old is not None else self.t("value.none"), new=new))
        if plan.linger:
            self.io.say(self.t("summary.item", label=self.t("label.linger"), value=self.t("yes")))
        if plan.open_browser:
            self.io.say(self.t("summary.item", label=self.t("label.browser"), value=self.t("yes")))
        while self.busy(plan):
            if self.io.choose(self.t("busy.q"), [self.t("check.again"), self.t("busy.cancel")], 0) == 1:
                return False
        return self.io.choose(self.t("summary.confirm"), [self.t("summary.yes"), self.t("summary.no")], 0) == 0

    def busy(self, plan: Plan) -> bool:
        """--setup: whether an instance that is restarted is running a task now (it would end with the restart): those
        the plan changes, and the main one, which scripts/install.sh always restarts."""
        if not self.setup:
            return False
        found = False
        restarted = changed_instances(self.root, plan)
        if self.service and not any(user.main for user, _ in restarted):
            restarted.insert(0, (plan.users[0], self.main))
        for user, instance in restarted:
            state = instance_state(instance)
            if state and state.get("run", {}).get("state") not in (None, "idle"):
                self.io.say(self.t("busy", name=self.label(plan, user)))
                found = True
        return found


def linger_on(tools: devices.Tools) -> bool:
    output = tools.run(["loginctl", "show-user", pwd.getpwuid(os.getuid()).pw_name, "--property=Linger"])
    return output.ok and output.out.strip() == "Linger=yes"


def urls(plan: Plan) -> tuple[dict[str, str], str]:
    """Each user's address to open (by slug), and the gateway's (empty without one)."""
    if plan.several and plan.gateway_port:
        base = instance_url(plan.lan or LOCAL, plan.gateway_port)[0]
        return {user.slug: f"{base}/{user.slug}/" for user in plan.users}, f"{base}/"
    return {user.slug: f"{instance_url(plan.lan or LOCAL, user.port)[0]}/" for user in plan.users}, ""


# Writing --------------------------------------------------------------------------------------------------------------


def env_value(value: str) -> str:
    """A value for a shell env file that sourcing reads back as it is, and runs nothing."""
    return shlex.quote(value) if value else ""


def update_env_file(path: Path, values: dict[str, str]) -> None:
    """Set each KEY: its last active line is replaced; else the line goes right after a commented-out `#KEY=` example;
    else it is added at the end. Comments and every other line stay. A new file gets mode 600, an existing one keeps its mode."""
    if not values:
        return
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    added = False
    for key, value in values.items():
        if "\n" in value or "\r" in value or "\0" in value:
            raise SetupError(f"{key}: a value with a line break")
        active = [index for index, line in enumerate(lines) if (match := _SETTING_RE.match(line)) and match.group(2) == key]
        if active:
            match = _SETTING_RE.match(lines[active[-1]])
            assert match is not None
            lines[active[-1]] = f"{match.group(1) or ''}{key}={env_value(value)}"
            continue
        examples = [index for index, line in enumerate(lines) if (match := _EXAMPLE_RE.match(line)) and match.group(1) == key]
        if examples:
            lines.insert(examples[0] + 1, f"{key}={env_value(value)}")
            continue
        if not added:
            lines += ["", "# Set by scripts/install.sh (the questions of the installation)."]
            added = True
        lines.append(f"{key}={env_value(value)}")
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _hosts_with(current: str, entry: str) -> str:
    items = [item.strip() for item in current.split(",") if item.strip()]
    return ",".join(items if entry.lower() in (item.lower() for item in items) else [*items, entry])


def desired_env(plan: Plan, user: User, instance: Instance) -> dict[str, str]:
    """The lines a user's local.env needs, only those that differ from what it sets now."""
    want: dict[str, str] = {}
    if user.main:
        want["MAA_WEBUI_PORT"] = str(user.port)
        if plan.several:
            want.update(MAA_WEBUI_NAME=user.name, MAA_WEBUI_SLUG=user.slug, MAA_WEBUI_HOST=LOCAL)
        else:
            want["MAA_WEBUI_HOST"] = plan.lan or LOCAL
            if plan.lan:
                want["MAA_WEBUI_ALLOWED_HOSTS"] = _hosts_with(instance.env.get("MAA_WEBUI_ALLOWED_HOSTS", ""), f"{plan.lan}:{user.port}")
    else:
        want["MAA_WEBUI_NAME"] = user.name
        if "MAA_WEBUI_HOST" in instance.own:
            want["MAA_WEBUI_HOST"] = LOCAL  # behind the gateway, instances listen on 127.0.0.1 only
    if user.device.kind in ("container", "waydroid", "adb") and not user.device.keep:
        want["MAA_WEBUI_CONTAINER"] = user.device.container
    defaults = {"MAA_WEBUI_HOST": LOCAL, "MAA_WEBUI_PORT": str(MAIN_PORT), "MAA_WEBUI_SLUG": "main"}
    return {key: value for key, value in want.items() if instance.env.get(key, defaults.get(key, "")) != value}


def desired_config(plan: Plan, user: User, config: dict[str, Any]) -> dict[str, Any]:
    """The config.json sections that change, as a partial update for Store.update_config."""
    want: dict[str, Any] = {"client_type": user.client, "ui": {"lang": plan.lang}}
    device = user.device
    if device.kind in ("container", "waydroid", "adb") and not device.keep:
        connection = {"preset": "Waydroid" if device.kind == "waydroid" else "ADB"}
        if device.kind == "waydroid":
            connection["address"] = ""  # looked up each time (DESIGN 9.5); the one found now is only shown
        elif device.address:
            connection["address"] = device.address
        want["connection"] = connection
        # MAA_WEBUI_CONTAINER is written for this answer: a container chosen on the page before must not override it (9.2).
        want["container"] = {"name": None}
    if device.kind == "container" and not device.keep:
        want["container"] = {**want["container"], "start": device.start, "stop": device.stop}
    partial: dict[str, Any] = {}
    for key, value in want.items():
        if isinstance(value, dict):
            changed = {sub: item for sub, item in value.items() if config[key].get(sub) != item}
            if changed:
                partial[key] = changed
        elif config.get(key) != value:
            partial[key] = value
    return partial


def instance_for(root: Path, user: User) -> Instance:
    if user.main:
        return installation(root)[0]
    return load_instance(root, user.folder) or Instance(user.folder, {}, set(), root / "instances" / user.folder / "data", default_config())


def changed_instances(root: Path, plan: Plan) -> list[tuple[User, Instance]]:
    """Existing instances that the plan changes (local.env or config.json)."""
    found = []
    for user in plan.users:
        instance = instance_for(root, user)
        if user.existing and (desired_env(plan, user, instance) or desired_config(plan, user, instance.config)):
            found.append((user, instance))
    return found


def instance_state(instance: Instance, timeout: float = 3.0) -> dict[str, Any] | None:
    """The instance's /api/state, or None when it does not answer."""
    base, host = instance_url(instance.host, instance.port)
    try:
        with httpx.Client(trust_env=False, timeout=timeout) as client:
            response = client.get(f"{base}/api/state", headers={"Host": host})
        doc = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def write_config(data: Path, partial: dict[str, Any]) -> None:
    """Change an instance's config.json through the app's Store and its validation (creating it with the defaults and
    the default task list when it is missing, as the app's first start does)."""
    catalog = CatalogLoader(PACKAGE_DIR / "catalog")
    store = Store(Paths(data), lambda task_type: catalog.get_sync().task_defaults(task_type))
    store.load()
    asyncio.run(store.update_config(partial, check_rev=False))


class Apply:
    """Writes the plan: local.env, instances (through scripts/add-instance.sh), gateway.env (through
    scripts/install-gateway.sh), each config.json (Store). With services, installs and (re)starts the extra instances
    and the gateway (the main instance is scripts/install.sh's step 6) and switches on linger."""

    def __init__(self, root: Path, plan: Plan, console: Console, tools: devices.Tools, service: bool = True) -> None:
        self.root = root
        self.plan = plan
        self.io = console
        self.tools = tools
        self.service = service

    def say(self, text: str) -> None:
        self.io.say(f"==> {text}")

    def script(self, name: str, *args: str) -> None:
        argv = ["bash", str(self.root / "scripts" / name), *args]
        self.say("Running: " + " ".join(shlex.quote(word) for word in ["scripts/" + name, *args]))
        try:
            done = subprocess.run(argv, env=self.tools.env, cwd=self.root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SetupError(f"scripts/{name} failed: {exc}") from None
        for line in (done.stdout + done.stderr).splitlines():
            # The scripts' closing advice (open the page and set the device, start it by hand) is the setup's to give.
            if not line.startswith(("==> Done.", "==> A gateway", "==> Skipped the user service")):
                self.io.say(line)
        if done.returncode != 0:
            raise SetupError(f"scripts/{name} failed (exit code {done.returncode})")

    def systemctl(self, *args: str) -> None:
        self.say("Running: systemctl --user " + " ".join(args))
        output = self.tools.run(["systemctl", "--user", *args], timeout=60)
        if not output.ok:
            raise SetupError(f"systemctl --user {' '.join(args)} failed: {output.last_line() or output.code}")

    def run(self) -> None:
        plan, root = self.plan, self.root
        main_file = root / "local.env"
        if not main_file.exists():
            fd = os.open(main_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write((root / "local.env.example").read_text(encoding="utf-8"))
            self.say("Created local.env from local.env.example")
        restart: list[User] = []
        for user in plan.users:
            if not user.main and not user.existing:
                args = [user.folder, str(user.port)] + (["--container", user.device.container] if user.device.container else [])
                self.script("add-instance.sh", *args, "--no-service")
            instance = instance_for(root, user)
            lines = desired_env(plan, user, instance)
            if lines:
                target = main_file if user.main else root / "instances" / user.folder / "local.env"
                update_env_file(target, lines)
                self.say(f"{target.relative_to(root)}: " + ", ".join(f"{key}={value}" for key, value in lines.items()))
            instance = instance_for(root, user)
            partial = desired_config(plan, user, instance.config)
            if partial or not (instance.data / "config.json").exists():
                write_config(instance.data, partial)
                self.say(f"{self.shown(instance.data / 'config.json')}: " + json.dumps(partial, ensure_ascii=False))
            if user.existing and not user.main and (lines or partial):
                restart.append(user)
        gateway_changed = False
        if plan.several:
            created = not (root / "gateway.env").exists()
            if created:
                self.script("install-gateway.sh", "--no-service")
            current = gateway_values(root) or {}
            want = {"MAA_WEBUI_GATEWAY_HOST": plan.lan or LOCAL, "MAA_WEBUI_GATEWAY_PORT": str(plan.gateway_port)}
            if plan.lan:
                want["MAA_WEBUI_GATEWAY_ALLOWED_HOSTS"] = _hosts_with(current.get("MAA_WEBUI_GATEWAY_ALLOWED_HOSTS", ""), f"{plan.lan}:{plan.gateway_port}")
            defaults = {"MAA_WEBUI_GATEWAY_HOST": LOCAL, "MAA_WEBUI_GATEWAY_PORT": str(GATEWAY_PORT)}
            lines = {key: value for key, value in want.items() if current.get(key, defaults.get(key, "")) != value}
            if lines:
                update_env_file(root / "gateway.env", lines)
                self.say("gateway.env: " + ", ".join(f"{key}={value}" for key, value in lines.items()))
            gateway_changed = created or bool(lines)
        self.say(self.io.t("done.written"))
        if not self.service:
            return
        for user in plan.users:
            if not user.main and (not user.existing or user in restart):
                self.script("add-instance.sh", user.folder, str(user.port))
            if user in restart:
                self.systemctl("restart", f"maa-webui@{user.folder}.service")
        if plan.several and (gateway_changed or not self.gateway_running()):
            self.script("install-gateway.sh")
        if plan.linger:
            name = pwd.getpwuid(os.getuid()).pw_name
            output = self.tools.run(["loginctl", "enable-linger", name])
            if output.ok:
                self.say(self.io.t("apply.linger"))
            else:
                self.say(self.io.t("apply.linger_failed", reason=output.last_line() or ("loginctl not found" if output.missing else f"exit code {output.code}"), user=name))

    def shown(self, path: Path) -> str:
        with contextlib.suppress(ValueError):
            return str(path.relative_to(self.root))
        return str(path)

    def gateway_running(self) -> bool:
        return self.tools.run(["systemctl", "--user", "is-active", "--quiet", "maa-webui-gateway.service"]).ok


# The readiness check --------------------------------------------------------------------------------------------------


class Readiness:
    """After the services are up (or with --check, on its own): per user, the instance answers, maa-cli, MaaCore and
    the resource are there, the device answers the app's own connection test, and resolution, ARM64 and the game of
    the chosen client type. One verdict per user. Asks nothing and changes nothing."""

    def __init__(self, root: Path, console: Console, tools: devices.Tools, plan: Plan | None = None, service: bool = True, wait: float = 0.0) -> None:
        self.root = root
        self.io = console
        self.tools = tools
        self.plan = plan
        self.service = service
        self.wait = wait  # seconds to wait for a service that was just (re)started
        self.strings = {lang: read_json(PACKAGE_DIR / "catalog" / "i18n" / f"{lang}.json") for lang in ("zh", "en")}

    def t(self, key: str, **values: Any) -> str:
        return self.io.t(key, **values)

    def run(self) -> bool:
        main, extras = installation(self.root)
        everyone = [main, *extras]
        gateway = gateway_values(self.root)
        if self.plan is not None:
            wanted = {(user.folder if not user.main else "") for user in self.plan.users}
            everyone = [item for item in everyone if item.folder in wanted]
            gateway = gateway if self.plan.several else None
        elif not extras:
            gateway = None
        gateway_url = ""
        if gateway is not None:
            port = gateway.get("MAA_WEBUI_GATEWAY_PORT") or str(GATEWAY_PORT)
            gateway_url = instance_url(gateway.get("MAA_WEBUI_GATEWAY_HOST") or LOCAL, int(port) if port.isdigit() else GATEWAY_PORT)[0]
        all_ready = True
        for instance in everyone:
            all_ready = self.instance(instance, gateway_url, len(everyone) > 1) and all_ready
        if gateway_url:
            self.io.say("")
            if self.answers(gateway_url, "/", self.wait):
                self.io.say(self.t("ready.gateway", url=f"{gateway_url}/"))
            else:
                all_ready = False
                self.io.say(self.t("ready.no_gateway", url=f"{gateway_url}/"))
                self.io.say(f"  - {self.t('step.gateway')}")
        self.io.say("")
        if all_ready:
            self.io.say(self.t("ready.tasks"))
        else:
            self.io.say(self.t("ready.again"))
        if self.plan is not None and self.plan.open_browser:
            self.open_browser(f"{gateway_url}/" if gateway_url else urls(self.plan)[0][self.plan.users[0].slug])
        return all_ready

    def answers(self, base: str, path: str, wait: float) -> dict[str, Any] | bool:
        """GET base+path with the right Host; the JSON document (or True for a page) once it answers, else False."""
        host = base.split("//", 1)[1]
        deadline = time.monotonic() + wait
        while True:
            try:
                with httpx.Client(trust_env=False, timeout=3.0) as client:
                    response = client.get(base + path, headers={"Host": host})
                if response.status_code in (200, 302):
                    if path == "/api/state":
                        doc = response.json()
                        return doc if isinstance(doc, dict) else False
                    return True
            except (httpx.HTTPError, ValueError):
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)

    def post(self, base: str, path: str, timeout: float) -> dict[str, Any] | None:
        host = base.split("//", 1)[1]
        try:
            with httpx.Client(trust_env=False, timeout=timeout) as client:
                response = client.post(base + path, headers={"Host": host, "X-MAA-WebUI": "1"})
            doc = response.json()
        except (httpx.HTTPError, ValueError):
            return None
        return doc if isinstance(doc, dict) else None

    def get(self, base: str, path: str) -> dict[str, Any] | None:
        host = base.split("//", 1)[1]
        try:
            with httpx.Client(trust_env=False, timeout=30.0) as client:
                doc = client.get(base + path, headers={"Host": host}).json()
        except (httpx.HTTPError, ValueError):
            return None
        return doc if isinstance(doc, dict) else None

    def user_of(self, instance: Instance) -> User | None:
        if self.plan is None:
            return None
        return next((user for user in self.plan.users if (user.main and instance.main) or (not user.main and user.folder == instance.folder)), None)

    def instance(self, instance: Instance, gateway_url: str, several: bool) -> bool:
        guide = GUIDE[self.io.lang]
        user = self.user_of(instance)
        env = {**_clean_env(), **instance.env}
        settings = Settings.from_env(env)
        config = read_config(instance.data)
        container = effective_name(config, settings.container)  # the one in effect (DESIGN 9.2)
        name = instance.name or instance.slug
        base = instance_url(settings.host, settings.port)[0]
        open_url = f"{gateway_url}/{instance.slug}/" if gateway_url else f"{base}/"
        self.io.say("")
        self.io.say(self.t("ready.head", name=name) if several else self.t("ready.head_one"))
        missing: list[tuple[str, str]] = []

        def bad(line: str, step: str) -> None:
            self.io.say(f"  {line}")
            missing.append((line.removeprefix("! "), step))

        state = self.answers(base, "/api/state", self.wait)
        # An empty address with the preset Waydroid is looked up in `waydroid status` (DESIGN 9.5).
        waydroid = devices.waydroid_status(self.tools) if config["connection"]["preset"] == "Waydroid" else None
        address = config["connection"]["address"].strip() or (waydroid.address if waydroid else "")
        if state:
            self.io.say(f"  {self.t('ready.answers')} ({base}/)")
            versions = self.get(base, "/api/versions") or {}
            test = self.post(base, "/api/connection/test", 120.0) or {"ok": False, "steps": []}
        else:
            bad(self.t("ready.no_answer") + f" ({base}/)", self.t("step.service", unit=instance.unit) if self.service else self.t("step.run", name=f" {instance.folder}" if instance.folder else ""))
            versions = asyncio.run(MaaInfo(settings, ResourceIndex(settings.resource_dirs)).versions())
            test = asyncio.run(Adb(settings).test(config, address)) if waydroid is None or (waydroid.running and address) else {"ok": False, "steps": []}
        resource = (versions.get("resource") or {}).get("last_updated", "") if isinstance(versions.get("resource"), dict) else ""
        if not versions.get("maa_cli"):
            bad(self.t("ready.no_cli"), self.t("step.install"))
        elif not versions.get("maa_core"):
            bad(self.t("ready.no_core"), self.t("step.install"))
        elif not resource:
            bad(self.t("ready.no_resource"), self.t("step.resource"))
        else:
            self.io.say(f"  {self.t('ready.maa', cli=versions['maa_cli'], core=versions['maa_core'], resource=resource)}")

        # Checked during the questions, or the device has answered this instance before (its first-visit hint is gone).
        known = (user is not None and user.checked) or (isinstance(state, dict) and state.get("setup_hint") is False)
        if test.get("ok"):
            self.io.say(f"  {self.t('ready.device', address=address)}")
            self.details(settings, config, address, waydroid is not None, bad)
        elif waydroid is not None and not waydroid.running:
            # Off counts like a container that is off: a run starts it.
            if known:
                self.io.say(f"  {self.t('ready.waydroid_off')}")
            else:
                bad(self.t("ready.waydroid_unchecked"), self.t("step.waydroid_start"))
        elif waydroid is None and container and self.container_off(settings, container):
            if config["container"]["start"] and known:
                self.io.say(f"  {self.t('ready.container_off')}")
            elif config["container"]["start"]:
                bad(self.t("ready.container_unchecked"), self.t("step.container_start", name=container))
            else:
                bad(self.t("ready.no_device", address=address, detail=self.t("found.stopped")), self.t("step.container_auto", name=container))
        elif user is not None and user.device.kind == "later" and address == DEFAULT_ADDRESS:
            steps = test.get("steps") or [{}]
            bad(self.t("ready.no_address") + f" ({address}: {steps[-1].get('detail', '-')})", self.t("step.later", guide=guide))
        else:
            steps = test.get("steps") or [{}]
            detail = str(steps[-1].get("detail") or "-")[:200]
            step = self.t("step.unauthorized") if "unauthorized" in detail or "authenticate" in detail else self.t("step.device", guide=guide)
            bad(self.t("ready.no_device", address=address, detail=detail), step)

        if missing:
            self.io.say(f"  {self.t('ready.not')}")
            for line, step in missing:
                self.io.say(f"    - {line} → {step}")
            return False
        self.io.say(f"  {self.t('ready.ok', url=open_url)}")
        return True

    def container_off(self, settings: Settings, container: str) -> bool:
        try:
            return not asyncio.run(Container(dataclasses.replace(settings, container=container)).running())
        except ContainerError:
            return False

    def details(self, settings: Settings, config: dict[str, Any], address: str, waydroid: bool, bad: Callable[[str, str], None]) -> None:
        guide = GUIDE[self.io.lang]
        adb = adb_for(config, settings.adb_bin) or settings.adb_bin
        check = devices.check_device(self.tools, adb, address)
        if not check.reached:
            return
        size = f"{check.size[0]}x{check.size[1]}" if check.size else "?"
        if check.resolution_ok:
            self.io.say(f"  {self.t('item.size_ok', size=size)}")
        else:
            bad(self.t("item.size_bad", size=size), self.t("step.size_waydroid") if waydroid else self.t("step.size", guide=guide))
        if check.arm64:
            self.io.say(f"  {self.t('item.arm_ok')}")
        else:
            bad(self.t("item.arm_bad", abis=check.abilist or "-", guide=guide), self.t("step.arm", guide=guide))
        client = config["client_type"]
        label = self.strings[self.io.lang].get(f"client_type.{client}", client)
        if client in check.clients:
            self.io.say(f"  {self.t('ready.game_ok', client=label)}")
        else:
            bad(self.t("ready.game_bad", client=label), self.t("step.game", client=label))

    def open_browser(self, url: str) -> None:
        program = self.tools.which("xdg-open")
        if program is None:
            return
        self.io.say(self.t("ready.opening", url=url))
        with contextlib.suppress(OSError):
            subprocess.Popen([program, url], env=self.tools.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# Command line ---------------------------------------------------------------------------------------------------------


def _write_plan(path: Path, plan: Plan) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(plan.dump())


def main(argv: list[str] | None = None, console: Console | None = None, tools: devices.Tools | None = None, free: Callable[[int], bool] = port_free) -> int:
    parser = argparse.ArgumentParser(prog="python -m maa_webui.setup", description="The questions of scripts/install.sh, and its readiness check.")
    parser.add_argument("command", choices=("ask", "apply", "check"))
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the checkout (default: the current directory)")
    parser.add_argument("--plan", type=Path, help="the answers: written by ask, read by apply and check")
    parser.add_argument("--setup", action="store_true", help="ask on an existing installation, its current values as the defaults")
    parser.add_argument("--no-service", dest="service", action="store_false", help="no user services")
    parser.add_argument("--wait", type=float, default=0.0, help="check: seconds to wait for instances that are starting")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    tools = tools or devices.Tools()
    if args.command == "ask":
        if args.plan is None:
            parser.error("ask needs --plan")
        console = console or Console(env_lang(tools.env))
        questions = Questions(root, console, tools, setup=args.setup, service=args.service, free=free)
        try:
            plan = questions.ask()
            confirmed = questions.confirm(plan)
        except (Cancelled, KeyboardInterrupt):
            console.say("")
            console.say(console.t("cancelled"))
            return 1
        if not confirmed:
            console.say(console.t("cancelled"))
            return 1
        _write_plan(args.plan, plan.checked())
        return 0
    try:
        plan = Plan.load(args.plan.read_text(encoding="utf-8")) if args.plan else None
    except (OSError, ValueError, TypeError, KeyError, SetupError) as exc:
        print(f"error: cannot read the plan: {exc}", file=sys.stderr)
        return 1
    if console is None:
        lang = plan.lang if plan else installation(root)[0].config["ui"]["lang"] if (root / "local.env").exists() else env_lang(tools.env)
        console = Console(lang)
    if args.command == "apply":
        if plan is None:
            parser.error("apply needs --plan")
        try:
            Apply(root, plan, console, tools, service=args.service).run()
        except SetupError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
    return 0 if Readiness(root, console, tools, plan, service=args.service, wait=args.wait).run() else 1


if __name__ == "__main__":
    raise SystemExit(main())

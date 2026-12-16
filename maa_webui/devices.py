"""Finding the Android device for the setup (DESIGN 12.6) and a read-only check of one over adb: Docker containers that
look like Redroid, Waydroid, the devices adb knows. Every program runs from PATH as an argument list with a timeout,
never through a shell; what it prints is untrusted and checked before it is used. Nothing here changes a device
setting or starts the game."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field

from .settings import CONTAINER_NAME_RE

# The game's package per client type, as MaaCore's resource/config.json names them (`packageName`).
CLIENT_PACKAGES: dict[str, str] = {
    "Official": "com.hypergryph.arknights",
    "Bilibili": "com.hypergryph.arknights.bilibili",
    "txwy": "tw.txwy.and.arknights",
    "YoStarEN": "com.YoStarEN.Arknights",
    "YoStarJP": "com.YoStarJP.Arknights",
    "YoStarKR": "com.YoStarKR.Arknights",
}
ADB_PORT = 5555
# An adb serial (`emulator-5554`, a phone's serial) or a network address (`host:port`, `[v6]:port`).
_ADDRESS_RE = re.compile(r"(?:\[[0-9A-Fa-f:]{2,39}\]|[A-Za-z0-9][A-Za-z0-9._-]{0,99})(?::(\d{1,5}))?")
_CONTAINER_ID_RE = re.compile(r"[0-9a-f]{12,64}")
# What `adb devices` says about one: device, unauthorized, offline, "no permissions (…)"; printable, not too long.
_STATE_RE = re.compile(r"[^\x00-\x1f\x7f-\x9f]{1,120}")
_SIZE_RE = re.compile(r"^(Physical|Override) size:\s*(\d{2,5})x(\d{2,5})\s*$", re.MULTILINE)
_LIMIT = 4 * 1024 * 1024  # more output than this from one command is not read


def valid_address(text: str) -> bool:
    """A device address the setup accepts: an adb serial or `host:port` with a port from 1 to 65535."""
    match = _ADDRESS_RE.fullmatch(text)
    if match is None:
        return False
    port = match.group(1)
    return port is None or 1 <= int(port) <= 65535


def is_network(address: str) -> bool:
    return ":" in address and valid_address(address)


@dataclass(frozen=True)
class Output:
    code: int | None
    out: str = ""
    err: str = ""
    missing: bool = False  # the program is not installed (or cannot be run)
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.code == 0

    def last_line(self) -> str:
        lines = (self.err.strip() or self.out.strip()).splitlines()
        return lines[-1].strip()[:200] if lines else ""


class Tools:
    """Runs the programs the setup asks: by name from the PATH of `env` (default: this process's)."""

    def __init__(self, env: Mapping[str, str] | None = None, timeout: float = 15.0) -> None:
        self.env = dict(os.environ if env is None else env)
        self.timeout = timeout

    def which(self, name: str) -> str | None:
        if os.sep in name:
            return name if os.access(name, os.X_OK) else None
        return shutil.which(name, path=self.env.get("PATH", ""))

    def run(self, argv: list[str], timeout: float | None = None) -> Output:
        program = self.which(argv[0])
        if program is None:
            return Output(None, missing=True)
        try:
            done = subprocess.run([program, *argv[1:]], env=self.env, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout or self.timeout, check=False, start_new_session=True)
        except subprocess.TimeoutExpired:
            return Output(None, timed_out=True)
        except OSError:
            return Output(None, missing=True)
        return Output(done.returncode, done.stdout[:_LIMIT].decode("utf-8", "replace"), done.stderr[:_LIMIT].decode("utf-8", "replace"))


# Docker -------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ContainerInfo:
    name: str
    image: str
    running: bool
    address: str  # the adb address from its port mapping; empty when it publishes none


def docker_problem(output: Output) -> str:
    """Why docker could not be asked: `missing`, `denied` (no permission for its socket), `daemon` (not running) or `failed`."""
    if output.missing:
        return "missing"
    text = (output.err + output.out).lower()
    if "permission denied" in text:
        return "denied"
    if "cannot connect to the docker daemon" in text or "is the docker daemon running" in text:
        return "daemon"
    return "failed"


def _published_address(doc: dict) -> str:
    """The adb address of a container from its port mapping (`5555/tcp`); host networking means the host's 5555."""
    host_config = doc.get("HostConfig") if isinstance(doc.get("HostConfig"), dict) else {}
    if host_config.get("NetworkMode") == "host":
        return f"127.0.0.1:{ADB_PORT}"
    bindings = host_config.get("PortBindings") if isinstance(host_config.get("PortBindings"), dict) else {}
    for binding in bindings.get(f"{ADB_PORT}/tcp") or []:
        if not isinstance(binding, dict):
            continue
        port, host = str(binding.get("HostPort") or ""), str(binding.get("HostIp") or "")
        if not (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535):
            continue
        if host in ("", "0.0.0.0"):
            return f"127.0.0.1:{int(port)}"
        try:
            parsed = ipaddress.ip_address(host)
        except ValueError:
            continue
        if parsed.is_unspecified:
            return f"[::1]:{int(port)}"
        return f"[{parsed}]:{int(port)}" if parsed.version == 6 else f"{parsed}:{int(port)}"
    return ""


def list_containers(tools: Tools) -> tuple[list[ContainerInfo], str | None]:
    """Containers that look like an Android device (the image names redroid, or port 5555 is published), running or
    stopped. The second value names the problem when docker could not be asked (see docker_problem)."""
    listed = tools.run(["docker", "ps", "-a", "-q", "--no-trunc"])
    if not listed.ok:
        return [], docker_problem(listed)
    ids = [line.strip() for line in listed.out.splitlines() if _CONTAINER_ID_RE.fullmatch(line.strip())]
    if not ids:
        return [], None
    inspected = tools.run(["docker", "inspect", *ids[:200]], timeout=30)
    if not inspected.ok:
        return [], docker_problem(inspected)
    try:
        docs = json.loads(inspected.out)
    except ValueError:
        return [], "failed"
    found: list[ContainerInfo] = []
    for doc in docs if isinstance(docs, list) else []:
        if not isinstance(doc, dict):
            continue
        name = str(doc.get("Name") or "").lstrip("/")
        config = doc.get("Config") if isinstance(doc.get("Config"), dict) else {}
        state = doc.get("State") if isinstance(doc.get("State"), dict) else {}
        image = str(config.get("Image") or "")[:120]
        if not CONTAINER_NAME_RE.fullmatch(name) or len(name) > 128 or not image.isprintable():
            continue
        address = _published_address(doc)
        if "redroid" in image.lower() or address:
            found.append(ContainerInfo(name, image, state.get("Running") is True, address))
    found.sort(key=lambda item: (not item.running, item.name))
    return found, None


# Waydroid -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class WaydroidInfo:
    installed: bool
    running: bool
    address: str  # `<IP address>:5555` while it runs, else empty


def waydroid_status(tools: Tools) -> WaydroidInfo:
    """`waydroid status`: whether its session runs, and the adb address from the `IP address` line."""
    output = tools.run(["waydroid", "status"])
    if output.missing:
        return WaydroidInfo(False, False, "")
    fields: dict[str, str] = {}
    for line in output.out.splitlines():
        key, _, value = line.partition(":")
        fields[key.strip().lower()] = value.strip()
    running = fields.get("session", "").upper() == "RUNNING"
    address = ""
    try:
        address = f"{ipaddress.IPv4Address(fields.get('ip address', ''))}:{ADB_PORT}" if running else ""
    except ValueError:
        pass
    return WaydroidInfo(True, running, address)


# adb ----------------------------------------------------------------------------------------------------------------


def adb_devices(tools: Tools, adb: str = "adb") -> tuple[list[tuple[str, str]], bool]:
    """`adb devices`: (serial, state) pairs, and whether adb is there at all."""
    output = tools.run([adb, "devices"])
    if output.missing:
        return [], False
    devices: list[tuple[str, str]] = []
    for line in output.out.splitlines():
        serial, _, state = line.partition("\t")
        serial, state = serial.strip(), state.strip()
        if valid_address(serial) and _STATE_RE.fullmatch(state):
            devices.append((serial, state))
    return devices, True


@dataclass
class DeviceCheck:
    """What a read-only look at one device found."""

    address: str
    adb: bool = True  # adb was found
    connect: str = ""  # adb connect's message when it did not connect
    state: str = ""  # device, unauthorized, offline, or empty: not found
    detail: str = ""  # adb's last message when the device was not found
    booted: bool = False
    size: tuple[int, int] | None = None
    abilist: str = ""
    packages: frozenset[str] = field(default_factory=frozenset)

    @property
    def reached(self) -> bool:
        return self.state == "device" and self.booted

    @property
    def clients(self) -> list[str]:
        """Client types whose game package is installed, in the order of the client type list."""
        return [client for client, package in CLIENT_PACKAGES.items() if package in self.packages]

    @property
    def resolution_ok(self) -> bool:
        """16:9 (either way round) and at least 1280x720."""
        if self.size is None:
            return False
        long, short = max(self.size), min(self.size)
        return long * 9 == short * 16 and short >= 720

    @property
    def arm64(self) -> bool:
        return "arm64-v8a" in [item.strip() for item in self.abilist.split(",")]


def check_device(tools: Tools, adb: str, address: str) -> DeviceCheck:
    """Connect (a network address), then device state, boot, resolution (`wm size`), ABIs and the installed game
    packages. Stops where the device stops answering."""
    check = DeviceCheck(address)
    if tools.which(adb) is None:
        check.adb = False
        return check
    serial = ["-s", address] if address else []
    if is_network(address):
        output = tools.run([adb, "connect", address])
        text = output.out.strip() or output.err.strip()
        if not (output.ok and "connected to" in text and not any(word in text.lower() for word in ("failed", "unable", "cannot"))):
            check.connect = output.last_line() or ("timed out" if output.timed_out else f"exit code {output.code}")
    state = tools.run([adb, *serial, "get-state"])
    if state.ok and state.out.strip() in ("device", "unauthorized", "offline"):
        check.state = state.out.strip()
    else:
        text = (state.err + state.out).lower()
        check.state = "unauthorized" if "unauthorized" in text else "offline" if "offline" in text else ""
        check.detail = state.last_line() or check.connect
    if check.state != "device":
        return check
    check.booted = tools.run([adb, *serial, "shell", "getprop", "sys.boot_completed"]).out.strip() == "1"
    if not check.booted:
        return check
    sizes = {kind: (int(width), int(height)) for kind, width, height in _SIZE_RE.findall(tools.run([adb, *serial, "shell", "wm", "size"]).out)}
    check.size = sizes.get("Override") or sizes.get("Physical")
    check.abilist = tools.run([adb, *serial, "shell", "getprop", "ro.product.cpu.abilist"]).out.strip()[:200]
    listed = tools.run([adb, *serial, "shell", "pm", "list", "packages"], timeout=30).out
    check.packages = frozenset(line.strip().removeprefix("package:") for line in listed.splitlines() if line.strip().startswith("package:"))
    return check


# The machine's own addresses --------------------------------------------------------------------------------------

# Interfaces of containers, virtual machines and tunnels: never the home network.
_VIRTUAL = ("lo", "docker", "br-", "veth", "virbr", "vnet", "waydroid", "lxc", "tun", "tap", "wg", "tailscale", "zt", "cni", "flannel", "podman", "vboxnet", "vmnet")


def lan_addresses(tools: Tools) -> list[str]:
    """The machine's private IPv4 addresses on real interfaces (`ip -o -4 addr show scope global`), in that order."""
    output = tools.run(["ip", "-o", "-4", "addr", "show", "scope", "global"])
    found: list[str] = []
    for line in output.out.splitlines() if output.ok else []:
        words = line.split()
        if len(words) < 4 or words[2] != "inet" or words[1].startswith(_VIRTUAL):
            continue
        try:
            address = ipaddress.IPv4Interface(words[3]).ip
        except ValueError:
            continue
        if address.is_private and not address.is_loopback and not address.is_link_local and str(address) not in found:
            found.append(str(address))
    return found

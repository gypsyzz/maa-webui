"""Environment settings (DESIGN section 2) and the data directory layout (section 1)."""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_DIR = PACKAGE_DIR.parent

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 3001
DEFAULT_ACTIVITY_URL = "https://api.maa.plus/MaaAssistantArknights/api/gui/StageActivityV2.json"
# Docker's own pattern for container names (a container ID matches it too).
CONTAINER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]+$")


def maa_cli_data_dir(env: Mapping[str, str]) -> Path:
    """maa-cli's data directory, resolved the way maa-cli does it (MAA_DATA_DIR, XDG_DATA_HOME/maa, platform default)."""
    if env.get("MAA_DATA_DIR"):
        return Path(env["MAA_DATA_DIR"])
    if env.get("XDG_DATA_HOME"):
        return Path(env["XDG_DATA_HOME"]) / "maa"
    home = Path(env.get("HOME") or Path.home())
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "com.loong.maa"
    return home / ".local" / "share" / "maa"


@dataclass(frozen=True)
class Paths:
    """Files and directories under the data directory."""

    data: Path

    @property
    def config_json(self) -> Path:
        return self.data / "config.json"

    @property
    def queue_json(self) -> Path:
        return self.data / "queue.json"

    @property
    def state_json(self) -> Path:
        return self.data / "state.json"

    @property
    def maa_config_dir(self) -> Path:
        return self.data / "maa"

    @property
    def profile_json(self) -> Path:
        return self.maa_config_dir / "profiles" / "default.json"

    @property
    def run_json(self) -> Path:
        return self.maa_config_dir / "tasks" / "run.json"

    @property
    def maa_state_dir(self) -> Path:
        return self.data / "state"

    @property
    def cache_dir(self) -> Path:
        return self.data / "cache"

    @property
    def activity_json(self) -> Path:
        return self.cache_dir / "activity.json"

    @property
    def logs_dir(self) -> Path:
        return self.data / "logs"

    @property
    def bundled_maa(self) -> Path:
        return self.data / "bin" / "maa"

    @property
    def synthesis_hook(self) -> Path:
        return self.data / "lib" / "synthesis_count.so"

    @property
    def user_resource_dir(self) -> Path:
        """maa-cli's user resource (`$MAA_CONFIG_DIR/resource`), loaded when the profile has `resource.user_resource`."""
        return self.maa_config_dir / "resource"

    @property
    def synthesis_task_file(self) -> Path:
        return self.user_resource_dir / "tasks" / "maa_webui_synthesis.json"


@dataclass(frozen=True)
class Settings:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    data_dir: Path = REPO_DIR / "data"
    maa_bin: str = "maa"
    adb_bin: str = "adb"
    allowed_hosts: tuple[str, ...] = ()
    resource_dir: Path = Path("resource")
    activity_url: str = DEFAULT_ACTIVITY_URL
    cc: str = "cc"
    # Shown in the tab title and the top bar, to tell instances apart (DESIGN 12.1). Empty: not shown.
    name: str = ""
    # The device's Docker container (DESIGN 9.2), from the environment only; empty: no container handling.
    container: str = ""
    docker_bin: str = "docker"
    # Taps and swipes from the screenshot panel (DESIGN 9.3); off unless MAA_WEBUI_TOUCH=1, because the page has no login.
    touch: bool = False
    # Set (by scripts/run.sh NAME) for an extra instance only: the main instance's port, for the link back to its
    # instance selector (DESIGN 12.3). None: this is the main instance.
    main_port: int | None = None
    # The checkout whose instances/*/local.env the main instance's selector lists (DESIGN 12.3); tests replace it.
    instances_root: Path = REPO_DIR
    catalog_dir: Path = PACKAGE_DIR / "catalog"
    # Tunables that are not part of the environment contract; tests shorten them.
    stop_timeout: float = 20.0
    scheduler_interval: float = 20.0
    command_timeout: float = 15.0
    versions_ttl: float = 300.0
    activity_ttl: float = 6 * 3600.0
    activity_retry: float = 600.0
    ring_size: int = 5000
    start_scheduler: bool = True
    extra_env: dict[str, str] = field(default_factory=dict)

    @property
    def paths(self) -> Paths:
        return Paths(self.data_dir)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        data_dir = Path(env.get("MAA_WEBUI_DATA") or REPO_DIR / "data").expanduser()
        if not data_dir.is_absolute():
            data_dir = (Path.cwd() / data_dir).resolve()
        maa_bin = env.get("MAA_WEBUI_MAA_BIN") or ""
        if not maa_bin:
            bundled = Paths(data_dir).bundled_maa
            maa_bin = str(bundled) if bundled.is_file() else "maa"
        port_text = env.get("MAA_WEBUI_PORT") or str(DEFAULT_PORT)
        try:
            port = int(port_text)
        except ValueError:
            raise SystemExit(f"MAA_WEBUI_PORT is not a number: {port_text!r}") from None
        allowed = tuple(item.strip().lower() for item in (env.get("MAA_WEBUI_ALLOWED_HOSTS") or "").split(",") if item.strip())
        resource = env.get("MAA_WEBUI_RESOURCE_DIR") or str(maa_cli_data_dir(env) / "resource")
        main_port_text = (env.get("MAA_WEBUI_MAIN_PORT") or "").strip()
        if main_port_text and not (main_port_text.isascii() and main_port_text.isdigit() and 1 <= int(main_port_text) <= 65535):
            raise SystemExit(f"MAA_WEBUI_MAIN_PORT is not a port number: {main_port_text!r}")
        container = (env.get("MAA_WEBUI_CONTAINER") or "").strip()
        if container and not CONTAINER_NAME_RE.match(container):
            raise SystemExit("MAA_WEBUI_CONTAINER is not a valid Docker container name (letters, digits, _ . -, starting with a letter or digit)")
        return cls(
            host=env.get("MAA_WEBUI_HOST") or DEFAULT_HOST,
            port=port,
            data_dir=data_dir,
            maa_bin=maa_bin,
            adb_bin=env.get("MAA_WEBUI_ADB_BIN") or "adb",
            allowed_hosts=allowed,
            resource_dir=Path(resource).expanduser(),
            activity_url=env.get("MAA_WEBUI_ACTIVITY_URL") or DEFAULT_ACTIVITY_URL,
            cc=env.get("CC") or "cc",
            name=(env.get("MAA_WEBUI_NAME") or "").strip(),
            container=container,
            docker_bin=env.get("MAA_WEBUI_DOCKER_BIN") or "docker",
            touch=(env.get("MAA_WEBUI_TOUCH") or "").strip() == "1",
            main_port=int(main_port_text) if main_port_text else None,
        )

    def resolve_maa(self) -> Path | None:
        """The maa-cli binary as an existing path, or None."""
        return resolve_executable(self.maa_bin)

    def resource_dirs(self) -> list[Path]:
        """The installed resource plus maa-cli's hot-update overlay (`<data>/MaaResource/resource`) when present."""
        dirs = [self.resource_dir]
        overlay = self.resource_dir.parent / "MaaResource" / "resource"
        if overlay.is_dir() and overlay.resolve() != self.resource_dir.resolve():
            dirs.append(overlay)
        return dirs

    def child_env(self) -> dict[str, str]:
        """Environment of maa-cli child processes. The 合成数量 count (DESIGN 7.1) is only ever set for its own run."""
        env = dict(os.environ)
        env.pop("MAA_WEBUI_SYNTHESIS_COUNT", None)
        env.pop("MAA_WEBUI_SYNTHESIS_READINGS", None)
        env.update(self.extra_env)
        env["MAA_CONFIG_DIR"] = str(self.paths.maa_config_dir)
        env["MAA_STATE_DIR"] = str(self.paths.maa_state_dir)
        # maa-cli logs at warn level by default, which hides task progress; keep an explicit user choice.
        env.setdefault("MAA_LOG", "Info")
        return env


def resolve_executable(name: str) -> Path | None:
    if not name:
        return None
    if os.sep in name or (os.altsep and os.altsep in name):
        path = Path(name).expanduser()
        return path if path.is_file() and os.access(path, os.X_OK) else None
    found = shutil.which(name)
    return Path(found) if found else None

"""Environment settings (DESIGN section 2) and the data directory layout (section 1)."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_DIR = PACKAGE_DIR.parent

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 3001
DEFAULT_ACTIVITY_URL = "https://api.maa.plus/MaaAssistantArknights/api/gui/StageActivityV2.json"
# The game's stage table (the Chinese server's), tried in this order for the drops MAA's data does not name (DESIGN 6.4).
DEFAULT_STAGE_TABLE_URLS = (
    "https://raw.githubusercontent.com/yuanyan3060/ArknightsGameResource/main/gamedata/excel/stage_table.json",
    "https://raw.githubusercontent.com/Kengxxiao/ArknightsGameData/master/zh_CN/gamedata/excel/stage_table.json",
)
# Docker's own pattern for container names (a container ID matches it too).
CONTAINER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]+$")


def shared_cache_from(env: Mapping[str, str]) -> Path:
    """The folder that every instance of this user shares (`$XDG_CACHE_HOME/maa-webui`, else `~/.cache/maa-webui`)."""
    if env.get("MAA_WEBUI_SHARED_CACHE"):
        return Path(env["MAA_WEBUI_SHARED_CACHE"]).expanduser().absolute()
    xdg = env.get("XDG_CACHE_HOME") or ""
    base = Path(xdg) if Path(xdg).is_absolute() else Path(env.get("HOME") or Path.home()) / ".cache"
    return base / "maa-webui"


def stage_table_urls_from(text: str | None) -> tuple[str, ...]:
    """MAA_WEBUI_STAGE_TABLE_URLS: comma-separated http(s) URLs; unset: the defaults; empty: none (the feature is off)."""
    if text is None:
        return DEFAULT_STAGE_TABLE_URLS
    urls = tuple(item.strip() for item in text.split(",") if item.strip())
    for url in urls:
        if not url.startswith(("https://", "http://")):
            raise SystemExit(f"MAA_WEBUI_STAGE_TABLE_URLS: not an http(s) URL: {url!r}")
    return urls


def maa_cli_data_dir(env: Mapping[str, str]) -> Path:
    """maa-cli's data directory, resolved the way maa-cli does it (MAA_DATA_DIR, XDG_DATA_HOME/maa, ~/.local/share/maa)."""
    if env.get("MAA_DATA_DIR"):
        return Path(env["MAA_DATA_DIR"])
    if env.get("XDG_DATA_HOME"):
        return Path(env["XDG_DATA_HOME"]) / "maa"
    home = Path(env.get("HOME") or Path.home())
    return home / ".local" / "share" / "maa"


def maa_cli_cache_dir(env: Mapping[str, str]) -> Path:
    """maa-cli's cache directory, the same way (MAA_CACHE_DIR, XDG_CACHE_HOME/maa, ~/.cache/maa)."""
    if env.get("MAA_CACHE_DIR"):
        return Path(env["MAA_CACHE_DIR"])
    if env.get("XDG_CACHE_HOME"):
        return Path(env["XDG_CACHE_HOME"]) / "maa"
    return Path(env.get("HOME") or Path.home()) / ".cache" / "maa"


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
    def depot_json(self) -> Path:
        return self.data / "depot.json"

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

    @property
    def waits_task_file(self) -> Path:
        """The longer waits for the game's server (DESIGN 5), generated for every run."""
        return self.user_resource_dir / "tasks" / "maa_webui_waits.json"

    @property
    def stock_plans_dir(self) -> Path:
        """The plans the backend writes for 库存合成 (DESIGN 7.2), cleared before every run."""
        return self.maa_config_dir / "stock-plans"


@dataclass(frozen=True)
class Settings:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    data_dir: Path = REPO_DIR / "data"
    maa_bin: str = "maa"
    adb_bin: str = "adb"
    allowed_hosts: tuple[str, ...] = ()
    resource_dir: Path = Path("resource")
    # The tasks MAA's server changes between releases, which maa-cli fetches into its cache before a run and loads after
    # the hot update. From from_env only; built in code (the tests) there are none.
    quick_resource_dir: Path | None = None
    activity_url: str = DEFAULT_ACTIVITY_URL
    # The stage table's sources and the folder shared by the instances, for stage drops (DESIGN 6.4). from_env gives the
    # defaults; built in code (the tests) there are none, so nothing is fetched and nothing outside the data folder is used.
    stage_table_urls: tuple[str, ...] = ()
    shared_cache: Path | None = None
    cc: str = "cc"
    # Shown in the tab title and the top bar, to tell instances apart (DESIGN 12.1). Empty: not shown.
    name: str = ""
    # The device's Docker container (DESIGN 9.2), from the environment only; empty: no container handling.
    container: str = ""
    docker_bin: str = "docker"
    # Waydroid as the device (DESIGN 9.5), started as a user unit through systemd-run (systemctl and journalctl are taken
    # from the same folder). Not part of the environment: the programs on PATH; tests give fakes.
    waydroid_bin: str = "waydroid"
    systemd_run_bin: str = "systemd-run"
    # Taps and swipes from the screenshot panel (DESIGN 9.3); off unless MAA_WEBUI_TOUCH=1, because the page has no login.
    touch: bool = False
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
            quick_resource_dir=maa_cli_cache_dir(env) / "resource",
            activity_url=env.get("MAA_WEBUI_ACTIVITY_URL") or DEFAULT_ACTIVITY_URL,
            stage_table_urls=stage_table_urls_from(env.get("MAA_WEBUI_STAGE_TABLE_URLS")),
            shared_cache=shared_cache_from(env),
            cc=env.get("CC") or "cc",
            name=(env.get("MAA_WEBUI_NAME") or "").strip(),
            container=container,
            docker_bin=env.get("MAA_WEBUI_DOCKER_BIN") or "docker",
            touch=(env.get("MAA_WEBUI_TOUCH") or "").strip() == "1",
        )

    def resolve_maa(self) -> Path | None:
        """The maa-cli binary as an existing path, or None."""
        return resolve_executable(self.maa_bin)

    def resource_dirs(self) -> list[Path]:
        """The resource folders in the order maa-cli loads them: the installed one, its hot-update overlay
        (`<data>/MaaResource/resource`) and the tasks changed between releases (quick_resource_dir), when present."""
        dirs = [self.resource_dir]
        overlay = self.resource_dir.parent / "MaaResource" / "resource"
        if overlay.is_dir() and overlay.resolve() != self.resource_dir.resolve():
            dirs.append(overlay)
        if self.quick_resource_dir is not None and self.quick_resource_dir.is_dir():
            dirs.append(self.quick_resource_dir)
        return dirs

    def child_env(self) -> dict[str, str]:
        """Environment of maa-cli child processes. The 合成数量 count (DESIGN 7.1) is only ever set for its own run."""
        env = dict(os.environ)
        env.pop("MAA_WEBUI_SYNTHESIS_COUNT", None)
        env.pop("MAA_WEBUI_SYNTHESIS_READINGS", None)
        for key in ("MAA_WEBUI_STOCK_PLANS", "MAA_WEBUI_STOCK_RUNS", "MAA_WEBUI_STOCK_DRY", "MAA_WEBUI_STOCK_WAITS"):
            env.pop(key, None)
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

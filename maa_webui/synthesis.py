"""合成数量 for 缺口材料合成 (DESIGN 7.1) and 库存合成 (7.2): the preloaded hook (native/synthesis_count.c and
native/stock_craft.c, one shared object), its build, the check that the installed MaaCore still has the functions it
replaces, and the environment of the run. Also which other runs get the task file for its longer waits (7.1).

`python -m maa_webui.synthesis` builds the hook into the data directory (scripts/install.sh does that).
"""

from __future__ import annotations

import asyncio
import contextlib
import mmap
import os
import shlex
import struct
import sys
from pathlib import Path
from typing import Any

from .settings import REPO_DIR, Settings
from .util import ApiError, ValidationError, is_int, run_command

COUNT_ENV = "MAA_WEBUI_SYNTHESIS_COUNT"
# 库存合成 (DESIGN 7.2): the folder the plans go to, and which counted Custom runs of the plugin are ours.
STOCK_PLANS_ENV = "MAA_WEBUI_STOCK_PLANS"
STOCK_RUNS_ENV = "MAA_WEBUI_STOCK_RUNS"
# Set with the task file in maa-cli's user resource: the hook may read the page and craft in batches.
READINGS_ENV = "MAA_WEBUI_SYNTHESIS_READINGS"
COUNT_MAX = 999
HOOK_SOURCE = REPO_DIR / "native" / "synthesis_count.c"
# Every file of the hook, the first the main one; the shared object is rebuilt when any of them is newer.
HOOK_SOURCES: tuple[Path, ...] = (HOOK_SOURCE, REPO_DIR / "native" / "stock_craft.c", REPO_DIR / "native" / "dual_chip.c")
HOOK_HEADER = REPO_DIR / "native" / "synthesis_hook.h"
# The hook's own tasks (page readings, the 最少 button, a marker), loaded by maa-cli as user resource for such runs.
# It also makes MaaCore wait longer after a tap that needs the game's server, so every run that can craft in the
# workshop gets it, without the hook (crafts_in_workshop).
TASK_FILE = REPO_DIR / "native" / "synthesis_tasks.json"
# MaaCore's material synthesis tasks: a Custom task with one of them can craft (its entry task runs the plugin).
SYNTHESIS_TASK_PREFIX = "MiniGame@MaterialSynthesis@"
CORE_LIBRARY = "libMaaCore.so"
BUILD_FLAGS = ("-shared", "-fPIC", "-O2", "-Wall", "-Wextra")
BUILD_TIMEOUT = 120.0
# The plugin members the hook replaces (asst::MaterialSynthesisTaskPlugin, libc++), as in native/synthesis_count.c.
REQUIRED_SYMBOLS: dict[str, bytes] = {
    "synthesize_material": b"_ZN4asst27MaterialSynthesisTaskPlugin19synthesize_materialEiRNSt3__113unordered_setINS1_12basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEENS1_4hashIS8_EENS1_8equal_toIS8_EENS6_IS8_EEEERiRNS_21InfrastProcessingTaskERb",
    "read_number": b"_ZN4asst27MaterialSynthesisTaskPlugin11read_numberERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE",
    "run_task": b"_ZN4asst27MaterialSynthesisTaskPlugin8run_taskERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEEi",
    "report_result": b"_ZN4asst27MaterialSynthesisTaskPlugin13report_resultENS0_6ResultE",
}
# 库存合成 needs two more (DESIGN 7.2); 合成数量 stays available without them.
STOCK_SYMBOLS: dict[str, bytes] = {
    "verify": b"_ZNK4asst27MaterialSynthesisTaskPlugin6verifyENS_7AsstMsgERKN4json5valueE",
    "recognize_material": b"_ZN4asst27MaterialSynthesisTaskPlugin18recognize_materialEv",
}

FileKey = tuple[str, int, int]


class HookUnavailable(ApiError):
    """合成数量 above 0 cannot be honoured; the run is refused (never run as 0 instead)."""

    def __init__(self, message: str) -> None:
        super().__init__(400, f"合成数量 (number to craft) is not available: {message}", "options.count")
        self.reason = message


def synthesis_count(options: dict[str, Any]) -> int:
    """`options.count` of a `build: material_synthesis` entry: 0 (the default, MaaCore as it is) to COUNT_MAX."""
    count = options.get("count", 0)
    if not (is_int(count) and 0 <= count <= COUNT_MAX):
        raise ValidationError(f"options.count must be a whole number from 0 to {COUNT_MAX}", "options.count")
    return count


def file_key(path: Path) -> FileKey | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return str(path), stat.st_mtime_ns, stat.st_size


def build_command(cc: str, target: Path, sources: tuple[Path, ...] = HOOK_SOURCES) -> list[str]:
    """One command line for the one shared object. `$CC` may carry words of its own (`ccache gcc`)."""
    return [*shlex.split(cc), *BUILD_FLAGS, "-o", str(target), *(str(source) for source in sources), "-ldl"]


def needs_build(target: Path, sources: tuple[Path, ...] = (*HOOK_SOURCES, HOOK_HEADER)) -> bool:
    """Missing, or older than one of its sources."""
    built = file_key(target)
    if built is None:
        return True
    return any(wanted is not None and built[1] < wanted[1] for wanted in (file_key(source) for source in sources))


async def build_hook(cc: str, target: Path, sources: tuple[Path, ...] = HOOK_SOURCES, timeout: float = BUILD_TIMEOUT) -> None:
    """Compile the hook to `target` (atomically: a run never sees half a file). Raises HookUnavailable."""
    missing = [source for source in sources if not source.is_file()]
    if missing:
        raise HookUnavailable(f"the hook source is missing ({missing[0]})")
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    command = build_command(cc, partial, sources)
    if not command:
        raise HookUnavailable("CC is empty")
    try:
        result = await run_command(command, timeout)
        if result.error and result.returncode is None:
            raise HookUnavailable(f"no C compiler to build the hook ({command[0]}): install one (for example gcc) or set CC")
        if not result.ok:
            output = (result.err_text() or result.text() or result.error).splitlines()[-8:]
            raise HookUnavailable(f"building the hook failed: {' | '.join(output) or f'exit code {result.returncode}'}")
        os.replace(partial, target)
    finally:
        with contextlib.suppress(OSError):
            partial.unlink()


def missing_symbols(library: Path, symbols: dict[str, bytes] | None = None) -> list[str]:
    """Names of the symbols (REQUIRED_SYMBOLS and STOCK_SYMBOLS) that the library file does not contain (a plain scan;
    the file is not loaded)."""
    symbols = {**REQUIRED_SYMBOLS, **STOCK_SYMBOLS} if symbols is None else symbols
    with open(library, "rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        if size == 0:
            return list(symbols)
        with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return [name for name, symbol in symbols.items() if data.find(symbol) < 0]


def is_static_elf(path: Path) -> bool:
    """An ELF executable without an interpreter: the dynamic loader never runs, so LD_PRELOAD would be ignored.
    Anything else (a dynamic executable, a script wrapper) passes."""
    with open(path, "rb") as handle:
        header = handle.read(64)
        if len(header) < 64 or header[:4] != b"\x7fELF" or header[4] not in (1, 2) or header[5] not in (1, 2):
            return False
        wide = header[4] == 2
        order = "<" if header[5] == 1 else ">"
        if wide:
            (phoff,) = struct.unpack_from(order + "Q", header, 32)
            phentsize, phnum = struct.unpack_from(order + "HH", header, 54)
        else:
            (phoff,) = struct.unpack_from(order + "I", header, 28)
            phentsize, phnum = struct.unpack_from(order + "HH", header, 42)
        for index in range(phnum):
            handle.seek(phoff + index * phentsize)
            entry = handle.read(4)
            if len(entry) == 4 and struct.unpack(order + "I", entry)[0] == 3:  # PT_INTERP
                return False
        return True


def preload_value(existing: str | None, hook: Path) -> str:
    """The hook appended to an LD_PRELOAD the environment already has."""
    existing = (existing or "").strip()
    return f"{existing}:{hook}" if existing else str(hook)


class SynthesisHook:
    """Prepares runs with 合成数量 above 0: builds the hook when needed and checks maa-cli and MaaCore, with the checks
    cached by path, mtime and size (MaaCore is updated often)."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = asyncio.Lock()
        self._library_dirs: dict[FileKey, Path] = {}
        self._symbols: tuple[FileKey, list[str]] | None = None
        self._static: tuple[FileKey, bool] | None = None
        self._user_resource: tuple[FileKey, bool] | None = None

    @property
    def hook_path(self) -> Path:
        return self.settings.paths.synthesis_hook

    async def _library(self, maa: Path, maa_key: FileKey) -> Path:
        """libMaaCore.so where maa-cli loads it from (`maa dir library`)."""
        directory = self._library_dirs.get(maa_key)
        if directory is None:
            result = await run_command([str(maa), "dir", "library"], self.settings.command_timeout, env=self.settings.child_env())
            lines = [line.strip() for line in result.text().splitlines() if line.strip()]
            if not result.ok or not lines:
                detail = result.error or (result.err_text().splitlines() or [f"exit code {result.returncode}"])[-1]
                raise HookUnavailable(f"cannot find MaaCore (`maa dir library`: {detail})")
            directory = Path(lines[-1])
            self._library_dirs = {maa_key: directory}
        return directory / CORE_LIBRARY

    def _check_library(self, library: Path, stock: bool = False) -> None:
        key = file_key(library)
        if key is None:
            raise HookUnavailable(f"{library} not found")
        if self._symbols is None or self._symbols[0] != key:
            self._symbols = (key, missing_symbols(library))
        needed = [*REQUIRED_SYMBOLS, *(STOCK_SYMBOLS if stock else ())]
        missing = [name for name in self._symbols[1] if name in needed]
        if missing:
            raise HookUnavailable(f"the installed MaaCore no longer has {', '.join(missing)} of the material synthesis plugin, which the hook replaces; MaaCore changed, so the option is refused until the hook is updated")

    def _check_maa(self, maa: Path, maa_key: FileKey) -> None:
        if self._static is None or self._static[0] != maa_key:
            self._static = (maa_key, is_static_elf(maa))
        if self._static[1]:
            raise HookUnavailable(f"{maa} is linked statically, so it cannot load the hook")

    def _knows_user_resource(self, maa: Path, maa_key: FileKey) -> bool:
        """Whether maa-cli has the profile key `resource.user_resource` (a scan of the binary, like the task types;
        a maa-cli without it ignores the key). A script wrapper around maa-cli reads as not knowing it."""
        if self._user_resource is None or self._user_resource[0] != maa_key:
            try:
                with open(maa, "rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    found = data.find(b"user_resource") >= 0
            except ValueError:  # an empty file cannot be mapped
                found = False
            self._user_resource = (maa_key, found)
        return self._user_resource[1]

    async def loads_user_resource(self) -> bool:
        """Whether maa-cli loads a user resource, for a run that gets the task file without the hook (crafts_in_workshop).
        False when maa-cli is not found: the run itself reports that."""
        maa = self.settings.resolve_maa()
        maa_key = file_key(maa) if maa is not None else None
        if maa is None or maa_key is None:
            return False
        async with self._lock:
            try:
                return await asyncio.to_thread(self._knows_user_resource, maa, maa_key)
            except OSError:
                return False

    async def run_env(self, count: int, env: dict[str, str]) -> dict[str, str]:
        """LD_PRELOAD (the existing value plus the hook) and COUNT_ENV for one run, after the build and the checks,
        plus READINGS_ENV when maa-cli can load the hook's task file (the caller then renders it, see task_file()).
        Raises HookUnavailable."""
        readings = await self._prepare(stock=False)
        result = {"LD_PRELOAD": preload_value(env.get("LD_PRELOAD"), self.hook_path), COUNT_ENV: str(count)}
        if readings:
            result[READINGS_ENV] = "1"
        return result

    async def stock_env(self, env: dict[str, str], plans: Path, runs: list[int]) -> dict[str, str]:
        """The environment of a run with 库存合成 tasks (DESIGN 7.2): LD_PRELOAD, READINGS_ENV (the hook's tasks are
        needed, so a maa-cli without user_resource is refused), the plan folder and which counted plugin runs are ours.
        Raises HookUnavailable."""
        if not await self._prepare(stock=True):
            raise HookUnavailable("this maa-cli cannot load the web UI's task file (it has no resource.user_resource), which 库存合成 needs")
        return {"LD_PRELOAD": preload_value(env.get("LD_PRELOAD"), self.hook_path), READINGS_ENV: "1", STOCK_PLANS_ENV: str(plans), STOCK_RUNS_ENV: ",".join(str(number) for number in runs)}

    async def check_stock(self) -> None:
        """Whether 库存合成 can run: the hook builds, MaaCore has its six functions, maa-cli loads a user resource.
        Raises HookUnavailable."""
        if not await self._prepare(stock=True):
            raise HookUnavailable("this maa-cli cannot load the web UI's task file (it has no resource.user_resource), which 库存合成 needs")

    async def _prepare(self, stock: bool) -> bool:
        """The build and the checks; whether maa-cli can load the hook's task file. Raises HookUnavailable."""
        if not sys.platform.startswith("linux"):
            raise HookUnavailable("it needs Linux (LD_PRELOAD)")
        maa = self.settings.resolve_maa()
        maa_key = file_key(maa) if maa is not None else None
        if maa is None or maa_key is None:
            raise ApiError(503, f"maa-cli not found ({self.settings.maa_bin}); set MAA_WEBUI_MAA_BIN or run scripts/install.sh")
        hook = self.hook_path
        if any(char.isspace() or char == ":" for char in str(hook)):
            raise HookUnavailable(f"the data directory path ({hook.parent}) has a space or colon, which LD_PRELOAD cannot take")
        async with self._lock:
            try:
                if needs_build(hook):
                    await build_hook(self.settings.cc, hook)
                await asyncio.to_thread(self._check_maa, maa, maa_key)
                library = await self._library(maa, maa_key)
                await asyncio.to_thread(self._check_library, library, stock)
                return await asyncio.to_thread(self._knows_user_resource, maa, maa_key)
            except OSError as exc:
                raise HookUnavailable(f"{exc.filename or 'a file'}: {exc.strerror or exc}") from exc


def task_file() -> bytes:
    """The hook's task file as maa-cli's user resource gets it (DESIGN 7.1)."""
    return TASK_FILE.read_bytes()


def crafts_in_workshop(entries: list[dict[str, Any]]) -> bool:
    """Whether a rendered run can craft in the workshop, so that the task file's longer waits are worth loading (DESIGN
    7.1): 干员培养 (OperProgress) or a Custom task with a material synthesis task (缺口材料合成 of 牛杂, a user's own,
    库存合成's)."""
    for entry in entries:
        params = entry.get("params")
        names = params.get("task_names") if isinstance(params, dict) else None
        if entry.get("type") == "OperProgress":
            return True
        if entry.get("type") == "Custom" and isinstance(names, list) and any(isinstance(name, str) and name.startswith(SYNTHESIS_TASK_PREFIX) for name in names):
            return True
    return False


def main() -> int:
    """Build the hook into the data directory (MAA_WEBUI_DATA, CC). Exit code 0 when built, 1 when not."""
    settings = Settings.from_env()
    target = settings.paths.synthesis_hook
    try:
        asyncio.run(build_hook(settings.cc, target))
    except HookUnavailable as exc:
        print(exc.message)
        return 1
    print(f"built {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

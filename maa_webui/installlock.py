"""The lock on the shared MAA installation (DESIGN 9.1): every instance of maa-webui that uses the same maa-cli, MaaCore
and resource takes `flock` on one file. A maa run holds it shared, an update exclusively, so an update never replaces
files under a run of another instance. Taking it never waits: a conflict is a 409 for the caller to report."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import tempfile
from pathlib import Path

from .util import ApiError

LOCK_NAME = ".maa-webui.lock"

RUNNING_ELSEWHERE = "another maa-webui instance is running maa on the same MAA installation; the update can start when it has ended"
UPDATING_ELSEWHERE = "another maa-webui instance is updating the MAA installation (maa-cli, MaaCore, resource); start again when it has finished"


class InstallBusy(ApiError):
    """The installation is in use by another instance. `updating`: another instance holds it for an update."""

    def __init__(self, updating: bool) -> None:
        super().__init__(409, UPDATING_ELSEWHERE if updating else RUNNING_ELSEWHERE)
        self.updating = updating


class HeldLock:
    """A taken lock: an open descriptor (close-on-exec) that the runner passes to each child it starts for the run."""

    def __init__(self, fd: int, exclusive: bool) -> None:
        self.fd = fd
        self.exclusive = exclusive

    def release(self) -> None:
        if self.fd >= 0:
            with contextlib.suppress(OSError):
                os.close(self.fd)
            self.fd = -1


class InstallLock:
    def __init__(self, resource_dir: Path, fallback_dir: Path | None = None) -> None:
        self.resource_dir = resource_dir
        self.fallback_dir = fallback_dir

    def candidates(self) -> list[Path]:
        """`<maa data dir>/.maa-webui.lock` beside resource/ and lib/ (maa-cli never cleans that folder itself), then a file
        named after the installation in $XDG_RUNTIME_DIR or the temp folder, for an installation in a folder this user
        cannot write. Every instance of the same user computes the same list, so they meet on the same file."""
        installation = self.resource_dir.expanduser().resolve().parent
        digest = hashlib.sha256(str(installation).encode()).hexdigest()[:16]
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        fallback = self.fallback_dir or (Path(runtime) if runtime and Path(runtime).is_dir() else Path(tempfile.gettempdir()))
        return [installation / LOCK_NAME, fallback / f"maa-webui-{os.getuid()}-{digest}.lock"]

    def path(self) -> Path:
        """The lock file the instances meet on: the first candidate that opens. For the web UI's update (DESIGN 13),
        whose own process takes the lock, because it outlives the service that starts it."""
        for path in self.candidates():
            try:
                os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600))
            except OSError:
                continue
            return path
        raise ApiError(500, "cannot open the MAA installation lock")

    def _open(self) -> int:
        error: OSError | None = None
        for path in self.candidates():
            try:
                return os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            except OSError as exc:
                error = exc
        assert error is not None
        raise ApiError(500, f"cannot open the MAA installation lock: {error}")

    def _try(self, exclusive: bool) -> int | None:
        fd = self._open()
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES):
                return None
            raise ApiError(500, f"cannot lock the MAA installation: {exc}") from exc
        return fd

    def acquire(self, exclusive: bool) -> HeldLock:
        """Shared for a run, exclusive for an update. Raises InstallBusy when another instance holds it in a conflicting way."""
        fd = self._try(exclusive)
        if fd is None:
            raise InstallBusy(updating=not exclusive or self.updating_elsewhere())
        return HeldLock(fd, exclusive)

    def updating_elsewhere(self) -> bool:
        """Whether another instance holds the lock exclusively (an update), tried with a shared lock that is dropped at once."""
        fd = self._try(exclusive=False)
        if fd is None:
            return True
        os.close(fd)
        return False

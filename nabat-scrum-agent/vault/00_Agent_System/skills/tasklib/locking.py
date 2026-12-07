"""One exclusive ``fcntl`` lock primitive for every record.

Rules (D18):

* The lock is an advisory ``flock`` on ``<record>.lock``. The file's existence
  is never the lock; the kernel releases it when the process dies, so a stale
  lock is never broken by hand.
* Acquisition is exclusive and non-blocking in a retry loop with a 10 second
  deadline (``manifest.json``); expiry raises ``LOCK_TIMEOUT``.
* Locking the same record twice in one process re-enters instead of deadlocking,
  so a command can hold the record lock while a lower-level writer also asks
  for it. Helpers are single-threaded per process.

One record lock per file. The scheduler's global lock is acquired *before* any
record lock, never the other way around.
"""

from __future__ import annotations

import errno
import fcntl
import os
import threading
import time
from pathlib import Path

from . import manifest as manifest_module
from .errors import LockTimeout

_POLL_SECONDS = 0.05

_GUARD = threading.Lock()
_HELD: dict[str, "_Held"] = {}


class _Held:
    __slots__ = ("descriptor", "references")

    def __init__(self, descriptor: int) -> None:
        self.descriptor = descriptor
        self.references = 1


def lock_path(record: Path) -> Path:
    return Path(str(record) + ".lock")


def default_timeout() -> float:
    configured = os.environ.get("TASK_LOCK_TIMEOUT")
    if configured:
        try:
            return float(configured)
        except ValueError:
            pass
    return manifest_module.api().lock_timeout()


class FileLock:
    """Exclusive lock on one record, safe to use as a context manager."""

    def __init__(
        self, record: Path, *, timeout: float | None = None, path: Path | None = None
    ) -> None:
        self.record = Path(record)
        self.path = Path(path) if path is not None else lock_path(self.record)
        self.timeout = default_timeout() if timeout is None else max(0.0, float(timeout))
        self._key = str(self.path.resolve())
        self._entered = False

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.release()

    def acquire(self) -> "FileLock":
        if self._entered:
            return self
        with _GUARD:
            held = _HELD.get(self._key)
            if held is not None:
                held.references += 1
                self._entered = True
                return self

            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                _wait_for_lock(descriptor, self.path, self.timeout)
            except BaseException:
                os.close(descriptor)
                raise
            _HELD[self._key] = _Held(descriptor)
            self._entered = True
            return self

    def release(self) -> None:
        if not self._entered:
            return
        with _GUARD:
            held = _HELD.get(self._key)
            if held is None:
                self._entered = False
                return
            held.references -= 1
            if held.references > 0:
                self._entered = False
                return
            del _HELD[self._key]
            try:
                fcntl.flock(held.descriptor, fcntl.LOCK_UN)
            finally:
                os.close(held.descriptor)
                self._entered = False


def _wait_for_lock(descriptor: int, path: Path, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LockTimeout(
                    f"could not lock {path} within {timeout:g}s; another writer holds it",
                    details={"lock": str(path), "timeout_seconds": timeout},
                ) from None
            time.sleep(min(_POLL_SECONDS, remaining))


def lock_for(record: Path, *, timeout: float | None = None) -> FileLock:
    return FileLock(record, timeout=timeout)

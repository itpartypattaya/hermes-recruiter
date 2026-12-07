"""An exclusive lock on a file, shared by every process on the machine.

Why: hh.ru burns the refresh token at each rotation, and the token file is shared by several processes —
each AI harness starts its own MCP server, the token watch runs on a schedule, `auth exchange` writes a
new pair. Two processes that rotate with the same refresh token at once leave one of them with
`invalid_grant`. Rotation therefore happens under this lock: take it, re-read the file, rotate only if
nobody did it meanwhile.

POSIX: flock(2); Windows: msvcrt.locking on the first byte. Both conflict between two handles of the
same process too, so the lock also orders threads. The lock file is never deleted: removing it would let
a late process lock a different inode than an early one.
"""
from __future__ import annotations

import asyncio
import errno
import os
import time
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


CONTENTION = frozenset({errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK})


class LockTimeout(RuntimeError):
    pass


class FileLock:
    def __init__(self, path: Path, timeout: float = 60.0, poll: float = 0.05):
        self.path = Path(path)
        self.timeout = timeout
        self.poll = poll
        self._fd: int | None = None

    def _try_acquire(self) -> bool:
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in CONTENTION:
                return False
            raise
        self._fd = fd
        return True

    def acquire(self) -> None:
        deadline = time.monotonic() + self.timeout
        while not self._try_acquire():
            if time.monotonic() >= deadline:
                raise LockTimeout(f"{self.path.name} is held by another process for over {self.timeout:.0f} s")
            time.sleep(self.poll)

    async def acquire_async(self) -> None:
        deadline = time.monotonic() + self.timeout
        while not self._try_acquire():
            if time.monotonic() >= deadline:
                raise LockTimeout(f"{self.path.name} is held by another process for over {self.timeout:.0f} s")
            await asyncio.sleep(self.poll)

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            if os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()

    async def __aenter__(self) -> "FileLock":
        await self.acquire_async()
        return self

    async def __aexit__(self, *exc) -> None:
        self.release()

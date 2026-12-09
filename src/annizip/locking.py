# AnniZip - storage-efficient archive extraction
# Copyright (C) 2026 KoiNoYume7
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""One AnniZip at a time per archive.

The lock is an operating-system file lock on ``<archive>.annizip-lock``
(``msvcrt.locking`` on Windows, ``flock`` elsewhere). The OS drops it
the moment the holder dies, so a crash or a kill never leaves a stale
lock behind that someone would have to delete by hand.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


LOCK_SUFFIX = ".annizip-lock"


class LockHeld(Exception):
    """Another process is working on this archive."""


def lock_path_for(archive: Path) -> Path:
    archive = Path(archive)
    return archive.with_name(archive.name + LOCK_SUFFIX)


class ArchiveLock:
    """Exclusive, non-blocking lock. Use as a context manager."""

    def __init__(self, archive: Path):
        self.path = lock_path_for(archive)
        self.fd: int | None = None

    def acquire(self):
        for _ in range(5):
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)

            try:
                _lock(fd)
            except OSError:
                os.close(fd)
                raise LockHeld(
                    f"Another AnniZip process is working on "
                    f"{self.path.name[: -len(LOCK_SUFFIX)]}."
                ) from None

            # POSIX: a previous holder may have unlinked the file between
            # our open and our lock. Make sure we locked the live file.
            try:
                same = os.path.samestat(os.fstat(fd), os.stat(self.path))
            except FileNotFoundError:
                same = False

            if same:
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, f"{os.getpid()}\n".encode())
                self.fd = fd
                return self

            _unlock(fd)
            os.close(fd)

        raise LockHeld(f"Could not lock {self.path}")

    def release(self):
        if self.fd is None:
            return

        fd, self.fd = self.fd, None

        # Remove the file while still holding the lock (POSIX), so a
        # waiter can never lock a file that is about to disappear.
        if sys.platform != "win32":
            try:
                os.unlink(self.path)
            except OSError:
                pass

        try:
            _unlock(fd)
        finally:
            os.close(fd)

        if sys.platform == "win32":
            try:
                os.unlink(self.path)
            except OSError:
                pass  # someone else has it open right now; harmless

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
        return False


if sys.platform == "win32":
    import msvcrt

    # Windows locks are mandatory: a locked byte cannot be read. Lock a
    # byte far past the end so the PID written at the start stays readable.
    LOCK_OFFSET = 1 << 30

    def _lock(fd: int):
        os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int):
        os.lseek(fd, LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass

else:
    import fcntl

    def _lock(fd: int):
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int):
        fcntl.flock(fd, fcntl.LOCK_UN)

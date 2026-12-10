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

"""Archive extraction.

Two modes share one streaming reader:

``copy``
    A normal extraction. The archive is never written to.

``in-place``
    Entries are extracted from the *end* of the archive towards the
    start. After each entry is safely on disk, the archive is truncated
    to that entry's local header, handing its bytes back to the file
    system. Peak usage is therefore roughly one entry, not the whole
    unpacked size.

In-place extraction is destructive, so every step is recorded in a
journal next to the archive. The very first truncation deletes the
central directory, so the journal also stores the complete entry
table: from then on the journal *is* the archive's index. Each step
follows the same order:

1. stream the entry to ``<target>.annizip-partial``, check size + CRC,
   fsync, and atomically rename it into place;
2. truncate the archive to the entry's offset and fsync;
3. record the step as complete in the journal (atomic replace).

A crash can only land between those points, and the archive's length
tells :func:`resume` which one: still long → redo the step; already
truncated → re-verify the extracted file and carry on.
"""

from __future__ import annotations

import errno
import hashlib
import json
import lzma
import os
import shutil
import struct
import sys
import threading
import time
import zipfile
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from .fsinfo import volume_info
from .locking import ArchiveLock, LockHeld
from .models import ArchiveEntry, ArchiveInfo
from .planner import allocated, create_plan


CHUNK = 1 << 20

JOURNAL_SUFFIX = ".annizip-journal"
PARTIAL_SUFFIX = ".annizip-partial"
JOURNAL_FORMAT = "annizip-journal"
JOURNAL_VERSION = 2
READABLE_JOURNAL_VERSIONS = {1, 2}

# The archive's first bytes survive until the very last step, so a hash
# of them identifies the archive at every point of an in-place run.
FINGERPRINT_BYTES = 64 * 1024

# Windows error codes for a full disk, alongside POSIX ENOSPC.
DISK_FULL_WINERRORS = {39, 112}

RENAME_RETRIES = 8

# The journal may trail the archive by up to this long: the archive's
# length on disk says where we really are (see ``_catch_up``). Saving
# after every step made 70k-entry archives quadratic.
JOURNAL_SAVE_INTERVAL = 1.0  # seconds

DECOMPRESS_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    OSError,
    ValueError,
    NotImplementedError,
)

LOCAL_HEADER = struct.Struct("<4s5H3I2H")
LOCAL_SIGNATURE = b"PK\x03\x04"

# How often progress callbacks may fire while streaming one entry.
PROGRESS_INTERVAL = 0.05


# ── Errors ───────────────────────────────────────────


class ExtractionError(Exception):
    """Extraction could not continue. The journal stays consistent."""


class ExtractionCancelled(ExtractionError):
    """Stopped on request at a safe point."""


class InsufficientSpace(ExtractionError):
    """Not enough free space to continue within the safety reserve."""


class DestinationConflict(ExtractionError):
    """A file the archive would create already exists."""


class JournalError(ExtractionError):
    """The journal does not match the archive on disk."""


class ArchiveLocked(ExtractionError):
    """Another AnniZip process is already working on this archive."""


class UnsafeDestination(ExtractionError):
    """The destination drive cannot do this safely."""


# ── Progress ─────────────────────────────────────────


@dataclass(frozen=True)
class Progress:
    mode: str               # "copy" | "in-place" | "verify"
    phase: str              # "extracting" | "truncating" | "verifying" | "finished"
    step: int               # 1-based index of the current entry
    total: int
    entry: ArchiveEntry | None
    bytes_done: int         # uncompressed bytes written so far, overall
    bytes_total: int
    archive_size: int       # archive length on disk right now
    free: int               # free space at the destination


ProgressCallback = Callable[[Progress], None]


@dataclass(frozen=True)
class ExtractionResult:
    mode: str
    destination: Path
    entries: int
    bytes_written: int
    archive_removed: bool
    seconds: float


# ── Paths ────────────────────────────────────────────


def journal_path_for(archive: Path) -> Path:
    archive = Path(archive)
    return archive.with_name(archive.name + JOURNAL_SUFFIX)


def default_destination(archive: Path) -> Path:
    """``photos.zip`` → ``photos/`` next to the archive."""
    archive = Path(archive)
    if archive.suffix and archive.stem:
        return archive.with_name(archive.stem)
    return archive.with_name(archive.name + ".d")


def target_path(destination: Path, entry: ArchiveEntry) -> Path:
    parts = entry.name.replace("\\", "/").rstrip("/").split("/")
    target = destination.joinpath(*parts)

    # The inspector already rejects traversal; this is a second lock.
    # Lexical, so it is cheap; links are checked by _check_contained.
    base = os.path.normpath(os.path.abspath(destination))
    try:
        inside = os.path.commonpath(
            [base, os.path.normpath(os.path.abspath(target))]
        ) == base
    except ValueError:  # different drives
        inside = False
    if not inside:
        raise ExtractionError(f"Entry escapes destination: {entry.name}")

    return target


def _check_contained(destination: Path, folders) -> None:
    """No existing symlink or junction may lead a folder out of the
    destination. Resolves each folder once (resolve() is slow on
    Windows; once per entry made 70k-entry archives crawl)."""
    root = Path(destination).resolve()
    seen: set[Path] = set()
    for folder in folders:
        if folder in seen:
            continue
        seen.add(folder)
        if not folder.resolve().is_relative_to(root):
            raise ExtractionError(f"A link leads outside the destination: {folder}")


def same_volume(a: Path, b: Path) -> bool:
    """True when both paths live on the same file system."""

    def existing(path: Path) -> Path:
        path = path.resolve()
        while not path.exists():
            path = path.parent
        return path

    return os.stat(existing(a)).st_dev == os.stat(existing(b)).st_dev


def free_space(path: Path) -> int:
    path = Path(path).resolve()
    while not path.exists():
        path = path.parent
    return shutil.disk_usage(path).free


def os_path(path: Path) -> str:
    """A path string the OS accepts at any length.

    Windows refuses paths over 260 characters unless long paths are
    enabled machine-wide, or the path uses the ``\\\\?\\`` prefix.
    """

    text = str(path)

    if sys.platform != "win32" or text.startswith("\\\\?\\"):
        return text

    text = os.path.abspath(text)

    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]

    return "\\\\?\\" + text


def _replace(source: Path, target: Path):
    """``os.replace`` that waits out a brief lock by antivirus or indexers."""

    delay = 0.05

    for attempt in range(RENAME_RETRIES):
        try:
            os.replace(os_path(source), os_path(target))
            return
        except PermissionError:
            if sys.platform != "win32" or attempt == RENAME_RETRIES - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 1.0)


def _is_disk_full(error: OSError) -> bool:
    return (
        error.errno == errno.ENOSPC
        or getattr(error, "winerror", None) in DISK_FULL_WINERRORS
    )


def check_destination(
    entries,
    destination: Path,
    *,
    in_place: bool,
):
    """Refuse drives that cannot hold these files or cannot be trusted."""

    volume = volume_info(destination)

    if in_place:
        problem = volume.in_place_problem()
        if problem:
            raise UnsafeDestination(
                f"In-place extraction is not safe here. {problem} "
                f"Use copy mode instead."
            )

    limit = volume.max_file_size
    if limit is not None:
        too_big = [e for e in entries if not e.is_directory and e.size > limit]
        if too_big:
            raise UnsafeDestination(
                f"{too_big[0].name} is {too_big[0].size:,} bytes, larger than "
                f"the {volume.fs_type.upper()} limit of {limit:,} bytes."
            )

    return volume


def _locked(archive: Path) -> ArchiveLock:
    lock = ArchiveLock(archive)
    try:
        return lock.acquire()
    except LockHeld as error:
        raise ArchiveLocked(str(error)) from None


# ── Streaming reader ─────────────────────────────────


def _zipinfo(entry: ArchiveEntry) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(entry.name)
    info.compress_type = entry.compression
    info.compress_size = entry.compressed_size
    info.file_size = entry.size
    info.CRC = entry.crc
    info.flag_bits = entry.flags
    return info


def open_entry(fp, entry: ArchiveEntry) -> zipfile.ZipExtFile:
    """Open one entry straight from its local header.

    No central directory is needed, which is what lets in-place
    extraction keep reading after the archive tail is gone.
    ``ZipExtFile`` bounds decompression to the declared size and
    checks the CRC once the stream is exhausted.
    """

    fp.seek(entry.offset)
    header = fp.read(LOCAL_HEADER.size)

    if len(header) < LOCAL_HEADER.size:
        raise ExtractionError(f"Truncated local header: {entry.name}")

    fields = LOCAL_HEADER.unpack(header)

    if fields[0] != LOCAL_SIGNATURE:
        raise ExtractionError(f"Missing local header: {entry.name}")

    name_length, extra_length = fields[-2], fields[-1]
    stored_name = fp.read(name_length)

    # The header must belong to this entry. For plain ASCII names the
    # bytes must match exactly; other names may be stored in a legacy
    # code page or replaced by a Unicode Path field, and are left to the
    # CRC check after decompression.
    expected = entry.name.replace("\\", "/")
    if expected.isascii():
        if stored_name.replace(b"\\", b"/") != expected.encode("ascii"):
            raise ExtractionError(
                f"Local header at offset {entry.offset} belongs to another "
                f"entry ({stored_name[:60]!r}), not {entry.name}"
            )

    fp.seek(entry.offset + LOCAL_HEADER.size + name_length + extra_length)

    return zipfile.ZipExtFile(fp, "rb", _zipinfo(entry))


def _apply_metadata(path: Path, entry: ArchiveEntry):
    if entry.mode is not None and sys.platform != "win32":
        try:
            # Permission bits only: never setuid, setgid or sticky.
            os.chmod(os_path(path), entry.mode & 0o777)
        except OSError:
            pass

    if not entry.modified:
        return
    try:
        stamp = time.mktime((*entry.modified, 0, 0, -1))
        os.utime(os_path(path), (stamp, stamp))
    except (OverflowError, ValueError, OSError):
        pass


def file_matches(path: Path, entry: ArchiveEntry) -> bool:
    """Does ``path`` hold exactly this entry's contents?"""

    try:
        if os.stat(os_path(path)).st_size != entry.size:
            return False
        crc = 0
        with open(os_path(path), "rb") as handle:
            while chunk := handle.read(CHUNK):
                crc = zlib.crc32(chunk, crc)
        return crc == entry.crc
    except OSError:
        return False


class _Reporter:
    """Throttles progress callbacks and tracks running totals."""

    def __init__(
        self,
        callback: ProgressCallback | None,
        *,
        mode: str,
        total: int,
        bytes_total: int,
        archive: Path,
        destination: Path,
    ):
        self.callback = callback
        self.mode = mode
        self.total = total
        self.bytes_total = bytes_total
        self.archive = archive
        self.destination = destination
        self.bytes_done = 0
        self.last = 0.0

    def emit(
        self,
        phase: str,
        step: int,
        entry: ArchiveEntry | None,
        *,
        force: bool = True,
    ):
        if self.callback is None:
            return

        now = time.monotonic()
        if not force and now - self.last < PROGRESS_INTERVAL:
            return
        self.last = now

        try:
            archive_size = self.archive.stat().st_size
        except OSError:
            archive_size = 0

        self.callback(
            Progress(
                mode=self.mode,
                phase=phase,
                step=step,
                total=self.total,
                entry=entry,
                bytes_done=self.bytes_done,
                bytes_total=self.bytes_total,
                archive_size=archive_size,
                free=free_space(self.destination),
            )
        )


def _check_cancel(cancel: threading.Event | None):
    if cancel is not None and cancel.is_set():
        raise ExtractionCancelled("Extraction cancelled.")


def _write_entry(
    fp,
    entry: ArchiveEntry,
    target: Path,
    reporter: _Reporter,
    step: int,
    cancel: threading.Event | None,
    *,
    durable: bool = True,
):
    """Stream one entry into place: partial file → verify → rename.

    ``durable`` fsyncs the file before the rename. In-place mode needs
    that before it may release the entry's bytes; copy mode never
    touches the archive, so it skips the (slow) per-file flush.
    """

    if entry.is_directory:
        os.makedirs(os_path(target), exist_ok=True)
        return

    os.makedirs(os_path(target.parent), exist_ok=True)
    partial = target.with_name(target.name + PARTIAL_SUFFIX)
    start = reporter.bytes_done

    try:
        with open_entry(fp, entry) as source, open(os_path(partial), "wb") as out:
            crc = 0
            written = 0

            while True:
                _check_cancel(cancel)

                try:
                    chunk = source.read(CHUNK)
                except DECOMPRESS_ERRORS as error:
                    # bz2 reports bad data as a bare OSError; on the read
                    # side every one of these means "this entry is broken".
                    raise ExtractionError(
                        f"Corrupt data in {entry.name}: {error}"
                    ) from error

                if not chunk:
                    break

                out.write(chunk)
                crc = zlib.crc32(chunk, crc)
                written += len(chunk)

                reporter.bytes_done = start + written
                reporter.emit("extracting", step, entry, force=False)

            if written != entry.size or crc != entry.crc:
                raise ExtractionError(
                    f"Verification failed for {entry.name}: "
                    f"expected {entry.size} bytes / CRC {entry.crc:08X}, "
                    f"got {written} bytes / CRC {crc:08X}"
                )

            if durable:
                out.flush()
                os.fsync(out.fileno())

        _replace(partial, target)
        _apply_metadata(target, entry)

    except OSError as error:
        reporter.bytes_done = start
        _discard(partial)
        if _is_disk_full(error):
            raise InsufficientSpace(
                f"The disk filled up while writing {entry.name}. Nothing "
                f"was lost: free some space and resume."
            ) from error
        raise

    except BaseException:
        reporter.bytes_done = start
        _discard(partial)
        raise

    reporter.bytes_done = start + entry.size


def _discard(path: Path):
    try:
        os.unlink(os_path(path))
    except FileNotFoundError:
        pass


def _check_conflicts(destination: Path, entries):
    folders = []
    for entry in entries:
        target = target_path(destination, entry)
        native = os_path(target)
        folders.append(target if entry.is_directory else target.parent)

        if entry.is_directory:
            if os.path.exists(native) and not os.path.isdir(native):
                raise DestinationConflict(f"Not a directory: {target}")
        elif os.path.lexists(native):
            raise DestinationConflict(f"Already exists: {target}")

    _check_contained(destination, folders)


# ── Copy mode ────────────────────────────────────────


def extract_copy(
    archive: ArchiveInfo,
    destination: Path,
    *,
    reserve: int = 0,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> ExtractionResult:
    """Extract everything; the archive is opened read-only."""

    started = time.monotonic()
    destination = Path(destination).resolve()

    entries = sorted(archive.entries, key=lambda e: e.offset)

    lock = _locked(archive.path)
    try:
        volume = check_destination(entries, destination, in_place=False)
        _check_conflicts(destination, entries)

        needed = sum(
            allocated(e.size, volume.cluster_size)
            for e in entries if not e.is_directory
        )
        available = free_space(destination)
        if available - needed < reserve:
            raise InsufficientSpace(
                f"Copy extraction needs {needed:,} bytes on disk plus a "
                f"{reserve:,} byte reserve; {available:,} bytes are free."
            )

        os.makedirs(os_path(destination), exist_ok=True)

        reporter = _Reporter(
            progress,
            mode="copy",
            total=len(entries),
            bytes_total=archive.extracted_size,
            archive=archive.path,
            destination=destination,
        )

        with open(archive.path, "rb") as fp:
            for step, entry in enumerate(entries, start=1):
                _check_cancel(cancel)
                reporter.emit("extracting", step, entry)
                _write_entry(
                    fp, entry, target_path(destination, entry),
                    reporter, step, cancel, durable=False,
                )

        reporter.emit("finished", len(entries), None)
    finally:
        lock.release()

    return ExtractionResult(
        mode="copy",
        destination=destination,
        entries=len(entries),
        bytes_written=reporter.bytes_done,
        archive_removed=False,
        seconds=time.monotonic() - started,
    )


# ── Verify ───────────────────────────────────────────


@dataclass(frozen=True)
class VerifyResult:
    entries: int
    bytes_checked: int
    damaged: list[tuple[str, str]] = field(default_factory=list)
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.damaged


def verify_archive(
    archive: ArchiveInfo,
    *,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> VerifyResult:
    """Decompress every entry and check its size and CRC. Writes nothing."""

    started = time.monotonic()
    entries = sorted(archive.entries, key=lambda e: e.offset)
    damaged: list[tuple[str, str]] = []

    reporter = _Reporter(
        progress,
        mode="verify",
        total=len(entries),
        bytes_total=archive.extracted_size,
        archive=archive.path,
        destination=archive.path.parent,
    )

    lock = _locked(archive.path)
    try:
        with open(archive.path, "rb") as fp:
            for step, entry in enumerate(entries, start=1):
                _check_cancel(cancel)
                reporter.emit("verifying", step, entry)

                if entry.is_directory:
                    continue

                start = reporter.bytes_done
                crc = 0
                seen = 0

                try:
                    with open_entry(fp, entry) as source:
                        while True:
                            _check_cancel(cancel)
                            chunk = source.read(CHUNK)
                            if not chunk:
                                break
                            crc = zlib.crc32(chunk, crc)
                            seen += len(chunk)
                            reporter.bytes_done = start + seen
                            reporter.emit("verifying", step, entry, force=False)
                except ExtractionCancelled:
                    raise
                except (ExtractionError, *DECOMPRESS_ERRORS) as error:
                    damaged.append((entry.name, str(error)))
                else:
                    if seen != entry.size or crc != entry.crc:
                        damaged.append((
                            entry.name,
                            f"expected {entry.size} bytes / CRC "
                            f"{entry.crc:08X}, got {seen} bytes / CRC {crc:08X}",
                        ))

                reporter.bytes_done = start + entry.size

        reporter.emit("finished", len(entries), None)
    finally:
        lock.release()

    return VerifyResult(
        entries=len(entries),
        bytes_checked=reporter.bytes_done,
        damaged=damaged,
        seconds=time.monotonic() - started,
    )


# ── Journal ──────────────────────────────────────────


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _checksum(header: dict, entries_hash: str) -> str:
    """Covers every field. The entry table, which never changes during a
    run, is hashed once and folded in by its own hash."""
    body = {k: v for k, v in header.items() if k not in ("checksum", "entries")}
    text = _canonical(body) + "|" + entries_hash
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fingerprint_length(entries: list[ArchiveEntry], original_size: int) -> int:
    """How many leading bytes stay intact until the final step.

    The final step (lowest offset) runs while the archive still ends at
    the second-lowest entry, so everything before that is untouched for
    the whole run.
    """
    end = entries[-2].offset if len(entries) >= 2 else original_size
    return min(FINGERPRINT_BYTES, end)


def prefix_hash(path: Path, length: int) -> str:
    with open(path, "rb") as handle:
        data = handle.read(length)
    if len(data) != length:
        raise JournalError(f"{path.name} is shorter than its fingerprint")
    return hashlib.sha256(data).hexdigest()


@dataclass
class Journal:
    path: Path
    archive: Path
    destination: Path
    original_size: int
    reserve: int
    entries: list[ArchiveEntry]     # in extraction order: highest offset first
    completed: int = 0
    cluster_size: int = 1
    fingerprint_length: int = 0
    fingerprint: str | None = None  # sha256 of the first fingerprint_length bytes

    # ── persistence ──

    def _entries_text(self) -> tuple[str, str]:
        """The entry table as JSON and its hash, computed once per journal:
        re-encoding 70k entries on every save made big archives crawl."""
        cached = self.__dict__.get("_entries_cache")
        if cached is None or cached[0] is not self.entries:
            text = _canonical([asdict(entry) for entry in self.entries])
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            cached = (self.entries, text, digest)
            self.__dict__["_entries_cache"] = cached
        return cached[1], cached[2]

    def to_text(self) -> str:
        header = {
            "format": JOURNAL_FORMAT,
            "version": JOURNAL_VERSION,
            "archive": str(self.archive),
            "destination": str(self.destination),
            "original_size": self.original_size,
            "reserve": self.reserve,
            "cluster_size": self.cluster_size,
            "fingerprint": {
                "length": self.fingerprint_length,
                "sha256": self.fingerprint,
            },
            "completed": self.completed,
        }
        entries, digest = self._entries_text()
        header["checksum"] = _checksum(header, digest)
        return _canonical(header)[:-1] + ',"entries":' + entries + "}"

    def save(self):
        temporary = self.path.with_name(self.path.name + ".tmp")

        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(self.to_text())
            handle.flush()
            os.fsync(handle.fileno())

        _replace(temporary, self.path)

    @classmethod
    def load(cls, path: Path) -> "Journal":
        path = Path(path)

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise JournalError(f"Cannot read journal {path}: {error}") from error

        if not isinstance(data, dict) or data.get("format") != JOURNAL_FORMAT:
            raise JournalError(f"Not an AnniZip journal: {path}")

        version = data.get("version")
        if version not in READABLE_JOURNAL_VERSIONS:
            raise JournalError(
                f"Journal version {version} is not supported by this AnniZip. "
                f"Resume it with the version that started it."
            )

        if version >= 2 and data.get("checksum") != _checksum(
            data,
            hashlib.sha256(
                _canonical(data.get("entries")).encode("utf-8")
            ).hexdigest(),
        ):
            raise JournalError(
                f"The journal {path.name} is damaged or was edited by hand. "
                f"AnniZip will not guess where the extraction stopped."
            )

        try:
            entries = []
            for raw in data["entries"]:
                if raw.get("modified") is not None:
                    raw["modified"] = tuple(raw["modified"])
                entries.append(ArchiveEntry(**raw))

            fingerprint = data.get("fingerprint") or {}

            return cls(
                path=path,
                archive=Path(data["archive"]),
                destination=Path(data["destination"]),
                original_size=data["original_size"],
                reserve=data["reserve"],
                entries=entries,
                completed=data["completed"],
                cluster_size=data.get("cluster_size", 1),
                fingerprint_length=fingerprint.get("length", 0),
                fingerprint=fingerprint.get("sha256"),
            )
        except (KeyError, TypeError) as error:
            raise JournalError(f"Incomplete journal {path}: {error}") from error

    # ── derived ──

    @property
    def total(self) -> int:
        return len(self.entries)

    @property
    def finished(self) -> bool:
        return self.completed >= self.total

    def expected_size(self, index: int) -> int:
        """Archive length right before step ``index`` (0-based) runs."""
        if index == 0:
            return self.original_size
        return self.entries[index - 1].offset

    @property
    def bytes_completed(self) -> int:
        return sum(e.size for e in self.entries[: self.completed])

    @property
    def bytes_total(self) -> int:
        return sum(e.size for e in self.entries)

    def check_fingerprint(self, size: int):
        """Refuse to continue on a different file with the same name."""
        if not self.fingerprint or size < self.fingerprint_length:
            return
        if prefix_hash(self.archive, self.fingerprint_length) != self.fingerprint:
            raise JournalError(
                f"{self.archive.name} is not the archive this journal was "
                f"started on (its first bytes differ). Nothing was touched."
            )


def find_journal(archive: Path) -> Journal | None:
    """The interrupted in-place run for ``archive``, if there is one."""
    path = journal_path_for(archive)
    if not path.exists():
        return None
    journal = Journal.load(path)

    # Report the real position, not the last save. Problems are left
    # for resume to explain.
    try:
        if journal.archive.exists():
            _catch_up(journal, journal.archive.stat().st_size)
    except (JournalError, OSError):
        pass
    return journal


# ── In-place mode ────────────────────────────────────


def start_in_place(
    archive: ArchiveInfo,
    destination: Path,
    *,
    reserve: int = 0,
) -> Journal:
    """Validate everything and write the journal. Touches nothing else.

    After this returns, the archive is still intact; :func:`resume`
    performs the actual work.
    """

    destination = Path(destination).resolve()
    journal_path = journal_path_for(archive.path)

    lock = _locked(archive.path)
    try:
        if journal_path.exists():
            raise JournalError(
                f"An in-place extraction is already in progress for "
                f"{archive.path.name}. Resume it instead."
            )

        if not same_volume(archive.path.parent, destination):
            raise ExtractionError(
                "In-place extraction only saves space when the destination "
                "is on the same drive as the archive. Use copy mode instead."
            )

        volume = check_destination(archive.entries, destination, in_place=True)

        # The planner rejects overlapping and out-of-range entries, which
        # in-place extraction relies on: each step only frees its own bytes.
        plan = create_plan(
            archive,
            free_space=free_space(destination),
            safety_margin=reserve,
            cluster_size=volume.cluster_size,
        )

        if not plan.feasible:
            raise InsufficientSpace(
                f"Not enough space: {plan.additional_space_required:,} more "
                f"bytes are needed to stay above the reserve."
            )

        entries = [step.entry for step in plan.steps]
        _check_conflicts(destination, entries)

        length = fingerprint_length(entries, archive.archive_size)

        journal = Journal(
            path=journal_path,
            archive=archive.path,
            destination=destination,
            original_size=archive.archive_size,
            reserve=reserve,
            entries=entries,
            cluster_size=volume.cluster_size,
            fingerprint_length=length,
            fingerprint=prefix_hash(archive.path, length),
        )

        if archive.path.stat().st_size != archive.archive_size:
            raise JournalError(
                f"{archive.path.name} changed since it was inspected. "
                f"Open it again."
            )

        journal.save()
    finally:
        lock.release()

    return journal


def resume(
    journal: Journal | Path,
    *,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> ExtractionResult:
    """Run (or continue) an in-place extraction from its journal.

    Safe to call again after any interruption, including a crash or
    power loss: the archive length on disk says where we stopped.
    """

    if not isinstance(journal, Journal):
        journal = Journal.load(journal)

    started = time.monotonic()

    lock = _locked(journal.archive)
    try:
        # Another process may have advanced it while we waited for the lock.
        if journal.path.exists():
            journal = Journal.load(journal.path)

        reporter = _Reporter(
            progress,
            mode="in-place",
            total=journal.total,
            bytes_total=journal.bytes_total,
            archive=journal.archive,
            destination=journal.destination,
        )
        reporter.bytes_done = journal.bytes_completed

        os.makedirs(os_path(journal.destination), exist_ok=True)

        if not journal.finished:
            if not journal.archive.exists():
                raise JournalError(
                    f"The archive is missing but "
                    f"{journal.total - journal.completed} entries are still "
                    f"unextracted: {journal.archive}"
                )

            size = journal.archive.stat().st_size
            journal.check_fingerprint(size)
            if _catch_up(journal, size):
                reporter.bytes_done = journal.bytes_completed

            last_save = time.monotonic()
            pause = JOURNAL_SAVE_INTERVAL
            with open(journal.archive, "r+b") as fp:
                try:
                    while not journal.finished:
                        _run_step(fp, journal, reporter, cancel)
                        now = time.monotonic()
                        if now - last_save >= pause:
                            journal.save()
                            last_save = time.monotonic()
                            # Spend at most ~5% of the run saving
                            # (an interval of 0 means every step).
                            if JOURNAL_SAVE_INTERVAL:
                                pause = max(
                                    JOURNAL_SAVE_INTERVAL,
                                    20 * (last_save - now),
                                )
                except ExtractionError:
                    # A clean stop (pause, full disk, damaged entry): leave
                    # an up-to-date journal behind. A crash leaves a
                    # trailing one, which _catch_up handles.
                    journal.save()
                    raise

        # Whatever precedes the first entry (usually nothing, sometimes a
        # self-extractor stub) holds no files. Release it and clean up.
        journal.archive.unlink(missing_ok=True)
        journal.path.unlink(missing_ok=True)

        reporter.emit("finished", journal.total, None)
    finally:
        lock.release()

    return ExtractionResult(
        mode="in-place",
        destination=journal.destination,
        entries=journal.total,
        bytes_written=journal.bytes_total,
        archive_removed=True,
        seconds=time.monotonic() - started,
    )


def _run_step(
    fp,
    journal: Journal,
    reporter: _Reporter,
    cancel: threading.Event | None,
):
    index = journal.completed
    step = index + 1
    entry = journal.entries[index]
    target = target_path(journal.destination, entry)

    size = os.fstat(fp.fileno()).st_size
    expected = journal.expected_size(index)

    if size == entry.offset:
        # Crashed after truncating but before the journal caught up.
        # The entry's bytes are gone; the extracted copy must be whole.
        if entry.is_directory:
            os.makedirs(os_path(target), exist_ok=True)
        elif not file_matches(target, entry):
            raise JournalError(
                f"{entry.name} was already released from the archive but "
                f"the extracted file is missing or damaged: {target}"
            )

    elif size == expected:
        _check_cancel(cancel)

        # A crash between the rename and the truncate leaves the finished
        # file in place: keep it rather than write it again, which would
        # briefly need its size twice.
        done = not entry.is_directory and file_matches(target, entry)

        if not done:
            if not entry.is_directory:
                # A crash mid-write leaves this entry's partial file
                # behind. It is never trusted and the write overwrites it,
                # but until then it holds the space checked for below.
                _discard(target.with_name(target.name + PARTIAL_SUFFIX))

            needed = allocated(entry.size, journal.cluster_size)
            available = free_space(journal.destination)
            if available - needed < journal.reserve:
                raise InsufficientSpace(
                    f"Stopping before {entry.name}: extracting it would leave "
                    f"{max(0, available - needed):,} bytes free, below the "
                    f"{journal.reserve:,} byte reserve. Free some space and resume."
                )

            reporter.emit("extracting", step, entry)
            _write_entry(fp, entry, target, reporter, step, cancel)

        # The entry is durable on disk. Only now give its bytes back.
        reporter.emit("truncating", step, entry)
        fp.truncate(entry.offset)
        fp.flush()
        os.fsync(fp.fileno())

    else:
        raise JournalError(
            f"Archive is {size:,} bytes; expected {expected:,} before "
            f"step {step} ({entry.name}). It was changed outside AnniZip."
        )

    reporter.bytes_done = journal.bytes_completed + entry.size
    journal.completed = step


def _catch_up(journal: Journal, size: int) -> bool:
    """Move a trailing journal forward to where the archive really is.

    Offsets strictly decrease along the journal, so the archive length
    names exactly one point. Entries whose bytes are already gone must
    be complete on disk, so each is checked before moving past it.
    """
    index = journal.completed
    if index >= journal.total:
        return False
    if size == journal.expected_size(index):
        return False

    for later in range(index, journal.total):
        if size != journal.entries[later].offset:
            continue

        for entry in journal.entries[index:later + 1]:
            target = target_path(journal.destination, entry)
            ok = (
                os.path.isdir(os_path(target)) if entry.is_directory
                else file_matches(target, entry)
            )
            if not ok:
                raise JournalError(
                    f"{entry.name} was already released from the archive "
                    f"but the extracted file is missing or damaged: {target}"
                )

        journal.completed = later + 1
        return True

    return False  # no match: _run_step reports the mismatch


def extract_in_place(
    archive: ArchiveInfo,
    destination: Path,
    *,
    reserve: int = 0,
    progress: ProgressCallback | None = None,
    cancel: threading.Event | None = None,
) -> ExtractionResult:
    """Start and run an in-place extraction in one call."""
    journal = start_in_place(archive, destination, reserve=reserve)
    return resume(journal, progress=progress, cancel=cancel)

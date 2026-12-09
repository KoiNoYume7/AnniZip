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

import json
import os
import shutil
import struct
import threading
import time
import zipfile
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from .models import ArchiveEntry, ArchiveInfo
from .planner import create_plan


CHUNK = 1 << 20

JOURNAL_SUFFIX = ".annizip-journal"
PARTIAL_SUFFIX = ".annizip-partial"
JOURNAL_FORMAT = "annizip-journal"
JOURNAL_VERSION = 1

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


# ── Progress ─────────────────────────────────────────


@dataclass(frozen=True)
class Progress:
    mode: str               # "copy" | "in-place"
    phase: str              # "extracting" | "truncating" | "finished"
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
    if not target.resolve().is_relative_to(destination.resolve()):
        raise ExtractionError(f"Entry escapes destination: {entry.name}")

    return target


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
    fp.seek(entry.offset + LOCAL_HEADER.size + name_length + extra_length)

    return zipfile.ZipExtFile(fp, "rb", _zipinfo(entry))


def _set_mtime(path: Path, entry: ArchiveEntry):
    if not entry.modified:
        return
    try:
        stamp = time.mktime((*entry.modified, 0, 0, -1))
        os.utime(path, (stamp, stamp))
    except (OverflowError, ValueError, OSError):
        pass


def file_matches(path: Path, entry: ArchiveEntry) -> bool:
    """Does ``path`` hold exactly this entry's contents?"""

    try:
        if path.stat().st_size != entry.size:
            return False
        crc = 0
        with open(path, "rb") as handle:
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
):
    """Stream one entry into place: partial file → verify → rename."""

    if entry.is_directory:
        target.mkdir(parents=True, exist_ok=True)
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + PARTIAL_SUFFIX)
    start = reporter.bytes_done

    try:
        with open_entry(fp, entry) as source, open(partial, "wb") as out:
            crc = 0
            written = 0

            while True:
                _check_cancel(cancel)

                try:
                    chunk = source.read(CHUNK)
                except (zipfile.BadZipFile, zlib.error, EOFError) as error:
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

            out.flush()
            os.fsync(out.fileno())

        os.replace(partial, target)
        _set_mtime(target, entry)

    except BaseException:
        reporter.bytes_done = start
        partial.unlink(missing_ok=True)
        raise

    reporter.bytes_done = start + entry.size


def _check_conflicts(destination: Path, entries):
    for entry in entries:
        target = target_path(destination, entry)

        if entry.is_directory:
            if target.exists() and not target.is_dir():
                raise DestinationConflict(f"Not a directory: {target}")
        elif target.exists():
            raise DestinationConflict(f"Already exists: {target}")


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
    _check_conflicts(destination, entries)

    available = free_space(destination)
    if available - archive.extracted_size < reserve:
        raise InsufficientSpace(
            f"Copy extraction needs {archive.extracted_size:,} bytes plus "
            f"a {reserve:,} byte reserve; {available:,} bytes are free."
        )

    destination.mkdir(parents=True, exist_ok=True)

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
                reporter, step, cancel,
            )

    reporter.emit("finished", len(entries), None)

    return ExtractionResult(
        mode="copy",
        destination=destination,
        entries=len(entries),
        bytes_written=reporter.bytes_done,
        archive_removed=False,
        seconds=time.monotonic() - started,
    )


# ── Journal ──────────────────────────────────────────


@dataclass
class Journal:
    path: Path
    archive: Path
    destination: Path
    original_size: int
    reserve: int
    entries: list[ArchiveEntry]     # in extraction order: highest offset first
    completed: int = 0

    # ── persistence ──

    def save(self):
        data = {
            "format": JOURNAL_FORMAT,
            "version": JOURNAL_VERSION,
            "archive": str(self.archive),
            "destination": str(self.destination),
            "original_size": self.original_size,
            "reserve": self.reserve,
            "completed": self.completed,
            "entries": [asdict(entry) for entry in self.entries],
        }

        temporary = self.path.with_name(self.path.name + ".tmp")

        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=1)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temporary, self.path)

    @classmethod
    def load(cls, path: Path) -> "Journal":
        path = Path(path)

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise JournalError(f"Cannot read journal {path}: {error}") from error

        if data.get("format") != JOURNAL_FORMAT:
            raise JournalError(f"Not an AnniZip journal: {path}")

        if data.get("version") != JOURNAL_VERSION:
            raise JournalError(
                f"Unsupported journal version {data.get('version')}"
            )

        entries = []
        for raw in data["entries"]:
            if raw.get("modified") is not None:
                raw["modified"] = tuple(raw["modified"])
            entries.append(ArchiveEntry(**raw))

        return cls(
            path=path,
            archive=Path(data["archive"]),
            destination=Path(data["destination"]),
            original_size=data["original_size"],
            reserve=data["reserve"],
            entries=entries,
            completed=data["completed"],
        )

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


def find_journal(archive: Path) -> Journal | None:
    """The interrupted in-place run for ``archive``, if there is one."""
    path = journal_path_for(archive)
    if not path.exists():
        return None
    return Journal.load(path)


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

    # The planner rejects overlapping and out-of-range entries, which
    # in-place extraction relies on: each step only frees its own bytes.
    plan = create_plan(
        archive,
        free_space=free_space(destination),
        safety_margin=reserve,
    )

    if not plan.feasible:
        raise InsufficientSpace(
            f"Not enough space: {plan.additional_space_required:,} more "
            f"bytes are needed to stay above the reserve."
        )

    entries = [step.entry for step in plan.steps]
    _check_conflicts(destination, entries)

    journal = Journal(
        path=journal_path,
        archive=archive.path,
        destination=destination,
        original_size=archive.archive_size,
        reserve=reserve,
        entries=entries,
    )

    journal.save()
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

    reporter = _Reporter(
        progress,
        mode="in-place",
        total=journal.total,
        bytes_total=journal.bytes_total,
        archive=journal.archive,
        destination=journal.destination,
    )
    reporter.bytes_done = journal.bytes_completed

    journal.destination.mkdir(parents=True, exist_ok=True)

    if not journal.finished:
        if not journal.archive.exists():
            raise JournalError(
                f"The archive is missing but {journal.total - journal.completed} "
                f"entries are still unextracted: {journal.archive}"
            )

        with open(journal.archive, "r+b") as fp:
            while not journal.finished:
                _run_step(fp, journal, reporter, cancel)

    # Whatever precedes the first entry (usually nothing, sometimes a
    # self-extractor stub) holds no files. Release it and clean up.
    journal.archive.unlink(missing_ok=True)
    journal.path.unlink(missing_ok=True)

    reporter.emit("finished", journal.total, None)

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
            target.mkdir(parents=True, exist_ok=True)
        elif not file_matches(target, entry):
            raise JournalError(
                f"{entry.name} was already released from the archive but "
                f"the extracted file is missing or damaged: {target}"
            )

    elif size == expected:
        _check_cancel(cancel)

        available = free_space(journal.destination)
        if available - entry.size < journal.reserve:
            raise InsufficientSpace(
                f"Stopping before {entry.name}: extracting it would leave "
                f"{max(0, available - entry.size):,} bytes free, below the "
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
    journal.save()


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

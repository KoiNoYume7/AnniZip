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

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ArchiveEntry:
    name: str
    size: int
    compressed_size: int
    offset: int
    crc: int
    compression: int
    flags: int
    is_directory: bool
    # (year, month, day, hour, minute, second) as stored in the
    # archive; None when unknown (e.g. hand-built entries in tests).
    modified: tuple[int, int, int, int, int, int] | None = None
    # Unix permission bits when the archive was made on Unix, else None.
    mode: int | None = None


@dataclass(frozen=True)
class ArchiveInfo:
    path: Path
    archive_size: int
    entries: tuple[ArchiveEntry, ...]

    @property
    def extracted_size(self) -> int:
        return sum(e.size for e in self.entries)

    @property
    def compressed_size(self) -> int:
        return sum(e.compressed_size for e in self.entries)

    @property
    def file_count(self) -> int:
        return sum(not e.is_directory for e in self.entries)

    @property
    def directory_count(self) -> int:
        return sum(e.is_directory for e in self.entries)

    @property
    def largest_file(self) -> ArchiveEntry | None:
        return max(
            (e for e in self.entries if not e.is_directory),
            key=lambda e: e.size,
            default=None,
        )


@dataclass(frozen=True)
class ExtractionStep:
    index: int
    entry: ArchiveEntry
    free_before: int
    free_during: int
    reclaimed: int
    free_after: int
    truncate_to: int


@dataclass(frozen=True)
class ExtractionPlan:
    archive: ArchiveInfo
    steps: tuple[ExtractionStep, ...]
    initial_free: int
    minimum_free: int
    final_free: int
    safety_margin: int

    @property
    def feasible(self) -> bool:
        return self.minimum_free >= self.safety_margin

    @property
    def additional_space_required(self) -> int:
        return max(
            0,
            self.safety_margin - self.minimum_free,
        )

    @property
    def critical_step(self) -> ExtractionStep | None:
        return min(
            self.steps,
            key=lambda step: step.free_during,
            default=None,
        )
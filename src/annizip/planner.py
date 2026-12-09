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

import shutil

from .models import (
    ArchiveInfo,
    ExtractionPlan,
    ExtractionStep,
)


GIB = 1024 ** 3


def allocated(size: int, cluster: int) -> int:
    """Bytes a file of ``size`` really occupies: whole clusters."""
    if cluster <= 1:
        return size
    return -(-size // cluster) * cluster


def create_plan(
    archive: ArchiveInfo,
    free_space: int | None = None,
    safety_margin: int = 5 * GIB,
    cluster_size: int = 1,
) -> ExtractionPlan:
    """Simulate an in-place extraction step by step.

    ``cluster_size`` is the destination's allocation unit. Every file
    is rounded up to whole clusters, and the archive only gives back
    whole clusters as it shrinks. With the default of 1 the numbers are
    exact byte counts.
    """

    if free_space is None:
        free_space = shutil.disk_usage(
            archive.path.parent
        ).free

    if free_space < 0 or safety_margin < 0:
        raise ValueError("Space values cannot be negative")

    if cluster_size < 1:
        raise ValueError("Cluster size must be positive")

    initial_free = free_space
    minimum_free = free_space
    archive_end = archive.archive_size
    steps = []

    entries = sorted(
        archive.entries,
        key=lambda entry: entry.offset,
        reverse=True,
    )

    for index, entry in enumerate(entries, start=1):
        if not 0 <= entry.offset < archive_end:
            raise ValueError(
                f"Invalid offset: {entry.name}"
            )

        if archive_end - entry.offset < entry.compressed_size + 30:
            raise ValueError(
                f"Overlapping entry: {entry.name}"
            )

        reclaimed = (
            allocated(archive_end, cluster_size)
            - allocated(entry.offset, cluster_size)
        )

        free_before = free_space
        free_during = free_before - allocated(entry.size, cluster_size)
        free_after = free_during + reclaimed

        minimum_free = min(
            minimum_free,
            free_during,
        )

        steps.append(
            ExtractionStep(
                index=index,
                entry=entry,
                free_before=free_before,
                free_during=free_during,
                reclaimed=reclaimed,
                free_after=free_after,
                truncate_to=entry.offset,
            )
        )

        free_space = free_after
        archive_end = entry.offset

    # Any remaining archive prefix is removed at completion.
    final_free = free_space + allocated(archive_end, cluster_size)

    return ExtractionPlan(
        archive=archive,
        steps=tuple(steps),
        initial_free=initial_free,
        minimum_free=minimum_free,
        final_free=final_free,
        safety_margin=safety_margin,
    )
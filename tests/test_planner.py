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

from pathlib import Path

from annizip.models import ArchiveEntry, ArchiveInfo
from annizip.planner import create_plan


def make_entry(name, size, packed, offset):
    return ArchiveEntry(
        name=name,
        size=size,
        compressed_size=packed,
        offset=offset,
        crc=0,
        compression=8,
        flags=0,
        is_directory=False,
    )


def make_archive():
    return ArchiveInfo(
        path=Path("dummy.zip"),
        archive_size=1000,
        entries=(
            make_entry("first.bin", 600, 400, 0),
            make_entry("second.bin", 500, 400, 500),
        ),
    )


def test_reverse_physical_order():
    plan = create_plan(
        make_archive(),
        free_space=1000,
        safety_margin=0,
    )

    assert plan.steps[0].entry.name == "second.bin"
    assert plan.steps[1].entry.name == "first.bin"


def test_successful_plan():
    plan = create_plan(
        make_archive(),
        free_space=1000,
        safety_margin=100,
    )

    assert plan.feasible
    assert plan.minimum_free == 400
    assert plan.final_free == 900


def test_insufficient_space():
    plan = create_plan(
        make_archive(),
        free_space=300,
        safety_margin=0,
    )

    assert not plan.feasible
    assert plan.additional_space_required == 300


def test_safety_margin():
    plan = create_plan(
        make_archive(),
        free_space=650,
        safety_margin=100,
    )

    assert not plan.feasible
    assert plan.minimum_free == 50
    assert plan.additional_space_required == 50


def test_empty_archive():
    archive = ArchiveInfo(
        path=Path("empty.zip"),
        archive_size=22,
        entries=(),
    )

    plan = create_plan(
        archive,
        free_space=100,
        safety_margin=0,
    )

    assert plan.feasible
    assert plan.final_free == 122
    assert plan.critical_step is None
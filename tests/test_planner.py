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
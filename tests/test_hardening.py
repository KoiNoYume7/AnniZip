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

"""v0.3 hardening: locks, fingerprints, journal integrity, full disks,
long paths, drive policy, cluster-aware planning, names and verify."""

import builtins
import errno
import json
import os
import struct
import sys
import zipfile
import zlib

import pytest

from annizip import extractor
from annizip.extractor import (
    ArchiveLocked,
    ExtractionError,
    InsufficientSpace,
    JournalError,
    UnsafeDestination,
    extract_copy,
    extract_in_place,
    find_journal,
    journal_path_for,
    os_path,
    resume,
    start_in_place,
    verify_archive,
)
from annizip.fsinfo import VolumeInfo
from annizip.inspector import InvalidArchive, inspect_archive
from annizip.locking import ArchiveLock, lock_path_for
from annizip.models import ArchiveEntry
from annizip.planner import allocated, create_plan


FILES = {
    "docs/a.txt": b"alpha " * 3000,
    "docs/b.txt": b"beta " * 5000,
    "bin/noise.bin": bytes(range(256)) * 700,
    "top.txt": b"top",
}


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "pack.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as handle:
        for name, data in FILES.items():
            handle.writestr(name, data)
    return path


def assert_extracted(destination):
    for name, data in FILES.items():
        with open(os_path(destination / name), "rb") as handle:
            assert handle.read() == data, name


class Crash(Exception):
    pass


def crash_at(step, phase="extracting"):
    def callback(progress):
        if progress.step == step and progress.phase == phase:
            raise Crash()
    return callback


# ── Lock ─────────────────────────────────────────────


def test_lock_blocks_every_operation(archive, tmp_path):
    info = inspect_archive(archive)

    with ArchiveLock(archive):
        with pytest.raises(ArchiveLocked):
            extract_copy(info, tmp_path / "copy")
        with pytest.raises(ArchiveLocked):
            start_in_place(info, tmp_path / "out")
        with pytest.raises(ArchiveLocked):
            verify_archive(info)

    assert not (tmp_path / "copy").exists()
    assert not journal_path_for(archive).exists()


def test_lock_blocks_resume_and_is_released_after_a_crash(archive, tmp_path):
    with pytest.raises(Crash):
        extract_in_place(
            inspect_archive(archive), tmp_path / "out", progress=crash_at(2),
        )

    # The crash released the lock: we can take it, and resume cannot.
    with ArchiveLock(archive):
        with pytest.raises(ArchiveLocked):
            resume(journal_path_for(archive))

    resume(journal_path_for(archive))
    assert_extracted(tmp_path / "out")
    assert not lock_path_for(archive).exists()


# ── Fingerprint & journal integrity ──────────────────


def test_resume_refuses_a_different_archive(archive, tmp_path):
    with pytest.raises(Crash):
        extract_in_place(
            inspect_archive(archive), tmp_path / "out", progress=crash_at(2),
        )

    # Swap in different bytes at the front, same length.
    with open(archive, "r+b") as handle:
        handle.seek(40)
        original = handle.read(1)
        handle.seek(40)
        handle.write(bytes([original[0] ^ 0xFF]))

    size = archive.stat().st_size
    with pytest.raises(JournalError, match="not the archive"):
        resume(journal_path_for(archive))
    assert archive.stat().st_size == size


def test_hand_edited_journal_is_refused(archive, tmp_path):
    journal = start_in_place(inspect_archive(archive), tmp_path / "out")
    data = json.loads(journal.path.read_text(encoding="utf-8"))
    data["completed"] = 2
    journal.path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(JournalError, match="damaged or was edited"):
        resume(journal.path)


def test_version_1_journal_still_resumes(archive, tmp_path):
    journal = start_in_place(inspect_archive(archive), tmp_path / "out")
    data = json.loads(journal.path.read_text(encoding="utf-8"))

    # What AnniZip 0.2 wrote: no checksum, fingerprint or cluster size.
    for key in ("checksum", "fingerprint", "cluster_size"):
        data.pop(key)
    data["version"] = 1
    for entry in data["entries"]:
        entry.pop("mode")
    journal.path.write_text(json.dumps(data), encoding="utf-8")

    resume(journal.path)
    assert_extracted(tmp_path / "out")


def test_unknown_future_journal_version_is_refused(archive, tmp_path):
    journal = start_in_place(inspect_archive(archive), tmp_path / "out")
    data = json.loads(journal.path.read_text(encoding="utf-8"))
    data["version"] = 99
    journal.path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(JournalError, match="version 99"):
        resume(journal.path)


def test_archive_changed_after_inspection_is_refused(archive, tmp_path):
    info = inspect_archive(archive)
    with open(archive, "ab") as handle:
        handle.write(b"appended later")

    with pytest.raises(JournalError, match="changed since"):
        start_in_place(info, tmp_path / "out")
    assert not journal_path_for(archive).exists()


# ── Disk full ────────────────────────────────────────


def test_disk_full_mid_write_stops_resumably(archive, tmp_path, monkeypatch):
    real_open = builtins.open
    state = {"armed": True}

    class FullDisk:
        def __init__(self, handle):
            self.handle = handle
            self.written = 0

        def write(self, data):
            self.written += len(data)
            if state["armed"] and self.written > 1000:
                raise OSError(errno.ENOSPC, "No space left on device")
            return self.handle.write(data)

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return self.handle.__exit__(*exc)

    def fake_open(path, mode="r", *args, **kwargs):
        handle = real_open(path, mode, *args, **kwargs)
        if str(path).endswith(extractor.PARTIAL_SUFFIX):
            return FullDisk(handle)
        return handle

    monkeypatch.setattr(extractor, "open", fake_open, raising=False)

    with pytest.raises(InsufficientSpace, match="filled up"):
        extract_in_place(inspect_archive(archive), tmp_path / "out")

    journal = find_journal(archive)
    assert archive.stat().st_size == journal.expected_size(journal.completed)
    assert not list((tmp_path / "out").rglob("*" + extractor.PARTIAL_SUFFIX))

    state["armed"] = False
    resume(journal.path)
    assert_extracted(tmp_path / "out")


# ── Long paths ───────────────────────────────────────


def test_paths_longer_than_260_characters(archive, tmp_path):
    deep = tmp_path / ("d" * 90) / ("e" * 90) / ("f" * 90)
    assert len(str(deep / "docs" / "a.txt")) > 260

    extract_copy(inspect_archive(archive), deep / "copy")
    assert_extracted(deep / "copy")

    extract_in_place(inspect_archive(archive), deep / "inplace")
    assert_extracted(deep / "inplace")


def test_os_path_prefixes_only_on_windows(tmp_path):
    text = os_path(tmp_path / "x")
    if sys.platform == "win32":
        assert text.startswith("\\\\?\\")
    else:
        assert text == str(tmp_path / "x")


# ── Drive policy ─────────────────────────────────────


def fake_volume(**changes):
    values = dict(root="X:\\", fs_type="ntfs", remote=False, cluster_size=4096)
    values.update(changes)
    return lambda path: VolumeInfo(**values)


def test_in_place_refused_on_network_drive(archive, tmp_path, monkeypatch):
    monkeypatch.setattr(extractor, "volume_info", fake_volume(remote=True))
    info = inspect_archive(archive)

    with pytest.raises(UnsafeDestination, match="network"):
        start_in_place(info, tmp_path / "out")
    assert not journal_path_for(archive).exists()

    extract_copy(info, tmp_path / "copy")  # copy mode is fine
    assert_extracted(tmp_path / "copy")


def test_in_place_refused_on_fat32(archive, tmp_path, monkeypatch):
    monkeypatch.setattr(extractor, "volume_info", fake_volume(fs_type="fat32"))

    with pytest.raises(UnsafeDestination, match="FAT32"):
        start_in_place(inspect_archive(archive), tmp_path / "out")


def test_fat32_rejects_files_of_4_gib(tmp_path, monkeypatch):
    monkeypatch.setattr(extractor, "volume_info", fake_volume(fs_type="fat32"))
    huge = ArchiveEntry("big.iso", 5 * 1024 ** 3, 100, 0, 0, 8, 0, False)

    with pytest.raises(UnsafeDestination, match="limit"):
        extractor.check_destination([huge], tmp_path, in_place=False)


# ── Clusters ─────────────────────────────────────────


def test_allocated_rounds_up_to_clusters():
    assert allocated(0, 4096) == 0
    assert allocated(1, 4096) == 4096
    assert allocated(4096, 4096) == 4096
    assert allocated(4097, 4096) == 8192
    assert allocated(4097, 1) == 4097


def test_plan_counts_whole_clusters_for_tiny_files(tmp_path):
    path = tmp_path / "tiny.zip"
    with zipfile.ZipFile(path, "w") as handle:
        for i in range(100):
            handle.writestr(f"f{i:03}.txt", b"x")

    info = inspect_archive(path)
    exact = create_plan(info, free_space=10 ** 9, safety_margin=0)
    real = create_plan(info, free_space=10 ** 9, safety_margin=0, cluster_size=4096)

    # One byte each in theory, a whole 4 KiB cluster each in practice.
    assert exact.minimum_free > real.minimum_free
    assert 10 ** 9 - real.minimum_free >= 4096


# ── Names ────────────────────────────────────────────


def zip_with_unicode_extra(path, plain, unicode_name):
    info = zipfile.ZipInfo(plain)
    payload = unicode_name.encode("utf-8")
    info.extra = struct.pack(
        "<HHBL", 0x7075, 5 + len(payload), 1, zlib.crc32(plain.encode("ascii"))
    ) + payload
    with zipfile.ZipFile(path, "w") as handle:
        handle.writestr(info, b"data")


def test_unicode_path_extra_field_is_used(tmp_path):
    path = tmp_path / "u.zip"
    zip_with_unicode_extra(path, "plain.txt", "café/naïve.txt")

    info = inspect_archive(path)
    assert info.entries[0].name == "café/naïve.txt"

    extract_copy(info, tmp_path / "out")
    assert (tmp_path / "out" / "café" / "naïve.txt").read_bytes() == b"data"


def test_unicode_path_cannot_smuggle_traversal(tmp_path):
    path = tmp_path / "evil.zip"
    zip_with_unicode_extra(path, "innocent.txt", "../../escaped.txt")

    with pytest.raises(ValueError, match="Unsafe"):
        inspect_archive(path)


def test_legacy_code_page_names(tmp_path):
    name = "日本.txt"
    raw = name.encode("shift_jis")
    placeholder = "ABCD.txt"
    assert len(raw) == len(placeholder)

    path = tmp_path / "sjis.zip"
    with zipfile.ZipFile(path, "w") as handle:
        handle.writestr(placeholder, b"konnichiwa")
    path.write_bytes(path.read_bytes().replace(placeholder.encode(), raw))

    info = inspect_archive(path, encoding="shift_jis")
    assert info.entries[0].name == name

    extract_in_place(info, tmp_path / "out")
    assert (tmp_path / "out" / name).read_bytes() == b"konnichiwa"


def test_local_header_of_another_entry_is_detected(archive):
    info = inspect_archive(archive)
    first, second = sorted(info.entries, key=lambda e: e.offset)[:2]
    wrong = ArchiveEntry(
        second.name, second.size, second.compressed_size, first.offset,
        second.crc, second.compression, second.flags, False,
    )

    with open(archive, "rb") as handle:
        with pytest.raises(ExtractionError, match="belongs to another"):
            extractor.open_entry(handle, wrong)


def test_garbage_is_an_invalid_archive(tmp_path):
    path = tmp_path / "junk.zip"
    path.write_bytes(b"PK\x05\x06" + b"\xff" * 40)

    with pytest.raises(InvalidArchive):
        inspect_archive(path)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix permissions")
def test_unix_permissions_kept_without_setuid(tmp_path):
    path = tmp_path / "perm.zip"
    with zipfile.ZipFile(path, "w") as handle:
        for name, mode in (("run.sh", 0o104755), ("plain.txt", 0o100640)):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = mode << 16
            handle.writestr(info, b"#!/bin/sh\n")

    extract_copy(inspect_archive(path), tmp_path / "out")

    assert (tmp_path / "out" / "run.sh").stat().st_mode & 0o7777 == 0o755
    assert (tmp_path / "out" / "plain.txt").stat().st_mode & 0o7777 == 0o640


# ── Verify ───────────────────────────────────────────


def test_verify_healthy_archive_writes_nothing(archive, tmp_path):
    before = sorted(p.name for p in tmp_path.iterdir())
    result = verify_archive(inspect_archive(archive))

    assert result.ok
    assert result.entries == len(FILES)
    assert result.bytes_checked == sum(map(len, FILES.values()))
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_verify_finds_damaged_entries(tmp_path):
    path = tmp_path / "stored.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as handle:
        for name, data in FILES.items():
            handle.writestr(name, data)

    info = inspect_archive(path)
    victim = next(e for e in info.entries if e.name == "docs/b.txt")
    with open(path, "r+b") as handle:
        handle.seek(victim.offset + 30 + len(victim.name) + 100)
        handle.write(b"XXXX")

    result = verify_archive(info)
    assert [name for name, _ in result.damaged] == ["docs/b.txt"]


def test_link_inside_destination_cannot_redirect_writes(archive, tmp_path):
    destination = tmp_path / "out"
    elsewhere = tmp_path / "elsewhere"
    destination.mkdir()
    elsewhere.mkdir()

    link = destination / "docs"
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(elsewhere), str(link))
    else:
        os.symlink(elsewhere, link, target_is_directory=True)

    with pytest.raises(ExtractionError, match="outside the destination"):
        extract_copy(inspect_archive(archive), destination)
    assert list(elsewhere.iterdir()) == []

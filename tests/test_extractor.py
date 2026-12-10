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

import os
import random
import threading
import zipfile

import pytest

from annizip import extractor
from annizip.extractor import (
    DestinationConflict,
    ExtractionCancelled,
    ExtractionError,
    InsufficientSpace,
    Journal,
    JournalError,
    extract_copy,
    extract_in_place,
    find_journal,
    journal_path_for,
    resume,
    start_in_place,
)
from annizip.inspector import inspect_archive


METHODS = [
    zipfile.ZIP_STORED,
    zipfile.ZIP_DEFLATED,
    zipfile.ZIP_BZIP2,
    zipfile.ZIP_LZMA,
]


def make_files():
    rng = random.Random(7)
    return {
        "docs/readme.txt": b"hello annizip\n" * 500,
        "docs/empty.txt": b"",
        "media/noise.bin": rng.randbytes(300_000),
        "media/deep/nested/data.csv": b"a,b,c\n1,2,3\n" * 20_000,
        "top.txt": b"top level",
    }


def build(path, method=zipfile.ZIP_DEFLATED, prefix=b""):
    files = make_files()

    with open(path, "wb") as raw:
        raw.write(prefix)
        with zipfile.ZipFile(raw, "w", method) as archive:
            archive.writestr("docs/", b"")
            archive.writestr("empty-dir/", b"")
            for name, data in files.items():
                info = zipfile.ZipInfo(name, date_time=(2024, 5, 17, 12, 30, 0))
                info.compress_type = method
                archive.writestr(info, data)

    return files


def assert_extracted(destination, files):
    for name, data in files.items():
        assert (destination / name).read_bytes() == data, name

    assert (destination / "empty-dir").is_dir()
    assert not list(destination.rglob("*" + extractor.PARTIAL_SUFFIX))


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "bundle.zip"
    files = build(path)
    return path, files


# ── Copy mode ────────────────────────────────────────


@pytest.mark.parametrize("method", METHODS)
def test_copy_roundtrip_every_method(tmp_path, method):
    path = tmp_path / "bundle.zip"
    files = build(path, method)
    original = path.read_bytes()

    result = extract_copy(inspect_archive(path), tmp_path / "out")

    assert_extracted(tmp_path / "out", files)
    assert path.read_bytes() == original
    assert not result.archive_removed
    assert result.bytes_written == sum(map(len, files.values()))


def test_copy_restores_timestamps(archive, tmp_path):
    path, _ = archive
    extract_copy(inspect_archive(path), tmp_path / "out")

    stamp = os.path.getmtime(tmp_path / "out" / "top.txt")
    import time
    assert time.localtime(stamp)[:5] == (2024, 5, 17, 12, 30)


def test_copy_refuses_to_overwrite(archive, tmp_path):
    path, _ = archive
    out = tmp_path / "out"
    (out / "docs").mkdir(parents=True)
    (out / "docs" / "readme.txt").write_text("mine")

    with pytest.raises(DestinationConflict):
        extract_copy(inspect_archive(path), out)

    assert (out / "docs" / "readme.txt").read_text() == "mine"
    assert not (out / "top.txt").exists()


def test_copy_reports_progress(archive, tmp_path):
    path, files = archive
    events = []

    extract_copy(inspect_archive(path), tmp_path / "out", progress=events.append)

    assert events[-1].phase == "finished"
    assert events[-1].bytes_done == events[-1].bytes_total
    assert {e.mode for e in events} == {"copy"}
    done = [e.bytes_done for e in events]
    assert done == sorted(done)


def test_copy_cancel_leaves_no_partials(archive, tmp_path):
    path, _ = archive
    cancel = threading.Event()

    def stop(progress):
        if progress.step == 3:
            cancel.set()

    with pytest.raises(ExtractionCancelled):
        extract_copy(
            inspect_archive(path), tmp_path / "out",
            progress=stop, cancel=cancel,
        )

    assert not list((tmp_path / "out").rglob("*" + extractor.PARTIAL_SUFFIX))


# ── In-place mode ────────────────────────────────────


@pytest.mark.parametrize("method", METHODS)
def test_in_place_roundtrip_every_method(tmp_path, method):
    path = tmp_path / "bundle.zip"
    files = build(path, method)

    result = extract_in_place(inspect_archive(path), tmp_path / "out")

    assert_extracted(tmp_path / "out", files)
    assert result.archive_removed
    assert not path.exists()
    assert not journal_path_for(path).exists()


def test_in_place_shrinks_archive_step_by_step(archive, tmp_path):
    path, _ = archive
    sizes = []

    def watch(progress):
        if progress.phase == "extracting" and progress.entry is not None:
            sizes.append(path.stat().st_size)

    extract_in_place(inspect_archive(path), tmp_path / "out", progress=watch)

    # Each step starts with a strictly shorter archive than the last.
    unique = list(dict.fromkeys(sizes))
    assert unique == sorted(unique, reverse=True)
    assert len(unique) == len(make_files()) + 2


def test_in_place_with_prefixed_archive(tmp_path):
    path = tmp_path / "selfextract.zip"
    files = build(path, prefix=b"MZ" + b"\0" * 4094)

    extract_in_place(inspect_archive(path), tmp_path / "out")

    assert_extracted(tmp_path / "out", files)
    assert not path.exists()


def test_start_touches_nothing_but_the_journal(archive, tmp_path):
    path, _ = archive
    original = path.read_bytes()

    journal = start_in_place(inspect_archive(path), tmp_path / "out")

    assert path.read_bytes() == original
    assert journal.path.exists()
    assert find_journal(path).completed == 0
    assert not (tmp_path / "out").exists()


def test_in_place_refuses_when_space_is_short(archive, tmp_path, monkeypatch):
    path, _ = archive
    original = path.read_bytes()
    monkeypatch.setattr(extractor, "free_space", lambda _: 1000)

    with pytest.raises(InsufficientSpace):
        extract_in_place(inspect_archive(path), tmp_path / "out", reserve=0)

    assert path.read_bytes() == original
    assert not journal_path_for(path).exists()


def test_in_place_refuses_conflicts_before_touching_archive(archive, tmp_path):
    path, _ = archive
    original = path.read_bytes()
    out = tmp_path / "out"
    out.mkdir()
    (out / "top.txt").write_text("mine")

    with pytest.raises(DestinationConflict):
        extract_in_place(inspect_archive(path), out)

    assert path.read_bytes() == original
    assert (out / "top.txt").read_text() == "mine"
    assert not journal_path_for(path).exists()


def test_second_start_is_refused(archive, tmp_path):
    path, _ = archive
    info = inspect_archive(path)
    start_in_place(info, tmp_path / "out")

    with pytest.raises(JournalError):
        start_in_place(info, tmp_path / "out")


# ── Interruption & resume ────────────────────────────


class Crash(Exception):
    pass


@pytest.mark.parametrize("phase", ["extracting", "truncating"])
@pytest.mark.parametrize("at_step", [1, 3, 7])
def test_resume_after_crash_mid_step(archive, tmp_path, phase, at_step):
    path, files = archive

    def crash(progress):
        if progress.phase == phase and progress.step == at_step:
            raise Crash()

    with pytest.raises(Crash):
        extract_in_place(inspect_archive(path), tmp_path / "out", progress=crash)

    journal = find_journal(path)
    assert journal is not None
    assert journal.completed == at_step - 1

    resume(journal_path_for(path))

    assert_extracted(tmp_path / "out", files)
    assert not path.exists()
    assert not journal_path_for(path).exists()


@pytest.mark.parametrize("at_step", [1, 4, 7])
def test_resume_after_crash_between_truncate_and_journal(
    archive, tmp_path, monkeypatch, at_step
):
    """The nastiest window: bytes released, journal not yet updated."""

    path, files = archive
    real_save = Journal.save
    calls = {"n": 0}
    monkeypatch.setattr(extractor, "JOURNAL_SAVE_INTERVAL", 0)

    def flaky_save(self):
        calls["n"] += 1
        # call 1 is the initial journal; call k+1 records step k.
        if calls["n"] == at_step + 1:
            raise Crash()
        real_save(self)

    monkeypatch.setattr(Journal, "save", flaky_save)

    with pytest.raises(Crash):
        extract_in_place(inspect_archive(path), tmp_path / "out")

    monkeypatch.setattr(Journal, "save", real_save)

    # On disk the journal still trails; find_journal reports the truth.
    journal = Journal.load(journal_path_for(path))
    assert journal.completed == at_step - 1
    # The archive was already cut at this step's entry.
    assert path.stat().st_size == journal.entries[at_step - 1].offset
    assert find_journal(path).completed == at_step

    resume(journal)

    assert_extracted(tmp_path / "out", files)
    assert not path.exists()


def test_cancel_then_resume(archive, tmp_path):
    path, files = archive
    cancel = threading.Event()

    def stop(progress):
        if progress.step == 4:
            cancel.set()

    with pytest.raises(ExtractionCancelled):
        extract_in_place(
            inspect_archive(path), tmp_path / "out",
            progress=stop, cancel=cancel,
        )

    journal = find_journal(path)
    assert 0 < journal.completed < journal.total
    assert path.stat().st_size == journal.expected_size(journal.completed)

    resume(journal)
    assert_extracted(tmp_path / "out", files)


def test_resume_refuses_tampered_archive(archive, tmp_path):
    path, _ = archive

    def crash(progress):
        if progress.step == 3 and progress.phase == "extracting":
            raise Crash()

    with pytest.raises(Crash):
        extract_in_place(inspect_archive(path), tmp_path / "out", progress=crash)

    with open(path, "ab") as handle:
        handle.write(b"surprise")

    with pytest.raises(JournalError):
        resume(journal_path_for(path))


def test_resume_refuses_damaged_extracted_file(
    archive, tmp_path, monkeypatch
):
    path, _ = archive
    real_save = Journal.save
    calls = {"n": 0}
    monkeypatch.setattr(extractor, "JOURNAL_SAVE_INTERVAL", 0)

    def flaky_save(self):
        calls["n"] += 1
        if calls["n"] == 3:
            raise Crash()
        real_save(self)

    monkeypatch.setattr(Journal, "save", flaky_save)

    with pytest.raises(Crash):
        extract_in_place(inspect_archive(path), tmp_path / "out")

    monkeypatch.setattr(Journal, "save", real_save)

    journal = Journal.load(journal_path_for(path))  # the trailing one
    entry = journal.entries[journal.completed]
    target = extractor.target_path(journal.destination, entry)
    if entry.is_directory:
        pytest.skip("step landed on a directory")
    target.write_bytes(b"tampered")

    with pytest.raises(JournalError):
        resume(journal)

    # Nothing further was consumed.
    assert path.stat().st_size == entry.offset


def test_corrupt_entry_stops_before_truncating(tmp_path):
    path = tmp_path / "bundle.zip"
    build(path, zipfile.ZIP_STORED)
    info = inspect_archive(path)

    # Corrupt the last entry's payload (it is extracted first).
    victim = max(
        (e for e in info.entries if e.size > 100),
        key=lambda e: e.offset,
    )
    with open(path, "r+b") as handle:
        handle.seek(victim.offset + 30 + len(victim.name.encode()) + 10)
        handle.write(b"\xff\xff\xff\xff")

    size_before = path.stat().st_size

    with pytest.raises(ExtractionError, match="Verification failed|Corrupt"):
        extract_in_place(info, tmp_path / "out")

    journal = find_journal(path)
    assert journal is not None
    step = journal.entries.index(victim)
    assert path.stat().st_size == journal.expected_size(step)
    assert path.stat().st_size <= size_before
    assert not list((tmp_path / "out").rglob("*" + extractor.PARTIAL_SUFFIX))


def test_resume_stops_when_space_runs_out(archive, tmp_path, monkeypatch):
    path, files = archive
    info = inspect_archive(path)
    journal = start_in_place(info, tmp_path / "out", reserve=0)

    real_free = extractor.free_space
    monkeypatch.setattr(extractor, "free_space", lambda _: 10)

    with pytest.raises(InsufficientSpace):
        resume(journal)

    monkeypatch.setattr(extractor, "free_space", real_free)

    resume(journal_path_for(path))
    assert_extracted(tmp_path / "out", files)


def test_resume_ignores_stale_partial_in_space_check(archive, tmp_path, monkeypatch):
    """A crash leaves a partial file; it must not count as used space.

    Real case: a 62 GiB entry, 20 GiB free, and the partial from the
    crash holding the rest. The step overwrites the partial anyway.
    """
    path, files = archive
    info = inspect_archive(path)
    journal = start_in_place(info, tmp_path / "out", reserve=0)

    entry = journal.entries[0]
    target = extractor.target_path(journal.destination, entry)
    partial = target.with_name(target.name + extractor.PARTIAL_SUFFIX)
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(b"half-written garbage")

    # "Disk full" for as long as any stale partial is still there.
    def free(_):
        leftovers = list((tmp_path / "out").rglob("*" + extractor.PARTIAL_SUFFIX))
        return 0 if leftovers else 10**12

    monkeypatch.setattr(extractor, "free_space", free)

    resume(journal)
    assert_extracted(tmp_path / "out", files)
    assert not partial.exists()


def test_resume_keeps_finished_file_instead_of_rewriting(archive, tmp_path, monkeypatch):
    """Crash after the rename, before the truncate: the file is already whole."""
    path, files = archive

    def crash(progress):
        if progress.phase == "truncating" and progress.step == 2:
            raise Crash()

    with pytest.raises(Crash):
        extract_in_place(inspect_archive(path), tmp_path / "out", progress=crash)

    written = []
    real_write = extractor._write_entry

    def spy(fp, entry, *args, **kwargs):
        written.append(entry.name)
        return real_write(fp, entry, *args, **kwargs)

    monkeypatch.setattr(extractor, "_write_entry", spy)
    journal = Journal.load(journal_path_for(path))
    finished = journal.entries[1].name

    resume(journal)
    assert finished not in written
    assert_extracted(tmp_path / "out", files)
    assert not path.exists()


def test_journal_is_human_readable_json(archive, tmp_path):
    import json

    path, _ = archive
    journal = start_in_place(inspect_archive(path), tmp_path / "out")
    data = json.loads(journal.path.read_text(encoding="utf-8"))

    assert data["format"] == "annizip-journal"
    assert data["completed"] == 0
    offsets = [e["offset"] for e in data["entries"]]
    assert offsets == sorted(offsets, reverse=True)

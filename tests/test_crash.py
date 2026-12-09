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

"""Crash safety, the real way and the thorough way.

* Kill tests start an in-place extraction in a separate process and kill
  it at a random moment (no cleanup, no ``finally``), then resume. Set
  ``ANNIZIP_KILL_RUNS`` to repeat more (CI nightly uses 50).
* Property tests let Hypothesis pick the archive and the crash point,
  including the nastiest one: after the truncate, before the journal.
"""

import os
import random
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from annizip import extractor
from annizip.extractor import (
    extract_in_place,
    find_journal,
    journal_path_for,
    resume,
)
from annizip.inspector import inspect_archive
from annizip.locking import lock_path_for


KILL_RUNS = int(os.environ.get("ANNIZIP_KILL_RUNS", "3"))

CHILD = r"""
import sys, time
from pathlib import Path
from annizip import extractor
from annizip.inspector import inspect_archive

archive, destination = Path(sys.argv[1]), Path(sys.argv[2])

def slow(progress):
    time.sleep(0.004)

journal = extractor.find_journal(archive)
if journal is None:
    journal = extractor.start_in_place(inspect_archive(archive), destination)
print("started", flush=True)
extractor.resume(journal, progress=slow)
"""


def make_archive(path: Path, seed: int) -> dict[str, bytes]:
    rng = random.Random(seed)
    files = {}
    with zipfile.ZipFile(path, "w") as handle:
        for i in range(40):
            size = rng.randrange(0, 120_000)
            # Half compressible text, half random bytes.
            if i % 2:
                data = rng.randbytes(size)
            else:
                data = (f"line {i} " * (size // 8 + 1)).encode()[:size]
            name = f"dir{i % 4}/file{i:02}.bin"
            method = zipfile.ZIP_DEFLATED if i % 3 else zipfile.ZIP_STORED
            handle.writestr(name, data, compress_type=method)
            files[name] = data
    return files


def check(destination: Path, files: dict[str, bytes]):
    for name, data in files.items():
        assert (destination / name).read_bytes() == data, name
    leftovers = list(destination.rglob("*" + extractor.PARTIAL_SUFFIX))
    assert not leftovers


@pytest.mark.parametrize("run", range(KILL_RUNS))
def test_killed_process_resumes_cleanly(tmp_path, run):
    seed = random.randrange(1 << 30)
    archive = tmp_path / "victim.zip"
    destination = tmp_path / "out"
    files = make_archive(archive, seed)

    env = dict(os.environ, PYTHONPATH=str(Path(extractor.__file__).parents[1]))
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(archive), str(destination)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )

    try:
        assert child.stdout.readline().strip() == b"started", child.stderr.read()
        time.sleep(random.Random(seed).uniform(0.0, 0.6))
    finally:
        child.kill()  # TerminateProcess / SIGKILL: no cleanup runs
        child.wait()

    # Killed or (rarely) finished: either way resume must finish the job.
    journal = find_journal(archive)
    if journal is not None:
        resume(journal)

    check(destination, files)
    assert not archive.exists(), f"seed {seed}"
    assert not journal_path_for(archive).exists()
    assert not lock_path_for(archive).exists()


# ── Property tests ───────────────────────────────────


archives = st.lists(
    st.tuples(
        st.binary(min_size=0, max_size=4000),
        st.sampled_from([zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED,
                         zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA]),
    ),
    min_size=1,
    max_size=12,
)


class Crash(Exception):
    pass


@given(
    archives,
    st.integers(min_value=1, max_value=12),
    st.sampled_from(["extracting", "truncating", "journal", "stale"]),
)
def test_any_crash_point_resumes(contents, step, where):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        archive = root / "a.zip"
        files = {}
        with zipfile.ZipFile(archive, "w") as handle:
            for i, (data, method) in enumerate(contents):
                name = f"f{i}.bin"
                handle.writestr(name, data, compress_type=method)
                files[name] = data

        step = min(step, len(contents))
        destination = root / "out"
        info = inspect_archive(archive)

        interval = extractor.JOURNAL_SAVE_INTERVAL

        if where == "journal":
            # The worst moment: entry written, archive truncated, journal
            # not yet updated. Save #1 is the start; #step+1 ends `step`.
            real_save = extractor.Journal.save
            calls = {"n": 0}

            def save(self):
                calls["n"] += 1
                if calls["n"] == step + 1:
                    raise Crash()
                real_save(self)

            extractor.Journal.save = save
            extractor.JOURNAL_SAVE_INTERVAL = 0  # save after every step
            try:
                with pytest.raises(Crash):
                    extract_in_place(info, destination)
            finally:
                extractor.Journal.save = real_save
                extractor.JOURNAL_SAVE_INTERVAL = interval
        elif where == "stale":
            # The journal never caught up after the start: resume must
            # find its place from the archive length alone.
            extractor.JOURNAL_SAVE_INTERVAL = 10 ** 9

            def crash(progress):
                if progress.step == step and progress.phase == "extracting":
                    raise Crash()

            try:
                with pytest.raises(Crash):
                    extract_in_place(info, destination, progress=crash)
            finally:
                extractor.JOURNAL_SAVE_INTERVAL = interval
        else:
            def crash(progress):
                if progress.step == step and progress.phase == where:
                    raise Crash()

            with pytest.raises(Crash):
                extract_in_place(info, destination, progress=crash)

        resume(journal_path_for(archive))

        check(destination, files)
        assert not archive.exists()
        assert not journal_path_for(archive).exists()


@given(archives, st.integers(min_value=1, max_value=12))
def test_repeated_crashes_still_finish(contents, every):
    """Crash, resume, crash again... until it finishes."""
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        archive = root / "a.zip"
        files = {}
        with zipfile.ZipFile(archive, "w") as handle:
            for i, (data, method) in enumerate(contents):
                handle.writestr(f"f{i}.bin", data, compress_type=method)
                files[f"f{i}.bin"] = data

        destination = root / "out"
        seen = {"n": 0}

        def flaky(progress):
            if progress.phase == "extracting":
                seen["n"] += 1
                if seen["n"] % (every + 1) == 0:
                    raise Crash()

        try:
            extract_in_place(inspect_archive(archive), destination, progress=flaky)
        except Crash:
            for _ in range(100):
                try:
                    resume(journal_path_for(archive), progress=flaky)
                    break
                except Crash:
                    continue

        check(destination, files)
        assert not archive.exists()

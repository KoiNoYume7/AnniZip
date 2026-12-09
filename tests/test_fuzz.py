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

"""Damaged archives: AnniZip must fail cleanly and never write outside
the destination, whatever the bytes say."""

import io
import tempfile
import zipfile
from pathlib import Path

from hypothesis import given, strategies as st

from annizip.extractor import (
    ExtractionError,
    extract_copy,
    extract_in_place,
    verify_archive,
)
from annizip.inspector import inspect_archive


def seed_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as handle:
        handle.writestr("a.txt", b"hello " * 200, compress_type=zipfile.ZIP_DEFLATED)
        handle.writestr("sub/b.bin", bytes(range(256)) * 4)
        handle.writestr("sub/deeper/c.txt", b"c" * 900, compress_type=zipfile.ZIP_BZIP2)
        handle.writestr("empty/", b"")
        handle.writestr("d.txt", b"tail", compress_type=zipfile.ZIP_LZMA)
    return buffer.getvalue()


SEED = seed_archive()

# Clean failures. Anything else (IndexError, struct.error, an OSError
# from a nonsense file name...) is a bug.
CLEAN = (ExtractionError, ValueError)

mutations = st.lists(
    st.tuples(st.integers(0, len(SEED) - 1), st.integers(0, 255)),
    min_size=1,
    max_size=8,
)


def mutate(edits) -> bytes:
    data = bytearray(SEED)
    for offset, value in edits:
        data[offset] = value
    return bytes(data)


def outside(root: Path, allowed: set[Path]) -> list[Path]:
    """Everything under ``root`` that is not one of the allowed trees."""
    found = []
    for path in root.rglob("*"):
        if not any(path == a or a in path.parents for a in allowed):
            found.append(path)
    return found


def run(data: bytes, in_place: bool):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        archive = root / "fuzz.zip"
        archive.write_bytes(data)
        destination = root / "out"

        try:
            info = inspect_archive(archive)
        except CLEAN:
            return

        try:
            verify_archive(info)
        except CLEAN:
            pass

        try:
            if in_place:
                extract_in_place(info, destination)
            else:
                extract_copy(info, destination)
        except CLEAN:
            pass

        allowed = {archive, destination}
        allowed |= {root / (archive.name + suffix)
                    for suffix in (".annizip-journal", ".annizip-journal.tmp",
                                   ".annizip-lock")}
        assert outside(root, allowed) == []


@given(mutations)
def test_mutated_archive_copy(edits):
    run(mutate(edits), in_place=False)


@given(mutations)
def test_mutated_archive_in_place(edits):
    run(mutate(edits), in_place=True)


@given(st.integers(1, len(SEED) - 1))
def test_truncated_archive(length):
    run(SEED[:length], in_place=False)


@given(st.binary(max_size=400))
def test_random_bytes(data):
    run(data, in_place=False)

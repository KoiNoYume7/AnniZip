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

"""ZIP64: more than 65,535 entries, and an entry over 4 GiB.

Both are slow (minutes, and the big one needs ~10 GiB free), so they only
run with ``--run-slow`` or ``ANNIZIP_SLOW=1``.
"""

import shutil
import zipfile
import zlib

import pytest

from annizip.extractor import extract_in_place, verify_archive
from annizip.inspector import inspect_archive


pytestmark = pytest.mark.slow

GIB = 1024 ** 3


def test_more_than_65535_entries(tmp_path):
    archive = tmp_path / "many.zip"
    count = 70_000
    with zipfile.ZipFile(archive, "w") as handle:
        for i in range(count):
            handle.writestr(f"d{i // 1000:03}/f{i:05}.txt", str(i))

    info = inspect_archive(archive)
    assert len([e for e in info.entries if not e.is_directory]) == count
    assert verify_archive(info).ok

    extract_in_place(info, tmp_path / "out")
    assert not archive.exists()
    assert (tmp_path / "out" / "d069" / "f69999.txt").read_text() == "69999"
    assert sum(1 for p in (tmp_path / "out").rglob("*.txt")) == count


def test_entry_larger_than_4_gib(tmp_path):
    size = 4 * GIB + 12345
    if shutil.disk_usage(tmp_path).free < size + 6 * GIB:
        pytest.skip("needs about 10 GiB free")

    archive = tmp_path / "big.zip"
    block = b"\0" * (16 * 1024 * 1024)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        z.writestr("small-before.txt", b"before")
        with z.open("huge.bin", "w", force_zip64=True) as out:
            left = size
            while left:
                chunk = block[: min(left, len(block))]
                out.write(chunk)
                left -= len(chunk)
        z.writestr("small-after.txt", b"after")

    info = inspect_archive(archive)
    huge = next(e for e in info.entries if e.name == "huge.bin")
    assert huge.size == size

    extract_in_place(info, tmp_path / "out")

    target = tmp_path / "out" / "huge.bin"
    assert target.stat().st_size == size
    crc = 0
    with open(target, "rb") as handle:
        while chunk := handle.read(len(block)):
            crc = zlib.crc32(chunk, crc)
    assert crc == huge.crc
    assert (tmp_path / "out" / "small-after.txt").read_bytes() == b"after"

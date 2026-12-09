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

import zipfile

import pytest

from annizip.inspector import inspect_archive
from annizip.planner import create_plan


def test_archive_inspection(tmp_path):
    path = tmp_path / "test.zip"

    with zipfile.ZipFile(
        path, "w", zipfile.ZIP_DEFLATED
    ) as archive:
        archive.writestr("folder/", b"")
        archive.writestr("folder/a.txt", b"A" * 1000)
        archive.writestr("b.txt", b"B" * 2000)

    info = inspect_archive(path)

    assert info.file_count == 2
    assert info.directory_count == 1
    assert info.extracted_size == 3000
    assert info.largest_file.name == "b.txt"


def test_read_only_operations(tmp_path):
    path = tmp_path / "test.zip"

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("test.txt", b"Hello AnniZip")

    original = path.read_bytes()

    info = inspect_archive(path)

    create_plan(
        info,
        free_space=10000,
        safety_margin=0,
    )

    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "name",
    [
        "../escape.txt",
        "/absolute.txt",
        "C:/absolute.txt",
        "folder/../../escape.txt",
        "CON.txt",
        "folder/NUL",
        "file.txt:stream",
    ],
)
def test_unsafe_paths(tmp_path, name):
    path = tmp_path / "unsafe.zip"

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(name, b"test")

    with pytest.raises(ValueError):
        inspect_archive(path)


def test_duplicate_windows_paths(tmp_path):
    path = tmp_path / "duplicate.zip"

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("File.txt", b"first")
        archive.writestr("file.txt", b"second")

    with pytest.raises(ValueError):
        inspect_archive(path)


def test_file_directory_conflict(tmp_path):
    path = tmp_path / "conflict.zip"

    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("folder", b"file")
        archive.writestr("folder/file.txt", b"test")

    with pytest.raises(ValueError):
        inspect_archive(path)


def test_invalid_archive(tmp_path):
    path = tmp_path / "invalid.zip"
    path.write_bytes(b"Not a ZIP archive")

    with pytest.raises(zipfile.BadZipFile):
        inspect_archive(path)
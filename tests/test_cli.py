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

import sys
import zipfile

import pytest

from annizip import cli, extractor
from annizip.inspector import inspect_archive


@pytest.fixture
def archive_path(tmp_path):
    path = tmp_path / "pack.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("a/one.txt", b"1" * 5000)
        archive.writestr("a/two.txt", b"2" * 7000)
        archive.writestr("three.txt", b"3" * 100)
    return path


def run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["annizip", *argv])
    return cli.main()


def test_extract_copy(monkeypatch, archive_path, tmp_path):
    original = archive_path.read_bytes()
    out = tmp_path / "out"

    assert run(monkeypatch, "extract", str(archive_path), "-o", str(out), "--reserve", "0") == 0

    assert (out / "a" / "two.txt").read_bytes() == b"2" * 7000
    assert archive_path.read_bytes() == original


def test_extract_default_destination(monkeypatch, archive_path):
    assert run(monkeypatch, "extract", str(archive_path), "--reserve", "0") == 0
    assert (archive_path.parent / "pack" / "three.txt").exists()


def test_in_place_requires_typed_confirmation(monkeypatch, archive_path, tmp_path):
    original = archive_path.read_bytes()
    monkeypatch.setattr("builtins.input", lambda _: "yes")

    code = run(
        monkeypatch, "extract", str(archive_path), "--in-place",
        "-o", str(tmp_path / "out"), "--reserve", "0",
    )

    assert code == 1
    assert archive_path.read_bytes() == original


def test_in_place_with_yes(monkeypatch, archive_path, tmp_path):
    out = tmp_path / "out"
    code = run(
        monkeypatch, "extract", str(archive_path), "--in-place", "-y",
        "-o", str(out), "--reserve", "0",
    )

    assert code == 0
    assert not archive_path.exists()
    assert (out / "a" / "one.txt").read_bytes() == b"1" * 5000


def test_resume_command(monkeypatch, archive_path, tmp_path, capsys):
    out = tmp_path / "out"

    class Crash(Exception):
        pass

    def crash(progress):
        if progress.step == 2 and progress.phase == "extracting":
            raise Crash()

    with pytest.raises(Crash):
        extractor.extract_in_place(inspect_archive(archive_path), out, progress=crash)

    # A second in-place start is turned away towards resume.
    assert run(monkeypatch, "extract", str(archive_path), "--in-place", "-y") == 1
    assert "annizip resume" in capsys.readouterr().err

    assert run(monkeypatch, "resume", str(archive_path)) == 0
    assert not archive_path.exists()
    assert (out / "three.txt").read_bytes() == b"3" * 100


def test_resume_without_journal(monkeypatch, archive_path):
    assert run(monkeypatch, "resume", str(archive_path)) == 1

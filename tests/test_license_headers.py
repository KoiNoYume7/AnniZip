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

"""Every source file must credit KoiNoYume7 and carry the GPL notice.

New files fail this test until the header is added, so the credit can
never silently go missing. Copy the header from any existing file.
"""

import re
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]

PATTERNS = (
    "src/**/*.py",
    "src/**/*.tcss",
    "tests/**/*.py",
    ".github/**/*.yml",
    "pyproject.toml",
)

COPYRIGHT = re.compile(r"Copyright \(C\) (\d{4})(?:-\d{4})? KoiNoYume7")
SPDX = "SPDX-License-Identifier: GPL-3.0-or-later"


def source_files():
    files = set()
    for pattern in PATTERNS:
        files.update(
            path for path in ROOT.glob(pattern)
            if "__pycache__" not in path.parts
        )
    return sorted(files)


def test_there_are_files_to_check():
    assert len(source_files()) > 10


@pytest.mark.parametrize(
    "path", source_files(), ids=lambda p: p.relative_to(ROOT).as_posix()
)
def test_file_has_copyright_header(path):
    head = "\n".join(path.read_text(encoding="utf-8").splitlines()[:25])

    assert COPYRIGHT.search(head), (
        f"{path.relative_to(ROOT)} is missing the "
        f"'Copyright (C) <year> KoiNoYume7' header"
    )
    assert SPDX in head, f"{path.relative_to(ROOT)} is missing '{SPDX}'"
    assert "GNU General Public License" in head


def test_license_file_is_gpl3():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "GNU GENERAL PUBLIC LICENSE" in text
    assert "Version 3, 29 June 2007" in text


def test_package_metadata_credits_author():
    import annizip

    assert annizip.__author__ == "KoiNoYume7"
    assert annizip.__license__ == "GPL-3.0-or-later"

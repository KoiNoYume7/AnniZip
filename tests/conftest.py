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

"""Shared test configuration.

Slow tests (multi-GiB ZIP64 archives, long kill campaigns) are skipped
unless ``--run-slow`` is given or ``ANNIZIP_SLOW=1`` is set; CI runs them
nightly.

Hypothesis has two profiles, picked with ``HYPOTHESIS_PROFILE``:
``dev`` (default, quick) and ``ci`` (many more examples).
"""

import os

import pytest
from hypothesis import HealthCheck, settings


settings.register_profile(
    "dev",
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.register_profile(
    "ci",
    max_examples=300,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


def pytest_addoption(parser):
    parser.addoption(
        "--run-slow",
        action="store_true",
        default=False,
        help="run slow tests (large ZIP64 archives, long kill campaigns)",
    )


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-slow") or os.environ.get("ANNIZIP_SLOW") == "1":
        return

    skip = pytest.mark.skip(reason="slow: use --run-slow or ANNIZIP_SLOW=1")
    for item in items:
        if "slow" in item.keywords:
            item.add_marker(skip)

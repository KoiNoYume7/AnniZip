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

from textual.widgets import (
    DataTable,
    Input,
    Static,
    TabbedContent,
)

from annizip.tui.app import AnniZipApp
from annizip.tui.screens import OpenArchiveScreen
from annizip.tui.widgets import MetricCard


@pytest.fixture
def archive_path(tmp_path):

    path = tmp_path / "sample.zip"

    with zipfile.ZipFile(
        path,
        "w",
        zipfile.ZIP_DEFLATED,
    ) as archive:

        archive.writestr(
            "folder/alpha.txt",
            b"A" * 1000,
        )

        archive.writestr(
            "folder/beta.txt",
            b"B" * 2000,
        )

    return path


async def wait_for_archive(app, pilot):

    for _ in range(100):

        if app.archive is not None and not app.loading:
            return

        await pilot.pause(0.05)

    pytest.fail("Archive loading timed out.")


async def test_app_launch():

    app = AnniZipApp()

    async with app.run_test(size=(120, 40)):

        assert app.archive is None

        assert app.query_one(
            "#main-tabs", TabbedContent
        ).active == "overview"


async def test_open_dialog():

    app = AnniZipApp()

    async with app.run_test(size=(120, 40)) as pilot:

        await pilot.press("ctrl+o")
        await pilot.pause()

        assert isinstance(
            app.screen,
            OpenArchiveScreen,
        )

        await pilot.press("escape")
        await pilot.pause()

        assert not isinstance(
            app.screen,
            OpenArchiveScreen,
        )


async def test_load_archive(archive_path):

    app = AnniZipApp(archive_path)

    async with app.run_test(size=(120, 40)) as pilot:

        await wait_for_archive(app, pilot)

        assert app.archive.file_count == 2
        assert app.archive.extracted_size == 3000
        assert app.plan is not None

        metric = app.query_one(
            "#file-count", MetricCard
        )

        assert metric.value == "2"


async def test_search_contents(archive_path):

    app = AnniZipApp(archive_path)

    async with app.run_test(size=(120, 40)) as pilot:

        await wait_for_archive(app, pilot)

        app.query_one(
            "#main-tabs", TabbedContent
        ).active = "contents"

        await pilot.pause()

        search = app.query_one(
            "#file-search", Input
        )

        search.value = "alpha"

        await pilot.pause()

        table = app.query_one(
            "#file-table", DataTable
        )

        assert table.row_count == 1


async def test_simulation_override(archive_path):

    app = AnniZipApp(archive_path)

    async with app.run_test(size=(120, 40)) as pilot:

        await wait_for_archive(app, pilot)

        app.query_one(
            "#free-space", Input
        ).value = "80"

        app.query_one(
            "#reserve", Input
        ).value = "5"

        app.simulate()

        assert app.plan.feasible
        assert app.plan.initial_free == 80 * 1024**3


async def test_insufficient_storage(archive_path):

    app = AnniZipApp(archive_path)

    async with app.run_test(size=(120, 40)) as pilot:

        await wait_for_archive(app, pilot)

        app.query_one(
            "#free-space", Input
        ).value = "0"

        app.simulate()

        assert not app.plan.feasible

        result = app.query_one(
            "#plan-result", Static
        )

        assert result.has_class("warning-panel")


async def test_archive_remains_unchanged(archive_path):

    original = archive_path.read_bytes()

    app = AnniZipApp(archive_path)

    async with app.run_test(size=(120, 40)) as pilot:

        await wait_for_archive(app, pilot)
        app.simulate()

    assert archive_path.read_bytes() == original

# ── Extraction view ──────────────────────────────────

from annizip import extractor  # noqa: E402
from annizip.inspector import inspect_archive  # noqa: E402
from annizip.tui.screens import ConsumeScreen  # noqa: E402


async def wait_until(pilot, condition, message):
    for _ in range(200):
        if condition():
            return
        await pilot.pause(0.05)
    pytest.fail(message)


async def test_copy_extraction_from_ui(archive_path, tmp_path):

    original = archive_path.read_bytes()
    out = tmp_path / "copied"
    app = AnniZipApp(archive_path)

    async with app.run_test(size=(140, 50)) as pilot:
        await wait_for_archive(app, pilot)

        app.query_one("#destination", Input).value = str(out)
        app.query_one("#reserve", Input).value = "0"
        app.extract_mode = "copy"
        app.start_extraction()

        await wait_until(pilot, lambda: not app.extracting, "copy never finished")

        assert app.monitor.state == "done"
        assert not app.consumed

    assert (out / "folder" / "alpha.txt").read_bytes() == b"A" * 1000
    assert archive_path.read_bytes() == original


async def test_in_place_extraction_needs_confirmation(archive_path, tmp_path):

    out = tmp_path / "consumed"
    app = AnniZipApp(archive_path)

    async with app.run_test(size=(140, 50)) as pilot:
        await wait_for_archive(app, pilot)

        app.query_one("#destination", Input).value = str(out)
        app.query_one("#reserve", Input).value = "0"
        app.extract_mode = "in-place"
        app.start_extraction()
        await pilot.pause()

        assert isinstance(app.screen, ConsumeScreen)

        # Escape keeps the archive.
        await pilot.press("escape")
        await pilot.pause()
        assert archive_path.exists() and not app.extracting

        app.start_extraction()
        await pilot.pause()
        await pilot.click("#consume")

        await wait_until(pilot, lambda: app.consumed, "in-place never finished")
        assert app.monitor.state == "done"

    assert not archive_path.exists()
    assert (out / "folder" / "beta.txt").read_bytes() == b"B" * 2000


async def test_interrupted_archive_opens_from_journal(archive_path, tmp_path):

    out = tmp_path / "resumed"

    class Crash(Exception):
        pass

    def crash(progress):
        if progress.step == 2 and progress.phase == "extracting":
            raise Crash()

    with pytest.raises(Crash):
        extractor.extract_in_place(
            inspect_archive(archive_path), out, progress=crash,
        )

    app = AnniZipApp(archive_path)

    async with app.run_test(size=(140, 50)) as pilot:
        await wait_for_archive(app, pilot)

        assert app.journal is not None
        assert app.query_one("#overview-resume").display
        assert app.query_one("#start-extract").disabled

        app.resume_extraction()
        await wait_until(pilot, lambda: app.consumed, "resume never finished")
        assert app.journal is None

    assert not archive_path.exists()
    assert (out / "folder" / "alpha.txt").read_bytes() == b"A" * 1000


async def test_verify_button(archive_path):

    original = archive_path.read_bytes()
    app = AnniZipApp(archive_path)

    async with app.run_test(size=(140, 50)) as pilot:
        await wait_for_archive(app, pilot)
        app.action_goto("extract")
        await pilot.pause()

        await pilot.click("#verify-archive")
        await wait_until(pilot, lambda: not app.extracting, "verify never finished")

        assert app.monitor.state == "done"
        assert not app.consumed

    assert archive_path.read_bytes() == original
    assert sorted(p.name for p in archive_path.parent.iterdir()) == [archive_path.name]

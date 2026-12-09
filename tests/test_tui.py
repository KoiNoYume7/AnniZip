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